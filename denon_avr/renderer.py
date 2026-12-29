"""
The receiver's UPnP media renderer, the audio path of Zone 2 and Zone 3.

A receiver has one network stream. The main zone plays it over AirPlay (or DLNA) through
Music Assistant's own providers. A second zone has no audio protocol of its own, so its
protocol plays the stream itself: it switches the zone to the network input and hands the
stream URL to the receiver's media renderer (AVTransport). The main zone stays where it is,
for example on the TV (zone test on an AVR-X2600H, 19.12.2026, with the HEOS app and AirPlay).

The renderer is found by the description URL Music Assistant's DLNA provider already knows for
the receiver, else by an SSDP search: unicast to the receiver, then multicast (many receivers
answer only that), keeping the answer from the receiver's address.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from aiohttp import ClientError
from async_upnp_client.aiohttp import AiohttpSessionRequester
from async_upnp_client.client_factory import UpnpFactory
from async_upnp_client.exceptions import UpnpError
from async_upnp_client.profiles.dlna import DmrDevice
from async_upnp_client.search import async_search

if TYPE_CHECKING:
    import aiohttp
    from async_upnp_client.utils import CaseInsensitiveDict

SSDP_PORT = 1900
MEDIA_RENDERER = "urn:schemas-upnp-org:device:MediaRenderer:1"
SEARCH_TIMEOUT = 4

RENDERER_ERRORS: tuple[type[Exception], ...] = (UpnpError, ClientError, TimeoutError, OSError)


def is_unreadable(err: Exception) -> bool:
    """
    Return whether the renderer answered, but with text that is no valid UTF-8.

    Denon receivers return titles with special characters in an encoding of their own
    (music-assistant/support#5457). The renderer is there and plays.

    :param err: The error of a request to the renderer.
    """
    return isinstance(err, UpnpError) and isinstance(err.__cause__, UnicodeDecodeError)


async def find_description_url(host: str) -> str | None:
    """
    Return the description URL of the media renderer at a host, or None.

    :param host: The IP address of the receiver.
    """
    for target in ((host, SSDP_PORT), None):
        if (location := await _search(host, target)) is not None:
            return location
    return None


async def _search(host: str, target: tuple[str, int] | None) -> str | None:
    """
    Search for media renderers and return the location of the one at a host, or None.

    :param host: The IP address of the receiver.
    :param target: Where to send the search; None for the multicast group.
    """
    found: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    async def on_response(info: CaseInsensitiveDict) -> None:
        location = info.get("location")
        if location and urlparse(location).hostname == host and not found.done():
            found.set_result(location)

    try:
        if target is None:
            await async_search(on_response, timeout=SEARCH_TIMEOUT, search_target=MEDIA_RENDERER)
        else:
            await async_search(
                on_response, timeout=SEARCH_TIMEOUT, search_target=MEDIA_RENDERER, target=target
            )
    except OSError:
        return None
    return found.result() if found.done() else None


class ReceiverRenderer:
    """The media renderer of one receiver, set up on first use and kept."""

    def __init__(self, host: str, session: aiohttp.ClientSession, logger: logging.Logger) -> None:
        """
        Initialize the renderer.

        :param host: The IP address of the receiver.
        :param session: The HTTP session of the server.
        :param logger: The logger of the receiver.
        """
        self.host = host
        self.logger = logger
        self._factory = UpnpFactory(
            AiohttpSessionRequester(session, with_sleep=True), non_strict=True
        )
        self._device: DmrDevice | None = None
        self._lock = asyncio.Lock()

    async def async_get_device(self, known_urls: Iterable[str] = ()) -> DmrDevice:
        """
        Return the renderer, finding it first if needed.

        :param known_urls: Description URLs of the receiver known elsewhere (the DLNA provider).
        :raises UpnpError: When the receiver has no media renderer that answers.
        """
        async with self._lock:
            if self._device is None:
                description_url = next(
                    (url for url in known_urls if urlparse(url).hostname == self.host), None
                ) or await find_description_url(self.host)
                if description_url is None:
                    raise UpnpError(f"No media renderer answers at {self.host}")
                upnp_device = await self._factory.async_create_device(description_url)
                self._device = DmrDevice(upnp_device, None)
                self.logger.debug("Media renderer at %s", description_url)
            return self._device

    def forget(self) -> None:
        """Find the renderer again next time, for example after the receiver's address changed."""
        self._device = None
