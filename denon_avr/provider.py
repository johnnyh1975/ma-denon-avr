"""The Denon & Marantz AVR player provider: finds the receivers and registers their zones."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from typing import Any, cast

import httpx
from music_assistant_models.config_entries import ConfigEntry, ConfigValueOption
from music_assistant_models.enums import ConfigEntryType

from music_assistant.helpers.util import get_mac_address, is_valid_mac_address
from music_assistant.models.player_provider import PlayerProvider

from ._vendor.denonavr import async_discover
from ._vendor.denonavr.exceptions import DenonAvrError
from .constants import (
    CONF_EXTRA_ZONES,
    CONF_MANUAL_IPS,
    CONF_SSDP_DISCOVERY,
    CONF_USE_TELNET,
    DESCRIPTION_RETRIES,
    DESCRIPTION_RETRY_DELAY,
    DOMAIN,
    EXTRA_ZONES,
    REDISCOVERY_FIRST_DELAYS,
    REDISCOVERY_INTERVAL,
    SSDP_TIMEOUT,
    ZONE_2,
    ZONE_3,
    ZONE_MAIN,
)
from .player import DenonZonePlayer
from .receiver import UNREACHABLE_ERRORS, DenonReceiver
from .renderer import ReceiverRenderer


def protocol_id_for(receiver_id: str, zone: str) -> str:
    """
    Return the protocol id of a zone of a receiver.

    :param receiver_id: What identifies the receiver: its serial number, else its MAC
        address, else its host.
    :param zone: The zone (Main, Zone2, Zone3).
    """
    clean = re.sub(r"[^0-9a-z]", "", receiver_id.lower())
    return f"{DOMAIN}_{clean}_{zone.lower()}"


async def resolve_host(host: str) -> str:
    """
    Return the IPv4 address of a host, or the host itself when it is none or unknown.

    AirPlay, DLNA and the media renderer of a receiver are found by its IP address, so a
    host name from the settings is resolved before it is used.

    :param host: An IP address or a host name.
    """
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return host
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, None, family=socket.AF_INET)
    except OSError, UnicodeError:
        return host
    return str(found[0][4][0]) if found else host


class DenonAvrProvider(PlayerProvider):
    """Player provider for Denon and Marantz AV receivers (control, no audio of its own)."""

    _receivers: dict[str, DenonReceiver]
    _discovery_lock: asyncio.Lock
    _http_client: httpx.AsyncClient | None
    _undescribed: dict[str, int]
    _rediscoveries: int

    async def handle_async_init(self) -> None:
        """Set up the provider's own state and the HTTP client all receivers share."""
        self._receivers = {}
        # how often a receiver answered without its description, by address
        self._undescribed = {}
        self._rediscoveries = 0
        self._discovery_lock = asyncio.Lock()
        # making a client loads the SSL certificates: not in the event loop
        self._http_client = await asyncio.to_thread(httpx.AsyncClient)

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the settings of the provider."""
        return (
            ConfigEntry(
                key=CONF_SSDP_DISCOVERY,
                type=ConfigEntryType.BOOLEAN,
                default_value=True,
            ),
            ConfigEntry(
                key=CONF_MANUAL_IPS,
                type=ConfigEntryType.STRING,
                default_value=[],
                required=False,
                multi_value=True,
            ),
            ConfigEntry(
                key=CONF_EXTRA_ZONES,
                type=ConfigEntryType.STRING,
                default_value=[ZONE_2, ZONE_3],
                required=False,
                multi_value=True,
                options=[
                    ConfigValueOption(title=ZONE_2, value=ZONE_2),
                    ConfigValueOption(title=ZONE_3, value=ZONE_3),
                ],
            ),
            ConfigEntry(
                key=CONF_USE_TELNET,
                type=ConfigEntryType.BOOLEAN,
                default_value=False,
                advanced=True,
            ),
        )

    async def loaded_in_mass(self) -> None:
        """Look for receivers now and again every few minutes, sooner at first."""
        self._schedule_rediscovery()

    async def unload(self, is_removed: bool = False) -> None:
        """Close the connections to the receivers."""
        self.mass.cancel_timer(f"{self.instance_id}_rediscover")
        self.mass.cancel_timer(f"{self.instance_id}_undescribed")
        # a discovery that runs right now sees self.unloading and stops
        async with self._discovery_lock:
            for receiver in self._receivers.values():
                for protocol in list(receiver.protocols.values()):
                    protocol.cancel_timers()
                await receiver.async_close()
            self._receivers.clear()
            if self._http_client is not None:
                await self._http_client.aclose()
                self._http_client = None

    # --- discovery ---

    async def discover_players(self) -> None:
        """Register the zones of every receiver found or configured that has no protocol yet."""
        if self.unloading:
            return
        async with self._discovery_lock:
            hosts = set(cast("list[str]", self.config.get_value(CONF_MANUAL_IPS) or []))
            if self.config.get_value(CONF_SSDP_DISCOVERY, True):
                hosts.update(await self._async_ssdp_hosts())
            # a host name and the address behind it are one receiver
            addresses = {await resolve_host(h.strip()) for h in hosts if h.strip()}
            for host in sorted(addresses):
                if self._stopping():
                    return
                try:
                    await self._setup_receiver(host)
                except Exception:  # one receiver must not stop the others
                    self.logger.exception("Setting up the receiver at %s failed", host)

    def _stopping(self) -> bool:
        """Return whether the provider unloads: it may start to while discovery awaits."""
        return self.unloading

    async def _async_ssdp_hosts(self) -> list[str]:
        """Return the hosts of the receivers that answer an SSDP search."""

        def discover() -> list[dict[str, Any]]:
            # the search reads the network adapters and makes its own HTTP client, both
            # blocking: it runs in a thread with an event loop of its own
            return cast("list[dict[str, Any]]", asyncio.run(async_discover()))

        try:
            # the thread is left to finish on its own after the timeout: unload and the
            # manual addresses do not wait for a slow network
            found = await asyncio.wait_for(asyncio.to_thread(discover), SSDP_TIMEOUT)
        except Exception as err:  # noqa: BLE001 - the manual addresses are still tried
            self.logger.debug("SSDP discovery failed: %r", err)
            return []
        return [str(item["host"]) for item in found if item.get("host")]

    async def _rediscover(self) -> None:
        """Find receivers that were off or away, then schedule the next look."""
        try:
            await self.discover_players()
        finally:
            if not self.unloading:
                self._schedule_rediscovery()

    def _schedule_rediscovery(self) -> None:
        """Schedule the next look for receivers."""
        delay = (
            REDISCOVERY_FIRST_DELAYS[self._rediscoveries]
            if self._rediscoveries < len(REDISCOVERY_FIRST_DELAYS)
            else REDISCOVERY_INTERVAL
        )
        self._rediscoveries += 1
        self.mass.call_later(delay, self._rediscover, task_id=f"{self.instance_id}_rediscover")

    async def _replace_receiver(self, protocol: DenonZonePlayer, receiver: DenonReceiver) -> None:
        """
        Hand a protocol the connection of its receiver found again, and close the old one.

        :param protocol: The protocol of a zone of the receiver.
        :param receiver: The new connection to the receiver.
        """
        old = protocol.receiver
        protocol.attach_receiver(receiver)
        if old is receiver:
            return
        await self._close_if_unused(old)

    async def _close_if_unused(self, receiver: DenonReceiver) -> None:
        """
        Close a connection that no attached protocol uses any more.

        :param receiver: The connection to a receiver.
        """
        if receiver.protocols:
            return
        if self._receivers.get(receiver.host) is receiver:
            del self._receivers[receiver.host]
        await receiver.async_close()

    async def _setup_receiver(self, host: str) -> None:
        """
        Connect to a receiver, unless that happened already, and register its zones.

        A known receiver gets back the zones whose players were switched off or removed and
        are wanted again.

        :param host: The IP address or host name of the receiver.
        """
        receiver = self._receivers.get(host)
        new = receiver is None
        if receiver is None:
            receiver = await self._connect(host)
            if receiver is None:
                return
        wanted = False
        for zone, zone_avr in receiver.zones.items():
            if zone != ZONE_MAIN and zone_avr.power is None:
                # the receiver reports no state for a zone it does not have
                continue
            wanted = await self._register_zone(receiver, zone) or wanted
        if not wanted:
            # every player of the receiver is switched off: no connection, no telnet slot;
            # the next discovery finds it again
            await self._close_if_unused(receiver)
        elif new:
            await receiver.async_start_telnet()

    async def _connect(self, host: str) -> DenonReceiver | None:
        """
        Connect to a receiver not known yet, or found at a new address.

        :param host: The IP address or host name of the receiver.
        :return: The connection, or None when the receiver does not answer or is known
            under another address and still answers there.
        """
        extra_zones = [
            zone
            for zone in cast("list[str]", self.config.get_value(CONF_EXTRA_ZONES) or [])
            if zone in EXTRA_ZONES
        ]
        if self._stopping():
            return None
        receiver = DenonReceiver(
            host,
            self.logger,
            extra_zones=extra_zones,
            use_telnet=bool(self.config.get_value(CONF_USE_TELNET, False)),
            http_client=self._http_client,
        )
        try:
            await receiver.async_setup()
        except (*UNREACHABLE_ERRORS, DenonAvrError) as err:
            self.logger.debug("Receiver at %s is not available: %s", host, err)
            await receiver.async_close()
            return None
        if not receiver.described:
            tries = self._undescribed[host] = self._undescribed.get(host, 0) + 1
            if tries <= DESCRIPTION_RETRIES:
                # without the serial number its players would get other ids, and with them
                # default settings: ask again once it has started
                self.logger.info("Receiver at %s is still starting, trying again soon", host)
                await receiver.async_close()
                self.mass.call_later(
                    DESCRIPTION_RETRY_DELAY,
                    self.discover_players,
                    task_id=f"{self.instance_id}_undescribed",
                )
                return None
        self._undescribed.pop(host, None)
        mac = await get_mac_address(host)
        receiver.mac_address = mac if is_valid_mac_address(mac) else None
        receiver.receiver_id = receiver.serial_number or receiver.mac_address or host
        known = next(
            (
                other
                for other in self._receivers.values()
                if other.receiver_id == receiver.receiver_id
            ),
            None,
        )
        if known is not None and not await self._still_answers(known):
            # the receiver moved to this address, and nothing polled the old one since
            known = None
        if known is not None or self.unloading:
            # the same receiver under a second address (a host name and its IP address):
            # keep the connection that works, or the two would take turns
            await receiver.async_close()
            return None
        self._receivers[host] = receiver
        receiver.on_unused = self._close_when_unused
        receiver.renderer = ReceiverRenderer(host, self.mass.http_session, receiver.logger)
        self.logger.info(
            "Found %s %s at %s (%s)", receiver.manufacturer, receiver.model, host, receiver.name
        )
        return receiver

    async def _still_answers(self, receiver: DenonReceiver) -> bool:
        """
        Return whether a known connection still reaches its receiver.

        Its available flag changes only when something polls it, and nothing does while
        every player of the receiver is switched off.

        :param receiver: The known connection.
        """
        try:
            await receiver.async_update(settings=False)
        except (*UNREACHABLE_ERRORS, DenonAvrError):
            return False
        return receiver.available

    async def _close_when_unused(self, receiver: DenonReceiver) -> None:
        """
        Close a connection once its last zone player left it, unless the provider unloads.

        :param receiver: The connection to a receiver.
        """
        if not self.unloading:
            await self._close_if_unused(receiver)

    async def _register_zone(self, receiver: DenonReceiver, zone: str) -> bool:
        """
        Register the protocol of a zone, or hand it the receiver's new connection.

        :param receiver: The receiver.
        :param zone: The zone (Main, Zone2, Zone3).
        :return: Whether the zone's player is wanted: False when the user switched it off.
        """
        protocol_id = protocol_id_for(receiver.receiver_id, zone)
        if (existing := self.get_protocol(protocol_id)) is not None:
            existing = cast("DenonZonePlayer", existing)
            if existing.receiver is not receiver:
                # the receiver came back, maybe at another address: hand the protocol the
                # new connection and close the old one
                await self._replace_receiver(existing, receiver)
            return True
        if not self.mass.players.wants_protocol(protocol_id):
            # the user switched the player off: nothing to build; it comes back through a
            # discovery once it is switched on again
            return False
        protocol = DenonZonePlayer(
            self, protocol_id, receiver, zone, mac_address=receiver.mac_address
        )
        if not self.mass.players.wants_protocol(protocol_id, protocol):
            return False
        await self.mass.players.register(protocol)
        return True
