"""
Tests for the paths around normal playback: takeovers, players switched off, failures.

They cover what the independent review of 20 December 2026 found: a TV takeover, a zone
moved between groups, a stop the user may not give, a renderer that another app takes or
that does not answer, a zone the receiver does not have, announcement levels, and a player
that is switched off and on again.
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from async_upnp_client.exceptions import UpnpError
from async_upnp_client.profiles.dlna import TransportState
from music_assistant_models.enums import MediaType, PlaybackState, PlayerFeature
from music_assistant_models.errors import InsufficientPermissions, PlayerCommandFailed

from music_assistant.constants import (
    CONF_ANNOUNCE_VOLUME,
    CONF_ANNOUNCE_VOLUME_STRATEGY,
)
from music_assistant.providers.denon_avr import player as player_module
from music_assistant.providers.denon_avr import provider as provider_module
from music_assistant.providers.denon_avr.constants import (
    CONF_LEAVE_ACTION,
    CONF_PLAYBACK_INPUT,
    CONF_VOLUME_MAX_DB,
    LEAVE_KEEP,
    OPT_MUSIC_ZONE,
    POLL_INTERVAL,
    POLL_INTERVAL_OFFLINE,
    VOLUME_MAX_DB_LIMIT,
    ZONE_2,
    ZONE_3,
    ZONE_MAIN,
)
from music_assistant.providers.denon_avr.receiver import DenonReceiver

from .test_player import (
    _fake_renderer,
    _playback,
    _player,
    _receiver,
    _receiver_with_airplay,
    _receiver_with_zones,
)
from .test_provider import _provider, _setup

if TYPE_CHECKING:
    from tests.scenarios.harness import Scenario


def _queue_state(scenario: Scenario, player_id: str) -> PlaybackState:
    """Return the state of a player's own queue, read anew."""
    queue = scenario.mass.player_queues.get(player_id)
    assert queue is not None
    return queue.state


# --- the TV takes over ---


async def test_switching_the_receiver_to_the_tv_ends_the_music(scenario: Scenario) -> None:
    """Music Assistant plays over AirPlay; the receiver goes to the TV: the queue stops."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    player = _player(zone)
    await scenario.play(player.player_id)
    fakes[ZONE_MAIN].input_func = "AirPlay"
    zone.refresh()
    await scenario.idle()
    assert _queue_state(scenario, player.player_id) == PlaybackState.PLAYING

    fakes[ZONE_MAIN].input_func = "TV Audio"
    zone.refresh()
    await scenario.idle()

    assert _queue_state(scenario, player.player_id) != PlaybackState.PLAYING


async def test_the_receiver_leaves_a_group_when_it_goes_to_the_tv(scenario: Scenario) -> None:
    """A member of another player's group leaves it on a switch to the TV; the group plays on."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    player = _player(zone)
    fakes[ZONE_MAIN].input_func = "AirPlay"
    zone.refresh()
    leader = SimpleNamespace(player_id="kitchen", playback_state=PlaybackState.PLAYING)
    member = SimpleNamespace(
        player_id=player.player_id,
        name=player.name,
        synced_to="kitchen",
        active_group=None,
        active_output_protocol=None,
        playback_state=PlaybackState.IDLE,
    )
    set_members = AsyncMock()
    stop = AsyncMock()
    with (
        patch.object(type(zone), "player", new_callable=PropertyMock, return_value=member),
        patch.object(scenario.mass.players, "get_player", return_value=leader),
        patch.object(scenario.mass.players, "cmd_set_members", set_members),
        patch.object(scenario.mass.players, "cmd_stop", stop),
    ):
        fakes[ZONE_MAIN].input_func = "TV Audio"
        zone._check_takeover()
        await scenario.idle()

    set_members.assert_awaited_once_with("kitchen", player_ids_to_remove=[player.player_id])
    stop.assert_not_awaited()


async def test_a_member_of_a_stopped_group_is_left_alone(scenario: Scenario) -> None:
    """Grouped, but the group plays nothing: a switch to the TV changes no group."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    player = _player(zone)
    fakes[ZONE_MAIN].input_func = "AirPlay"
    zone.refresh()
    leader = SimpleNamespace(player_id="kitchen", playback_state=PlaybackState.IDLE)
    member = SimpleNamespace(
        player_id=player.player_id,
        name=player.name,
        synced_to="kitchen",
        active_group=None,
        active_output_protocol=None,
        playback_state=PlaybackState.IDLE,
    )
    set_members = AsyncMock()
    with (
        patch.object(type(zone), "player", new_callable=PropertyMock, return_value=member),
        patch.object(scenario.mass.players, "get_player", return_value=leader),
        patch.object(scenario.mass.players, "cmd_set_members", set_members),
    ):
        fakes[ZONE_MAIN].input_func = "TV Audio"
        zone._check_takeover()
        await scenario.idle()

    set_members.assert_not_awaited()


async def test_music_that_starts_while_the_tv_plays_goes_on(scenario: Scenario) -> None:
    """Before AirPlay switches the receiver over, the TV input is no takeover."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    player = _player(zone)
    assert fakes[ZONE_MAIN].input_func == "TV Audio"

    await scenario.play(player.player_id)
    zone.refresh()
    await scenario.idle()

    assert _queue_state(scenario, player.player_id) == PlaybackState.PLAYING


async def test_a_zone_on_the_tv_is_reported_playing_the_tv(scenario: Scenario) -> None:
    """A second zone on an input of its own plays it: Music Assistant does not power it off."""
    _, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    fakes[ZONE_2].power = "ON"
    fakes[ZONE_2].input_func = "TV Audio"
    extra[ZONE_2].refresh()
    await scenario.idle()

    zone_player = _player(extra[ZONE_2])
    assert zone_player.playback_state == PlaybackState.PLAYING
    assert zone_player.active_source == "TV Audio"

    # on the network without music of its own, it waits for music
    fakes[ZONE_2].input_func = "HEOS Music"
    extra[ZONE_2].refresh()
    await scenario.idle()
    assert _playback(zone_player) == PlaybackState.IDLE


# --- groups ---


async def test_a_zone_moved_to_another_group_stays_on(scenario: Scenario) -> None:
    """Zone 2 leaves the receiver's group for Zone 3's: the first group does not switch it off."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2, ZONE_3)
    zone2 = extra[ZONE_2]
    zone3 = extra[ZONE_3]
    await main.set_members(player_ids_to_add=[zone2.protocol_id])
    await main.set_members(player_ids_to_remove=[zone2.protocol_id])
    await zone3.set_members(player_ids_to_add=[zone2.protocol_id])

    await scenario.advance(20)
    await scenario.idle()

    fakes[ZONE_2].async_power_off.assert_not_awaited()
    assert ZONE_2 in zone3._grouped


async def test_a_failed_join_still_publishes_the_group(scenario: Scenario) -> None:
    """A zone that does not answer: the group state is published all the same."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    fakes[ZONE_2].async_power_on.side_effect = OSError("no answer")
    refreshed: list[bool] = []
    original = main.refresh

    def refresh() -> None:
        refreshed.append(True)
        original()

    main.refresh = refresh  # type: ignore[method-assign]
    with contextlib.suppress(PlayerCommandFailed):
        await main.set_members(player_ids_to_add=[extra[ZONE_2].protocol_id])
    assert refreshed


async def test_a_stop_the_user_may_not_give_does_not_block_playback(
    scenario: Scenario,
) -> None:
    """Zone 2 takes the stream from the receiver's player, as the server, not as the user."""
    main, extra, _ = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    await scenario.play(_player(main).player_id)
    scenario.expect_log("Could not stop")

    with patch.object(
        scenario.mass.players,
        "cmd_stop",
        AsyncMock(side_effect=InsufficientPermissions("no access")),
    ):
        await scenario.play(_player(extra[ZONE_2]).player_id)

    renderer.async_play.assert_awaited()


# --- the renderer ---


async def test_another_app_on_the_renderer_ends_the_zones_music(scenario: Scenario) -> None:
    """The HEOS app takes the renderer: the zone's queue ends and the app plays on."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    zone2_id = _player(extra[ZONE_2]).player_id
    await scenario.play(zone2_id)
    renderer.transport_state = TransportState.PLAYING
    renderer.current_track_uri = "http://heos.example/other-stream.flac"
    renderer.async_stop.reset_mock()

    await scenario.advance(15)
    await scenario.idle()

    assert _queue_state(scenario, zone2_id) != PlaybackState.PLAYING
    renderer.async_stop.assert_not_awaited()
    assert fakes[ZONE_2].power == "ON"


async def test_zone_2_streams_in_flac_by_default(scenario: Scenario) -> None:
    """Zone 2 gets one endless stream, which receivers with HEOS end after 2 GiB of WAV."""
    main, extra, _fakes = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )

    await scenario.play(_player(extra[ZONE_2]).player_id)

    url = renderer.async_set_transport_uri.await_args.args[0]
    assert url.split("?")[0].endswith(".flac")


async def test_a_zone_with_heos_asks_for_a_wav_header_it_does_not_stop_at(
    scenario: Scenario,
) -> None:
    """Only a second zone of a receiver with HEOS, and only on a server that knows the quirk."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    zone = extra[ZONE_2]
    quirk = SimpleNamespace(REQUIRES_ZERO_WAV_DATA_SIZE="zero")

    with patch.object(player_module, "PLAYBACK_QUIRK", quirk):
        assert zone.default_playback_quirks == {"zero"}
        assert main.default_playback_quirks == set()
        for fake in fakes.values():
            fake.input_func_list = ["Phono", "NET"]
        assert zone.default_playback_quirks == set()
    with patch.object(player_module, "PLAYBACK_QUIRK", None):
        assert zone.default_playback_quirks == set()


@pytest.mark.skipif(player_module.PLAYBACK_QUIRK is not None, reason="the server reads quirks")
async def test_server_2_11_3_reads_the_wav_header_from_a_property(scenario: Scenario) -> None:
    """Music Assistant 2.11.3 got the fix before the quirks: it asks for a property."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)

    assert extra[ZONE_2].requires_zero_wav_data_size
    assert not main.requires_zero_wav_data_size
    for fake in fakes.values():
        fake.input_func_list = ["Phono", "NET"]
    assert not extra[ZONE_2].requires_zero_wav_data_size


@pytest.mark.skipif(player_module.PLAYBACK_QUIRK is None, reason="the server knows no quirks")
def test_a_server_with_quirks_sees_no_deprecated_property() -> None:
    """A server that reads quirks warns about a class that still has the property."""
    assert "requires_zero_wav_data_size" not in vars(player_module.DenonZonePlayer)


async def test_a_renderer_that_does_not_answer_changes_nothing(scenario: Scenario) -> None:
    """Without a renderer, Zone 2 fails before the receiver's player is stopped."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    main.receiver.renderer = cast(
        "Any",
        SimpleNamespace(async_get_device=AsyncMock(side_effect=UpnpError("no renderer"))),
    )
    fakes[ZONE_MAIN].input_func = "HEOS Music"
    main.refresh()

    try:
        await extra[ZONE_2].play_media(
            cast("Any", SimpleNamespace(title="x", uri="x", media_type=MediaType.TRACK))
        )
    except PlayerCommandFailed:
        pass
    else:
        raise AssertionError("play_media should fail without a renderer")
    fakes[ZONE_MAIN].async_power_off.assert_not_awaited()
    fakes[ZONE_2].async_power_on.assert_not_awaited()


async def test_an_announcement_in_zone_2_leaves_the_receivers_music(scenario: Scenario) -> None:
    """A doorbell to Zone 2 must not stop the music of the receiver's player."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    player_id = _player(main).player_id
    await scenario.play(player_id)
    fakes[ZONE_MAIN].input_func = "AirPlay"
    main.refresh()

    announcement = cast(
        "Any", SimpleNamespace(title="Doorbell", uri="x", media_type=MediaType.ANNOUNCEMENT)
    )
    with pytest.raises(PlayerCommandFailed):
        await extra[ZONE_2].play_media(announcement)
    await scenario.idle()

    renderer.async_play.assert_not_awaited()
    fakes[ZONE_MAIN].async_power_off.assert_not_awaited()
    assert _queue_state(scenario, player_id) == PlaybackState.PLAYING


async def test_a_stale_renderer_is_found_again_before_other_music_ends(
    scenario: Scenario,
) -> None:
    """The renderer found earlier is gone: it is searched again, and nothing stops if it stays so."""
    main, extra, _ = await _receiver_with_zones(scenario, ZONE_2)
    stale = _fake_renderer()
    stale.async_update = AsyncMock(side_effect=UpnpError("gone"))
    forget = MagicMock()
    main.receiver.renderer = cast(
        "Any",
        SimpleNamespace(
            async_get_device=AsyncMock(side_effect=[stale, UpnpError("no renderer")]),
            forget=forget,
        ),
    )
    main_id = _player(main).player_id
    await scenario.play(main_id)

    with pytest.raises(PlayerCommandFailed):
        await extra[ZONE_2].play_media(
            cast("Any", SimpleNamespace(title="x", uri="x", media_type=MediaType.TRACK))
        )
    await scenario.idle()

    forget.assert_called_once()
    assert _queue_state(scenario, main_id) == PlaybackState.PLAYING


async def test_zone_3_takes_the_stream_of_zone_2(scenario: Scenario) -> None:
    """Also when Zone 2 is set to do nothing: its queue ends, or it would claim Zone 3's music."""
    main, extra, _ = await _receiver_with_zones(scenario, ZONE_2, ZONE_3)
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    scenario.mass.config.set_protocol_value(
        extra[ZONE_2].protocol_id, CONF_LEAVE_ACTION, LEAVE_KEEP
    )
    zone2_id, zone3_id = (_player(extra[zone]).player_id for zone in (ZONE_2, ZONE_3))
    await scenario.play(zone2_id)

    await scenario.play(zone3_id)
    await scenario.advance(15)

    assert _queue_state(scenario, zone2_id) != PlaybackState.PLAYING
    assert _queue_state(scenario, zone3_id) == PlaybackState.PLAYING
    assert not extra[ZONE_2].has_music()


async def test_a_zone_that_leaves_ends_its_stream(scenario: Scenario) -> None:
    """A provider reload or a player switched off: no stream plays on that nobody can stop."""
    main, extra, _ = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    await scenario.play(_player(extra[ZONE_2]).player_id)
    renderer.async_stop.reset_mock()
    # Music Assistant logs that the queue lost its player
    scenario.expect_log("Failed to stop queue")

    await scenario.mass.players.unregister(extra[ZONE_2].protocol_id)

    renderer.async_stop.assert_awaited_once()


async def test_an_offline_receiver_is_asked_less_often(scenario: Scenario) -> None:
    """Each try waits for the timeout and holds up the other players; the renderer is not asked."""
    main, extra, _ = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    await scenario.play(_player(extra[ZONE_2]).player_id)
    assert main.poll_interval == POLL_INTERVAL
    renderer.async_update.reset_mock()

    main.receiver.available = False
    await extra[ZONE_2].poll()

    assert main.poll_interval == POLL_INTERVAL_OFFLINE
    renderer.async_update.assert_not_awaited()


# --- the input for playback, with the zone already on ---


async def test_playback_selects_the_input_of_a_zone_that_is_on(scenario: Scenario) -> None:
    """The main zone is on the TV: playback switches it to the input picked for playback."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    scenario.mass.config.set_protocol_value(zone.protocol_id, CONF_PLAYBACK_INPUT, "HEOS Music")

    await scenario.play(_player(zone).player_id)

    fakes[ZONE_MAIN].async_set_input_func.assert_awaited_once_with("HEOS Music")


async def test_playback_leaves_a_network_input_alone(scenario: Scenario) -> None:
    """The zone is on AirPlay already: selecting another network input would cut the music."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    scenario.mass.config.set_protocol_value(zone.protocol_id, CONF_PLAYBACK_INPUT, "HEOS Music")
    fakes[ZONE_MAIN].input_func = "AirPlay"

    await scenario.play(_player(zone).player_id)

    fakes[ZONE_MAIN].async_set_input_func.assert_not_awaited()


async def test_music_in_zone_2_reaches_it_from_the_turntable(scenario: Scenario) -> None:
    """With "Music plays in" on Zone 2, which is on, the zone leaves the turntable for the music."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    fakes[ZONE_2].power = "ON"
    extra[ZONE_2].refresh()
    await main.set_option(OPT_MUSIC_ZONE, ZONE_2)

    await scenario.play(_player(main).player_id)

    fakes[ZONE_2].async_set_input_func.assert_awaited_once_with("HEOS Music")
    fakes[ZONE_MAIN].async_set_input_func.assert_not_awaited()


async def test_a_renamed_network_input_is_recognised(scenario: Scenario) -> None:
    """The user named the network input "Musik" on the receiver: it is no foreign source."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    fake = fakes[ZONE_2]
    fake.input_func_list = ["Phono", "Musik"]
    fake.input = SimpleNamespace(_input_func_map={"Phono": "PHONO", "Musik": "NET"})
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    zone2_id = _player(extra[ZONE_2]).player_id

    await scenario.play(zone2_id)
    await scenario.advance(15)

    fake.async_set_input_func.assert_awaited_once_with("Musik")
    assert extra[ZONE_2].active_source != "Musik"
    assert _queue_state(scenario, zone2_id) == PlaybackState.PLAYING


# --- zones the receiver does not have ---


async def test_an_absent_zone_3_is_not_offered() -> None:
    """Zone 3 configured on a receiver with Zone 2 only: it is neither a choice nor polled."""
    receiver, fakes = _receiver(ZONE_2, ZONE_3)
    fakes[ZONE_3].power = None
    await receiver.async_update()

    assert list(receiver.zones) == [ZONE_MAIN, ZONE_2]
    fakes[ZONE_3].async_update.reset_mock()
    await receiver.async_update()
    fakes[ZONE_3].async_update.assert_not_awaited()


async def test_a_failed_first_read_hides_no_zone() -> None:
    """Zone 2 fails its first read: it is not dropped, and the next read decides."""
    from music_assistant.providers.denon_avr._vendor.denonavr.exceptions import (  # noqa: PLC0415
        AvrCommandError,
    )

    receiver, fakes = _receiver(ZONE_2, ZONE_3)
    fakes[ZONE_2].power = None
    fakes[ZONE_3].power = None
    fakes[ZONE_2].async_update.side_effect = AvrCommandError("busy")
    await receiver.async_update()
    assert list(receiver.zones) == [ZONE_MAIN, ZONE_2, ZONE_3]

    fakes[ZONE_2].async_update.side_effect = None
    fakes[ZONE_2].power = "STANDBY"
    await receiver.async_update()
    assert list(receiver.zones) == [ZONE_MAIN, ZONE_2]


async def test_the_zone_count_of_the_description_decides() -> None:
    """A receiver that names two zones keeps Zone 2, even if its first read failed."""
    from music_assistant.providers.denon_avr._vendor.denonavr.exceptions import (  # noqa: PLC0415
        AvrCommandError,
    )

    receiver, fakes = _receiver(ZONE_2, ZONE_3)
    fakes[ZONE_MAIN]._device = SimpleNamespace(zones=2)
    fakes[ZONE_2].power = None
    fakes[ZONE_2].async_update.side_effect = AvrCommandError("busy")
    await receiver.async_update()

    assert list(receiver.zones) == [ZONE_MAIN, ZONE_2]


async def test_a_single_zone_receiver_offers_no_groups(scenario: Scenario) -> None:
    """Zone 2 and 3 configured but absent: no group feature, no "Music plays in"."""
    zone, _, _ = await _receiver_with_airplay(scenario)
    assert PlayerFeature.SET_MEMBERS not in zone.supported_features
    assert OPT_MUSIC_ZONE not in {option.key for option in zone.options}


async def test_one_zone_that_rejects_its_read_leaves_the_others(scenario: Scenario) -> None:
    """A zone that rejects its read does not stop the update of the other zones."""
    del scenario
    receiver, fakes = _receiver(ZONE_2)
    from music_assistant.providers.denon_avr._vendor.denonavr.exceptions import (  # noqa: PLC0415
        AvrCommandError,
    )

    fakes[ZONE_2].async_update.side_effect = AvrCommandError("rejected")
    await receiver.async_update(settings=True)
    fakes[ZONE_MAIN].async_update_tonecontrol.assert_awaited()
    assert receiver.available


# --- announcements ---


async def test_announcements_suit_the_receivers_volume_scale(scenario: Scenario) -> None:
    """A few dB above the music, not 85 % of the level: once, and the user's choice stays."""
    zone, _, _ = await _receiver_with_airplay(scenario)
    player = _player(zone)
    config = scenario.mass.config
    assert config.get_player_value(player.player_id, CONF_ANNOUNCE_VOLUME_STRATEGY) == "relative"
    assert config.get_player_value(player.player_id, CONF_ANNOUNCE_VOLUME) == 8
    # 50 is -40 dB: the announcement plays at 58, -33.6 dB
    assert scenario.mass.players.get_announcement_volume(player.player_id, None) == 58

    config.set_player_value(player.player_id, CONF_ANNOUNCE_VOLUME, 10)
    await zone.on_attach(player)
    assert config.get_player_value(player.player_id, CONF_ANNOUNCE_VOLUME) == 10


# --- players switched off and on ---


async def test_a_switched_off_zone_leaves_the_receiver(scenario: Scenario) -> None:
    """A disabled zone player takes no part in the music and listens to nothing."""
    main, extra, _ = await _receiver_with_zones(scenario, ZONE_2)
    receiver = main.receiver
    zone2 = extra[ZONE_2]
    await scenario.disable(_player(zone2).player_id)
    await scenario.idle()

    assert ZONE_2 not in receiver.protocols
    assert zone2.protocol_id not in main.can_group_with
    assert not any(
        getattr(listener, "__self__", None) is zone2
        for listeners in receiver._listeners.values()
        for listener in listeners
    )


async def test_a_zone_switched_on_again_comes_back() -> None:
    """A zone whose player was off is registered by the next discovery once it is wanted."""
    provider, mass = _provider(manual_discovery_ip_addresses=["192.168.1.60"])
    provider.config.get_value = lambda key, default=None: {  # type: ignore[method-assign,assignment,return-value]
        "ssdp_discovery": False,
        "manual_discovery_ip_addresses": ["192.168.1.60"],
        "extra_zones": [ZONE_2],
        "use_telnet": False,
    }.get(key, default)

    def wanted(protocol_id: str, protocol: object = None) -> bool:
        del protocol
        return not protocol_id.endswith("zone2")

    mass.players.wants_protocol.side_effect = wanted
    with (
        patch.object(provider_module, "get_mac_address", AsyncMock(return_value=None)),
        patch.object(DenonReceiver, "async_setup", _setup),
        patch.object(DenonReceiver, "async_close", AsyncMock()),
    ):
        await provider.discover_players()
        assert [c.args[0].zone for c in mass.players.register.await_args_list] == [ZONE_MAIN]

        mass.players.wants_protocol.side_effect = None
        mass.players.wants_protocol.return_value = True
        await provider.discover_players()

    assert [c.args[0].zone for c in mass.players.register.await_args_list] == [
        ZONE_MAIN,
        ZONE_2,
    ]


async def test_a_detached_zone_stops_listening(scenario: Scenario) -> None:
    """After a reload the old protocol follows no player and no receiver any more."""
    zone, _, _ = await _receiver_with_airplay(scenario)
    receiver = zone.receiver
    await zone.on_detach()
    await zone.on_detach()  # twice: nothing to remove the second time

    assert ZONE_MAIN not in receiver.protocols
    assert not receiver._listeners.get(ZONE_MAIN)


async def test_a_second_name_for_the_same_receiver_is_ignored() -> None:
    """A host name and the IP address of one receiver: the working connection stays."""
    provider, mass = _provider()
    provider.config.get_value = lambda key, default=None: {  # type: ignore[method-assign,assignment,return-value]
        "ssdp_discovery": False,
        "manual_discovery_ip_addresses": ["192.168.1.60", "avr.local"],
        "extra_zones": [],
        "use_telnet": False,
    }.get(key, default)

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
        await provider.discover_players()

    assert list(provider._receivers) == ["192.168.1.60"]
    assert len(mass.players.register.await_args_list) == 1


async def test_a_discovery_during_unload_sets_nothing_up() -> None:
    """The provider unloads: a discovery that runs now neither connects nor reschedules."""
    provider, mass = _provider()
    provider.unloading = True
    with patch.object(DenonReceiver, "async_setup", _setup):
        await provider._rediscover()

    mass.players.register.assert_not_awaited()
    mass.call_later.assert_not_called()


# --- the connection closed under a command (unload) ---


async def test_a_command_on_a_closed_connection_fails_cleanly(scenario: Scenario) -> None:
    """The HTTP client closed under a command: a command error, not a bare RuntimeError."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    await zone.receiver.async_close()
    fakes[ZONE_MAIN].async_mute = AsyncMock(side_effect=RuntimeError("client has been closed"))

    with pytest.raises(PlayerCommandFailed):
        await zone.volume_mute(True)


async def test_a_poll_on_a_closed_connection_is_quiet(scenario: Scenario) -> None:
    """A poll in flight when the connection closes ends without an error."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    await zone.receiver.async_close()
    fakes[ZONE_MAIN].async_update = AsyncMock(side_effect=RuntimeError("client has been closed"))

    await zone.poll()


async def test_a_runtime_error_of_an_open_connection_is_not_hidden(scenario: Scenario) -> None:
    """Only a closed connection explains a RuntimeError: any other one is a bug and shows."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    fakes[ZONE_MAIN].async_mute = AsyncMock(side_effect=RuntimeError("bug"))

    with pytest.raises(RuntimeError):
        await zone.volume_mute(True)


# --- the loudest volume ---


async def test_100_is_0_db_unless_raised(scenario: Scenario) -> None:
    """By default 100 sends 0 dB, not +18 dB; raised to +18 dB, 100 sends +18 dB."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    player = _player(zone)

    await scenario.mass.players.cmd_volume_set(player.player_id, 100)
    await scenario.idle()
    fakes[ZONE_MAIN].async_set_volume.assert_awaited_with(0.0)

    scenario.mass.config.set_protocol_value(
        zone.protocol_id, CONF_VOLUME_MAX_DB, VOLUME_MAX_DB_LIMIT
    )
    await scenario.mass.players.cmd_volume_set(player.player_id, 100)
    await scenario.idle()
    fakes[ZONE_MAIN].async_set_volume.assert_awaited_with(18.0)


async def test_every_level_of_zone_2_reads_back_as_it_was_set(scenario: Scenario) -> None:
    """Zone 2 takes whole dB only: a level that reads back one off would stop volume up."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    zone = extra[ZONE_2]
    for level in range(101):
        await zone.volume_set(level)
        zone.refresh()
        assert zone.volume_level == level
        assert fakes[ZONE_2].volume == round(fakes[ZONE_2].volume)

    # a volume set on the receiver itself shows as it is
    fakes[ZONE_2].volume = -40.0
    zone.refresh()
    assert zone.volume_level == 50
    assert main.volume_level == 50


async def test_over_telnet_the_main_zone_gets_whole_db(scenario: Scenario) -> None:
    """The library cuts a half step off over telnet: the provider rounds it instead."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    zone.receiver.use_telnet = True
    fakes[ZONE_MAIN].telnet_connected = True
    fakes[ZONE_MAIN].telnet_healthy = True

    await zone.volume_set(52)
    zone.refresh()

    # 52 is -38.4 dB
    fakes[ZONE_MAIN].async_set_volume.assert_awaited_once_with(-38.0)
    assert zone.volume_level == 52
