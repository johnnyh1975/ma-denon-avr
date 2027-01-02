"""Tests for finding receivers: SSDP, IP addresses from the settings, and receivers that are off."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

from music_assistant.providers.denon_avr import provider as provider_module
from music_assistant.providers.denon_avr.constants import (
    CONF_EXTRA_ZONES,
    CONF_MANUAL_IPS,
    CONF_SSDP_DISCOVERY,
    CONF_USE_TELNET,
    DESCRIPTION_RETRIES,
    DESCRIPTION_RETRY_DELAY,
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
    registered: dict[str, Any] = {}

    async def register(protocol: Any) -> None:
        registered[protocol.protocol_id] = protocol

    mass.players.register = AsyncMock(side_effect=register)
    mass.players.wants_protocol = MagicMock(return_value=True)
    mass.players.get_protocol = MagicMock(side_effect=registered.get)
    provider = DenonAvrProvider.__new__(DenonAvrProvider)
    provider.mass = mass
    provider.logger = logging.getLogger("test_denon_avr")
    provider.manifest = MagicMock(domain="denon_avr")
    provider.config = MagicMock()
    provider.config.get_value = lambda key, default=None: values.get(key, default)
    provider._receivers = {}
    provider._undescribed = {}
    provider._rediscoveries = 0
    provider._discovery_lock = asyncio.Lock()
    provider._http_client = None
    provider.unloading = False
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
    receiver.avr = cast("Any", zones["Main"])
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


async def test_a_receiver_at_a_new_address_replaces_the_old_connection() -> None:
    """The receiver found again under another IP: its protocols move, the old one closes."""
    provider, mass = _provider(**{CONF_SSDP_DISCOVERY: False, CONF_MANUAL_IPS: ["192.168.1.60"]})

    async def setup_anywhere(receiver: DenonReceiver) -> None:
        host = receiver.host
        receiver.host = "192.168.1.60"
        await _setup(receiver)
        receiver.host = host

    close = AsyncMock()
    with (
        patch.object(provider_module, "get_mac_address", AsyncMock(return_value=None)),
        patch.object(DenonReceiver, "async_setup", setup_anywhere),
        patch.object(DenonReceiver, "async_close", close),
    ):
        await provider.discover_players()
        protocol = mass.players.register.await_args_list[0].args[0]
        protocol.refresh = MagicMock()
        mass.players.get_protocol = MagicMock(return_value=protocol)
        old = provider._receivers["192.168.1.60"]
        # the receiver no longer answers at its old address
        old.available = False
        old.async_update = AsyncMock(side_effect=OSError("host is down"))  # type: ignore[method-assign]

        provider.config.get_value = lambda key, default=None: {  # type: ignore[method-assign,assignment,return-value]
            CONF_SSDP_DISCOVERY: False,
            CONF_MANUAL_IPS: ["192.168.1.61"],
            CONF_EXTRA_ZONES: [],
            CONF_USE_TELNET: False,
        }.get(key, default)
        await provider.discover_players()

    assert protocol.receiver is not old
    assert protocol.receiver.host == "192.168.1.61"
    assert list(provider._receivers) == ["192.168.1.61"]
    close.assert_awaited_once()


def _second_address_config(provider: DenonAvrProvider) -> None:
    """Point the settings at 192.168.1.61, the receiver's second or new address."""
    provider.config.get_value = lambda key, default=None: {  # type: ignore[method-assign,assignment,return-value]
        CONF_SSDP_DISCOVERY: False,
        CONF_MANUAL_IPS: ["192.168.1.61"],
        CONF_EXTRA_ZONES: [],
        CONF_USE_TELNET: False,
    }.get(key, default)


async def _setup_anywhere(receiver: DenonReceiver) -> None:
    """Stand in for a receiver that answers at any address."""
    host = receiver.host
    receiver.host = "192.168.1.60"
    await _setup(receiver)
    receiver.host = host


async def test_a_stale_available_flag_does_not_block_a_new_address() -> None:
    """Nothing polled the old connection: it is asked once, and the new address wins."""
    provider, _ = _provider(**{CONF_SSDP_DISCOVERY: False, CONF_MANUAL_IPS: ["192.168.1.60"]})
    with (
        patch.object(provider_module, "get_mac_address", AsyncMock(return_value=None)),
        patch.object(DenonReceiver, "async_setup", _setup_anywhere),
        patch.object(DenonReceiver, "async_close", AsyncMock()),
    ):
        await provider.discover_players()
        old = provider._receivers["192.168.1.60"]
        # still marked available, but the receiver moved
        assert old.available
        old.async_update = AsyncMock(side_effect=OSError("host is down"))  # type: ignore[method-assign]
        _second_address_config(provider)
        await provider.discover_players()

    old.async_update.assert_awaited_once()
    assert "192.168.1.61" in provider._receivers


async def test_a_second_address_opens_no_telnet() -> None:
    """The same receiver under a second address is dropped before telnet would connect."""
    provider, _ = _provider(**{CONF_SSDP_DISCOVERY: False, CONF_MANUAL_IPS: ["192.168.1.60"]})
    start = AsyncMock()
    with (
        patch.object(provider_module, "get_mac_address", AsyncMock(return_value=None)),
        patch.object(DenonReceiver, "async_setup", _setup_anywhere),
        patch.object(DenonReceiver, "async_close", AsyncMock()),
        patch.object(DenonReceiver, "async_update", AsyncMock()),
        patch.object(DenonReceiver, "async_start_telnet", start),
    ):
        await provider.discover_players()
        assert start.await_count == 1
        _second_address_config(provider)
        await provider.discover_players()

    # the old connection answers: the second one is closed, and no second telnet session
    assert list(provider._receivers) == ["192.168.1.60"]
    assert start.await_count == 1


async def test_a_receiver_whose_players_are_all_off_is_not_kept() -> None:
    """With every player of a receiver switched off, its connection is closed again."""
    provider, mass = _provider(**{CONF_SSDP_DISCOVERY: False, CONF_MANUAL_IPS: ["192.168.1.60"]})
    mass.players.wants_protocol = MagicMock(return_value=False)
    close = AsyncMock()
    start = AsyncMock()
    with (
        patch.object(provider_module, "get_mac_address", AsyncMock(return_value=None)),
        patch.object(DenonReceiver, "async_setup", _setup),
        patch.object(DenonReceiver, "async_close", close),
        patch.object(DenonReceiver, "async_start_telnet", start),
    ):
        await provider.discover_players()

    mass.players.register.assert_not_awaited()
    assert provider._receivers == {}
    close.assert_awaited_once()
    start.assert_not_awaited()


async def test_the_last_player_leaving_closes_the_connection() -> None:
    """The callback the receiver gets closes it once no zone player is left."""
    provider, _ = _provider(**{CONF_SSDP_DISCOVERY: False, CONF_MANUAL_IPS: ["192.168.1.60"]})
    close = AsyncMock()
    with (
        patch.object(provider_module, "get_mac_address", AsyncMock(return_value=None)),
        patch.object(DenonReceiver, "async_setup", _setup),
        patch.object(DenonReceiver, "async_close", close),
    ):
        await provider.discover_players()
        receiver = provider._receivers["192.168.1.60"]
        assert receiver.on_unused is not None
        await receiver.on_unused(receiver)

    assert provider._receivers == {}
    close.assert_awaited_once()


async def test_a_failing_ssdp_search_still_tries_the_manual_addresses() -> None:
    """Any error of the SSDP search, not only network errors, leaves the manual IPs."""
    provider, mass = _provider(**{CONF_MANUAL_IPS: ["192.168.1.60"]})
    with (
        patch.object(
            provider_module, "async_discover", AsyncMock(side_effect=RuntimeError("loop"))
        ),
        patch.object(provider_module, "get_mac_address", AsyncMock(return_value=None)),
        patch.object(DenonReceiver, "async_setup", _setup),
    ):
        await provider.discover_players()

    assert list(provider._receivers) == ["192.168.1.60"]
    assert mass.players.register.await_count == 1


async def test_no_connection_is_made_while_the_provider_unloads() -> None:
    """Unload may begin while discovery awaits: no receiver is set up after that."""
    provider, mass = _provider(**{CONF_SSDP_DISCOVERY: False})
    provider.unloading = True
    setup = AsyncMock()
    with patch.object(DenonReceiver, "async_setup", setup):
        assert await provider._connect("192.168.1.60") is None

    setup.assert_not_awaited()
    mass.players.register.assert_not_awaited()


async def test_a_host_name_is_resolved_before_it_is_used() -> None:
    """AirPlay, DLNA and the renderer are matched by IP address, never by name."""
    provider, _ = _provider(
        **{CONF_SSDP_DISCOVERY: False, CONF_MANUAL_IPS: ["avr.local", "192.168.1.60"]}
    )
    resolve = AsyncMock(return_value=[(None, None, 0, "", ("192.168.1.60", 0))])
    with (
        patch.object(asyncio.get_running_loop(), "getaddrinfo", resolve),
        patch.object(provider_module, "get_mac_address", AsyncMock(return_value=None)),
        patch.object(DenonReceiver, "async_setup", _setup),
    ):
        await provider.discover_players()

    resolve.assert_awaited_once()
    assert list(provider._receivers) == ["192.168.1.60"]


async def test_an_unknown_host_name_is_kept() -> None:
    """A name that does not resolve is tried as it is."""
    resolve = AsyncMock(side_effect=OSError("unknown host"))
    with patch.object(asyncio.get_running_loop(), "getaddrinfo", resolve):
        assert await provider_module.resolve_host("avr.local") == "avr.local"


async def test_a_receiver_that_still_boots_is_asked_again() -> None:
    """Without its description it has no serial number: its players would get other ids."""
    provider, mass = _provider(**{CONF_SSDP_DISCOVERY: False, CONF_MANUAL_IPS: ["192.168.1.60"]})
    booting = True

    async def setup(receiver: DenonReceiver) -> None:
        await _setup(receiver)
        if booting:
            receiver.avr.serial_number = None
            receiver.avr.model_name = "Unknown"

    with (
        patch.object(
            provider_module, "get_mac_address", AsyncMock(return_value="00:05:cd:11:22:33")
        ),
        patch.object(DenonReceiver, "async_setup", setup),
    ):
        await provider.discover_players()
        mass.players.register.assert_not_awaited()
        assert mass.call_later.call_args.args == (
            DESCRIPTION_RETRY_DELAY,
            provider.discover_players,
        )

        booting = False
        await provider.discover_players()

    protocol = mass.players.register.await_args.args[0]
    assert protocol.protocol_id == "denon_avr_abc123456_main"


async def test_a_receiver_without_a_description_is_taken_in_the_end() -> None:
    """A receiver that never gives one still works, with its MAC address as its id."""
    provider, mass = _provider(**{CONF_SSDP_DISCOVERY: False, CONF_MANUAL_IPS: ["192.168.1.60"]})

    async def setup(receiver: DenonReceiver) -> None:
        await _setup(receiver)
        receiver.avr.serial_number = None
        receiver.avr.model_name = "Unknown"

    with (
        patch.object(
            provider_module, "get_mac_address", AsyncMock(return_value="00:05:cd:11:22:33")
        ),
        patch.object(DenonReceiver, "async_setup", setup),
    ):
        for _ in range(DESCRIPTION_RETRIES):
            await provider.discover_players()
        mass.players.register.assert_not_awaited()
        await provider.discover_players()

    protocol = mass.players.register.await_args.args[0]
    assert protocol.protocol_id == "denon_avr_0005cd112233_main"
