"""Tests that a recorded receiver of each generation is read as it answered."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import httpx
import pytest

from music_assistant.providers.denon_avr.constants import ZONE_2, ZONE_3, ZONE_MAIN
from music_assistant.providers.denon_avr.receiver import DenonReceiver

from .recordings import network, recorded, with_values
from .test_player import _receiver_with_zones

if TYPE_CHECKING:
    from tests.scenarios.harness import Scenario

HOST = "192.0.2.10"


async def _read(client: httpx.AsyncClient) -> DenonReceiver:
    """Set up the receiver on this network, with every zone asked for."""
    receiver = DenonReceiver(
        HOST, logging.getLogger("test_denon_avr"), extra_zones=[ZONE_2, ZONE_3], http_client=client
    )
    await receiver.async_setup()
    return receiver


@pytest.mark.parametrize(
    ("model", "zone", "expected"),
    [
        # BD is renamed to Kodi, CBL/SAT to HTPC, CD to CCAUX, Media Player to Apple TV
        ("AVR-1912", ZONE_MAIN, ("ON", -60.0, False, "Kodi")),
        ("AVR-X2000", ZONE_MAIN, ("ON", -55.0, False, "HTPC")),
        ("AVR-X2000", ZONE_2, ("ON", -26.0, False, "CCAUX")),
        ("AVC-X3700H", ZONE_MAIN, ("OFF", -42.5, False, "Apple TV")),
    ],
)
async def test_a_zone_is_read_as_the_receiver_answered(
    model: str, zone: str, expected: tuple[str, float, bool, str]
) -> None:
    """Power, volume, mute and input are those on the recorded pages."""
    async with httpx.AsyncClient(transport=network(model)) as client:
        receiver = await _read(client)

    avr = receiver.zones[zone]
    assert (avr.power, avr.volume, avr.muted, avr.input_func) == expected


@pytest.mark.parametrize(
    ("model", "older"), [("AVR-1912", True), ("AVR-X2000", False), ("AVC-X3700H", False)]
)
async def test_the_generation_of_a_recorded_receiver(model: str, older: bool) -> None:
    """Only a receiver from before the AVR-X series is asked with fewer requests."""
    async with httpx.AsyncClient(transport=network(model)) as client:
        receiver = await _read(client)

    assert receiver.before_avr_x is older


@pytest.mark.parametrize("model", ["AVR-X2000", "AVC-X3700H"])
async def test_a_zone_the_receiver_does_not_have_is_left_out(model: str) -> None:
    """Both describe two zones (DeviceZones in Deviceinfo.xml): there is no Zone 3."""
    async with httpx.AsyncClient(transport=network(model)) as client:
        receiver = await _read(client)

    assert set(receiver.zones) == {ZONE_MAIN, ZONE_2}


async def test_the_lowest_volume_is_a_volume() -> None:
    """Receivers report the minimum as two dashes (denonavr issue 429; no recording has it)."""
    pages = {
        page: with_values(recorded(f"AVR-1912-{page}"), MasterVolume="--")
        for page in ("formMainZone_MainZoneXml", "formMainZone_MainZoneXmlStatus")
    }
    async with httpx.AsyncClient(transport=network("AVR-1912", pages)) as client:
        receiver = await _read(client)

    assert receiver.zones[ZONE_MAIN].volume == -80.0


@pytest.mark.parametrize("muted", [None, True, False])
async def test_the_receivers_player_shows_mute_as_reported(
    scenario: Scenario, muted: bool | None
) -> None:
    """A mute the receiver has not reported yet is unknown, not off."""
    main, _extra, fakes = await _receiver_with_zones(scenario, ZONE_2)
    fakes[ZONE_MAIN].muted = muted

    await main.receiver.async_update(settings=False)

    assert main.volume_muted is muted
