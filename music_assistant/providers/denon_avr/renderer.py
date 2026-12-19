"""
The receiver's UPnP media renderer, the audio path of Zone 2 and Zone 3.

A receiver has one network stream. The main zone plays it over AirPlay (or DLNA) through
Music Assistant's own providers. A second zone has no audio protocol of its own, so its
protocol plays the stream itself: it switches the zone to the network input and hands the
stream URL to the receiver's media renderer (AVTransport). The main zone stays where it is,
for example on the TV (zone test on an AVR-X2600H, 19.12.2026, with the HEOS app and AirPlay).

The renderer is found by a unicast SSDP search to the receiver.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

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


async def find_description_url(host: str) -> str | None:
    """
    Return the description URL of the media renderer at a host, or None.

    :param host: The IP address of the receiver.
    """
    found: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    async def on_response(info: CaseInsensitiveDict) -> None:
        location = info.get("location")
        if location and not found.done():
            found.set_result(location)

    try:
        await async_search(
            on_response,
            timeout=SEARCH_TIMEOUT,
            search_target=MEDIA_RENDERER,
            target=(host, SSDP_PORT),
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

    async def async_get_device(self) -> DmrDevice:
        """
        Return the renderer, finding it first if needed.

        :raises UpnpError: When the receiver has no media renderer that answers.
        """
        async with self._lock:
            if self._device is None:
                description_url = await find_description_url(self.host)
                if description_url is None:
                    raise UpnpError(f"No media renderer answers at {self.host}")
                upnp_device = await self._factory.async_create_device(description_url)
                self._device = DmrDevice(upnp_device, None)
                self.logger.debug("Media renderer at %s", description_url)
            return self._device

    def forget(self) -> None:
        """Find the renderer again next time, for example after the receiver's address changed."""
        self._device = None
