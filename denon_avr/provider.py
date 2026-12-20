"""The Denon & Marantz AVR player provider: finds the receivers and registers their zones."""

from __future__ import annotations

import asyncio
import re
from typing import cast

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
    DOMAIN,
    EXTRA_ZONES,
    REDISCOVERY_INTERVAL,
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


class DenonAvrProvider(PlayerProvider):
    """Player provider for Denon and Marantz AV receivers (control, no audio of its own)."""

    _receivers: dict[str, DenonReceiver]
    _discovery_lock: asyncio.Lock

    async def handle_async_init(self) -> None:
        """Set up the provider's own state."""
        self._receivers = {}
        self._discovery_lock = asyncio.Lock()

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
        """Look for receivers now and again every few minutes."""
        self.mass.call_later(
            REDISCOVERY_INTERVAL, self._rediscover, task_id=f"{self.instance_id}_rediscover"
        )

    async def unload(self, is_removed: bool = False) -> None:
        """Close the connections to the receivers."""
        self.mass.cancel_timer(f"{self.instance_id}_rediscover")
        for receiver in self._receivers.values():
            for protocol in receiver.protocols.values():
                protocol.cancel_timers()
            await receiver.async_close()
        self._receivers.clear()

    # --- discovery ---

    async def discover_players(self) -> None:
        """Register the zones of every receiver found or configured that has no protocol yet."""
        async with self._discovery_lock:
            hosts = set(cast("list[str]", self.config.get_value(CONF_MANUAL_IPS) or []))
            if self.config.get_value(CONF_SSDP_DISCOVERY, True):
                try:
                    found = await async_discover()
                except (OSError, DenonAvrError) as err:
                    self.logger.debug("SSDP discovery failed: %s", err)
                    found = []
                hosts.update(item["host"] for item in found if item.get("host"))
            for host in sorted(h.strip() for h in hosts if h.strip()):
                await self._setup_receiver(host)

    async def _rediscover(self) -> None:
        """Find receivers that were off or away, then schedule the next look."""
        try:
            await self.discover_players()
        finally:
            self.mass.call_later(
                REDISCOVERY_INTERVAL, self._rediscover, task_id=f"{self.instance_id}_rediscover"
            )

    async def _replace_receiver(self, protocol: DenonZonePlayer, receiver: DenonReceiver) -> None:
        """
        Hand a protocol the connection of its receiver found again, and close the old one.

        :param protocol: The protocol of a zone of the receiver.
        :param receiver: The new connection to the receiver.
        """
        old = protocol.receiver
        protocol.attach_receiver(receiver)
        if old is receiver or old.protocols:
            return
        # the last protocol left the old connection: nothing uses it any more
        if self._receivers.get(old.host) is old:
            del self._receivers[old.host]
        await old.async_close()

    async def _setup_receiver(self, host: str) -> None:
        """
        Connect to a receiver and register its zones, unless that happened already.

        :param host: The IP address or host name of the receiver.
        """
        if host in self._receivers:
            # known: its protocols poll it and pick it up again once it answers
            return
        extra_zones = [
            zone
            for zone in cast("list[str]", self.config.get_value(CONF_EXTRA_ZONES) or [])
            if zone in EXTRA_ZONES
        ]
        receiver = DenonReceiver(
            host,
            self.logger,
            extra_zones=extra_zones,
            use_telnet=bool(self.config.get_value(CONF_USE_TELNET, False)),
        )
        try:
            await receiver.async_setup()
        except (*UNREACHABLE_ERRORS, DenonAvrError) as err:
            self.logger.debug("Receiver at %s is not available: %s", host, err)
            await receiver.async_close()
            return
        self._receivers[host] = receiver
        receiver.renderer = ReceiverRenderer(host, self.mass.http_session, receiver.logger)
        mac = await get_mac_address(host)
        if not is_valid_mac_address(mac):
            mac = None
        receiver_id = receiver.serial_number or mac or host
        self.logger.info(
            "Found %s %s at %s (%s)", receiver.manufacturer, receiver.model, host, receiver.name
        )
        for zone, zone_avr in receiver.zones.items():
            protocol_id = protocol_id_for(receiver_id, zone)
            if (existing := self.get_protocol(protocol_id)) is not None:
                # the receiver came back, maybe at another address: hand the protocol the
                # new connection and close the old one
                await self._replace_receiver(cast("DenonZonePlayer", existing), receiver)
                continue
            if zone != ZONE_MAIN and zone_avr.power is None:
                # the receiver reports no state for a zone it does not have
                continue
            if not self.mass.players.wants_protocol(protocol_id):
                continue
            protocol = DenonZonePlayer(self, protocol_id, receiver, zone, mac_address=mac)
            await self.mass.players.register(protocol)
