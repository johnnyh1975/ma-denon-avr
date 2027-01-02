"""
One Denon or Marantz AV receiver, as the provider talks to it.

The receiver is reached over its HTTP interface (AppCommand.xml or the older status
XML), which accepts any number of clients. Telnet (port 23) pushes every change at
once, but most models accept only one telnet client at a time: when Home Assistant
or another controller holds it, a second client either fails or pushes the first one
out. So telnet is opt-in, and the provider falls back to HTTP polling whenever telnet
is off or not connected.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from ._vendor.denonavr import DenonAVR
from ._vendor.denonavr.exceptions import AvrNetworkError, AvrTimoutError, DenonAvrError
from .constants import (
    AIRPLAY_AFTER_START_UP,
    AIRPLAY_NEEDS_MAIN_ZONE,
    EXTRA_ZONES,
    RENDERER_NEEDS_MAIN_ZONE,
    SETTINGS_POLL_EVERY,
    WAKING_TIME,
    ZONE_2,
    ZONE_3,
    ZONE_MAIN,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Iterable

    import httpx

    from .player import DenonZonePlayer
    from .renderer import ReceiverRenderer

# the number of each zone, as the receiver's description counts them
ZONE_NUMBERS: dict[str, int] = {ZONE_MAIN: 1, ZONE_2: 2, ZONE_3: 3}

# the errors that mean the receiver can not be reached right now
UNREACHABLE_ERRORS: tuple[type[Exception], ...] = (
    AvrNetworkError,
    AvrTimoutError,
    OSError,
    asyncio.TimeoutError,
)

# the library stumbles over an answer it does not expect, as some older receivers give
UNREADABLE_ERRORS: tuple[type[Exception], ...] = (
    DenonAvrError,
    AttributeError,
    LookupError,
    TypeError,
    ValueError,
)

type ZoneListener = Callable[[], None]


class DenonReceiver:
    """The connection to one receiver and the state of its zones."""

    def __init__(
        self,
        host: str,
        logger: logging.Logger,
        *,
        extra_zones: Iterable[str] = (),
        use_telnet: bool = False,
        timeout: float = 5.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        """
        Initialize the receiver.

        :param host: The IP address or host name of the receiver.
        :param logger: The logger of the provider.
        :param extra_zones: The zones besides the main zone to control (Zone2, Zone3).
        :param use_telnet: Whether to hold a telnet connection for instant updates.
        :param timeout: The timeout of a single HTTP request, in seconds.
        :param http_client: The HTTP client to share. Without one, the library makes a new
            client for every request, which loads the SSL certificates in the event loop.
        """
        self.host = host
        # what identifies the receiver: its serial number, else its MAC address, else the host
        self.receiver_id = host
        self.mac_address: str | None = None
        self.logger = logger.getChild(host)
        self.use_telnet = use_telnet
        add_zones = {zone: None for zone in extra_zones if zone in EXTRA_ZONES}
        self.avr = DenonAVR(host, add_zones=add_zones or None, timeout=timeout)
        if http_client is not None:
            self.avr.set_async_client_getter(lambda: http_client)
        # the extra zones the receiver does not have: it reports no power for them
        self._absent_zones: set[str] = set()
        self._zones_checked = False
        self.available = False
        # the media renderer, the audio path of the second zones; set by the provider
        self.renderer: ReceiverRenderer | None = None
        # the player protocol of each zone: a second zone may play along with the main
        # zone's music, and the receiver has one network stream for all of them
        self.protocols: dict[str, DenonZonePlayer] = {}
        # the last volume sent to each zone: Music Assistant's level, the dB, and the dB that
        # level 100 stood for
        self.volumes_sent: dict[str, tuple[int, float, float]] = {}
        self._listeners: dict[str, list[ZoneListener]] = {}
        self._update_lock = asyncio.Lock()
        self._updates_since_settings = 0
        # whether a zone is on, and when the first one last came on (time.monotonic)
        self._awake: bool | None = None
        self._awake_since: float | None = None
        # whether the music of a second zone ended when the main zone was put back: some
        # receivers play the network in a second zone only along with the main zone
        self.needs_main_zone = False
        self._telnet_task: asyncio.Task[None] | None = None
        self._telnet_started = False
        # called once the last zone player left the connection; set by the provider
        self.on_unused: Callable[[DenonReceiver], Awaitable[None]] | None = None
        # set once the connection is closed: a request still in flight then fails with a
        # bare RuntimeError of the closed HTTP client
        self.closed = False

    # --- identity ---

    @property
    def name(self) -> str:
        """Return the name the receiver gives itself."""
        return self.avr.name or self.host

    @property
    def manufacturer(self) -> str:
        """Return the brand of the receiver."""
        return self.avr.manufacturer or "Denon"

    @property
    def model(self) -> str:
        """Return the model of the receiver."""
        # some receivers mark the model ("*AVR-X2000") or put the brand in front of it
        model = (self.avr.model_name or "").strip().lstrip("*").strip()
        brand = self.manufacturer
        if brand and model.lower().startswith(brand.lower() + " "):
            model = model[len(brand) + 1 :]
        return model or "AV receiver"

    @property
    def before_avr_x(self) -> bool:
        """Return whether the receiver is older than the AVR-X series, such as an AVR-1912."""
        return getattr(self.avr, "receiver_type", None) == "avr"

    @property
    def airplay_needs_main_zone(self) -> bool:
        """Return whether the main zone plays along with AirPlay in another zone."""
        return self.before_avr_x and self._model_number in AIRPLAY_NEEDS_MAIN_ZONE

    @property
    def renderer_needs_main_zone(self) -> bool:
        """Return whether the main zone plays along with a second zone's own music."""
        return self.needs_main_zone or (
            self.before_avr_x and self._model_number in RENDERER_NEEDS_MAIN_ZONE
        )

    @property
    def airplay_after_start_up(self) -> bool:
        """Return whether AirPlay has to wait until the receiver has started up."""
        return self.before_avr_x and self._model_number in AIRPLAY_AFTER_START_UP

    @property
    def awake_for(self) -> float:
        """Return for how many seconds a zone has been on: 0 with every zone off, inf if unknown."""
        if not self._awake:
            return 0.0
        return math.inf if self._awake_since is None else time.monotonic() - self._awake_since

    @property
    def waking(self) -> bool:
        """Return whether every zone is off, or the first one came on only just now."""
        return self.awake_for < WAKING_TIME

    @property
    def serial_number(self) -> str | None:
        """Return the serial number of the receiver, if it reports one."""
        serial = self.avr.serial_number
        return str(serial) if serial else None

    @property
    def described(self) -> bool:
        """
        Return whether the receiver gave its description (model, serial number).

        A receiver that is still booting may refuse it; the library then goes on with a
        placeholder instead of the model.
        """
        return self.serial_number is not None or self.avr.model_name not in (None, "Unknown")

    @property
    def zones(self) -> dict[str, DenonAVR]:
        """Return the zones the receiver has, the main zone first."""
        zones = self.avr.zones
        return {
            ZONE_MAIN: zones[ZONE_MAIN],
            **{k: v for k, v in zones.items() if k != ZONE_MAIN and k not in self._absent_zones},
        }

    @property
    def telnet_connected(self) -> bool:
        """Return whether telnet pushes the changes of the receiver right now."""
        return bool(self.use_telnet and self.avr.telnet_connected and self.avr.telnet_healthy)

    # --- lifecycle ---

    async def async_setup(self) -> None:
        """
        Read the receiver's description, inputs, sound modes and zones, then its state.

        Telnet is not opened here: the provider first checks that the receiver is not known
        under another address and that a zone of it is wanted (async_start_telnet).

        :raises DenonAvrError: When the receiver can not be reached or is no AVR.
        """
        await self.avr.async_setup()
        await self.async_update(settings=True)

    async def async_start_telnet(self) -> None:
        """Open the telnet connection when telnet is on; the HTTP poll stands in until then."""
        if not self.use_telnet or self._telnet_started or self.closed:
            return
        self._telnet_started = True
        self.avr.register_callback("ALL", self._on_telnet_event)
        await self._async_telnet_connect()

    async def async_close(self) -> None:
        """Close the telnet connection, if any; closing twice does nothing."""
        if self.closed:
            return
        self.closed = True
        if self._telnet_task is not None:
            self._telnet_task.cancel()
            self._telnet_task = None
        if self._telnet_started:
            self._telnet_started = False
            self.avr.unregister_callback("ALL", self._on_telnet_event)
            try:
                await self.avr.async_telnet_disconnect()
            except DenonAvrError as err:
                self.logger.debug("Closing telnet failed: %s", err)

    def ensure_telnet(self) -> None:
        """Reconnect telnet in the background when it is on and the connection was lost."""
        if not self._telnet_started or self.telnet_connected or not self.available:
            return
        if self._telnet_task is not None and not self._telnet_task.done():
            return
        self._telnet_task = asyncio.create_task(self._async_telnet_connect())

    # --- state ---

    async def async_update(self, settings: bool | None = None) -> None:
        """
        Read the state of every zone over HTTP, and now and then tone control and Audyssey.

        The sound settings are slow to read and seldom change outside a command that reads
        them back itself: they are read on every SETTINGS_POLL_EVERY-th update only.

        :param settings: True to read the sound settings now, False to leave them out,
            None to read them when it is their turn.
        """
        if settings is None:
            settings = self._updates_since_settings >= SETTINGS_POLL_EVERY - 1
        async with self._update_lock:
            try:
                await self._async_update_zones()
                if settings:
                    # these two are read separately and only exist on the main zone
                    await self.avr.async_update_tonecontrol()
                    await self._async_update_audyssey()
                    self._updates_since_settings = 0
                else:
                    self._updates_since_settings += 1
            except UNREACHABLE_ERRORS as err:
                if self.available:
                    self.logger.info("Receiver is not reachable: %s", err)
                self.available = False
                self._notify(None)
                raise
            except UNREADABLE_ERRORS as err:
                # a receiver that answers but rejects one of the reads stays available
                self.logger.debug("Update incomplete: %r", err)
            if not self.available:
                self.logger.debug("Receiver is reachable")
            self.available = True
        # one read covers every zone: tell them all
        self._notify(None)
        self.ensure_telnet()

    # --- change notification ---

    def add_listener(self, zone: str, listener: ZoneListener) -> Callable[[], None]:
        """
        Call a listener whenever telnet reports a change of a zone.

        :param zone: The zone (Main, Zone2, Zone3).
        :param listener: Called without arguments, in the event loop.
        :return: A function that removes the listener again.
        """
        self._listeners.setdefault(zone, []).append(listener)

        def remove() -> None:
            if listener in self._listeners.get(zone, []):
                self._listeners[zone].remove(listener)

        return remove

    @property
    def _model_number(self) -> str | None:
        """Return the number in the name of the model, such as 1912 for AVR-1912."""
        number = re.search(r"\d+", self.model)
        return number[0] if number else None

    async def _async_update_zones(self) -> None:
        """
        Read the state of every zone; after the first full read, leave out the absent zones.

        The library makes an object for every configured zone, whether the receiver has it
        or not. Which zones the receiver has comes from the zone count of its description,
        else from the first read: a zone the receiver does not have reports no power. A
        read that failed decides nothing, so a passing error at start-up hides no zone.
        """
        zones = self.avr.zones if not self._zones_checked else self.zones
        # the pages read for one zone also serve the next ones
        cache_id = time.monotonic() if self.before_avr_x and self._zones_checked else None
        failed = False
        for name, zone in zones.items():
            try:
                if cache_id is None:
                    await zone.async_update()
                else:
                    await self._async_update_older_zone(zone, cache_id)
            except UNREACHABLE_ERRORS:
                raise
            except UNREADABLE_ERRORS as err:
                # one zone that rejects the read must not stop the others
                self.logger.debug("Update of %s incomplete: %r", name, err)
                failed = True
        if not self._zones_checked:
            count = self._zone_count()
            if count:
                self._absent_zones = {
                    name for name in zones if name != ZONE_MAIN and ZONE_NUMBERS[name] > count
                }
                self._zones_checked = True
            elif not failed:
                self._absent_zones = {
                    name for name, zone in zones.items() if name != ZONE_MAIN and zone.power is None
                }
                self._zones_checked = True

    async def _async_update_older_zone(self, zone: DenonAVR, cache_id: float) -> None:
        """
        Read a zone of a receiver from before the AVR-X series with fewer requests.

        These receivers answer a page for each value, and their network module is slow. The
        library reads every zone on its own, so it fetches the page of the main zone, which
        lists the inputs, once per zone. It also reads what the display shows about the
        music, which nothing here uses.

        :param zone: The zone to read.
        :param cache_id: The same for all zones of one update: a page is fetched only once.
        """
        # the library offers no update without the display, so its parts are updated here
        await zone._device.async_update(global_update=True, cache_id=cache_id)
        await zone.input.async_update_inputfuncs(global_update=True, cache_id=cache_id)
        await zone.input.async_update_state(global_update=True, cache_id=cache_id)
        await zone.soundmode.async_update(global_update=True, cache_id=cache_id)
        await zone.tonecontrol.async_update(global_update=True, cache_id=cache_id)
        await zone.vol.async_update(global_update=True, cache_id=cache_id)

    def _zone_count(self) -> int:
        """Return the number of zones in the receiver's description, 0 when it gives none."""
        # the library reads DeviceZones from Deviceinfo.xml but does not expose it
        count = getattr(getattr(self.avr, "_device", None), "zones", 0)
        return count if isinstance(count, int) and count > 0 else 0

    async def _async_telnet_connect(self) -> None:
        """Open the telnet connection; the HTTP poll stands in while that fails."""
        try:
            await self.avr.async_telnet_connect()
        except Exception as err:  # noqa: BLE001 - runs as a task: nothing else would log it
            self.logger.info(
                "Telnet is not available (%s); another controller may hold the only "
                "telnet connection. Falling back to polling over HTTP",
                err,
            )

    async def _async_update_audyssey(self) -> None:
        """Read the Audyssey settings; models without Audyssey (Dirac) reject the read."""
        try:
            await self.avr.async_update_audyssey()
        except DenonAvrError as err:
            self.logger.debug("No Audyssey settings: %s", err)

    def _on_telnet_event(self, zone: str, event: str, parameter: str) -> None:
        """Pass a telnet event on to the listeners of its zone; denonavr already applied it."""
        del event, parameter  # the library keeps the state, the listeners only re-read it
        self._notify(None if zone in ("All", "", None) else zone)

    def _notify(self, zone: str | None) -> None:
        """
        Call the listeners of a zone, or of every zone.

        :param zone: The zone whose state changed, None for all of them.
        """
        awake = any(avr.power == "ON" for avr in self.avr.zones.values())
        if awake and self._awake is False:
            self._awake_since = time.monotonic()
        self._awake = awake
        targets = self._listeners.values() if zone is None else [self._listeners.get(zone, [])]
        for listeners in list(targets):
            for listener in list(listeners):
                listener()


def level_from_db(volume_db: float | None, max_db: float = 0.0) -> int | None:
    """
    Return the Music Assistant level (0..100) of a receiver volume in dB.

    0 is -80 dB and 100 is max_db; a volume above max_db, set on the receiver itself,
    shows as 100.

    :param volume_db: The volume as the receiver reports it, -80.0..18.0.
    :param max_db: The volume that level 100 stands for, 0..18 dB.
    """
    if volume_db is None:
        return None
    return max(0, min(100, round((volume_db + 80.0) * 100 / (max_db + 80.0))))


def db_from_level(level: int, max_db: float = 0.0) -> float:
    """
    Return the receiver volume in dB for a Music Assistant level, in steps of 0.5 dB.

    :param level: The level, 0..100.
    :param max_db: The volume that level 100 stands for, 0..18 dB.
    """
    level = max(0, min(level, 100))
    return round((level * (max_db + 80.0) / 100 - 80.0) * 2) / 2
