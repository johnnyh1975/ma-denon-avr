"""
Tests for a Denon or Marantz receiver on a running server.

The receiver's zones are controlled by this provider (role CONTROL); the audio arrives over
AirPlay, DLNA or a Sendspin bridge that rides on AirPlay. These tests check that the players
controller puts those protocols on one player, that commands reach the right protocol, and
what becomes of the receiver's HEOS player.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock

import pytest
from async_upnp_client.profiles.dlna import TransportState
from music_assistant_models.enums import (
    IdentifierType,
    PlaybackState,
    PlayerFeature,
    ProtocolRole,
)
from music_assistant_models.errors import PlayerCommandFailed

from music_assistant.constants import CONF_PLAYERS, CONF_PREFERRED_OUTPUT_PROTOCOL
from music_assistant.providers.denon_avr.constants import (
    CONF_LEAVE_ACTION,
    CONF_LEAVE_INPUT,
    CONF_MUSIC_ZONE,
    CONF_ON_TAKEN_OVER,
    CONF_PLAYBACK_INPUT,
    LEAVE_INPUT,
    OPT_BASS,
    OPT_DYNAMIC_EQ,
    OPT_DYNAMIC_VOLUME,
    OPT_MUSIC_ZONE,
    TAKEN_OVER_LEAVE,
    ZONE_2,
    ZONE_3,
    ZONE_MAIN,
)
from music_assistant.providers.denon_avr.player import DenonZonePlayer
from music_assistant.providers.denon_avr.provider import protocol_id_for
from music_assistant.providers.denon_avr.receiver import (
    DenonReceiver,
    db_from_level,
    level_from_db,
)

if TYPE_CHECKING:
    from music_assistant.models.player import Player
    from tests.scenarios.harness import FakePlayerProvider, FakeProtocol, Scenario

AVR_MAC = "00:05:CD:11:22:33"
AVR_IP = "192.168.1.60"
AVR_IDS = {IdentifierType.MAC_ADDRESS: AVR_MAC, IdentifierType.IP_ADDRESS: AVR_IP}


def _fake_zone(**state: Any) -> SimpleNamespace:
    """
    Return a stand-in for the denonavr object of one zone, with the state of a running X2600H.

    Every command is an AsyncMock; power and input commands also change the state, as the
    receiver would.
    """
    zone = SimpleNamespace(
        name="Living Room",
        manufacturer="Denon",
        model_name="AVR-X2600H",
        serial_number="ABC123456",
        power="ON",
        volume=-40.0,
        muted=False,
        input_func="TV Audio",
        input_func_list=["TV Audio", "Blu-ray", "Phono", "AirPlay", "HEOS Music"],
        sound_mode="STEREO",
        sound_mode_list=["MUSIC", "MOVIE", "GAME", "DIRECT", "STEREO", "AUTO"],
        support_tone_control=True,
        tone_control_status=True,
        bass=6,
        treble=8,
        dynamic_eq=True,
        dynamic_volume="Off",
        reference_level_offset="0dB",
        multi_eq="Reference",
        dimmer=None,
        sleep=None,
        eco_mode=None,
        telnet_connected=False,
        telnet_healthy=False,
    )
    # settings of the whole receiver: telnet reports them, so they start unknown
    zone.sound_mode_raw = "STEREO"
    zone.speaker_preset = None
    zone.hdmi_output = None
    zone.soundmode = SimpleNamespace(
        cinema_eq=None,
        center_spread=None,
        neural_x=None,
        loudness_management=None,
        dialog_enhancer=None,
    )
    zone.vol = SimpleNamespace(subwoofer=None, lfe=None, bass_sync=None)
    zone.dirac = SimpleNamespace(dirac_filter=None)
    # every command the receiver got, in order, as (name, arguments)
    zone.commands = []
    zone.__dict__.update(state)

    def logged(owner: SimpleNamespace, name: str, effect: Any = None) -> None:
        async def run(*args: Any) -> None:
            zone.commands.append((name, args))
            if effect is not None:
                await effect(*args)

        setattr(owner, name, AsyncMock(side_effect=run))

    async def power_on() -> None:
        zone.power = "ON"

    async def power_off() -> None:
        zone.power = "STANDBY"

    async def set_input(source: str) -> None:
        zone.input_func = source

    async def set_volume(volume: float) -> None:
        zone.volume = volume

    logged(zone, "async_power_on", power_on)
    logged(zone, "async_power_off", power_off)
    logged(zone, "async_set_input_func", set_input)
    logged(zone, "async_set_volume", set_volume)
    for name in (
        "async_update",
        "async_update_tonecontrol",
        "async_update_audyssey",
    ):
        setattr(zone, name, AsyncMock())
    for name in (
        "async_mute",
        "async_set_sound_mode",
        "async_set_bass",
        "async_set_treble",
        "async_enable_tone_control",
        "async_disable_tone_control",
        "async_dynamic_eq_on",
        "async_dynamic_eq_off",
        "async_set_dynamicvol",
        "async_set_reflevoffset",
        "async_set_multieq",
        "async_dimmer",
        "async_eco_mode",
        "async_sleep",
        "async_speaker_preset",
        "async_hdmi_output",
    ):
        logged(zone, name)
    for name in (
        "async_cinema_eq_on",
        "async_cinema_eq_off",
        "async_center_spread_on",
        "async_center_spread_off",
        "async_neural_x_on",
        "async_neural_x_off",
        "async_loudness_management_on",
        "async_loudness_management_off",
        "async_dialog_enhancer",
    ):
        logged(zone.soundmode, name)
    for name in ("async_subwoofer_on", "async_subwoofer_off", "async_lfe", "async_bass_sync"):
        logged(zone.vol, name)
    logged(zone.dirac, "async_dirac_filter")
    return zone


def _synced_to(player: Player) -> str | None:
    """Return whom a player is synced to, read anew (no narrowing between assertions)."""
    return player.synced_to


def _playback(player: Player) -> PlaybackState:
    """Return the playback state of a player, read anew (no narrowing between assertions)."""
    return player.playback_state


def _receiver(*zones: str) -> tuple[DenonReceiver, dict[str, SimpleNamespace]]:
    """Return a receiver whose denonavr objects are stand-ins, with the given extra zones."""
    receiver = DenonReceiver(AVR_IP, logging.getLogger("test_denon_avr"))
    fakes = {ZONE_MAIN: _fake_zone()}
    for zone in zones:
        fakes[zone] = _fake_zone(power="STANDBY", volume=-50.0, input_func="Phono")
    fakes[ZONE_MAIN].zones = fakes
    receiver.avr = cast("Any", fakes[ZONE_MAIN])
    receiver.available = True
    return receiver, fakes


async def _register_zone(
    scenario: Scenario,
    denon: FakePlayerProvider,
    receiver: DenonReceiver,
    zone: str = ZONE_MAIN,
) -> DenonZonePlayer:
    """Register the control protocol of one zone of the receiver."""
    protocol = DenonZonePlayer(
        cast("Any", denon),
        protocol_id_for(receiver.serial_number or AVR_MAC, zone),
        receiver,
        zone,
        mac_address=AVR_MAC,
    )
    await scenario.mass.players.register(protocol)
    await scenario.settle()
    return protocol


def _enabled(scenario: Scenario, player_id: str) -> bool:
    """Return whether a player is switched on in its config."""
    raw = scenario.mass.config.get(f"{CONF_PLAYERS}/{player_id}") or {}
    return bool(raw.get("enabled", True))


def _player(protocol: DenonZonePlayer) -> Player:
    """Return the player the protocol is attached to."""
    assert protocol.player is not None
    return protocol.player


async def _receiver_with_airplay(
    scenario: Scenario,
) -> tuple[DenonZonePlayer, FakeProtocol, dict[str, SimpleNamespace]]:
    """Attach the main zone and the AirPlay receiver of one AVR."""
    scenario.arp[AVR_IP] = AVR_MAC
    denon = await scenario.add_provider("denon_avr")
    airplay = await scenario.add_provider("airplay")
    receiver, fakes = _receiver()
    zone = await _register_zone(scenario, denon, receiver)
    airplay_receiver = airplay.protocol(
        "ap_living", "Living Room", role="audio", identifiers=AVR_IDS
    )
    await scenario.register(airplay_receiver)
    # past the moment the receiver looks for its outputs on other players
    await scenario.advance(30)
    await scenario.idle()
    return zone, airplay_receiver, fakes


# --- conversions ---


@pytest.mark.parametrize(
    ("volume_db", "max_db", "level"),
    [
        (-80.0, 0.0, 0),
        (-40.0, 0.0, 50),
        (0.0, 0.0, 100),
        # set louder on the receiver itself: shown as 100
        (6.0, 0.0, 100),
        (-31.0, 18.0, 50),
        (18.0, 18.0, 100),
        (None, 0.0, None),
    ],
)
def test_level_100_is_the_loudest_volume_set(
    volume_db: float | None, max_db: float, level: int | None
) -> None:
    """0 is -80 dB, 100 the volume set for the zone: 0 dB unless raised, up to +18 dB."""
    assert level_from_db(volume_db, max_db) == level


@pytest.mark.parametrize(
    ("level", "max_db", "volume_db"),
    [(0, 0.0, -80.0), (50, 0.0, -40.0), (100, 0.0, 0.0), (100, 18.0, 18.0), (50, 18.0, -31.0)],
)
def test_a_level_is_sent_in_db_and_never_above_the_loudest_volume(
    level: int, max_db: float, volume_db: float
) -> None:
    """A level becomes dB: 100 is never more than the loudest volume set, 0 dB by default."""
    assert db_from_level(level, max_db) == volume_db
    assert db_from_level(level) <= 0.0


def test_protocol_ids_are_stable_per_receiver_and_zone() -> None:
    """The id is made of what identifies the receiver and the zone, nothing else."""
    assert protocol_id_for("ABC-123 456", ZONE_MAIN) == "denon_avr_abc123456_main"
    assert protocol_id_for("00:05:CD:11:22:33", ZONE_2) == "denon_avr_0005cd112233_zone2"


# --- one player with AirPlay and Sendspin ---


async def test_the_main_zone_and_airplay_are_one_player(scenario: Scenario) -> None:
    """The control protocol stands for the receiver, AirPlay is its output."""
    zone, airplay_receiver, _ = await _receiver_with_airplay(scenario)

    player = _player(zone)
    assert airplay_receiver.player is player
    assert player.own_protocol is zone
    assert player.get_role(zone.protocol_id) == ProtocolRole.CONTROL
    # the level is the receiver's, not the AirPlay receiver's
    assert player.volume_level == 50
    assert player.powered is True
    assert [visible.provider for visible in scenario.visible_players()] == ["denon_avr"]


async def test_playback_goes_to_airplay(scenario: Scenario) -> None:
    """Music Assistant plays to the receiver over AirPlay."""
    zone, airplay_receiver, _ = await _receiver_with_airplay(scenario)
    player = _player(zone)

    await scenario.play(player.player_id)

    assert player.active_output_protocol == airplay_receiver.protocol_id
    assert [command[0] for command in airplay_receiver.commands] == ["play_media"]


async def test_airplay_is_preferred_over_dlna(scenario: Scenario) -> None:
    """With AirPlay and DLNA both there, the receiver plays over AirPlay."""
    zone, airplay_receiver, _ = await _receiver_with_airplay(scenario)
    dlna = await scenario.add_provider("dlna")
    renderer = dlna.protocol("uuid:avr", "Living Room", role="audio", identifiers=AVR_IDS)
    await scenario.register(renderer)
    await scenario.idle()
    player = _player(zone)
    assert renderer.player is player

    await scenario.play(player.player_id)

    assert player.active_output_protocol == airplay_receiver.protocol_id
    assert renderer.commands == []


async def test_dlna_plays_in_full_quality_when_the_user_prefers_it(scenario: Scenario) -> None:
    """
    With DLNA as preferred output, the receiver plays over its own renderer alone.

    The renderer is what HEOS plays over inside the receiver: lossless up to 192 kHz/24 bit,
    where AirPlay stays at 44.1 kHz/16 bit. Volume and power still go to the receiver.
    """
    zone, airplay_receiver, fakes = await _receiver_with_airplay(scenario)
    dlna = await scenario.add_provider("dlna")
    renderer = dlna.protocol("uuid:avr", "Living Room", role="audio", identifiers=AVR_IDS)
    await scenario.register(renderer)
    await scenario.idle()
    player = _player(zone)
    await scenario.mass.config.save_player_config(
        player.player_id, {CONF_PREFERRED_OUTPUT_PROTOCOL: renderer.protocol_id}
    )
    await scenario.idle()

    await scenario.play(player.player_id)
    await scenario.mass.players.cmd_volume_set(player.player_id, 50)
    await scenario.idle()

    assert player.active_output_protocol == renderer.protocol_id
    assert [command[0] for command in renderer.commands] == ["play_media"]
    assert airplay_receiver.commands == []
    fakes[ZONE_MAIN].async_set_volume.assert_awaited_with(-40.0)
    assert not any(command[0] == "volume_set" for command in renderer.commands)


async def test_a_sendspin_bridge_on_airplay_joins_the_receiver(scenario: Scenario) -> None:
    """Sendspin riding on the AirPlay receiver is an output of the same player."""
    zone, airplay_receiver, _ = await _receiver_with_airplay(scenario)
    sendspin = await scenario.add_provider("sendspin")
    bridge = sendspin.protocol(
        "sendspin_bridge_living",
        "Living Room",
        role="audio",
        underlying_protocol_id=airplay_receiver.protocol_id,
    )
    await scenario.register(bridge)
    await scenario.idle()

    player = _player(zone)
    assert bridge.player is player
    assert scenario.single_player(airplay_receiver, bridge).outputs == (
        ("airplay", True),
        ("sendspin", True),
    )


async def test_volume_and_power_go_to_the_receiver(scenario: Scenario) -> None:
    """Volume, mute and power of the player reach the receiver, not the AirPlay receiver."""
    zone, airplay_receiver, fakes = await _receiver_with_airplay(scenario)
    player_id = _player(zone).player_id
    # music plays: the receiver switched to AirPlay
    fakes[ZONE_MAIN].input_func = "AirPlay"
    zone.refresh()

    await scenario.mass.players.cmd_volume_set(player_id, 50)
    await scenario.mass.players.cmd_volume_mute(player_id, True)
    await scenario.mass.players.cmd_power(player_id, False)
    await scenario.idle()

    fakes[ZONE_MAIN].async_set_volume.assert_awaited_with(-40.0)
    fakes[ZONE_MAIN].async_mute.assert_awaited_with(True)
    fakes[ZONE_MAIN].async_power_off.assert_awaited()
    assert not any(command[0] == "volume_set" for command in airplay_receiver.commands)
    assert _player(zone).powered is False


async def test_playback_switches_on_and_selects_the_picked_input(scenario: Scenario) -> None:
    """A zone in standby is switched on for playback, and on the input the user picked."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    player = _player(zone)
    fakes[ZONE_MAIN].power = "STANDBY"
    zone.refresh()
    await scenario.mass.config.save_protocol_config(
        zone.protocol_id, {CONF_PLAYBACK_INPUT: "AirPlay"}
    )
    await scenario.idle()

    await scenario.play(player.player_id)

    fakes[ZONE_MAIN].async_power_on.assert_awaited()
    fakes[ZONE_MAIN].async_set_input_func.assert_awaited_with("AirPlay")


async def test_a_power_on_by_hand_keeps_the_input(scenario: Scenario) -> None:
    """Switching the zone on by hand does not change its input."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    fakes[ZONE_MAIN].power = "STANDBY"
    zone.refresh()
    await scenario.mass.config.save_protocol_config(
        zone.protocol_id, {CONF_PLAYBACK_INPUT: "AirPlay"}
    )

    await scenario.mass.players.cmd_power(_player(zone).player_id, True)
    await scenario.idle()

    fakes[ZONE_MAIN].async_power_on.assert_awaited()
    fakes[ZONE_MAIN].async_set_input_func.assert_not_awaited()


async def test_a_network_input_is_no_foreign_source(scenario: Scenario) -> None:
    """The input MA's own AirPlay stream arrives on is never reported as an external source."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    fakes[ZONE_MAIN].input_func = "AirPlay"
    zone.refresh()
    assert zone.active_source is None

    fakes[ZONE_MAIN].input_func = "Phono"
    zone.refresh()
    assert zone.active_source == "Phono"


# --- input, sound mode and options ---


async def test_inputs_and_sound_modes_are_offered(scenario: Scenario) -> None:
    """The receiver's inputs and sound modes can be selected from the player."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    player_id = _player(zone).player_id

    assert [source.id for source in zone.source_list][:3] == ["TV Audio", "Blu-ray", "Phono"]
    assert zone.active_sound_mode == "STEREO"
    await scenario.mass.players.select_source(player_id, "Phono")
    await scenario.mass.players.select_sound_mode(player_id, "DIRECT")
    await scenario.idle()

    fakes[ZONE_MAIN].async_set_input_func.assert_awaited_with("Phono")
    fakes[ZONE_MAIN].async_set_sound_mode.assert_awaited_with("DIRECT")


async def test_sound_settings_are_player_options(scenario: Scenario) -> None:
    """Tone control and Audyssey show as options; dimmer and sleep only once telnet reads them."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    options = {option.key: option for option in zone.options}

    assert PlayerFeature.OPTIONS in zone.supported_features
    assert options[OPT_BASS].value == 0
    assert options["treble"].value == 2
    assert options[OPT_DYNAMIC_EQ].value is True
    assert options[OPT_DYNAMIC_VOLUME].value == "Off"
    assert "dimmer" not in options
    assert "sleep" not in options

    await zone.set_option(OPT_BASS, -3)
    await zone.set_option(OPT_DYNAMIC_EQ, False)
    await zone.set_option(OPT_DYNAMIC_VOLUME, "Medium")

    fakes[ZONE_MAIN].async_set_bass.assert_awaited_with(3)
    fakes[ZONE_MAIN].async_dynamic_eq_off.assert_awaited()
    fakes[ZONE_MAIN].async_set_dynamicvol.assert_awaited_with("Medium")


# --- zones ---


async def test_zone_2_is_a_player_of_its_own_and_airplay_stays_on_the_main_zone(
    scenario: Scenario,
) -> None:
    """Zone 2 gets its own player; AirPlay, which reports no zone, plays on the main zone."""
    scenario.arp[AVR_IP] = AVR_MAC
    denon = await scenario.add_provider("denon_avr")
    airplay = await scenario.add_provider("airplay")
    receiver, fakes = _receiver(ZONE_2)
    # zone 2 found first, the way discovery may run
    zone2 = await _register_zone(scenario, denon, receiver, ZONE_2)
    main = await _register_zone(scenario, denon, receiver)
    airplay_receiver = airplay.protocol(
        "ap_living", "Living Room", role="audio", identifiers=AVR_IDS
    )
    await scenario.register(airplay_receiver)
    await scenario.advance(30)
    await scenario.idle()

    assert airplay_receiver.player is _player(main)
    assert _player(zone2) is not _player(main)
    assert _player(zone2).name == "Living Room Zone 2"
    assert PlayerFeature.SELECT_SOUND_MODE not in zone2.supported_features
    # a zone is shown as a player you can use, with its own state
    zone2_state = scenario.player(_player(zone2).player_id)
    assert zone2_state is not None
    assert zone2_state.available is True
    assert zone2_state.powered is False
    assert zone2_state.volume_level == 38
    assert [visible.name for visible in scenario.visible_players()] == [
        "Living Room",
        "Living Room Zone 2",
    ]

    zone2_id = _player(zone2).player_id
    await scenario.mass.players.cmd_power(zone2_id, True)
    await scenario.mass.players.cmd_volume_set(zone2_id, 35)
    await scenario.mass.players.select_source(zone2_id, "Phono")
    await scenario.idle()
    fakes[ZONE_2].async_power_on.assert_awaited()
    fakes[ZONE_2].async_set_volume.assert_awaited_with(-52.0)
    fakes[ZONE_2].async_set_input_func.assert_awaited_with("Phono")
    fakes[ZONE_MAIN].async_power_on.assert_not_awaited()
    fakes[ZONE_MAIN].async_set_volume.assert_not_awaited()


async def _receiver_with_zones(
    scenario: Scenario, *zones: str
) -> tuple[DenonZonePlayer, dict[str, DenonZonePlayer], dict[str, SimpleNamespace]]:
    """Attach the main zone with AirPlay, and a player for each extra zone."""
    scenario.arp[AVR_IP] = AVR_MAC
    denon = await scenario.add_provider("denon_avr")
    airplay = await scenario.add_provider("airplay")
    receiver, fakes = _receiver(*zones)
    extra = {zone: await _register_zone(scenario, denon, receiver, zone) for zone in zones}
    main = await _register_zone(scenario, denon, receiver)
    await scenario.register(
        airplay.protocol("ap_living", "Living Room", role="audio", identifiers=AVR_IDS)
    )
    await scenario.advance(30)
    await scenario.idle()
    return main, extra, fakes


# --- music plays in (the same rule as Denon AVR Plus) ---


async def test_music_plays_in_is_offered_only_with_more_zones(scenario: Scenario) -> None:
    """A receiver with one zone has nothing to choose."""
    zone, _, _ = await _receiver_with_airplay(scenario)
    assert OPT_MUSIC_ZONE not in {option.key for option in zone.options}


async def test_off_never_ends_a_film(scenario: Scenario) -> None:
    """Off switches off only zones that play the network; the TV keeps playing."""
    zone, _, fakes = await _receiver_with_airplay(scenario)

    await scenario.mass.players.cmd_power(_player(zone).player_id, False)
    await scenario.idle()

    fakes[ZONE_MAIN].async_power_off.assert_not_awaited()
    assert fakes[ZONE_MAIN].power == "ON"


async def test_music_in_zone_2_follows_the_choice(scenario: Scenario) -> None:
    """With zone 2 chosen, playback, volume, mute and off go to zone 2; the main zone stays."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    player = _player(main)
    option = next(option for option in main.options if option.key == OPT_MUSIC_ZONE)
    assert [entry.value for entry in option.options or []] == [ZONE_MAIN, ZONE_2]
    assert option.value == ZONE_MAIN

    await main.set_option(OPT_MUSIC_ZONE, ZONE_2)
    await scenario.idle()
    assert main.get_config_value(CONF_MUSIC_ZONE) == ZONE_2
    # zone 2 is in standby: the player shows it, not the main zone with the TV
    assert player.powered is False
    assert player.volume_level == 38

    await scenario.play(player.player_id)
    fakes[ZONE_2].async_power_on.assert_awaited()
    fakes[ZONE_2].async_set_input_func.assert_awaited_with("HEOS Music")
    fakes[ZONE_MAIN].async_power_on.assert_not_awaited()
    fakes[ZONE_MAIN].async_set_input_func.assert_not_awaited()
    assert fakes[ZONE_MAIN].input_func == "TV Audio"
    # zone 2 is part of the receiver's player here, not a member synced to it
    assert player.group_members == []

    await scenario.mass.players.cmd_volume_set(player.player_id, 35)
    await scenario.mass.players.cmd_volume_mute(player.player_id, True)
    await scenario.mass.players.cmd_power(player.player_id, False)
    await scenario.idle()
    fakes[ZONE_2].async_set_volume.assert_awaited_with(-52.0)
    fakes[ZONE_2].async_mute.assert_awaited_with(True)
    fakes[ZONE_2].async_power_off.assert_awaited()
    fakes[ZONE_MAIN].async_set_volume.assert_not_awaited()
    fakes[ZONE_MAIN].async_mute.assert_not_awaited()
    fakes[ZONE_MAIN].async_power_off.assert_not_awaited()
    # the zone's own player still controls zone 2 alone
    assert _player(extra[ZONE_2]).powered is False


async def test_a_zone_switched_to_the_network_is_synced(scenario: Scenario) -> None:
    """A zone put on the network by hand hears the receiver's music: it shows as synced."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    player = _player(main)
    zone_player = _player(extra[ZONE_2])

    await scenario.play(player.player_id)
    assert _playback(player) == PlaybackState.PLAYING
    assert _synced_to(zone_player) is None

    fakes[ZONE_2].power = "ON"
    fakes[ZONE_2].input_func = "HEOS Music"
    extra[ZONE_2].refresh()
    await scenario.idle()
    assert _synced_to(zone_player) == player.player_id
    assert zone_player.player_id in player.group_members
    assert _playback(zone_player) == PlaybackState.PLAYING
    assert zone_player.current_media is not None
    assert player.current_media is not None
    assert zone_player.current_media.uri == player.current_media.uri

    # pause on the zone's player pauses the music it hears
    await scenario.mass.players.cmd_pause(zone_player.player_id)
    await scenario.idle()
    assert _playback(player) == PlaybackState.PAUSED

    # back on a physical input, the zone no longer hears the music
    fakes[ZONE_2].input_func = "Phono"
    extra[ZONE_2].refresh()
    main.refresh()
    await scenario.idle()
    assert _synced_to(zone_player) is None
    # it plays the turntable now: reported as its own source
    assert _playback(zone_player) == PlaybackState.PLAYING
    assert zone_player.active_source == "Phono"


async def test_grouping_a_zone_switches_it_to_the_music(scenario: Scenario) -> None:
    """Grouping zone 2 with the receiver's player switches zone 2 on and to the network."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    player = _player(main)
    zone_player = _player(extra[ZONE_2])
    assert zone_player.player_id in player.can_group_with

    await scenario.play(player.player_id)
    await scenario.mass.players.cmd_group(zone_player.player_id, player.player_id)
    await scenario.idle()
    fakes[ZONE_2].async_power_on.assert_awaited()
    assert fakes[ZONE_2].input_func == "HEOS Music"
    assert _synced_to(zone_player) == player.player_id
    fakes[ZONE_MAIN].async_set_input_func.assert_not_awaited()

    await scenario.mass.players.cmd_ungroup(zone_player.player_id)
    # zone 2 goes off while it played: MA ends its own queue after a while, if any
    await scenario.advance(20)
    await scenario.idle()
    fakes[ZONE_2].async_power_off.assert_awaited()
    assert _synced_to(zone_player) is None
    fakes[ZONE_MAIN].async_power_off.assert_not_awaited()


async def test_a_stored_choice_of_all_zones_falls_back_to_the_main_zone(scenario: Scenario) -> None:
    """The former choice "all" is gone: a stored value plays in the main zone only."""
    main, _, fakes = await _receiver_with_zones(scenario, ZONE_2, ZONE_3)
    scenario.mass.config.set_protocol_value(main.protocol_id, CONF_MUSIC_ZONE, "all")

    await scenario.mass.players.cmd_volume_set(_player(main).player_id, 45)
    await scenario.idle()

    fakes[ZONE_MAIN].async_set_volume.assert_awaited_with(-44.0)
    fakes[ZONE_2].async_set_volume.assert_not_awaited()
    fakes[ZONE_3].async_set_volume.assert_not_awaited()
    with pytest.raises(PlayerCommandFailed):
        await main.set_option(OPT_MUSIC_ZONE, "all")


async def test_a_new_choice_moves_the_music(scenario: Scenario) -> None:
    """Changing the choice while music plays starts it in the new zone and ends it in the old."""
    main, _, fakes = await _receiver_with_zones(scenario, ZONE_2)
    await scenario.play(_player(main).player_id)
    fakes[ZONE_MAIN].input_func = "AirPlay"
    main.refresh()

    await main.set_option(OPT_MUSIC_ZONE, ZONE_2)
    await scenario.idle()

    fakes[ZONE_2].async_power_on.assert_awaited()
    assert fakes[ZONE_2].input_func == "HEOS Music"
    fakes[ZONE_MAIN].async_power_off.assert_awaited()


async def test_a_new_choice_leaves_a_phone_on_airplay_alone(scenario: Scenario) -> None:
    """AirPlay from a phone is no music of Music Assistant's: a new choice does not move it."""
    main, _, fakes = await _receiver_with_zones(scenario, ZONE_2)
    fakes[ZONE_MAIN].input_func = "AirPlay"
    main.refresh()

    await main.set_option(OPT_MUSIC_ZONE, ZONE_2)
    await scenario.idle()

    fakes[ZONE_2].async_power_on.assert_not_awaited()
    fakes[ZONE_MAIN].async_power_off.assert_not_awaited()


async def test_a_new_choice_without_music_switches_nothing(scenario: Scenario) -> None:
    """Without music playing, the choice only changes where the next music goes."""
    main, _, fakes = await _receiver_with_zones(scenario, ZONE_2)

    await main.set_option(OPT_MUSIC_ZONE, ZONE_2)
    await scenario.idle()

    fakes[ZONE_2].async_power_on.assert_not_awaited()
    fakes[ZONE_MAIN].async_power_off.assert_not_awaited()


def _fake_renderer() -> SimpleNamespace:
    """Return a stand-in for the receiver's media renderer (a DmrDevice)."""
    renderer = SimpleNamespace(
        can_stop=False, transport_state=None, media_position=None, current_track_uri=None
    )

    async def play() -> None:
        renderer.transport_state = "PLAYING"

    renderer.async_set_transport_uri = AsyncMock()
    renderer.async_wait_for_can_play = AsyncMock()
    renderer.async_play = AsyncMock(side_effect=play)
    renderer.async_pause = AsyncMock()
    renderer.async_stop = AsyncMock()
    renderer.async_update = AsyncMock()
    return renderer


async def test_zone_2_plays_on_its_own_over_the_renderer(scenario: Scenario) -> None:
    """Zone 2's own player switches zone 2 to the network and sends the stream to the renderer."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    zone2_id = _player(extra[ZONE_2]).player_id

    await scenario.play(zone2_id)

    fakes[ZONE_2].async_power_on.assert_awaited()
    assert fakes[ZONE_2].input_func == "HEOS Music"
    renderer.async_set_transport_uri.assert_awaited()
    renderer.async_play.assert_awaited()
    fakes[ZONE_MAIN].async_set_input_func.assert_not_awaited()

    # the receiver reports the stream under another network input name: it still plays
    fakes[ZONE_2].input_func = "Online Music"
    renderer.transport_state = TransportState.PLAYING
    await scenario.advance(15)
    await scenario.idle()
    assert _player(extra[ZONE_2]).playback_state == PlaybackState.PLAYING

    await scenario.mass.players.cmd_stop(zone2_id)
    await scenario.idle()
    renderer.async_stop.assert_awaited()
    # the zone keeps its power and input
    fakes[ZONE_2].async_power_off.assert_not_awaited()

    # playing again, then switched to another input: the stream is not heard any more
    await scenario.play(zone2_id)
    fakes[ZONE_2].input_func = "Phono"
    await scenario.advance(15)
    await scenario.idle()
    # it plays the turntable now, not the queue
    zone_player = _player(extra[ZONE_2])
    assert zone_player.active_source == "Phono"
    zone_queue = scenario.mass.player_queues.get(zone2_id)
    assert zone_queue is not None
    assert not zone_queue.active


# --- HEOS ---


async def test_the_heos_player_is_switched_off_once(scenario: Scenario) -> None:
    """
    After the take-over, the receiver's HEOS player is switched off once; on again, it stays on.

    HEOS and this provider both stand for the receiver and rank the same, so the players
    controller keeps them apart. Playback goes over AirPlay on the receiver's player, so the
    HEOS player would be a second player of the same receiver (as Denon AVR Plus decides in
    Home Assistant). A user with HEOS groups switches it on again, and it still plays.
    """
    zone, airplay_receiver, _ = await _receiver_with_airplay(scenario)
    await zone.handle_config_action("take_over_outputs")
    # HEOS finds the receiver later than this provider
    heos = await scenario.add_provider("heos")
    heos_player = heos.protocol(
        "12345678",
        "Living Room",
        identifiers={IdentifierType.UUID: "12345678", IdentifierType.IP_ADDRESS: AVR_IP},
    )
    other_heos = heos.protocol(
        "87654321",
        "Kitchen",
        identifiers={IdentifierType.UUID: "87654321", IdentifierType.IP_ADDRESS: "192.168.1.61"},
    )
    await scenario.register(heos_player)
    await scenario.register(other_heos)
    await scenario.advance(30)
    await scenario.idle()

    assert airplay_receiver.player is _player(zone)
    switched_off = [
        player_id
        for player_id, raw in (scenario.mass.config.get(CONF_PLAYERS) or {}).items()
        if not raw.get("enabled", True)
    ]
    assert len(switched_off) == 1
    heos_id = switched_off[0]
    assert heos_player.player is None
    assert other_heos.player is not None
    assert other_heos.player.enabled is True

    await scenario.mass.config.save_player_config(heos_id, {"enabled": True})
    await scenario.advance(30)
    await scenario.idle()
    heos_state = scenario.mass.players.get_player(heos_id)
    assert heos_state is not None
    assert heos_state.enabled is True
    await scenario.play(heos_id)
    assert [command[0] for command in heos_player.commands] == ["play_media"]


async def test_outputs_on_the_heos_player_move_to_the_receiver(scenario: Scenario) -> None:
    """
    An install that had HEOS before: AirPlay and its Sendspin bridge move only on request.

    HEOS and AirPlay were one player before the provider was added. Nothing changes by
    itself; the action in the player settings moves the AirPlay output (with the bridge
    riding on it) to the receiver's player and switches the HEOS player off. That happens
    once: an output the user moves back later stays where the user put it.
    """
    scenario.arp[AVR_IP] = AVR_MAC
    heos = await scenario.add_provider("heos")
    airplay = await scenario.add_provider("airplay")
    sendspin = await scenario.add_provider("sendspin")
    heos_player = heos.protocol(
        "12345678",
        "Living Room",
        identifiers={IdentifierType.UUID: "12345678", IdentifierType.IP_ADDRESS: AVR_IP},
    )
    airplay_receiver = airplay.protocol(
        "ap_living", "Living Room", role="audio", identifiers=AVR_IDS
    )
    bridge = sendspin.protocol(
        "sendspin_bridge_living", "Living Room", role="audio", underlying_protocol_id="ap_living"
    )
    for protocol in (heos_player, airplay_receiver, bridge):
        await scenario.register(protocol)
    await scenario.idle()
    assert airplay_receiver.player is heos_player.player
    assert heos_player.player is not None
    heos_id = heos_player.player.player_id

    denon = await scenario.add_provider("denon_avr")
    receiver, _ = _receiver()
    zone = await _register_zone(scenario, denon, receiver)
    # nothing moves by itself
    await scenario.advance(30)
    await scenario.idle()
    assert airplay_receiver.player is heos_player.player
    assert _enabled(scenario, heos_id) is True

    await zone.handle_config_action("take_over_outputs")
    await scenario.idle()
    player = _player(zone)
    assert airplay_receiver.player is player
    assert bridge.player is player
    # the HEOS player is switched off once its outputs moved
    assert _enabled(scenario, heos_id) is False

    # the user takes AirPlay off again: it stays off, also after a restart
    await scenario.mass.players.unlink_protocol(airplay_receiver.protocol_id)
    await scenario.advance(30)
    await scenario.idle()
    assert airplay_receiver.player is not player


async def test_airplay_with_another_mac_moves_by_its_ip_address(scenario: Scenario) -> None:
    """
    AirPlay naming the MAC address of another interface still moves, by the receiver's IP.

    An AVR-X2600H on Ethernet announces AirPlay with another MAC address than ARP finds, so
    the players controller had put AirPlay on the HEOS player by the IP address alone.
    """
    scenario.arp[AVR_IP] = AVR_MAC
    heos = await scenario.add_provider("heos")
    airplay = await scenario.add_provider("airplay")
    heos_player = heos.protocol(
        "12345678",
        "Living Room",
        identifiers={IdentifierType.UUID: "12345678", IdentifierType.IP_ADDRESS: AVR_IP},
    )
    airplay_receiver = airplay.protocol(
        "ap_living",
        "Living Room",
        role="audio",
        identifiers={
            IdentifierType.MAC_ADDRESS: "00:05:CD:99:88:77",
            IdentifierType.IP_ADDRESS: AVR_IP,
        },
    )
    for protocol in (heos_player, airplay_receiver):
        await scenario.register(protocol)
    await scenario.idle()
    assert heos_player.player is not None
    heos_id = heos_player.player.player_id

    denon = await scenario.add_provider("denon_avr")
    receiver, _ = _receiver()
    zone = await _register_zone(scenario, denon, receiver)
    await zone.handle_config_action("take_over_outputs")
    await scenario.idle()

    assert airplay_receiver.player is _player(zone)
    # with its outputs gone, the HEOS player is switched off
    assert _enabled(scenario, heos_id) is False


async def test_the_take_over_action_reports_what_it_moved(scenario: Scenario) -> None:
    """The action in the player settings moves outputs on demand and says how many."""
    zone, _, _ = await _receiver_with_airplay(scenario)

    result = await zone.handle_config_action("take_over_outputs")

    assert result is not None
    assert getattr(result, "translation_key", None) == "no_outputs_to_take_over"


async def test_the_receivers_player_takes_the_stream_of_zone_2(scenario: Scenario) -> None:
    """Music on the receiver's player ends the stream zone 2 played; MA does not restart it."""
    main, extra, _ = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    player = _player(main)
    zone_player = _player(extra[ZONE_2])
    await scenario.play(zone_player.player_id)
    assert _playback(zone_player) == PlaybackState.PLAYING

    await scenario.play(player.player_id)
    await scenario.advance(30)
    await scenario.idle()

    assert _playback(player) == PlaybackState.PLAYING
    # zone 2 stays on the network and now hears the receiver's music
    assert _synced_to(zone_player) == player.player_id
    assert renderer.async_set_transport_uri.await_count == 1
    # zone 2's own queue ended with its stream, so it is not restarted as a lost stream
    renderer.async_stop.assert_awaited()
    zone_queue = scenario.mass.player_queues.get(zone_player.player_id)
    assert zone_queue is not None
    assert zone_queue.state != PlaybackState.PLAYING


async def test_zone_2_takes_the_stream_of_the_receivers_player(scenario: Scenario) -> None:
    """Music on zone 2's own player stops the music of the receiver's player first."""
    main, extra, _ = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    player = _player(main)
    zone_player = _player(extra[ZONE_2])
    await scenario.play(player.player_id)
    assert _playback(player) == PlaybackState.PLAYING

    await scenario.play(zone_player.player_id)
    await scenario.idle()

    assert _playback(player) != PlaybackState.PLAYING
    assert _playback(zone_player) == PlaybackState.PLAYING
    assert _synced_to(zone_player) is None
    renderer.async_play.assert_awaited()


async def test_taking_the_receiver_out_hands_the_music_to_zone_2(scenario: Scenario) -> None:
    """Ungrouping the receiver's player: zone 2 plays on by itself, the main zone goes off."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    player = _player(main)
    zone_player = _player(extra[ZONE_2])
    await scenario.play(player.player_id)
    fakes[ZONE_MAIN].input_func = "AirPlay"
    await scenario.mass.players.cmd_group(zone_player.player_id, player.player_id)
    await scenario.idle()
    assert _synced_to(zone_player) == player.player_id

    await scenario.mass.players.cmd_ungroup(player.player_id)
    await scenario.advance(20)
    await scenario.idle()

    fakes[ZONE_2].async_power_off.assert_not_awaited()
    assert fakes[ZONE_2].power == "ON"
    renderer.async_play.assert_awaited()
    assert _synced_to(zone_player) is None
    assert _playback(zone_player) == PlaybackState.PLAYING
    fakes[ZONE_MAIN].async_power_off.assert_awaited()


async def test_the_main_zone_joins_the_music_of_zone_2(scenario: Scenario) -> None:
    """Grouping the receiver's player with a playing zone 2: the main zone hears zone 2's music."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    player = _player(main)
    zone_player = _player(extra[ZONE_2])
    await scenario.play(zone_player.player_id)
    assert _playback(zone_player) == PlaybackState.PLAYING
    assert player.player_id in zone_player.can_group_with

    await scenario.mass.players.cmd_group(player.player_id, zone_player.player_id)
    await scenario.idle()

    # the main zone went to the network, zone 2 kept its stream
    assert fakes[ZONE_MAIN].power == "ON"
    assert fakes[ZONE_MAIN].input_func.lower() in {"heos music", "net", "online music"}
    assert renderer.async_set_transport_uri.await_count == 1
    assert _synced_to(player) == zone_player.player_id
    assert _playback(zone_player) == PlaybackState.PLAYING
    assert _playback(player) == PlaybackState.PLAYING
    assert player.current_media is not None
    assert zone_player.current_media is not None
    assert player.current_media.uri == zone_player.current_media.uri


async def test_a_main_zone_switched_to_the_network_hears_zone_2(scenario: Scenario) -> None:
    """The main zone put on the network by hand while zone 2 plays shows as synced to it."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    player = _player(main)
    zone_player = _player(extra[ZONE_2])
    await scenario.play(zone_player.player_id)

    fakes[ZONE_MAIN].power = "ON"
    fakes[ZONE_MAIN].input_func = "HEOS Music"
    main.refresh()
    extra[ZONE_2].refresh()
    await scenario.idle()

    assert _synced_to(player) == zone_player.player_id


async def test_switching_the_main_zone_on_joins_the_music_of_zone_2(scenario: Scenario) -> None:
    """Main zone on while zone 2 plays: it hears zone 2's music, and play on it goes there."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    player = _player(main)
    zone_player = _player(extra[ZONE_2])
    await scenario.play(zone_player.player_id)
    fakes[ZONE_MAIN].power = "STANDBY"
    fakes[ZONE_MAIN].input_func = "HEOS Music"
    main.refresh()
    await scenario.idle()

    await scenario.mass.players.cmd_power(player.player_id, True)
    await scenario.idle()

    assert fakes[ZONE_MAIN].power == "ON"
    assert _synced_to(player) == zone_player.player_id
    assert renderer.async_set_transport_uri.await_count == 1
    assert _playback(zone_player) == PlaybackState.PLAYING

    # play on the receiver's player goes to the zone with the music
    await scenario.mass.players.cmd_play(player.player_id)
    await scenario.idle()
    assert renderer.async_set_transport_uri.await_count == 1
    assert _playback(zone_player) == PlaybackState.PLAYING
    assert _synced_to(player) == zone_player.player_id


async def test_a_zone_on_source_hears_the_music_of_the_main_zone(scenario: Scenario) -> None:
    """Zone 2 on "Source" plays what the main zone plays: synced while that is the network."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    player = _player(main)
    zone_player = _player(extra[ZONE_2])
    fakes[ZONE_MAIN].input_func = "AirPlay"
    await scenario.play(player.player_id)

    fakes[ZONE_2].power = "ON"
    fakes[ZONE_2].input_func = "SOURCE"
    extra[ZONE_2].refresh()
    await scenario.idle()
    assert _synced_to(zone_player) == player.player_id

    # the main zone back on the TV: zone 2 hears the TV, not the music
    fakes[ZONE_MAIN].input_func = "TV Audio"
    main.refresh()
    await scenario.idle()
    assert _synced_to(zone_player) is None


async def test_a_zone_pauses_by_stopping_its_stream(scenario: Scenario) -> None:
    """A second zone's continuous stream stalls when paused: MA stops it instead."""
    main, extra, _ = await _receiver_with_zones(scenario, ZONE_2)
    assert extra[ZONE_2].stops_on_pause is True
    assert main.stops_on_pause is False
    assert main.trusts_reported_source is True


async def test_a_zone_leaving_the_music_switches_to_its_input(scenario: Scenario) -> None:
    """Set to another input, a zone taken out of the group goes there instead of off."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    player = _player(main)
    zone_player = _player(extra[ZONE_2])
    entries = {entry.key: entry for entry in await extra[ZONE_2].get_config_entries()}
    assert CONF_LEAVE_ACTION in entries
    assert "HEOS Music" not in [option.value for option in entries[CONF_LEAVE_INPUT].options]
    await scenario.mass.config.save_protocol_config(
        extra[ZONE_2].protocol_id, {CONF_LEAVE_ACTION: LEAVE_INPUT, CONF_LEAVE_INPUT: "Phono"}
    )
    await scenario.play(player.player_id)
    await scenario.mass.players.cmd_group(zone_player.player_id, player.player_id)
    await scenario.idle()

    await scenario.mass.players.cmd_ungroup(zone_player.player_id)
    await scenario.advance(20)
    await scenario.idle()

    fakes[ZONE_2].async_power_off.assert_not_awaited()
    assert fakes[ZONE_2].input_func == "Phono"


async def test_a_zone_set_to_leave_goes_off_when_the_receiver_takes_over(
    scenario: Scenario,
) -> None:
    """Set to leave, a zone whose stream the receiver's player takes switches off."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    await scenario.mass.config.save_protocol_config(
        extra[ZONE_2].protocol_id, {CONF_ON_TAKEN_OVER: TAKEN_OVER_LEAVE}
    )
    zone_player = _player(extra[ZONE_2])
    await scenario.play(zone_player.player_id)

    await scenario.play(_player(main).player_id)
    await scenario.advance(30)
    await scenario.idle()

    fakes[ZONE_2].async_power_off.assert_awaited()
    assert _synced_to(zone_player) is None


async def test_the_dlna_player_seeing_zone_2s_stream_leaves_the_receiver_idle(
    scenario: Scenario,
) -> None:
    """
    The DLNA provider watches the same renderer zone 2 streams to.

    It then reports zone 2's stream as playing; the receiver's player must not take that
    for music of its own.
    """
    main, extra, _ = await _receiver_with_zones(scenario, ZONE_2)
    dlna = await scenario.add_provider("dlna")
    dmr = dlna.protocol("uuid:avr", "Living Room", role="audio", identifiers=AVR_IDS)
    await scenario.register(dmr)
    await scenario.idle()
    renderer = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=renderer))
    )
    player = _player(main)
    zone_player = _player(extra[ZONE_2])
    await scenario.play(zone_player.player_id)

    await scenario.report(
        dmr, playback_state=PlaybackState.PLAYING, current_media=zone_player.current_media
    )
    await scenario.idle()

    assert _playback(player) == PlaybackState.IDLE
    assert _playback(zone_player) == PlaybackState.PLAYING
    assert not main.has_music()


async def test_sound_settings_are_read_on_every_sixth_update() -> None:
    """Tone control and Audyssey are slow to read: zones every time, settings now and then."""
    receiver, fakes = _receiver(ZONE_2)
    for _ in range(12):
        await receiver.async_update()
    assert fakes[ZONE_2].async_update.await_count == 12
    assert fakes[ZONE_MAIN].async_update_tonecontrol.await_count == 2

    await receiver.async_update(settings=True)
    assert fakes[ZONE_MAIN].async_update_tonecontrol.await_count == 3
