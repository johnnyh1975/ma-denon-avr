"""
Tests for announcements, through Music Assistant's own announcement flow.

Music Assistant puts back the volume, the power and the music of the announced player. The
receiver has one network stream and an input per zone, which Music Assistant knows nothing
of: these tests cover what the provider puts back itself.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, patch

import pytest
from async_upnp_client.profiles.dlna import TransportState
from music_assistant_models.enums import PlaybackState

from music_assistant.controllers.streams.announcements import AnnouncementRender
from music_assistant.providers.denon_avr.constants import (
    CONF_ON_TAKEN_OVER,
    RELEASE_DELAY,
    TAKEN_OVER_LEAVE,
    ZONE_2,
    ZONE_MAIN,
)
from tests.scenarios.test_group_power_on import _announce, _rendered_clip

from .test_player import (
    _fake_renderer,
    _player,
    _receiver_with_airplay,
    _receiver_with_zones,
)
from .test_robustness import _queue_state

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from music_assistant.models.player import PlayerMedia
    from music_assistant.providers.denon_avr.player import DenonZonePlayer
    from tests.scenarios.harness import FakeProtocol, Scenario


def _renderer_of(zone: DenonZonePlayer) -> SimpleNamespace:
    """Give the receiver of a zone a media renderer and return it."""
    renderer = _fake_renderer()

    async def play() -> None:
        renderer.transport_state = TransportState.PLAYING

    renderer.async_play = AsyncMock(side_effect=play)
    zone.receiver.renderer = cast(
        "Any",
        SimpleNamespace(async_get_device=AsyncMock(return_value=renderer), forget=lambda: None),
    )
    return renderer


def _airplay(zone: DenonZonePlayer) -> FakeProtocol:
    """Return the AirPlay output of the receiver."""
    return cast("FakeProtocol", _player(zone).attached_protocols["ap_living"])


def _switches_to_airplay(
    airplay: FakeProtocol, avr: SimpleNamespace
) -> Callable[[PlayerMedia], Awaitable[None]]:
    """Return an AirPlay playback that switches the receiver over, as a real one does."""
    play_media = airplay.play_media

    async def play(media: PlayerMedia) -> None:
        avr.input_func = "AirPlay"
        await play_media(media)

    return play


async def _announce_on_airplay(
    scenario: Scenario, zone: DenonZonePlayer, avr: SimpleNamespace
) -> None:
    """Play an announcement on the receiver's player, over AirPlay, and let it end."""
    airplay = _airplay(zone)
    with patch.object(airplay, "play_media", _switches_to_airplay(airplay, avr)):
        await _announce(scenario, _player(zone).player_id, None, [airplay])
    await scenario.advance(5)
    await scenario.idle()


@pytest.mark.parametrize("leaves_when_taken_over", [False, True])
async def test_the_music_of_zone_2_goes_on_after_an_announcement(
    scenario: Scenario, leaves_when_taken_over: bool
) -> None:
    """A doorbell on the receiver's player takes the one stream, and gives it back."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _renderer_of(main)
    if leaves_when_taken_over:
        # that setting is for music on the receiver's player, not for a doorbell
        scenario.mass.config.set_protocol_value(
            extra[ZONE_2].protocol_id, CONF_ON_TAKEN_OVER, TAKEN_OVER_LEAVE
        )
    zone2_id = _player(extra[ZONE_2]).player_id
    await scenario.play(zone2_id)
    renderer.async_stop.reset_mock()
    renderer.async_play.reset_mock()

    await _announce_on_airplay(scenario, main, fakes[ZONE_MAIN])

    renderer.async_stop.assert_awaited()
    renderer.async_play.assert_awaited_once()
    assert _queue_state(scenario, zone2_id) == PlaybackState.PLAYING
    fakes[ZONE_2].async_power_off.assert_not_awaited()
    # the main zone was on the TV: it is there again, and on
    assert fakes[ZONE_MAIN].input_func == "TV Audio"
    assert fakes[ZONE_MAIN].power == "ON"


async def test_paused_music_of_zone_2_stays_paused(scenario: Scenario) -> None:
    """An announcement does not start music nobody was listening to."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _renderer_of(main)
    zone2_id = _player(extra[ZONE_2]).player_id
    await scenario.play(zone2_id)
    await scenario.mass.players.cmd_pause(zone2_id)
    await scenario.idle()
    renderer.async_play.reset_mock()

    await _announce_on_airplay(scenario, main, fakes[ZONE_MAIN])

    renderer.async_play.assert_not_awaited()


async def test_a_zone_switched_off_during_an_announcement_stays_off(scenario: Scenario) -> None:
    """The user switches Zone 2 off while the clip plays: its music does not come back."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _renderer_of(main)
    await scenario.play(_player(extra[ZONE_2]).player_id)
    renderer.async_play.reset_mock()
    airplay = _airplay(main)
    play_media = airplay.play_media

    async def play(media: PlayerMedia) -> None:
        fakes[ZONE_2].power = "STANDBY"
        await play_media(media)

    with patch.object(airplay, "play_media", play):
        await _announce(scenario, _player(main).player_id, None, [airplay])
    await scenario.advance(5)
    await scenario.idle()

    renderer.async_play.assert_not_awaited()
    fakes[ZONE_2].async_power_on.assert_awaited_once()


async def test_a_film_goes_on_after_an_announcement(scenario: Scenario) -> None:
    """The receiver switches to AirPlay for the doorbell, and back to the TV after it."""
    main, _, fakes = await _receiver_with_airplay(scenario)

    await _announce_on_airplay(scenario, main, fakes[ZONE_MAIN])

    assert fakes[ZONE_MAIN].input_func == "TV Audio"
    fakes[ZONE_MAIN].async_set_input_func.assert_awaited_once_with("TV Audio")


async def test_an_input_picked_during_an_announcement_stays(scenario: Scenario) -> None:
    """Whoever switches the receiver to another input while the clip plays wins."""
    main, _, fakes = await _receiver_with_airplay(scenario)
    airplay = _airplay(main)
    play_media = airplay.play_media

    async def play(media: PlayerMedia) -> None:
        await play_media(media)
        fakes[ZONE_MAIN].input_func = "Blu-ray"

    with patch.object(airplay, "play_media", play):
        await _announce(scenario, _player(main).player_id, None, [airplay])
    await scenario.advance(5)
    await scenario.idle()

    assert fakes[ZONE_MAIN].input_func == "Blu-ray"


async def test_a_grouped_zone_stays_on_during_a_long_announcement(scenario: Scenario) -> None:
    """Music Assistant takes Zone 2 out of the group for the clip only: it is not switched off."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    main_id, zone2_id = _player(main).player_id, _player(extra[ZONE_2]).player_id
    await scenario.play(main_id)
    fakes[ZONE_MAIN].input_func = "AirPlay"
    await scenario.mass.players.cmd_group(zone2_id, main_id)
    await scenario.idle()

    with patch.object(AnnouncementRender, "_render", new=_rendered_clip):
        clip = await scenario.command(
            scenario.mass.players.play_announcement(
                main_id, url="http://clip.invalid/announcement.wav", pre_announce=False
            )
        )
        # the clip is still playing when a released zone would go off
        await scenario.advance(RELEASE_DELAY + 4)
        fakes[ZONE_2].async_power_off.assert_not_awaited()
        await _airplay(main).stop()
        await scenario.advance(30)
        await clip

    fakes[ZONE_2].async_power_off.assert_not_awaited()
    assert _player(extra[ZONE_2]).player_id in _player(main).group_members


async def test_an_announcement_to_a_zone_on_the_turntable_starts_at_once(
    scenario: Scenario,
) -> None:
    """The zone plays its own input, which nothing can stop: the clip does not wait for it."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _renderer_of(main)
    fakes[ZONE_2].power = "ON"
    extra[ZONE_2].refresh()
    await scenario.idle()

    async def play() -> None:
        renderer.transport_state = TransportState.PLAYING
        asyncio.get_running_loop().call_later(
            2, lambda: setattr(renderer, "transport_state", TransportState.STOPPED)
        )

    renderer.async_play = AsyncMock(side_effect=play)
    with patch.object(AnnouncementRender, "_render", new=_rendered_clip):
        clip = await scenario.command(
            scenario.mass.players.play_announcement(
                _player(extra[ZONE_2]).player_id,
                url="http://clip.invalid/announcement.wav",
                pre_announce=False,
            )
        )
        await scenario.advance(2)
        renderer.async_play.assert_awaited_once()
        await scenario.advance(30)
        await clip
    await scenario.idle()

    # back on the turntable, and reported as playing it
    assert fakes[ZONE_2].input_func == "Phono"
    assert extra[ZONE_2].playback_state == PlaybackState.PLAYING
