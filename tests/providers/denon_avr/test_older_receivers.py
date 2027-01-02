"""
Tests for receivers from before the AVR-X series, after a report from an AVR-1912 (2011).

They name their network input NET/USB, answer with empty lines, run the media renderer only
while a zone is on, and take the main zone along when the renderer starts.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from async_upnp_client.exceptions import UpnpCommunicationError, UpnpConnectionTimeoutError
from async_upnp_client.profiles.dlna import TransportState
from music_assistant_models.enums import PlaybackState
from music_assistant_models.errors import PlayerCommandFailed

from music_assistant.providers.denon_avr.constants import (
    AIRPLAY_START_UP_TIME,
    CONF_SWITCH_ZONES,
    OPT_MUSIC_ZONE,
    REDISCOVERY_INTERVAL,
    ZONE_2,
    ZONE_MAIN,
)
from music_assistant.providers.denon_avr.receiver import DenonReceiver

from .recordings import network, recorded, with_values
from .test_player import _fake_renderer, _player, _receiver_with_zones
from .test_provider import _provider

if TYPE_CHECKING:
    from music_assistant.providers.denon_avr.player import DenonZonePlayer
    from tests.scenarios.harness import Scenario

HOST = "192.0.2.10"
HARNESS = "tests.scenarios.harness"
# the inputs of the stand-ins of test_player.py, which report no names of the user
INPUTS = ["SOURCE", "TUNER", "NET/USB", "DVD", "BD"]
# the inputs the recorded AVR-1912 shows (SourceDelete is USE), by the names its user gave them
RECORDED_INPUTS = ["Chrome", "Chrome A", "Kodi", "NET/USB", "TUNER"]


def _pages(main: tuple[str, str, str], zone2: tuple[str, str, str]) -> dict[str, str]:
    """
    Return the status pages of the recorded AVR-1912, with its zones in another state.

    Zone 2 is not recorded: its page is the one of the main zone with other values.

    :param main: The power, the input and the volume of the main zone.
    :param zone2: The same for Zone 2.
    """

    def page(name: str, state: tuple[str, str, str]) -> str:
        power, source, volume = state
        return with_values(
            recorded(f"AVR-1912-{name}"), Power=power, InputFuncSelect=source, MasterVolume=volume
        )

    return {
        "formMainZone_MainZoneXml": page("formMainZone_MainZoneXml", main),
        "formMainZone_MainZoneXmlStatus": page("formMainZone_MainZoneXmlStatus", main),
        "formZone2_Zone2XmlStatus": page("formMainZone_MainZoneXmlStatus", zone2),
    }


def _avr_1912(lines: str | None = None, asked: list[str] | None = None) -> httpx.MockTransport:
    """
    Return an AVR-1912 on the network, with both zones on NET/USB.

    :param lines: What the display shows on the network input, as XML; None as recorded.
    :param asked: Collects the path of every request.
    """
    pages = _pages(("ON", "NET/USB", "-40.0"), ("ON", "NET/USB", "-50.0"))
    if lines is not None:
        display = recorded("AVR-1912-formNetAudio_StatusXml")
        start, end = display.index("<szLine>") + len("<szLine>"), display.index("</szLine>")
        pages["formNetAudio_StatusXml"] = display[:start] + lines + display[end:]
    return network("AVR-1912", pages, asked)


@pytest.mark.parametrize("lines", ["<value></value>" * 9, "", None])
async def test_an_empty_display_does_not_stop_the_update(lines: str | None) -> None:
    """The network input shows nothing, or its menu as recorded: power, input and volume of both zones are still read."""
    async with httpx.AsyncClient(transport=_avr_1912(lines)) as client:
        receiver = DenonReceiver(
            HOST, logging.getLogger("test_denon_avr"), extra_zones=[ZONE_2], http_client=client
        )
        await receiver.async_setup()
        await receiver.async_update(settings=False)

    assert receiver.available
    assert receiver.before_avr_x
    assert set(receiver.zones) == {ZONE_MAIN, ZONE_2}
    assert [zone.volume for zone in receiver.zones.values()] == [-40.0, -50.0]
    assert {zone.input_func for zone in receiver.zones.values()} == {"NET/USB"}


async def test_a_poll_reads_no_page_twice() -> None:
    """The network module of an older receiver is slow: a poll of both zones is four requests."""
    asked: list[str] = []
    transport = _avr_1912(asked=asked)
    async with httpx.AsyncClient(transport=transport) as client:
        receiver = DenonReceiver(
            HOST, logging.getLogger("test_denon_avr"), extra_zones=[ZONE_2], http_client=client
        )
        await receiver.async_setup()
        polls = []
        for _ in range(2):
            asked.clear()
            await receiver.async_update(settings=False)
            polls.append(sorted(asked))

    # the second poll asks again: a page is kept for one poll only
    assert (
        polls
        == [
            [
                "/goform/formMainZone_MainZoneXml.xml",
                "/goform/formMainZone_MainZoneXml.xml?ZoneName=Zone2",
                "/goform/formMainZone_MainZoneXmlStatus.xml",
                "/goform/formZone2_Zone2XmlStatus.xml",
            ]
        ]
        * 2
    )


async def test_a_poll_sees_changes_of_an_older_receiver() -> None:
    """Power, input and volume follow the receiver, with fewer requests as well."""
    async with httpx.AsyncClient(transport=_avr_1912()) as client:
        receiver = DenonReceiver(
            HOST, logging.getLogger("test_denon_avr"), extra_zones=[ZONE_2], http_client=client
        )
        await receiver.async_setup()
        pages = _pages(("OFF", "BD", "-30.0"), ("ON", "TUNER", "-20.0"))
        async with httpx.AsyncClient(transport=network("AVR-1912", pages)) as changed:
            receiver.avr.set_async_client_getter(lambda: changed)
            await receiver.async_update(settings=False)

    main, zone2 = receiver.zones.values()
    assert (main.power, main.input_func, main.volume) == ("OFF", "Kodi", -30.0)
    assert (zone2.power, zone2.input_func, zone2.volume) == ("ON", "TUNER", -20.0)
    assert main.input_func_list == zone2.input_func_list == RECORDED_INPUTS


async def test_an_answer_the_library_stumbles_over_fails_no_command(scenario: Scenario) -> None:
    """A read that ends in an error of the library is an incomplete read, not a failed command."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    fakes[ZONE_MAIN].async_update.side_effect = AttributeError("'NoneType' object")
    fakes[ZONE_2].async_update.reset_mock()

    await extra[ZONE_2].power(True)
    await main.poll()

    assert main.receiver.available
    assert fakes[ZONE_2].async_update.await_count == 2


async def _older_receiver(
    scenario: Scenario,
) -> tuple[DenonZonePlayer, DenonZonePlayer, dict[str, SimpleNamespace], SimpleNamespace]:
    """Attach both zones of a receiver with NET/USB, off, and its media renderer."""
    main, extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    for fake in fakes.values():
        fake.input_func_list = list(INPUTS)
        fake.input_func = "BD"
        fake.power = "STANDBY"
        fake.receiver_type = "avr"
    await main.receiver.async_update(settings=False)
    device = _fake_renderer()
    main.receiver.renderer = cast(
        "Any", SimpleNamespace(async_get_device=AsyncMock(return_value=device), forget=MagicMock())
    )
    return main, extra[ZONE_2], fakes, device


def _takes_the_main_zone_along(device: SimpleNamespace, main: SimpleNamespace) -> None:
    """Let the renderer switch the main zone on, to the network input, once it plays."""

    async def play() -> None:
        device.transport_state = TransportState.PLAYING
        main.power = "ON"
        main.input_func = "NET/USB"

    device.async_play.side_effect = play


async def test_net_usb_is_the_network_input(scenario: Scenario) -> None:
    """Zone 2 finds the input by itself, and its music goes on after the next polls."""
    _, zone2, fakes, device = await _older_receiver(scenario)
    zone2_id = _player(zone2).player_id

    await scenario.play(zone2_id)
    device.transport_state = TransportState.PLAYING
    device.current_track_uri = zone2._stream_url
    await scenario.advance(40)
    await scenario.idle()

    assert fakes[ZONE_2].input_func == "NET/USB"
    assert _player(zone2).playback_state == PlaybackState.PLAYING
    assert device.async_play.await_count == 1


async def test_a_sleeping_receiver_is_woken_for_its_renderer(scenario: Scenario) -> None:
    """Every zone is off: the renderer answers some seconds after Zone 2 came on, and plays."""
    main, zone2, fakes, device = await _older_receiver(scenario)
    asked: list[bool] = []

    async def update() -> None:
        asked.append(fakes[ZONE_2].power == "ON")
        if asked.count(True) < 3:
            raise UpnpConnectionTimeoutError("no answer")

    device.async_update.side_effect = update
    renderer = cast("Any", main.receiver.renderer)

    async def get_device(_urls: Any = ()) -> SimpleNamespace:
        await update()
        return device

    renderer.async_get_device.side_effect = get_device

    task = await scenario.command(zone2.play_media(MagicMock()))
    await scenario.advance(20)
    await task

    device.async_play.assert_awaited_once()
    assert fakes[ZONE_2].power == "ON"
    assert fakes[ZONE_MAIN].power == "STANDBY"


async def test_a_renderer_that_stays_silent_leaves_the_zone_off(scenario: Scenario) -> None:
    """The renderer does not come up: playback fails, and Zone 2 is off as before."""
    main, zone2, fakes, _device = await _older_receiver(scenario)
    renderer = cast("Any", main.receiver.renderer)
    renderer.async_get_device.side_effect = UpnpConnectionTimeoutError("no answer")

    task = await scenario.command(zone2.play_media(MagicMock()))
    await scenario.advance(60)

    with pytest.raises(PlayerCommandFailed, match="does not answer"):
        await task
    assert [name for name, _ in fakes[ZONE_2].commands] == ["async_power_on", "async_power_off"]


async def test_a_failed_start_stops_the_renderer(scenario: Scenario) -> None:
    """The renderer took the address of the stream but fails to play: it is not left with it."""
    _, zone2, _, device = await _older_receiver(scenario)
    device.async_play.side_effect = UpnpConnectionTimeoutError("no answer")
    order: list[str] = []
    device.async_update.side_effect = lambda: order.append("update")
    device.async_stop.side_effect = lambda: order.append("stop")

    with pytest.raises(PlayerCommandFailed, match="did not take the stream"):
        await zone2.play_media(MagicMock())

    device.async_set_transport_uri.assert_awaited_once()
    assert order[-2:] == ["update", "stop"]
    assert not zone2._streaming


async def test_a_failed_start_is_reported_when_the_renderer_is_gone(scenario: Scenario) -> None:
    """The renderer does not answer the clean-up either: the error of the start is shown."""
    _, zone2, _, device = await _older_receiver(scenario)
    device.async_play.side_effect = UpnpConnectionTimeoutError("no play")
    device.async_stop.side_effect = UpnpConnectionTimeoutError("no stop")

    with pytest.raises(PlayerCommandFailed, match="no play"):
        await zone2.play_media(MagicMock())


async def test_a_silent_renderer_switches_nothing_while_a_zone_is_on(scenario: Scenario) -> None:
    """The main zone is on, so the renderer is not asleep but broken: no zone is touched."""
    main, zone2, fakes, _device = await _older_receiver(scenario)
    fakes[ZONE_MAIN].power = "ON"
    await main.receiver.async_update(settings=False)
    await scenario.advance(90)
    renderer = cast("Any", main.receiver.renderer)
    renderer.async_get_device.side_effect = UpnpConnectionTimeoutError("no answer")

    with pytest.raises(PlayerCommandFailed, match="does not answer"):
        await zone2.play_media(MagicMock())
    assert fakes[ZONE_2].commands == []


@pytest.mark.parametrize("was_on", [False, True])
async def test_the_main_zone_goes_back_when_the_receiver_takes_it_along(
    scenario: Scenario, was_on: bool
) -> None:
    """Music for Zone 2 alone: the main zone is off again, or back on its input."""
    _, zone2, fakes, device = await _older_receiver(scenario)
    if was_on:
        fakes[ZONE_MAIN].power = "ON"
    _takes_the_main_zone_along(device, fakes[ZONE_MAIN])

    await scenario.play(_player(zone2).player_id)
    device.current_track_uri = zone2._stream_url
    await scenario.advance(5)

    assert fakes[ZONE_MAIN].power == ("ON" if was_on else "STANDBY")
    assert fakes[ZONE_MAIN].input_func == ("BD" if was_on else "NET/USB")
    assert _player(zone2).playback_state == PlaybackState.PLAYING


async def _put_back(
    scenario: Scenario,
) -> tuple[DenonZonePlayer, dict[str, SimpleNamespace], SimpleNamespace]:
    """Play in Zone 2, and let the main zone come on and be put back."""
    _, zone2, fakes, device = await _older_receiver(scenario)
    _takes_the_main_zone_along(device, fakes[ZONE_MAIN])
    await scenario.play(_player(zone2).player_id)
    device.current_track_uri = zone2._stream_url
    await scenario.advance(4)
    assert fakes[ZONE_MAIN].power == "STANDBY"
    return zone2, fakes, device


@pytest.mark.parametrize("polled", [False, True])
async def test_a_main_zone_the_music_needs_stays_on(scenario: Scenario, polled: bool) -> None:
    """Without the main zone the receiver drops the music: the next start leaves it on."""
    zone2, fakes, device = await _put_back(scenario)
    device.transport_state = TransportState.STOPPED
    if polled:
        await zone2.poll()

    await zone2.play_media(MagicMock())
    await scenario.advance(30)

    assert zone2.receiver.needs_main_zone
    assert fakes[ZONE_MAIN].power == "ON"


async def test_a_skip_does_not_keep_the_main_zone_on(scenario: Scenario) -> None:
    """The next start comes while the music still plays: it did not need the main zone."""
    zone2, fakes, _device = await _put_back(scenario)

    await zone2.play_media(MagicMock())
    await scenario.advance(30)

    assert not zone2.receiver.needs_main_zone
    assert fakes[ZONE_MAIN].power == "STANDBY"


async def test_music_the_user_stops_did_not_need_the_main_zone(scenario: Scenario) -> None:
    """The user stops the music soon after the main zone was put back, and starts it again."""
    zone2, _fakes, device = await _put_back(scenario)
    await zone2.stop()
    device.transport_state = TransportState.STOPPED

    await zone2.play_media(MagicMock())

    assert not zone2.receiver.needs_main_zone


async def test_an_unreadable_title_does_not_lose_the_renderer(scenario: Scenario) -> None:
    """The receiver returns the title in its own encoding: the zone goes on playing, then stops."""
    main, zone2, _fakes, device = await _older_receiver(scenario)
    await scenario.play(_player(zone2).player_id)
    unreadable = UpnpCommunicationError("no UTF-8")
    unreadable.__cause__ = UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "invalid")
    device.async_update.side_effect = unreadable
    device.current_track_uri = "http://elsewhere/before"
    renderer = cast("Any", main.receiver.renderer)
    renderer.forget.reset_mock()

    device.transport_state = TransportState.PLAYING
    await zone2.poll()
    assert _player(zone2).playback_state == PlaybackState.PLAYING

    device.transport_state = TransportState.STOPPED
    await zone2.poll()
    assert zone2._attr_playback_state == PlaybackState.IDLE
    renderer.forget.assert_not_called()


async def test_a_main_zone_in_the_group_stays_on(scenario: Scenario) -> None:
    """The main zone was grouped with Zone 2 meanwhile: it plays along."""
    _, zone2, fakes, device = await _older_receiver(scenario)
    _takes_the_main_zone_along(device, fakes[ZONE_MAIN])

    await scenario.play(_player(zone2).player_id)
    zone2._grouped.add(ZONE_MAIN)
    await scenario.advance(30)

    assert fakes[ZONE_MAIN].power == "ON"


async def test_a_main_zone_switched_on_in_music_assistant_stays_on(scenario: Scenario) -> None:
    """The user switches the main zone on right after the start: it joins the music."""
    main, zone2, fakes, _device = await _older_receiver(scenario)

    await scenario.play(_player(zone2).player_id)
    await (await scenario.command(main.join_network()))
    await scenario.advance(30)

    assert fakes[ZONE_MAIN].power == "ON"
    assert fakes[ZONE_MAIN].input_func == "NET/USB"


async def test_newer_receivers_are_not_watched(scenario: Scenario) -> None:
    """An AVR-X leaves its main zone alone: one that comes on was switched on by someone."""
    _, zone2, fakes, device = await _older_receiver(scenario)
    fakes[ZONE_MAIN].receiver_type = "avr-x"
    _takes_the_main_zone_along(device, fakes[ZONE_MAIN])

    await scenario.play(_player(zone2).player_id)
    await scenario.advance(30)

    assert fakes[ZONE_MAIN].power == "ON"


async def test_a_main_zone_switched_on_later_stays_on(scenario: Scenario) -> None:
    """Only the first seconds count: later the user switched the main zone on."""
    _, zone2, fakes, device = await _older_receiver(scenario)

    await scenario.play(_player(zone2).player_id)
    device.transport_state = TransportState.PLAYING
    device.current_track_uri = zone2._stream_url
    await scenario.advance(20)
    fakes[ZONE_MAIN].power = "ON"
    fakes[ZONE_MAIN].input_func = "NET/USB"
    await scenario.advance(30)

    assert fakes[ZONE_MAIN].power == "ON"


async def test_the_main_zone_is_left_alone_when_zones_are_not_switched(
    scenario: Scenario,
) -> None:
    """The provider is set to switch no zone by itself."""
    main, zone2, fakes, device = await _older_receiver(scenario)
    _takes_the_main_zone_along(device, fakes[ZONE_MAIN])
    original = main.get_config_value

    def configured(key: str, default: Any = None) -> Any:
        return False if key == CONF_SWITCH_ZONES else original(key, default)

    with patch.object(main, "get_config_value", configured):
        await scenario.play(_player(zone2).player_id)
        await scenario.advance(30)

    assert fakes[ZONE_MAIN].power == "ON"


@pytest.mark.parametrize("off", ["zone 2", "main"])
@pytest.mark.parametrize("was_on", [False, True])
async def test_an_avr_1912_keeps_the_main_zone_while_zone_2_plays(
    scenario: Scenario, was_on: bool, off: str
) -> None:
    """
    The main zone stays on the music, not in the group, and is as before after off.

    An AVR-1912 dropped the music a second after its main zone was put back. Kept on, the
    main zone went off with the music although it had played the TV (issue 19, 1.1.2027).
    """
    main, zone2, fakes, device = await _older_receiver(scenario)
    fakes[ZONE_MAIN].model_name = "AVR-1912"
    fakes[ZONE_MAIN].power = "ON" if was_on else "STANDBY"
    await main.set_option(OPT_MUSIC_ZONE, ZONE_2)
    _takes_the_main_zone_along(device, fakes[ZONE_MAIN])

    # the second start must not take the network input for what the main zone was on before
    for _ in range(2):
        await scenario.play(_player(zone2).player_id)
        device.current_track_uri = zone2._stream_url
        await scenario.advance(30)
    assert (fakes[ZONE_MAIN].power, fakes[ZONE_MAIN].input_func) == ("ON", "NET/USB")
    assert zone2.group_members == []

    player = _player(zone2) if off == "zone 2" else _player(main)
    await scenario.mass.players.cmd_power(player.player_id, False)
    await scenario.advance(10)

    assert fakes[ZONE_2].power == "STANDBY"
    assert fakes[ZONE_MAIN].power == ("ON" if was_on else "STANDBY")
    assert fakes[ZONE_MAIN].input_func == ("BD" if was_on else "NET/USB")


# --- AirPlay on the models of 2011 ---


async def _airplay_receiver(
    scenario: Scenario, music_zone: str, model: str = "AVR-1912"
) -> tuple[DenonZonePlayer, dict[str, SimpleNamespace]]:
    """Return the receiver's player, which plays over AirPlay in the given zone; both zones are off."""
    main, _, fakes, _ = await _older_receiver(scenario)
    fakes[ZONE_MAIN].model_name = model
    if music_zone != ZONE_MAIN:
        await main.set_option(OPT_MUSIC_ZONE, music_zone)
    await scenario.idle()
    return main, fakes


async def _start_awaited(scenario: Scenario, main: DenonZonePlayer) -> float:
    """Play on the receiver's player; return after how many seconds AirPlay started."""
    player = _player(main)
    output = next(
        protocol
        for protocol in player.attached_protocols.values()
        if protocol.provider.domain == "airplay"
    )
    play_media = output.play_media
    begun = scenario._clock.now
    started: list[float] = []

    async def play(media: Any) -> None:
        started.append(scenario._clock.now - begun)
        await play_media(media)

    # the music may start later than the harness expects of a player
    with patch.object(output, "play_media", play), patch(f"{HARNESS}.PLAYBACK_START_TIMEOUT", 60):
        await scenario.play(player.player_id)
    assert len(started) == 1
    return started[0]


def _comes_on(zone: SimpleNamespace) -> None:
    """Let the main zone come on for AirPlay, to the network input, as an AVR-1912 does by itself."""
    zone.power = "ON"
    zone.input_func = "NET/USB"


@pytest.mark.parametrize("music_zone", [ZONE_MAIN, ZONE_2])
async def test_airplay_waits_until_the_receiver_has_started_up(
    scenario: Scenario, music_zone: str
) -> None:
    """
    Both zones are off: AirPlay starts once the receiver has been on for a while.

    An AVR-1912 took AirPlay 2 seconds after it was switched on, left it 6 seconds later, and
    then refused every sender until it was cut from the mains (issue 19, 31.12.2026).
    """
    main, fakes = await _airplay_receiver(scenario, music_zone)

    waited = await _start_awaited(scenario, main)

    assert waited >= AIRPLAY_START_UP_TIME
    assert [name for name, fake in fakes.items() if fake.power == "ON"] == [music_zone]


async def test_airplay_waits_for_the_rest_of_the_start_up_only(scenario: Scenario) -> None:
    """Zone 2 was switched on by hand 15 seconds ago: only the rest is waited for."""
    main, fakes = await _airplay_receiver(scenario, ZONE_2)
    fakes[ZONE_2].power = "ON"
    await main.receiver.async_update(settings=False)
    await scenario.advance(15)

    waited = await _start_awaited(scenario, main)

    assert AIRPLAY_START_UP_TIME - 16 < waited < AIRPLAY_START_UP_TIME - 14


async def test_airplay_starts_at_once_on_a_receiver_that_is_on(scenario: Scenario) -> None:
    """Zone 2 has been on for a minute: AirPlay starts at once (issue 19, the second test)."""
    main, fakes = await _airplay_receiver(scenario, ZONE_2)
    fakes[ZONE_2].power = "ON"
    await main.receiver.async_update(settings=False)
    await scenario.advance(60)

    assert await _start_awaited(scenario, main) < 1


@pytest.mark.parametrize("model", ["AVR-1913", "*AVR-X2000"])
async def test_other_models_wait_for_nothing(scenario: Scenario, model: str) -> None:
    """Only a receiver reported to hang gets the time to start up."""
    main, _ = await _airplay_receiver(scenario, ZONE_MAIN, model)

    assert await _start_awaited(scenario, main) < 1


@pytest.mark.parametrize(("source", "power"), [("NET/USB", "STANDBY"), ("BD", "ON")])
async def test_the_main_zone_that_came_along_goes_off_with_the_music(
    scenario: Scenario, source: str, power: str
) -> None:
    """
    Off ends the music of Zone 2 in both zones, but not a film in the main zone.

    An AVR-1912 switches its main zone on for AirPlay in Zone 2; it stayed on (issue 19).
    """
    main, fakes = await _airplay_receiver(scenario, ZONE_2)
    await _start_awaited(scenario, main)
    _comes_on(fakes[ZONE_MAIN])
    fakes[ZONE_MAIN].input_func = source

    await scenario.mass.players.cmd_power(_player(main).player_id, False)
    await scenario.idle()

    assert fakes[ZONE_2].power == "STANDBY"
    assert fakes[ZONE_MAIN].power == power


async def test_a_main_zone_that_was_on_before_the_music_stays_on(scenario: Scenario) -> None:
    """The main zone was on already: off leaves it on, on the network input too."""
    main, fakes = await _airplay_receiver(scenario, ZONE_2)
    _comes_on(fakes[ZONE_MAIN])
    await _start_awaited(scenario, main)

    await scenario.mass.players.cmd_power(_player(main).player_id, False)
    await scenario.idle()

    assert fakes[ZONE_2].power == "STANDBY"
    assert fakes[ZONE_MAIN].power == "ON"


@pytest.mark.parametrize("meanwhile", [None, "DVD", "off"])
async def test_the_main_zone_goes_back_to_its_input_after_the_music(
    scenario: Scenario, meanwhile: str | None
) -> None:
    """
    Off gives the main zone its film back, unless the user switched it during the music.

    An AVR-1912 takes its main zone from the TV to the network for AirPlay in Zone 2, and
    left it there (issue 19, 31.12.2026).
    """
    main, fakes = await _airplay_receiver(scenario, ZONE_2)
    film = fakes[ZONE_MAIN]
    film.power = "ON"
    await _start_awaited(scenario, main)
    _comes_on(film)
    if meanwhile:
        await main.receiver.async_update(settings=False)
        main.refresh()
        if meanwhile == "off":
            film.power = "STANDBY"
        else:
            film.input_func = meanwhile
        await main.receiver.async_update(settings=False)
        main.refresh()
        # on the network again, by the user's own choice
        _comes_on(film)

    await scenario.mass.players.cmd_power(_player(main).player_id, False)
    await scenario.idle()

    assert fakes[ZONE_2].power == "STANDBY"
    assert (film.power, film.input_func) == ("ON", "NET/USB" if meanwhile else "BD")


async def test_the_next_album_does_not_forget_the_film(scenario: Scenario) -> None:
    """Music started again while the main zone plays along: off still gives the film back."""
    main, fakes = await _airplay_receiver(scenario, ZONE_2)
    fakes[ZONE_MAIN].power = "ON"
    await _start_awaited(scenario, main)
    _comes_on(fakes[ZONE_MAIN])
    await _start_awaited(scenario, main)

    await scenario.mass.players.cmd_power(_player(main).player_id, False)
    await scenario.idle()

    assert fakes[ZONE_MAIN].input_func == "BD"


async def test_music_that_moves_to_zone_2_keeps_the_main_zone_on(scenario: Scenario) -> None:
    """The main zone plays over AirPlay: with Zone 2 chosen it stays on, or the music would end."""
    main, _, fakes, _ = await _older_receiver(scenario)
    fakes[ZONE_MAIN].model_name = "AVR-2112CI"
    await scenario.play(_player(main).player_id)
    fakes[ZONE_MAIN].input_func = "NET/USB"
    main.refresh()

    await main.set_option(OPT_MUSIC_ZONE, ZONE_2)
    await scenario.idle()

    assert fakes[ZONE_2].power == "ON"
    assert fakes[ZONE_MAIN].power == "ON"


async def test_receivers_are_looked_for_sooner_at_first() -> None:
    """A receiver missed while the server starts is not missing for five minutes."""
    provider, mass = _provider()
    provider.discover_players = AsyncMock()  # type: ignore[method-assign]

    await provider.loaded_in_mass()
    for _ in range(4):
        await provider._rediscover()

    delays = [call.args[0] for call in mass.call_later.call_args_list]
    assert delays == [30, 60, 120, REDISCOVERY_INTERVAL, REDISCOVERY_INTERVAL]
