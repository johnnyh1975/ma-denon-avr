"""
Tests for the opt-in telnet connection of a receiver.

Telnet pushes every change at once; the HTTP poll stands in whenever it is off or not
connected, as most receivers take one telnet client only.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock

from music_assistant.providers.denon_avr.constants import (
    POLL_INTERVAL,
    POLL_INTERVAL_TELNET,
    ZONE_2,
    ZONE_MAIN,
)
from music_assistant.providers.denon_avr.receiver import DenonReceiver

from .test_player import _fake_zone, _player, _receiver_with_airplay

if TYPE_CHECKING:
    from types import SimpleNamespace

    from tests.scenarios.harness import Scenario


def _telnet_receiver(**state: Any) -> tuple[DenonReceiver, SimpleNamespace]:
    """Return a receiver with telnet on, whose denonavr object is a stand-in."""
    receiver = DenonReceiver("192.168.1.60", logging.getLogger("test_denon_avr"), use_telnet=True)
    fake = _fake_zone(**state)
    fake.zones = {ZONE_MAIN: fake}
    fake.async_setup = AsyncMock()
    fake.register_callback = MagicMock()
    fake.unregister_callback = MagicMock()

    async def connect() -> None:
        fake.telnet_connected = True
        fake.telnet_healthy = True

    fake.async_telnet_connect = AsyncMock(side_effect=connect)
    fake.async_telnet_disconnect = AsyncMock()
    receiver.avr = cast("Any", fake)
    return receiver, fake


async def test_setup_alone_opens_no_telnet() -> None:
    """Telnet waits until the provider accepted the receiver: a second address opens none."""
    receiver, fake = _telnet_receiver()
    await receiver.async_setup()
    receiver.ensure_telnet()
    await receiver.async_close()

    fake.register_callback.assert_not_called()
    fake.async_telnet_connect.assert_not_awaited()
    # nothing was registered, so nothing is unregistered (the library would raise)
    fake.unregister_callback.assert_not_called()
    fake.async_telnet_disconnect.assert_not_awaited()


async def test_closing_twice_disconnects_once() -> None:
    """A connection closed by the provider and again on unload disconnects telnet once."""
    receiver, fake = _telnet_receiver()
    await receiver.async_setup()
    await receiver.async_start_telnet()

    await receiver.async_close()
    await receiver.async_close()
    await receiver.async_start_telnet()

    fake.unregister_callback.assert_called_once()
    fake.async_telnet_disconnect.assert_awaited_once()
    fake.async_telnet_connect.assert_awaited_once()


async def test_setup_connects_telnet_and_listens_to_it() -> None:
    """With telnet on, setup and start register for every event and connect."""
    receiver, fake = _telnet_receiver()
    await receiver.async_setup()
    await receiver.async_start_telnet()

    fake.register_callback.assert_called_once_with("ALL", receiver._on_telnet_event)
    fake.async_telnet_connect.assert_awaited_once()
    assert receiver.telnet_connected


async def test_a_telnet_event_reaches_the_listeners_of_its_zone() -> None:
    """An event of a zone calls that zone's listeners; one without a zone calls all."""
    receiver, _ = _telnet_receiver()
    main, zone2 = MagicMock(), MagicMock()
    receiver.add_listener(ZONE_MAIN, main)
    receiver.add_listener(ZONE_2, zone2)

    receiver._on_telnet_event(ZONE_MAIN, "MV", "50")
    assert main.call_count == 1
    assert zone2.call_count == 0

    receiver._on_telnet_event("All", "PW", "ON")
    assert main.call_count == 2
    assert zone2.call_count == 1


async def test_a_listener_removed_twice_is_harmless() -> None:
    """The remover of a listener can run more than once."""
    receiver, _ = _telnet_receiver()
    listener = MagicMock()
    remove = receiver.add_listener(ZONE_MAIN, listener)
    remove()
    remove()
    receiver._on_telnet_event(ZONE_MAIN, "MV", "50")
    listener.assert_not_called()


async def test_a_refused_telnet_falls_back_to_polling() -> None:
    """Another controller holds telnet: setup goes on, the receiver is read over HTTP."""
    receiver, fake = _telnet_receiver()
    fake.async_telnet_connect.side_effect = OSError("connection refused")

    await receiver.async_setup()
    await receiver.async_start_telnet()

    assert receiver.available
    assert not receiver.telnet_connected


async def test_lost_telnet_reconnects_in_the_background() -> None:
    """After an update with telnet lost, one reconnect runs, not one per update."""
    receiver, fake = _telnet_receiver()
    await receiver.async_setup()
    await receiver.async_start_telnet()
    fake.telnet_connected = False
    fake.async_telnet_connect.reset_mock()
    gate = asyncio.Event()

    async def slow_connect() -> None:
        await gate.wait()

    fake.async_telnet_connect.side_effect = slow_connect
    await receiver.async_update()
    await receiver.async_update()
    gate.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    fake.async_telnet_connect.assert_awaited_once()
    await receiver.async_close()


async def test_close_disconnects_telnet_and_stops_listening() -> None:
    """Closing the receiver unregisters from telnet and disconnects."""
    receiver, fake = _telnet_receiver()
    await receiver.async_setup()
    await receiver.async_start_telnet()

    await receiver.async_close()

    fake.unregister_callback.assert_called_once_with("ALL", receiver._on_telnet_event)
    fake.async_telnet_disconnect.assert_awaited_once()


async def test_without_telnet_nothing_connects() -> None:
    """Telnet is opt-in: off, setup neither registers nor connects."""
    receiver, fake = _telnet_receiver()
    receiver.use_telnet = False
    await receiver.async_setup()
    await receiver.async_start_telnet()
    receiver.ensure_telnet()

    fake.register_callback.assert_not_called()
    fake.async_telnet_connect.assert_not_awaited()


async def test_the_poll_slows_down_while_telnet_pushes(scenario: Scenario) -> None:
    """With telnet connected, the HTTP poll is only a safety net."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    assert zone.poll_interval == POLL_INTERVAL

    zone.receiver.use_telnet = True
    fakes[ZONE_MAIN].telnet_connected = True
    fakes[ZONE_MAIN].telnet_healthy = True
    assert zone.poll_interval == POLL_INTERVAL_TELNET

    # telnet does not report what the renderer plays: a zone that streams polls on
    zone._streaming = True
    assert zone.poll_interval == POLL_INTERVAL


async def test_a_telnet_change_shows_on_the_player_at_once(scenario: Scenario) -> None:
    """A volume change telnet reports reaches the player without a poll."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    fakes[ZONE_MAIN].volume = -30.0

    zone.receiver._on_telnet_event(ZONE_MAIN, "MV", "50")
    await scenario.settle()

    assert _player(zone).volume_level == 62
