"""Tests for finding receivers: SSDP, IP addresses from the settings, and receivers that are off."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from music_assistant.providers.denon_avr import provider as provider_module
from music_assistant.providers.denon_avr.constants import (
    CONF_EXTRA_ZONES,
    CONF_MANUAL_IPS,
    CONF_SSDP_DISCOVERY,
    CONF_USE_TELNET,
)
from music_assistant.providers.denon_avr.provider import DenonAvrProvider
from music_assistant.providers.denon_avr.receiver import DenonReceiver

from .test_player import _fake_zone


def _provider(**config: Any) -> tuple[DenonAvrProvider, MagicMock]:
    """Return the provider over a stand-in server, with the given settings."""
    values = {
        CONF_SSDP_DISCOVERY: True,
        CONF_MANUAL_IPS: [],
        CONF_EXTRA_ZONES: [],
        CONF_USE_TELNET: False,
        **config,
    }
    mass = MagicMock()
    mass.players.register = AsyncMock()
    mass.players.wants_protocol = MagicMock(return_value=True)
    mass.players.get_protocol = MagicMock(return_value=None)
    provider = DenonAvrProvider.__new__(DenonAvrProvider)
    provider.mass = mass
    provider.logger = logging.getLogger("test_denon_avr")
    provider.config = MagicMock()
    provider.config.get_value = lambda key, default=None: values.get(key, default)
    provider._receivers = {}
    provider._discovery_lock = asyncio.Lock()
    return provider, mass


async def _setup(receiver: DenonReceiver) -> None:
    """Stand in for the setup of a receiver at 192.168.1.60, which answers."""
    if receiver.host != "192.168.1.60":
        raise OSError("host is down")
    zones = {"Main": _fake_zone()}
    for zone in receiver.avr.zones:
        if zone != "Main":
            # this receiver has a Zone 2, but no Zone 3: that one reports nothing
            zones[zone] = _fake_zone(power="STANDBY" if zone == "Zone2" else None)
    zones["Main"].zones = zones
    receiver.avr = zones["Main"]
    receiver.available = True


async def test_receivers_from_ssdp_and_settings_register_one_protocol_per_zone() -> None:
    """Each receiver that answers gets a protocol per zone it has; one that is off waits."""
    provider, mass = _provider(**{CONF_MANUAL_IPS: ["192.168.1.99"], CONF_EXTRA_ZONES: ["Zone2"]})
    with (
        patch.object(
            provider_module,
            "async_discover",
            AsyncMock(return_value=[{"host": "192.168.1.60"}]),
        ),
        patch.object(
            provider_module, "get_mac_address", AsyncMock(return_value="00:05:cd:11:22:33")
        ),
        patch.object(DenonReceiver, "async_setup", _setup),
        patch.object(DenonReceiver, "async_close", AsyncMock()),
    ):
        await provider.discover_players()
        # a second discovery finds the same receiver and registers nothing new
        await provider.discover_players()

    registered = [call.args[0] for call in mass.players.register.await_args_list]
    assert [protocol.protocol_id for protocol in registered] == [
        "denon_avr_abc123456_main",
        "denon_avr_abc123456_zone2",
    ]
    assert list(provider._receivers) == ["192.168.1.60"]


async def test_without_ssdp_only_the_configured_receivers_are_used() -> None:
    """With discovery off, SSDP is not asked."""
    provider, mass = _provider(**{CONF_SSDP_DISCOVERY: False, CONF_MANUAL_IPS: ["192.168.1.60"]})
    discover = AsyncMock(return_value=[])
    with (
        patch.object(provider_module, "async_discover", discover),
        patch.object(provider_module, "get_mac_address", AsyncMock(return_value=None)),
        patch.object(DenonReceiver, "async_setup", _setup),
    ):
        await provider.discover_players()

    discover.assert_not_awaited()
    assert len(mass.players.register.await_args_list) == 1
