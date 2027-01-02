"""
Tests for the settings of the whole receiver as player options, and for "Switch zones".

Like the receiver settings of Yamaha MusicCast, they show on the receiver's player only,
once the receiver reported them (most of them over telnet); what it decodes is shown only.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from music_assistant_models.errors import PlayerCommandFailed
from music_assistant_models.translations import TRANSLATION_RESOLVER

from music_assistant.providers.denon_avr.constants import (
    CONF_SWITCH_ZONES,
    OPT_BASS_SYNC,
    OPT_CINEMA_EQ,
    OPT_DECODER,
    OPT_DIALOG_ENHANCER,
    OPT_DIRAC_FILTER,
    OPT_HDMI_OUTPUT,
    OPT_LFE,
    OPT_MAIN_ZONE_POWER,
    OPT_MAIN_ZONE_VOLUME,
    OPT_MUSIC_ZONE,
    OPT_SPEAKER_PRESET,
    OPT_SUBWOOFER,
    ZONE_2,
    ZONE_MAIN,
)

from .test_player import _player, _receiver_with_airplay, _receiver_with_zones

if TYPE_CHECKING:
    from music_assistant_models.player import PlayerOption

    from music_assistant.providers.denon_avr.player import DenonZonePlayer
    from tests.scenarios.harness import Scenario


def _options(protocol: DenonZonePlayer) -> dict[str, PlayerOption]:
    """Return the options of a zone's player by key, read anew."""
    return {option.key: option for option in _player(protocol).options}


def _report_settings(fake: Any) -> None:
    """Let the receiver report its settings, as telnet does after it connects."""
    fake.speaker_preset = 1
    fake.hdmi_output = "Auto"
    fake.sound_mode_raw = "DOLBY ATMOS"
    fake.soundmode.cinema_eq = False
    fake.soundmode.dialog_enhancer = "Low"
    fake.vol.subwoofer = True
    fake.vol.lfe = -2
    fake.vol.bass_sync = 0
    fake.dirac.dirac_filter = "Slot 1"


async def test_unknown_settings_are_not_offered(scenario: Scenario) -> None:
    """Without telnet the receiver reports none of these: no option shows."""
    zone, _, _ = await _receiver_with_airplay(scenario)
    options = _options(zone)
    for key in (OPT_SPEAKER_PRESET, OPT_CINEMA_EQ, OPT_SUBWOOFER, OPT_DIRAC_FILTER, OPT_LFE):
        assert key not in options


async def test_reported_settings_show_on_the_receivers_player(scenario: Scenario) -> None:
    """Speaker preset, Cinema EQ, Dirac, LFE and more show once the receiver reported them."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    _report_settings(fakes[ZONE_MAIN])
    main.refresh()
    await scenario.idle()

    options = _options(main)
    assert options[OPT_SPEAKER_PRESET].value == "1"
    assert options[OPT_CINEMA_EQ].value is False
    assert options[OPT_DIALOG_ENHANCER].value == "Low"
    assert options[OPT_SUBWOOFER].value is True
    assert options[OPT_LFE].value == -2
    assert options[OPT_LFE].min_value == -10
    assert options[OPT_BASS_SYNC].max_value == 0
    assert options[OPT_DIRAC_FILTER].value == "Slot 1"
    assert options[OPT_HDMI_OUTPUT].value == "Auto"
    # the settings belong to the whole receiver: not on a zone's player
    assert OPT_SPEAKER_PRESET not in _options(extra[ZONE_2])


async def test_the_decoder_is_shown_not_set(scenario: Scenario) -> None:
    """What the receiver decodes shows read-only while it is on, and can not be set."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    _report_settings(fakes[ZONE_MAIN])
    zone.refresh()
    decoder = _options(zone)[OPT_DECODER]
    assert decoder.read_only
    assert decoder.value == "Dolby Atmos"
    with pytest.raises(PlayerCommandFailed):
        await zone.set_option(OPT_DECODER, "Stereo")

    fakes[ZONE_MAIN].power = "STANDBY"
    zone.refresh()
    assert OPT_DECODER not in _options(zone)


@pytest.mark.parametrize(
    ("key", "value", "owner", "command", "args"),
    [
        (OPT_SPEAKER_PRESET, "2", "", "async_speaker_preset", (2,)),
        (OPT_CINEMA_EQ, True, "soundmode", "async_cinema_eq_on", ()),
        (OPT_CINEMA_EQ, False, "soundmode", "async_cinema_eq_off", ()),
        (OPT_DIALOG_ENHANCER, "High", "soundmode", "async_dialog_enhancer", ("High",)),
        (OPT_SUBWOOFER, False, "vol", "async_subwoofer_off", ()),
        (OPT_LFE, -4, "vol", "async_lfe", (-4,)),
        (OPT_LFE, -15, "vol", "async_lfe", (-10,)),
        (OPT_BASS_SYNC, 3, "vol", "async_bass_sync", (0,)),
        (OPT_DIRAC_FILTER, "Off", "dirac", "async_dirac_filter", ("Off",)),
        (OPT_HDMI_OUTPUT, "HDMI2", "", "async_hdmi_output", ("HDMI2",)),
    ],
)
async def test_a_setting_reaches_the_receiver(
    scenario: Scenario, key: str, value: Any, owner: str, command: str, args: tuple[Any, ...]
) -> None:
    """Each setting sends its own command, levels kept within -10..0 dB."""
    zone, _, fakes = await _receiver_with_airplay(scenario)
    fake = fakes[ZONE_MAIN]
    _report_settings(fake)
    zone.refresh()

    await zone.set_option(key, value)

    target = getattr(fake, owner) if owner else fake
    getattr(target, command).assert_awaited_once_with(*args)
    assert (command, args) in fake.commands


# --- switch zones automatically ---


async def test_without_switching_zones_a_zone_keeps_playing(scenario: Scenario) -> None:
    """Switched off on the receiver's player: an ungrouped zone is left as it is."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    scenario.mass.config.set_protocol_value(main.protocol_id, CONF_SWITCH_ZONES, False)
    await scenario.play(_player(main).player_id)
    await scenario.mass.players.cmd_group(_player(extra[ZONE_2]).player_id, _player(main).player_id)
    await scenario.idle()
    assert fakes[ZONE_2].power == "ON"

    await scenario.mass.players.cmd_ungroup(_player(extra[ZONE_2]).player_id)
    await scenario.advance(20)
    await scenario.idle()

    fakes[ZONE_2].async_power_off.assert_not_awaited()


async def test_switching_zones_is_offered_with_more_zones(scenario: Scenario) -> None:
    """The setting is on the receiver's player, and only with a second zone."""
    main, extra, _ = await _receiver_with_zones(scenario, ZONE_2)
    assert CONF_SWITCH_ZONES in {entry.key for entry in await main.get_config_entries()}
    assert CONF_SWITCH_ZONES not in {
        entry.key for entry in await extra[ZONE_2].get_config_entries()
    }


async def test_the_main_zone_has_controls_while_the_music_plays_elsewhere(
    scenario: Scenario,
) -> None:
    """The player's power and volume are those of Zone 2: the main zone's own are options."""
    main, _, fakes = await _receiver_with_zones(scenario, ZONE_2)
    tv = fakes[ZONE_MAIN]
    tv.power, tv.volume = "ON", -40.0
    main.refresh()
    assert not {OPT_MAIN_ZONE_POWER, OPT_MAIN_ZONE_VOLUME} & set(_options(main))

    await main.set_option(OPT_MUSIC_ZONE, ZONE_2)
    options = _options(main)
    assert options[OPT_MAIN_ZONE_POWER].value is True
    assert options[OPT_MAIN_ZONE_VOLUME].value == 50

    zone_2_volume = fakes[ZONE_2].volume
    await main.set_option(OPT_MAIN_ZONE_VOLUME, 60)
    assert tv.volume == pytest.approx(-32)
    assert fakes[ZONE_2].volume == zone_2_volume
    assert _options(main)[OPT_MAIN_ZONE_VOLUME].value == 60

    fakes[ZONE_2].power = "ON"
    await main.set_option(OPT_MAIN_ZONE_POWER, False)
    assert (tv.power, fakes[ZONE_2].power) == ("STANDBY", "ON")
    options = _options(main)
    assert options[OPT_MAIN_ZONE_POWER].value is False
    # a zone that is off takes no volume
    assert OPT_MAIN_ZONE_VOLUME not in options

    await main.set_option(OPT_MAIN_ZONE_POWER, True)
    assert tv.power == "ON"


async def test_the_names_of_the_options_are_translated(scenario: Scenario) -> None:
    """Every option says that its texts are the provider's: without it the server leaves them."""
    main, _, _ = await _receiver_with_zones(scenario, ZONE_2)
    await main.set_option(OPT_MUSIC_ZONE, ZONE_2)
    texts = {
        "player_options.main_zone_volume.name": "Lautstärke der Hauptzone",
        "player_options.music_zone.options.zone2": "Zone zwei",
    }

    def resolver(key: str, owner: str | None = None, **_: Any) -> str | None:
        return texts.get(key) if owner == "provider.denon_avr" else None

    active = TRANSLATION_RESOLVER.set(resolver)
    try:
        sent = {option["key"]: option for option in (o.to_dict() for o in _options(main).values())}
    finally:
        TRANSLATION_RESOLVER.reset(active)
    assert sent[OPT_MAIN_ZONE_VOLUME]["name"] == "Lautstärke der Hauptzone"
    names = {choice["value"]: choice["name"] for choice in sent[OPT_MUSIC_ZONE]["options"]}
    assert names[ZONE_2] == "Zone zwei"
