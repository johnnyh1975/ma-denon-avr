"""
The control protocol of one zone of a Denon or Marantz AV receiver.

The protocol controls the zone (power, volume, mute, input, sound mode and the sound
settings as player options) but carries no audio: Music Assistant plays to the receiver
over AirPlay (preferred), DLNA or a protocol that rides on one of them, such as Sendspin.
The players controller puts these protocols of the receiver on one player, matched by
the receiver's MAC address; see README.md of this provider.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING, Any, cast

from async_upnp_client.profiles.dlna import TransportState
from music_assistant_models.config_entries import (
    ConfigActionResult,
    ConfigEntry,
    ConfigValueOption,
)
from music_assistant_models.enums import (
    ConfigEntryType,
    EventType,
    IdentifierType,
    MediaType,
    PlaybackState,
    PlayerFeature,
    ProtocolRole,
)
from music_assistant_models.errors import MusicAssistantError, PlayerCommandFailed
from music_assistant_models.player import (
    DeviceInfo,
    PlayerOption,
    PlayerOptionEntry,
    PlayerOptionType,
    PlayerOptionValueType,
    PlayerSoundMode,
    PlayerSource,
)

from music_assistant.constants import (
    ATTR_ANNOUNCEMENT_IN_PROGRESS,
    CONF_ENABLED,
    MAIN_ZONE,
    PlaybackMethod,
    PlaybackQuality,
    create_sample_rates_config_entry,
)
from music_assistant.controllers.webserver.helpers.auth_middleware import system_auth_context
from music_assistant.helpers.upnp import create_didl_metadata
from music_assistant.helpers.util import is_valid_mac_address, normalize_mac_for_matching
from music_assistant.models import player_protocol
from music_assistant.models.player_protocol import PlayerProtocol

from ._vendor.denonavr.exceptions import AvrCommandError, DenonAvrError
from .constants import (
    ACTION_TAKE_OVER_OUTPUTS,
    AIRPLAY_START_UP_TIME,
    ANNOUNCE_DEFAULTS,
    ANNOUNCEMENT_CHECK_INTERVAL,
    CONF_ANNOUNCE_DEFAULTS_SET,
    CONF_HEOS_PLAYER_DISABLED,
    CONF_LEAVE_ACTION,
    CONF_LEAVE_INPUT,
    CONF_MUSIC_ZONE,
    CONF_ON_TAKEN_OVER,
    CONF_OUTPUTS_TAKEN_OVER,
    CONF_PLAYBACK_INPUT,
    CONF_SWITCH_ZONES,
    CONF_VOLUME_MAX_DB,
    DLNA_DOMAIN,
    HEOS_DOMAIN,
    HEOS_INPUT,
    LEAVE_INPUT,
    LEAVE_KEEP,
    LEAVE_OFF,
    MAIN_ZONE_CHECK_DELAY,
    MAIN_ZONE_CHECKS,
    MAIN_ZONE_NEEDED_WITHIN,
    NETWORK_INPUTS,
    OPT_BASS,
    OPT_BASS_SYNC,
    OPT_CENTER_SPREAD,
    OPT_CINEMA_EQ,
    OPT_DECODER,
    OPT_DIALOG_ENHANCER,
    OPT_DIMMER,
    OPT_DIRAC_FILTER,
    OPT_DYNAMIC_EQ,
    OPT_DYNAMIC_VOLUME,
    OPT_ECO_MODE,
    OPT_HDMI_OUTPUT,
    OPT_LFE,
    OPT_LOUDNESS_MANAGEMENT,
    OPT_MAIN_ZONE_POWER,
    OPT_MAIN_ZONE_VOLUME,
    OPT_MULTI_EQ,
    OPT_MUSIC_ZONE,
    OPT_NEURAL_X,
    OPT_REFERENCE_LEVEL,
    OPT_SLEEP,
    OPT_SPEAKER_PRESET,
    OPT_SUBWOOFER,
    OPT_TONE_CONTROL,
    OPT_TREBLE,
    PLAYBACK_INPUT_AUTO,
    POLL_INTERVAL,
    POLL_INTERVAL_OFFLINE,
    POLL_INTERVAL_TELNET,
    RELEASE_DELAY,
    RENDERER_WAKE_DELAY,
    RENDERER_WAKE_TIME,
    SLEEP_CHOICES,
    TAKEN_OVER_LEAVE,
    TAKEN_OVER_LISTEN,
    VOLUME_MAX_DB_DEFAULT,
    VOLUME_MAX_DB_LIMIT,
    ZONE_FOLLOWS_MAIN,
    ZONE_IDENTIFIERS,
    ZONE_MAIN,
    ZONE_STREAM_INPUTS,
)
from .receiver import UNREACHABLE_ERRORS, db_from_level, level_from_db
from .renderer import RENDERER_ERRORS, is_unreadable

if TYPE_CHECKING:
    from async_upnp_client.profiles.dlna import DmrDevice
    from music_assistant_models.event import MassEvent

    from music_assistant.models.player import Player, PlayerMedia

    from ._vendor.denonavr import DenonAVR
    from .provider import DenonAvrProvider
    from .receiver import DenonReceiver

# the receiver's choices for the select options, as the denonavr library names them
# the renderer still has the music, or is about to play it
PLAYING_STATES = (
    TransportState.PLAYING,
    TransportState.TRANSITIONING,
    TransportState.PAUSED_PLAYBACK,
)

DYNAMIC_VOLUME_CHOICES = ("Off", "Light", "Medium", "Heavy")
REFERENCE_LEVEL_CHOICES = ("0dB", "+5dB", "+10dB", "+15dB")
MULTI_EQ_CHOICES = ("Off", "Flat", "L/R Bypass", "Reference")
DIMMER_CHOICES = ("Off", "Dark", "Dim", "Bright")
ECO_CHOICES = ("Off", "On", "Auto")
DIALOG_ENHANCER_CHOICES = ("Off", "Low", "Medium", "High")
DIRAC_FILTER_CHOICES = ("Off", "Slot 1", "Slot 2", "Slot 3")
HDMI_OUTPUT_CHOICES = ("Auto", "HDMI1", "HDMI2")
SPEAKER_PRESET_CHOICES = ("1", "2")
# LFE and Bass Sync: the receiver takes -10..0 dB
LEVEL_MIN = -10

# how a player wants its audio delivered; 2.11.3 has a property for each trait instead, and
# older servers know neither
PLAYBACK_QUIRK: Any = getattr(player_protocol, "PlaybackQuirk", None)

# bass and treble: the library counts 0..12, the receiver shows -6..+6 dB
TONE_OFFSET = 6


def _noop() -> None:
    """Do nothing: what a remover is while there is nothing to remove."""


def _once(remove: Callable[[], None]) -> Callable[[], None]:
    """Return a remover that runs once: a second call does nothing."""
    done = False

    def run() -> None:
        nonlocal done
        if not done:
            done = True
            remove()

    return run


def _choice_key(value: str) -> str:
    """Return a translation key for a choice of the receiver."""
    return (
        value.lower()
        .replace("+", "plus_")
        .replace("/", "_")
        .replace(" ", "_")
        .replace("db", "_db")
        .strip("_")
    )


def _own_input_name(avr: DenonAVR, source: str) -> str:
    """
    Return the receiver's own name of an input, in lower case.

    The user can rename inputs on the receiver; the library reports the new name and keeps
    the receiver's own one next to it.

    :param avr: The zone.
    :param source: The input, as the library reports it.
    """
    own_names = getattr(getattr(avr, "input", None), "_input_func_map", None) or {}
    return str(own_names.get(source, source)).lower()


def _is_network_input(avr: DenonAVR, source: str) -> bool:
    """Return whether an input plays the receiver's network stream, also when renamed."""
    return source.lower() in NETWORK_INPUTS or _own_input_name(avr, source) in NETWORK_INPUTS


def _network_input(avr: DenonAVR) -> str | None:
    """Return a zone's input for the receiver's network stream, by its name, if it has one."""
    sources = list(avr.input_func_list or [])
    names = {_own_input_name(avr, source): source for source in sources}
    names |= {source.lower(): source for source in sources}
    for candidate in ZONE_STREAM_INPUTS:
        if candidate in names:
            return str(names[candidate])
    return None


def _plays_network(avr: DenonAVR, main: DenonAVR | None = None) -> bool:
    """
    Return whether a zone is on and plays the receiver's network stream.

    A second zone on "Source" plays what the main zone plays: the network stream too
    while the main zone is on it.

    :param avr: The zone.
    :param main: The main zone, for a second zone that may follow it.
    """
    if avr.power != "ON":
        return False
    current = avr.input_func or ""
    if current.lower() == ZONE_FOLLOWS_MAIN and main is not None and main is not avr:
        return _plays_network(main)
    return _is_network_input(avr, current)


def _level(value: PlayerOptionValueType) -> int:
    """Return an LFE or Bass Sync level within what the receiver takes, -10..0 dB."""
    return max(LEVEL_MIN, min(0, int(cast("int", value))))


def _receiver_setting_command(avr: DenonAVR, key: str, option_value: PlayerOptionValueType) -> Any:
    """
    Return the command that changes a setting of the whole receiver, None for another key.

    :param avr: The main zone of the receiver.
    :param key: The option key.
    :param option_value: The new value.
    """
    match key:
        case "speaker_preset":
            return avr.async_speaker_preset(int(cast("str", option_value)))
        case "cinema_eq":
            return (
                avr.soundmode.async_cinema_eq_on()
                if option_value
                else avr.soundmode.async_cinema_eq_off()
            )
        case "center_spread":
            return (
                avr.soundmode.async_center_spread_on()
                if option_value
                else avr.soundmode.async_center_spread_off()
            )
        case "neural_x":
            return (
                avr.soundmode.async_neural_x_on()
                if option_value
                else avr.soundmode.async_neural_x_off()
            )
        case "loudness_management":
            return (
                avr.soundmode.async_loudness_management_on()
                if option_value
                else avr.soundmode.async_loudness_management_off()
            )
        case "dialog_enhancer":
            return avr.soundmode.async_dialog_enhancer(cast("Any", option_value))
        case "subwoofer":
            return avr.vol.async_subwoofer_on() if option_value else avr.vol.async_subwoofer_off()
        case "lfe":
            return avr.vol.async_lfe(_level(option_value))
        case "bass_sync":
            return avr.vol.async_bass_sync(_level(option_value))
        case "dirac_filter":
            return avr.dirac.async_dirac_filter(cast("Any", option_value))
        case "hdmi_output":
            return avr.async_hdmi_output(cast("Any", option_value))
    return None


def _select(key: str, value: str, choices: tuple[str, ...]) -> PlayerOption:
    """Return a select option with the receiver's choices."""
    return PlayerOption(
        key=key,
        name=key.replace("_", " ").capitalize(),
        type=PlayerOptionType.STRING,
        value=value,
        options=[
            PlayerOptionEntry(
                key=choice,
                name=choice,
                type=PlayerOptionType.STRING,
                value=choice,
                translation_key=_choice_key(choice),
            )
            for choice in choices
        ],
    )


class DenonZonePlayer(PlayerProtocol):
    """The control protocol of one zone of a receiver."""

    _attr_role = ProtocolRole.CONTROL

    def __init__(
        self,
        provider: DenonAvrProvider,
        protocol_id: str,
        receiver: DenonReceiver,
        zone: str,
        mac_address: str | None = None,
    ) -> None:
        """
        Initialize the protocol of a zone.

        :param provider: The provider.
        :param protocol_id: The id of the protocol, stable for the receiver and the zone.
        :param receiver: The receiver the zone belongs to.
        :param zone: The zone, as the denonavr library names it (Main, Zone2, Zone3).
        :param mac_address: The MAC address of the receiver, if known.
        """
        super().__init__(provider, protocol_id)
        self.receiver = receiver
        self.zone = zone
        # set while attached: the receiver's listeners and this player's updates
        self._remove_listener: Callable[[], None] = _noop
        self._remove_player_listener: Callable[[], None] = _noop
        self._playback_pending = False
        # what an announcement interrupted, put back once it is over: the zone and the input
        # it was on, and the second zones whose own music gave up the network stream
        self._input_before: tuple[str, str] | None = None
        self._interrupted_zones: list[str] = []
        # Music Assistant stopped this second zone for an announcement: its TV or turntable
        # no longer counts as playing
        self._quiet_for_announcement = False
        # the URL this zone sent to the renderer; a URL there that is not Music Assistant's
        # is another controller's
        self._stream_url: str | None = None
        # the zone the main player's music plays in, and whether it was on the network
        self._network_seen: tuple[str, bool] | None = None
        is_main = zone == ZONE_MAIN
        # The main zone controls the player of the receiver's AirPlay and DLNA output, so it
        # is a control protocol. Zone 2 and 3 have no audio protocol of their own: as control
        # protocols their players would count as unreachable and take no command. They stand
        # for their zone as its native protocol instead, a player of power, volume and input.
        self._attr_role = ProtocolRole.CONTROL if is_main else ProtocolRole.NATIVE
        name = receiver.name if is_main else f"{receiver.name} {zone.replace('Zone', 'Zone ')}"
        self._attr_name = name
        self._attr_device_info = DeviceInfo(
            model=receiver.model,
            manufacturer=receiver.manufacturer,
        )
        self._attr_device_info.ip_address = receiver.host
        if mac_address:
            self._attr_device_info.add_identifier(IdentifierType.MAC_ADDRESS, mac_address)
        # the zone tells the players controller where AirPlay and DLNA land: the main zone
        self._attr_device_info.add_identifier(
            IdentifierType.ZONE, MAIN_ZONE if is_main else ZONE_IDENTIFIERS[zone]
        )
        features = {
            PlayerFeature.POWER,
            PlayerFeature.VOLUME_SET,
            PlayerFeature.VOLUME_MUTE,
            PlayerFeature.SELECT_SOURCE,
        }
        if len(receiver.zones) > 1:
            # the other zones of the receiver join the music this zone plays
            features.add(PlayerFeature.SET_MEMBERS)
        if is_main:
            features |= {PlayerFeature.SELECT_SOUND_MODE, PlayerFeature.OPTIONS}
        else:
            # a second zone plays the receiver's network stream itself, see renderer.py
            features |= {PlayerFeature.PLAY_MEDIA, PlayerFeature.PAUSE}
        self._attr_supported_features = features
        # the inputs this provider reports are the receiver's own: AirPlay and the other
        # network inputs, where Music Assistant's audio arrives, are never reported, so a
        # reported source (TV, Bluetooth, Spotify Connect) is a real takeover
        self._attr_trusts_reported_source = True
        # a second zone plays one continuous stream over the renderer: a paused renderer
        # stalls it, so Music Assistant stops it instead and resumes where it was
        self._attr_stops_on_pause = not is_main
        self._streaming = False
        # when the main zone was last put back after this zone's music switched it on
        self._put_back_at: float | None = None
        # whether the main zone was off before the music of another zone took it along
        self._main_zone_along = False
        # the input the main zone was on, such as the TV, before it was taken along
        self._main_zone_input: str | None = None
        # the zones last shown synced to this player
        self._shown_members: list[str] = []
        # the zones grouped with this player in Music Assistant
        self._grouped: set[str] = set()
        # the zones taken out of the group in Music Assistant, while still on the network
        self._released: set[str] = set()
        self._read_state()

    # --- what the players controller reads ---

    @property
    def avr(self) -> DenonAVR:
        """Return the denonavr object of this zone."""
        return self.receiver.zones[self.zone]

    @property
    def available(self) -> bool:
        """Return whether the receiver answers."""
        return self.receiver.available

    @property
    def needs_poll(self) -> bool:
        """
        Poll over HTTP; with telnet only now and then, as a safety net.

        One read covers every zone of the receiver, so the receiver's player polls for all
        of them; a second zone polls only the renderer while it streams, or the receiver if
        the receiver's player is not there.
        """
        return self._polls_receiver() or self._streaming

    @property
    def poll_interval(self) -> int:
        """
        Return the poll interval: short without telnet, long with it.

        Telnet does not report what the renderer plays, so a zone that streams polls at the
        short interval either way. A receiver that does not answer is asked less often: Music
        Assistant polls its players one after another, and each try waits for the timeout.
        """
        if not self.receiver.available:
            return POLL_INTERVAL_OFFLINE
        if self.receiver.telnet_connected and not self._streaming:
            return POLL_INTERVAL_TELNET
        return POLL_INTERVAL

    @property
    def default_output_protocol_domain(self) -> str | None:
        """Play the main zone over AirPlay by default: every network receiver has it."""
        return "airplay" if self.zone == ZONE_MAIN else None

    @property
    def playback_methods(self) -> set[PlaybackMethod]:
        """Play a second zone as one continuous stream: the renderer takes no queue."""
        if self.zone == ZONE_MAIN:
            return super().playback_methods
        return {PlaybackMethod.CONTINUOUS}

    @property
    def default_playback_quality(self) -> PlaybackQuality:
        """
        Stream to a second zone in FLAC unless the user picked another quality.

        Receivers with HEOS end an endless WAV stream after 2 GiB, which is some three hours
        of music at 44.1 kHz/16 bit and two at 24 bit (music-assistant/support#7635).
        """
        return PlaybackQuality.LOSSLESS_COMPRESSED

    @property
    def default_playback_quirks(self) -> set[Any]:
        """Return how the zone wants its audio delivered, see _stops_at_wav_size."""
        if PLAYBACK_QUIRK is None or not self._stops_at_wav_size():
            return set()
        return {PLAYBACK_QUIRK.REQUIRES_ZERO_WAV_DATA_SIZE}

    if PLAYBACK_QUIRK is None:
        # only where it is read: a server with quirks warns about a class that has it
        @property
        def requires_zero_wav_data_size(self) -> bool:
            """Return whether the zone needs a WAV header without a size (server 2.11.3)."""
            return self._stops_at_wav_size()

    @property
    def group_members(self) -> list[str]:
        """
        Return the other zones that hear the music this zone plays.

        The receiver has one network stream. A zone on a network input while another zone
        plays music from Music Assistant hears that music: Music Assistant shows it synced
        to the player of the zone with the music, and play, pause and next on it go to
        that player's queue. The receiver's player plays over AirPlay; a second zone plays
        its own music over the renderer, and then the main zone can hear it too, unless the
        receiver took it along by itself: it leaves with the music again. The zones
        chosen in "Music plays in" are part of the receiver's player itself and are not
        listed.
        """
        has_music = self.has_music()
        if not has_music and not self._grouped:
            return []
        own_zones = self._music_zones() if self.zone == ZONE_MAIN else [self.zone]
        members = [
            protocol.protocol_id
            for zone, protocol in self.receiver.protocols.items()
            if zone not in own_zones
            and protocol.hears_network()
            and not protocol._taken_along()
            and zone not in self._released
            and (has_music or zone in self._grouped)
        ]
        return [self.protocol_id, *members] if members else []

    @property
    def can_group_with(self) -> set[str]:
        """Return the other zones of the receiver: they can hear its network stream."""
        return {
            protocol.protocol_id
            for zone, protocol in self.receiver.protocols.items()
            if zone != self.zone
        }

    async def set_members(
        self,
        player_ids_to_add: list[str] | None = None,
        player_ids_to_remove: list[str] | None = None,
    ) -> None:
        """
        Let other zones of the receiver hear the music this zone plays, or no longer.

        A zone that joins is switched on and to its network input. One that leaves is no
        longer shown synced at once, and switched off a moment later, but only while it
        still plays the network and has no music of its own: when this player itself
        leaves the group, Music Assistant hands its music to the zone, which then plays
        it, and a film never ends.

        :param player_ids_to_add: Protocol ids of the zones to join.
        :param player_ids_to_remove: Protocol ids of the zones to leave.
        """
        by_id = {
            protocol.protocol_id: (zone, protocol)
            for zone, protocol in self.receiver.protocols.items()
            if zone != self.zone
        }
        try:
            for protocol_id in player_ids_to_remove or []:
                if found := by_id.get(protocol_id):
                    zone, _ = found
                    self._grouped.discard(zone)
                    self._released.add(zone)
                    self.mass.call_later(
                        RELEASE_DELAY,
                        self._switch_off_released,
                        zone,
                        task_id=f"{self.protocol_id}_release_{zone}",
                    )
            for protocol_id in player_ids_to_add or []:
                if found := by_id.get(protocol_id):
                    zone, protocol = found
                    # a zone moved from another group: that group lets it go without
                    # switching it off
                    for other in self.receiver.protocols.values():
                        other._grouped.discard(zone)
                        other._released.discard(zone)
                        self.mass.cancel_timer(f"{other.protocol_id}_release_{zone}")
                    self._grouped.add(zone)
                    await protocol.give_up_stream()
                    await protocol.join_network()
        finally:
            self.refresh()

    async def get_config_entries(self) -> list[ConfigEntry]:
        """Return the settings of this zone."""
        inputs = list(self.avr.input_func_list or [])
        return [
            ConfigEntry(
                key=CONF_PLAYBACK_INPUT,
                category="receiver",
                type=ConfigEntryType.STRING,
                default_value=PLAYBACK_INPUT_AUTO,
                required=False,
                options=[
                    ConfigValueOption(title=PLAYBACK_INPUT_AUTO, value=PLAYBACK_INPUT_AUTO),
                    *(ConfigValueOption(title=f"{source}", value=source) for source in inputs),
                ],
            ),
            ConfigEntry(
                key=CONF_VOLUME_MAX_DB,
                category="receiver",
                type=ConfigEntryType.INTEGER,
                default_value=VOLUME_MAX_DB_DEFAULT,
                range=(0, VOLUME_MAX_DB_LIMIT),
                required=False,
                advanced=True,
            ),
            *self._zone_config_entries(inputs),
            # kept by the provider itself; declared so the stored value is read back
            ConfigEntry(
                key=CONF_ANNOUNCE_DEFAULTS_SET,
                type=ConfigEntryType.BOOLEAN,
                default_value=False,
                required=False,
                hidden=True,
            ),
            *(
                [
                    ConfigEntry(
                        key=ACTION_TAKE_OVER_OUTPUTS,
                        category="receiver",
                        type=ConfigEntryType.ACTION,
                        action=ACTION_TAKE_OVER_OUTPUTS,
                    ),
                    # kept by the provider itself; declared so the stored values are read back
                    ConfigEntry(
                        key=CONF_MUSIC_ZONE,
                        type=ConfigEntryType.STRING,
                        default_value=ZONE_MAIN,
                        required=False,
                        hidden=True,
                    ),
                    ConfigEntry(
                        key=CONF_OUTPUTS_TAKEN_OVER,
                        type=ConfigEntryType.BOOLEAN,
                        default_value=False,
                        required=False,
                        hidden=True,
                    ),
                    ConfigEntry(
                        key=CONF_HEOS_PLAYER_DISABLED,
                        type=ConfigEntryType.BOOLEAN,
                        default_value=False,
                        required=False,
                        hidden=True,
                    ),
                ]
                if self.zone == ZONE_MAIN
                else []
            ),
        ]

    async def handle_config_action(
        self, action: str
    ) -> list[ConfigEntry] | ConfigActionResult | None:
        """
        Take over from the receiver's HEOS player, when the user asks for it.

        The receiver's AirPlay and DLNA outputs move to this player and the HEOS player is
        switched off once. Nothing of this happens by itself, so an install that uses the
        HEOS provider is not changed behind the user's back.
        """
        if action != ACTION_TAKE_OVER_OUTPUTS:
            return await super().handle_config_action(action)
        moved = await self.take_over_audio_outputs()
        self.mass.config.set_protocol_value(self.protocol_id, CONF_OUTPUTS_TAKEN_OVER, True)
        await self._disable_heos_player_once()
        return ConfigActionResult(
            translation_key="outputs_taken_over" if moved else "no_outputs_to_take_over",
            translation_args=[moved],
        )

    async def take_over_audio_outputs(self) -> int:
        """
        Move the audio outputs of this receiver that sit on another player to this player.

        An install that had the receiver's HEOS player before this provider was added has the
        receiver's AirPlay (and DLNA) receiver on the HEOS player: both stood for the device
        then. This provider ranks the same as HEOS, so the players controller does not move
        them by itself. Here they are taken off that player and merged into this one, with the
        same public commands the UI offers (unlink, then merge); a Sendspin bridge that rides
        on AirPlay moves with it. The HEOS player stays and keeps playing over HEOS.

        :return: How many outputs were moved.
        """
        if self.player is None or self.zone != ZONE_MAIN:
            return 0
        own_player_id = self.player.player_id
        moved = 0
        for protocol_id in self._audio_outputs_on_other_players():
            new_player_id = await self.mass.players.unlink_protocol(protocol_id)
            await self.mass.players.merge_players(own_player_id, new_player_id)
            self.provider.logger.info(
                "Moved output %s of %s to its player", protocol_id, self.display_name
            )
            moved += 1
        return moved

    # --- state ---

    async def poll(self) -> None:
        """Read the state of the receiver over HTTP, and of the stream a second zone plays."""
        if self._polls_receiver():
            try:
                await self.receiver.async_update()
            except UNREACHABLE_ERRORS:
                pass
            except RuntimeError:
                # the HTTP client was closed under a poll in flight: the provider unloads
                if not self.receiver.closed:
                    raise
        if self._streaming and self.receiver.available:
            await self._read_stream_state()
        if (
            self.zone == ZONE_MAIN
            and self.get_config_value(CONF_OUTPUTS_TAKEN_OVER, False)
            and not self.get_config_value(CONF_HEOS_PLAYER_DISABLED, False)
        ):
            # HEOS may find the receiver later than this provider
            await self._disable_heos_player_once()

    def attach_receiver(self, receiver: DenonReceiver) -> None:
        """
        Take the new connection of a receiver that was away and came back.

        :param receiver: The receiver object that replaces the old one.
        """
        attached = self.receiver.protocols.get(self.zone) is self
        self._remove_listener()
        self._remove_listener = _noop
        if attached:
            del self.receiver.protocols[self.zone]
        self.receiver = receiver
        # the receiver may answer at another address now
        self._attr_device_info.ip_address = receiver.host
        if attached:
            receiver.protocols[self.zone] = self
            self._remove_listener = self._listen(receiver)
        self.refresh()

    def refresh(self) -> None:
        """Re-read the state of the zone from the receiver object and publish it."""
        self._read_state()
        if self.player is not None:
            self.update_state()
        self._sync_groups()

    # --- commands ---

    @contextlib.asynccontextmanager
    async def prepare_play_media(self) -> AsyncIterator[None]:
        """
        Make way for playback from Music Assistant on the receiver's player.

        Playback on the receiver's player takes the one network stream of the receiver, so
        a second zone that streamed music of its own has ended it. A zone that is already on
        is switched to the input for playback here; one in standby once it is powered on,
        which is marked as being for playback.

        After an announcement the interrupted music and the input come back.
        """
        if self.zone == ZONE_MAIN:
            announcing = self._announcing()
            if announcing:
                self._remember_before_announcement()
            for zone, protocol in list(self.receiver.protocols.items()):
                if zone != ZONE_MAIN:
                    await protocol.give_up_stream(taken_over=not announcing)
            main = self.receiver.zones[ZONE_MAIN]
            for zone in self._music_zones():
                avr = self.receiver.zones[zone]
                if avr.power == "ON":
                    if not _plays_network(avr, main):
                        await self._select_playback_input(zone)
                    await self._let_receiver_start_up()
            if self._airplay_needs_main_zone(self._music_zones()):
                await self._remember_main_zone()
            elif not announcing:
                self._forget_main_zone()
        self._playback_pending = True
        try:
            yield
        finally:
            self._playback_pending = False

    async def power(self, powered: bool) -> None:
        """
        Switch the zone on or to standby.

        The main player stands for the zones its music plays in. On switches them on; for
        playback from Music Assistant also to the network input. Off switches off only
        those that still play the network, so music never ends a film in another zone.
        """
        self._keep_main_zone()
        if not powered:
            self._put_back_at = None
        if self.zone != ZONE_MAIN:
            await self._command(
                "power on" if powered else "power off",
                self.avr.async_power_on() if powered else self.avr.async_power_off(),
            )
            main = self.receiver.protocols.get(ZONE_MAIN)
            if not powered and main is not None and not self._other_zone_has_music():
                await main._give_main_zone_back()
            return
        for zone in self._music_zones():
            if powered:
                await self._music_on(zone, select_input=self._playback_pending)
            else:
                await self._music_off(zone)
        if powered and self._playback_pending:
            await self._let_receiver_start_up()
        if not powered:
            await self._give_main_zone_back()

    async def volume_set(self, volume_level: int) -> None:
        """
        Set the volume: 0..100 is -80 dB up to the loudest volume set for the zone.

        On the main player the volume follows the zone the music plays in.
        """
        zone = self._music_zones()[0] if self.zone == ZONE_MAIN else self.zone
        await self._set_zone_volume(zone, volume_level)

    async def volume_mute(self, muted: bool) -> None:
        """Mute or unmute the zone; on the main player the zone the music plays in."""
        zones = self._music_zones() if self.zone == ZONE_MAIN else [self.zone]
        for zone in zones:
            await self._command(f"mute {zone}", self.receiver.zones[zone].async_mute(muted))

    async def select_source(self, source: str) -> None:
        """Switch the zone to an input."""
        self._keep_main_zone()
        await self._command(f"select {source}", self.avr.async_set_input_func(source))

    async def select_sound_mode(self, sound_mode: str) -> None:
        """Select a sound mode of the main zone."""
        await self._command(f"sound mode {sound_mode}", self.avr.async_set_sound_mode(sound_mode))

    async def set_option(self, option_key: str, option_value: PlayerOptionValueType) -> None:
        """Change a sound setting of the receiver."""
        if option_key == OPT_MUSIC_ZONE:
            await self._choose_music_zone(str(option_value))
            return
        avr = self.avr
        description = f"set {option_key}"
        match option_key:
            case "tone_control":
                command = (
                    avr.async_enable_tone_control()
                    if option_value
                    else avr.async_disable_tone_control()
                )
            case "bass":
                command = avr.async_set_bass(int(cast("int", option_value)) + TONE_OFFSET)
            case "treble":
                command = avr.async_set_treble(int(cast("int", option_value)) + TONE_OFFSET)
            case "dynamic_eq":
                command = avr.async_dynamic_eq_on() if option_value else avr.async_dynamic_eq_off()
            case "dynamic_volume":
                command = avr.async_set_dynamicvol(cast("Any", option_value))
            case "reference_level_offset":
                command = avr.async_set_reflevoffset(cast("Any", option_value))
            case "multi_eq":
                command = avr.async_set_multieq(cast("Any", option_value))
            case "dimmer":
                command = avr.async_dimmer(cast("Any", option_value))
            case "eco_mode":
                command = avr.async_eco_mode(cast("Any", option_value))
            case "main_zone_power":
                # the user's own choice: off gives the zone nothing back after this
                self._keep_main_zone()
                self._forget_main_zone()
                command = avr.async_power_on() if option_value else avr.async_power_off()
            case "main_zone_volume":
                await self._set_zone_volume(ZONE_MAIN, int(cast("int", option_value)))
                return
            case "sleep":
                minutes = int(cast("int", option_value))
                command = avr.async_sleep("OFF" if minutes <= 0 else min(minutes, 119))
            case _:
                command = _receiver_setting_command(avr, option_key, option_value)
                if command is None:
                    raise PlayerCommandFailed(f"{self.display_name}: unknown option {option_key}")
        await self._command(description, command)
        # the receiver needs a moment for tone control and Audyssey; read them back
        if not self.receiver.telnet_connected:
            with contextlib.suppress(*UNREACHABLE_ERRORS, DenonAvrError):
                await self.receiver.async_update(settings=True)
            self.refresh()

    # --- playback: the main zone plays over AirPlay/DLNA, a second zone over the renderer ---

    async def play_media(self, media: PlayerMedia) -> None:
        """
        Play a stream in a second zone: network input, then the receiver's media renderer.

        The main zone is not touched: it stays on its input, for example the TV.
        """
        if self.zone == ZONE_MAIN:
            raise PlayerCommandFailed(f"{self.display_name} plays over AirPlay or DLNA")
        main = self.receiver.zones[ZONE_MAIN]
        main_was_on = main.power == "ON"
        if media.media_type == MediaType.ANNOUNCEMENT:
            # an announcement must not end the music of another zone: Music Assistant
            # restores only this zone afterwards, and the receiver has one network stream
            if self._other_zone_has_music():
                raise PlayerCommandFailed(
                    f"{self.display_name}: the receiver's network stream plays music in "
                    "another zone; announce on the receiver's player instead"
                )
            device = await self._awake_renderer(self._renderer)
        else:
            # the renderer first: nothing else is stopped or switched off if it does not answer
            device = await self._awake_renderer(self._answering_renderer)
            if device.transport_state not in PLAYING_STATES:
                # Music Assistant starts a stream again that the receiver dropped
                self._music_ended()
            self._put_back_at = None
            await self._take_stream()
        # what the main zone does without this music: off, on an input, or on the network
        main_was_on = main_was_on and main.power == "ON"
        main_input = main.input_func
        main_heard = main_was_on and _plays_network(main)
        if self.avr.power != "ON":
            await self._command("power on", self.avr.async_power_on())
        stream_input = self._zone_stream_input()
        if self.avr.input_func != stream_input:
            await self._command(
                f"select {stream_input}", self.avr.async_set_input_func(stream_input)
            )
        url = await self.mass.streams.resolve_stream_url(self.protocol_id, media)
        metadata = create_didl_metadata(
            media, url, self.mass.streams.stream_url_serves_as_file(url)
        )
        try:
            if device.can_stop:
                with contextlib.suppress(*RENDERER_ERRORS):
                    await device.async_stop()
            await device.async_set_transport_uri(url, media.title or media.uri, metadata)
            await device.async_wait_for_can_play(10)
            await device.async_play()
        except RENDERER_ERRORS as err:
            await self._clear_renderer(device)
            self._forget_renderer()
            raise PlayerCommandFailed(
                f"{self.display_name}: the receiver did not take the stream: {err}"
            ) from err
        self._streaming = True
        self._stream_url = url
        self.set_current_media(uri=url, clear_all=True)
        self._attr_playback_state = PlaybackState.PLAYING
        self._attr_elapsed_time = 0
        self._attr_elapsed_time_last_updated = time.time()
        self.update_state()
        if (
            self.receiver.before_avr_x
            and not main_heard
            and not self.receiver.renderer_needs_main_zone
        ):
            self._look_after_main_zone(main_was_on, main_input)

    async def play(self) -> None:
        """Resume the stream of a second zone; the main zone plays over its audio protocol."""
        if self._streaming:
            await self._renderer_command("play", "async_play")
            self._attr_playback_state = PlaybackState.PLAYING
            self.update_state()

    async def pause(self) -> None:
        """Pause the stream of a second zone; the main zone plays over its audio protocol."""
        if self._streaming:
            await self._renderer_command("pause", "async_pause")
            self._attr_playback_state = PlaybackState.PAUSED
            self.update_state()

    async def stop(self) -> None:
        """Stop the stream of a second zone; the zone keeps its power and input."""
        self._put_back_at = None
        if self._streaming:
            with contextlib.suppress(PlayerCommandFailed):
                await self._renderer_command("stop", "async_stop")
            self._end_stream()
        elif self.zone != ZONE_MAIN and self._announcing():
            # the zone is on an input of its own, which has nothing to stop: say so, or the
            # announcement waits for a silence that never comes
            self._quiet_for_announcement = True
            self._watch_announcement()
            self.refresh()

    # --- lifecycle ---

    async def on_attach(self, player: Player) -> None:
        """Join the receiver's zones, listen to the receiver and publish its state."""
        await super().on_attach(player)
        self._release_receiver()
        self.receiver.protocols[self.zone] = self
        self._remove_listener = self._listen(self.receiver)
        # the zones that hear the music follow the playback of this player
        unsubscribe = self.mass.subscribe(
            self._on_player_updated, EventType.PLAYER_UPDATED, player.player_id
        )
        self._remove_player_listener = _once(unsubscribe)
        self._set_announcement_defaults_once(player)
        self.refresh()

    async def on_detach(self) -> None:
        """
        Leave the receiver's zones: the player was switched off, or the provider unloads.

        A detached zone takes no part in the music of the others; a discovery brings it
        back once it is wanted again.
        """
        if self._streaming:
            # nobody could stop the stream any more: this object is the one that knows of it
            self._streaming = False
            if self.receiver.available and self.receiver.renderer is not None:
                with contextlib.suppress(*RENDERER_ERRORS):
                    await (await self.receiver.renderer.async_get_device()).async_stop()
        self._release_receiver()
        await super().on_detach()
        # the zones still there no longer show this one synced
        self._sync_groups()
        # the last zone player of the receiver gone: the provider closes the connection and
        # its telnet slot, which another controller may want
        if not self.receiver.protocols and self.receiver.on_unused is not None:
            await self.receiver.on_unused(self.receiver)

    def cancel_timers(self) -> None:
        """Call off the delayed work of this zone: it leaves, or the provider unloads."""
        for zone in self.receiver.avr.zones:
            self.mass.cancel_timer(f"{self.protocol_id}_release_{zone}")
        self.mass.cancel_timer(f"{self.protocol_id}_announcement")
        self.mass.cancel_timer(f"{self.protocol_id}_main_zone")

    async def on_remove(self) -> None:
        """Stop listening to the receiver when the protocol is removed for good."""
        self._release_receiver()
        await super().on_remove()

    def hears_network(self) -> bool:
        """Return whether this zone is on the network without music of its own."""
        return _plays_network(self.avr, self.receiver.zones[ZONE_MAIN]) and not self.has_music()

    async def join_network(self) -> None:
        """Switch this zone on and to its network input, to hear the music of another zone."""
        self._keep_main_zone()
        self._forget_main_zone()
        if self.avr.power != "ON":
            await self._command("power on", self.avr.async_power_on())
        if not _plays_network(self.avr, self.receiver.zones[ZONE_MAIN]):
            if self.zone == ZONE_MAIN:
                stream_input = self._playback_input() or _network_input(self.avr)
                if not stream_input:
                    raise PlayerCommandFailed(f"{self.display_name} lists no network input")
            else:
                stream_input = self._zone_stream_input()
            await self._command(
                f"select {stream_input}", self.avr.async_set_input_func(stream_input)
            )
        self.refresh()

    async def give_up_stream(self, taken_over: bool = False) -> None:
        """
        End the music of this second zone: another zone takes the receiver's network stream.

        Its queue is stopped too, or Music Assistant would restart it as a lost stream and
        take the stream back.

        :param taken_over: The receiver's player starts music of its own: the zone hears
            it, or leaves the music, as set for the zone.
        """
        if not self._streaming:
            return
        if self.player is not None:
            await self._stop_player(self.player)
        self._end_stream()
        if taken_over and (
            self.get_config_value(CONF_ON_TAKEN_OVER, TAKEN_OVER_LISTEN) == TAKEN_OVER_LEAVE
        ):
            await self.leave_music()

    async def leave_music(self) -> None:
        """
        Leave Music Assistant's music as set for this zone: off, another input, or as is.

        Only a zone that still plays the network is touched: a film never ends.
        """
        if not self._switches_zones() or not _plays_network(
            self.avr, self.receiver.zones[ZONE_MAIN]
        ):
            return
        action = self.get_config_value(CONF_LEAVE_ACTION, LEAVE_OFF)
        if action == LEAVE_KEEP:
            return
        wanted = str(self.get_config_value(CONF_LEAVE_INPUT, "") or "")
        if action == LEAVE_INPUT and wanted in (self.avr.input_func_list or []):
            await self._command(f"select {wanted}", self.avr.async_set_input_func(wanted))
        else:
            await self._command("power off", self.avr.async_power_off())
        self.refresh()

    def has_music(self) -> bool:
        """
        Return whether this zone plays or holds music from Music Assistant.

        The receiver's player over its audio protocol, a second zone over the renderer.
        """
        if self.zone != ZONE_MAIN:
            return self._streaming and self._attr_playback_state in (
                PlaybackState.PLAYING,
                PlaybackState.PAUSED,
            )
        player = self.player
        return (
            player is not None
            and player.active_output_protocol is not None
            and player.playback_state in (PlaybackState.PLAYING, PlaybackState.PAUSED)
        )

    def _zone_config_entries(self, inputs: list[str]) -> list[ConfigEntry]:
        """
        Return the settings for what this zone does around the receiver's one stream.

        Like Yamaha MusicCast: a zone that leaves the music switches off, to an input of
        its own, or stays as it is; a second zone also picks whether it hears music the
        receiver's player starts. A second zone streams to the renderer, so it takes a
        sample rate.

        :param inputs: The inputs of the zone.
        """
        if len(self.receiver.zones) < 2:
            return []
        own_inputs = [
            source
            for source in inputs
            if not _is_network_input(self.avr, source) and source.lower() != ZONE_FOLLOWS_MAIN
        ]
        entries: list[ConfigEntry] = []
        if self.zone == ZONE_MAIN:
            entries.append(
                ConfigEntry(
                    key=CONF_SWITCH_ZONES,
                    category="zones",
                    type=ConfigEntryType.BOOLEAN,
                    default_value=True,
                    advanced=True,
                )
            )
        leave_options = [ConfigValueOption(value=LEAVE_OFF)]
        if own_inputs:
            leave_options.append(ConfigValueOption(value=LEAVE_INPUT))
        leave_options.append(ConfigValueOption(value=LEAVE_KEEP))
        entries += [
            ConfigEntry(
                key=CONF_LEAVE_ACTION,
                category="zones",
                type=ConfigEntryType.STRING,
                default_value=LEAVE_OFF,
                options=leave_options,
            ),
        ]
        if own_inputs:
            entries.append(
                ConfigEntry(
                    key=CONF_LEAVE_INPUT,
                    category="zones",
                    type=ConfigEntryType.STRING,
                    default_value=own_inputs[0],
                    options=[
                        ConfigValueOption(title=source, value=source) for source in own_inputs
                    ],
                    depends_on=CONF_LEAVE_ACTION,
                    depends_on_value=LEAVE_INPUT,
                )
            )
        if self.zone != ZONE_MAIN:
            entries += [
                ConfigEntry(
                    key=CONF_ON_TAKEN_OVER,
                    category="zones",
                    type=ConfigEntryType.STRING,
                    default_value=TAKEN_OVER_LISTEN,
                    options=[
                        ConfigValueOption(value=TAKEN_OVER_LISTEN),
                        ConfigValueOption(value=TAKEN_OVER_LEAVE),
                    ],
                    advanced=True,
                ),
                create_sample_rates_config_entry(max_sample_rate=192000, max_bit_depth=24),
            ]
        return entries

    def _stops_at_wav_size(self) -> bool:
        """
        Return whether the zone stops at the size a WAV header declares: Zone 2/3 with HEOS.

        Receivers with HEOS end a WAV stream near 2 GiB when its header declares the largest
        size, and play on when it declares none (music-assistant/server#9367). For who
        picked WAV: FLAC is the default. Whether receivers without HEOS take such a header
        is not known.
        """
        return self.zone != ZONE_MAIN and self._has_heos()

    def _has_heos(self) -> bool:
        """Return whether the receiver has HEOS: it lists the input for it."""
        return any(
            _own_input_name(avr, source) == HEOS_INPUT or source.lower() == HEOS_INPUT
            for avr in self.receiver.zones.values()
            for source in avr.input_func_list or []
        )

    def _switches_zones(self) -> bool:
        """
        Return whether the provider switches zones by itself, as set on the receiver's player.

        Off, a zone is never switched off or to another input because it left the music,
        was taken out of a group, or another zone started music of its own: the user
        switches it. What the user asks for directly (grouping, power) still happens.
        """
        main = self.receiver.protocols.get(ZONE_MAIN)
        if main is None:
            return True
        return bool(main.get_config_value(CONF_SWITCH_ZONES, True))

    def _polls_receiver(self) -> bool:
        """Return whether this zone reads the receiver's state for every zone."""
        if self.zone == ZONE_MAIN:
            return True
        main = self.receiver.protocols.get(ZONE_MAIN)
        return main is None or main.player is None

    def _on_player_updated(self, event: MassEvent) -> None:
        """
        Show the zones that hear the music as synced once this player plays.

        :param event: The update of this player.
        """
        self._sync_groups()

    def _sync_groups(self) -> None:
        """
        Publish which zones hear the music of another zone, once that changed.

        The zones with music first: a zone reads its sync leader from them. A zone that
        is switched on while another plays shows synced at once, so play on it goes to
        the zone with the music instead of taking the receiver's one stream from it.
        """
        protocols = list(self.receiver.protocols.values())
        changed = False
        for protocol in protocols:
            members = protocol.group_members
            if members != protocol._shown_members:
                protocol._shown_members = members
                changed = True
        if not changed:
            return
        for leads in (True, False):
            for protocol in protocols:
                if protocol.player is not None and bool(protocol._shown_members) is leads:
                    protocol.update_state()

    def _on_receiver_changed(self) -> None:
        """Telnet reported a change of this zone: the library already applied it."""
        self._read_state()
        if self.player is not None:
            self.update_state()
        self._sync_groups()

    def _read_state(self) -> None:
        """Copy the state the denonavr library holds into the reported values."""
        avr = self.avr
        if self.zone == ZONE_MAIN:
            # the main player shows the zones its music plays in
            zones = [self.receiver.zones[zone] for zone in self._music_zones()]
            powers = [zone.power for zone in zones]
            self._attr_powered = (
                None if all(p is None for p in powers) else any(p == "ON" for p in powers)
            )
            self._attr_volume_level = self._shown_level(self._music_zones()[0])
            self._attr_volume_muted = zones[0].muted
            if avr.power != "ON" or (
                not _plays_network(avr) and avr.input_func != self._main_zone_input
            ):
                # the user switched the main zone: the input from before is no longer wanted
                self._main_zone_input = None
        else:
            self._attr_powered = None if avr.power is None else avr.power == "ON"
            self._attr_volume_level = self._shown_level(self.zone)
            self._attr_volume_muted = avr.muted
        self._attr_source_list = [
            PlayerSource(id=source, name=source, passive=False, is_input=True)
            for source in avr.input_func_list or []
        ]
        # a network input is how Music Assistant's own audio arrives: never report it as a
        # foreign source, or MA would read its own AirPlay stream as a takeover
        # the main player shows the input of the zone its music plays in
        shown = self.receiver.zones[self._music_zones()[0]] if self.zone == ZONE_MAIN else avr
        current = shown.input_func
        if current and not _is_network_input(shown, current):
            self._attr_active_source = current
        else:
            self._attr_active_source = None
        if self.zone == ZONE_MAIN:
            self._attr_sound_mode_list = [
                PlayerSoundMode(id=mode, name=mode) for mode in avr.sound_mode_list or []
            ]
            self._attr_active_sound_mode = avr.sound_mode
            self._attr_options = self._build_options()
            self._check_takeover()
        elif not self._streaming:
            # a second zone on an input of its own (the TV, the turntable) plays that: it
            # is reported playing, so Music Assistant neither powers it off as idle nor
            # takes it for a zone waiting for music
            external = (
                avr.power == "ON"
                and not self._quiet_for_announcement
                and not _plays_network(avr, self.receiver.zones[ZONE_MAIN])
            )
            self._attr_playback_state = PlaybackState.PLAYING if external else PlaybackState.IDLE
        # a zone switched to another input or off no longer hears the music
        self._released = {
            zone
            for zone in self._released
            if zone in self.receiver.protocols and self.receiver.protocols[zone].hears_network()
        }
        self._grouped = {
            zone
            for zone in self._grouped
            if zone in self.receiver.protocols and self.receiver.protocols[zone].hears_network()
        }

    def _shown_level(self, zone: str) -> int | None:
        """
        Return the volume level of a zone, as Music Assistant shows it.

        The receiver's steps are coarser than Music Assistant's levels in places. While the
        zone is at the volume last sent to it, the level that was asked for is shown: read
        back from the dB it may be one off, and volume up or down would then never get past it.

        :param zone: The zone.
        """
        volume_db = self.receiver.zones[zone].volume
        max_db = self._volume_max_db()
        level, sent_db, sent_max_db = self.receiver.volumes_sent.get(zone, (0, None, 0.0))
        if volume_db is not None and volume_db == sent_db and max_db == sent_max_db:
            return level
        return level_from_db(volume_db, max_db)

    def _volume_max_db(self) -> float:
        """Return the receiver volume in dB that level 100 stands for, 0..18."""
        try:
            value = float(self.get_config_value(CONF_VOLUME_MAX_DB, VOLUME_MAX_DB_DEFAULT))
        except TypeError, ValueError:
            return float(VOLUME_MAX_DB_DEFAULT)
        return max(0.0, min(value, float(VOLUME_MAX_DB_LIMIT)))

    def _check_takeover(self) -> None:
        """
        End the music of the receiver's player when its zone leaves the network input.

        The receiver's player plays over AirPlay or DLNA, which go on streaming when someone
        switches the receiver to the TV. Only the change counts, from the network input to
        another one in the same zone: before the music starts, the zone may still be on the
        TV while AirPlay switches it over.
        """
        zone = self._music_zones()[0]
        avr = self.receiver.zones[zone]
        on_network = _plays_network(avr, self.receiver.zones[ZONE_MAIN])
        seen, self._network_seen = self._network_seen, (zone, on_network)
        if seen != (zone, True) or on_network or avr.power != "ON" or self.player is None:
            return
        if self.has_music():
            self.logger.info(
                "%s switched to %s: the music of %s ends",
                zone,
                avr.input_func,
                self.display_name,
            )
            self.mass.create_task(self._stop_player(self.player))
        elif group_id := self._foreign_group():
            # a member of another player's group: it leaves the group, and the music of
            # the others plays on
            self.logger.info(
                "%s switched to %s: %s leaves the group",
                zone,
                avr.input_func,
                self.display_name,
            )
            self.mass.create_task(self._leave_group(group_id, self.player))

    def _foreign_group(self) -> str | None:
        """Return the leader or group player whose music the receiver's player plays, if any."""
        player = self.player
        if player is None:
            return None
        group_id = player.synced_to or player.active_group
        if group_id is None or group_id == player.player_id:
            return None
        leader = self.mass.players.get_player(group_id)
        if leader is None or leader.playback_state not in (
            PlaybackState.PLAYING,
            PlaybackState.PAUSED,
        ):
            return None
        return group_id

    async def _leave_group(self, group_id: str, player: Player) -> None:
        """
        Take the player out of the group it plays in, as the server: not as the user.

        :param group_id: The sync leader or group player.
        :param player: The player of this zone.
        """
        try:
            with system_auth_context():
                await self.mass.players.cmd_set_members(
                    group_id, player_ids_to_remove=[player.player_id]
                )
        except MusicAssistantError as err:
            self.logger.warning("%s could not leave its group: %s", player.name, err)

    def _build_options(self) -> list[PlayerOption]:
        """Return the sound settings the receiver reported, as player options."""
        avr = self.avr
        options: list[PlayerOption] = []
        if len(self.receiver.zones) > 1:
            choices = tuple(self.receiver.zones)
            choice = self._music_zone_choice()
            options.append(
                PlayerOption(
                    key=OPT_MUSIC_ZONE,
                    name="Music plays in",
                    type=PlayerOptionType.STRING,
                    value=choice,
                    translation_key=OPT_MUSIC_ZONE,
                    options=[
                        PlayerOptionEntry(
                            key=zone,
                            name=zone,
                            type=PlayerOptionType.STRING,
                            value=zone,
                            translation_key=_choice_key(zone),
                        )
                        for zone in choices
                    ],
                )
            )
            if choice != ZONE_MAIN:
                options += self._main_zone_options()
        if avr.support_tone_control and avr.bass is not None and avr.treble is not None:
            options.append(
                PlayerOption(
                    key=OPT_TONE_CONTROL,
                    name="Tone control",
                    type=PlayerOptionType.BOOLEAN,
                    value=bool(avr.tone_control_status),
                )
            )
            for key, name, raw in (
                (OPT_BASS, "Bass", avr.bass),
                (OPT_TREBLE, "Treble", avr.treble),
            ):
                options.append(
                    PlayerOption(
                        key=key,
                        name=name,
                        type=PlayerOptionType.INTEGER,
                        value=int(raw) - TONE_OFFSET,
                        min_value=-TONE_OFFSET,
                        max_value=TONE_OFFSET,
                        step=1,
                    )
                )
        if avr.dynamic_eq is not None:
            options.append(
                PlayerOption(
                    key=OPT_DYNAMIC_EQ,
                    name="Dynamic EQ",
                    type=PlayerOptionType.BOOLEAN,
                    value=bool(avr.dynamic_eq),
                )
            )
        for key, value, choices in (
            (OPT_DYNAMIC_VOLUME, avr.dynamic_volume, DYNAMIC_VOLUME_CHOICES),
            (OPT_REFERENCE_LEVEL, avr.reference_level_offset, REFERENCE_LEVEL_CHOICES),
            (OPT_MULTI_EQ, avr.multi_eq, MULTI_EQ_CHOICES),
            (OPT_DIMMER, avr.dimmer, DIMMER_CHOICES),
            (OPT_ECO_MODE, avr.eco_mode, ECO_CHOICES),
        ):
            if value in choices:
                options.append(_select(key, cast("str", value), choices))
        if avr.sleep is not None:
            sleep = 0 if avr.sleep == "OFF" else int(avr.sleep)
            options.append(
                PlayerOption(
                    key=OPT_SLEEP,
                    name="Sleep timer",
                    type=PlayerOptionType.INTEGER,
                    value=sleep,
                    options=[
                        PlayerOptionEntry(
                            key=str(minutes),
                            name="Off" if minutes == 0 else f"{minutes} min",
                            type=PlayerOptionType.INTEGER,
                            value=minutes,
                        )
                        for minutes in sorted({*SLEEP_CHOICES, sleep})
                    ],
                )
            )
        options += self._receiver_setting_options()
        for option in options:
            # the server translates the names only for an option that says whose texts they are
            option.translation_owner = self.translation_owner
        return options

    def _main_zone_options(self) -> list[PlayerOption]:
        """Return power and volume of the main zone, while the player has those of another zone."""
        if self.avr.power is None:
            return []
        options = [
            PlayerOption(
                key=OPT_MAIN_ZONE_POWER,
                name="Main zone on",
                type=PlayerOptionType.BOOLEAN,
                value=self.avr.power == "ON",
            )
        ]
        level = self._shown_level(ZONE_MAIN)
        if self.avr.power == "ON" and level is not None:
            options.append(
                PlayerOption(
                    key=OPT_MAIN_ZONE_VOLUME,
                    name="Main zone volume",
                    type=PlayerOptionType.INTEGER,
                    value=level,
                    min_value=0,
                    max_value=100,
                    step=1,
                )
            )
        return options

    def _receiver_setting_options(self) -> list[PlayerOption]:
        """
        Return the settings of the whole receiver that it reported, as player options.

        Like the receiver settings of Yamaha MusicCast, they show on the receiver's player
        only. The receiver reports most of them over telnet only: without telnet they do
        not show. What it decodes right now is shown, not set.
        """
        avr = self.avr
        soundmode = avr.soundmode
        vol = avr.vol
        options: list[PlayerOption] = []
        if avr.power == "ON" and avr.sound_mode_raw:
            options.append(
                PlayerOption(
                    key=OPT_DECODER,
                    name="Decoder",
                    type=PlayerOptionType.STRING,
                    value=str(avr.sound_mode_raw).title(),
                    read_only=True,
                )
            )
        preset = avr.speaker_preset
        if preset is not None and str(preset) in SPEAKER_PRESET_CHOICES:
            options.append(_select(OPT_SPEAKER_PRESET, str(preset), SPEAKER_PRESET_CHOICES))
        for key, name, value in (
            (OPT_CINEMA_EQ, "Cinema EQ", soundmode.cinema_eq),
            (OPT_CENTER_SPREAD, "Center Spread", soundmode.center_spread),
            (OPT_NEURAL_X, "Neural:X", soundmode.neural_x),
            (OPT_LOUDNESS_MANAGEMENT, "Loudness management", soundmode.loudness_management),
            (OPT_SUBWOOFER, "Subwoofer", vol.subwoofer),
        ):
            if value is not None:
                options.append(
                    PlayerOption(
                        key=key, name=name, type=PlayerOptionType.BOOLEAN, value=bool(value)
                    )
                )
        for key, value, choices in (
            (OPT_DIALOG_ENHANCER, soundmode.dialog_enhancer, DIALOG_ENHANCER_CHOICES),
            (OPT_DIRAC_FILTER, avr.dirac.dirac_filter, DIRAC_FILTER_CHOICES),
            (OPT_HDMI_OUTPUT, avr.hdmi_output, HDMI_OUTPUT_CHOICES),
        ):
            if value in choices:
                options.append(_select(key, cast("str", value), choices))
        for key, name, level in (
            (OPT_LFE, "LFE", vol.lfe),
            (OPT_BASS_SYNC, "Bass Sync", vol.bass_sync),
        ):
            if level is not None:
                options.append(
                    PlayerOption(
                        key=key,
                        name=name,
                        type=PlayerOptionType.INTEGER,
                        value=int(level),
                        min_value=LEVEL_MIN,
                        max_value=0,
                        step=1,
                    )
                )
        return options

    async def _set_zone_volume(self, zone: str, volume_level: int) -> None:
        """
        Set the volume of a zone.

        :param zone: The zone.
        :param volume_level: Music Assistant's level, 0..100.
        """
        avr = self.receiver.zones[zone]
        volume_db = db_from_level(volume_level, self._volume_max_db())
        if zone != ZONE_MAIN or self.receiver.telnet_connected:
            # Zone 2 and 3 take whole dB only and ignore a half step without a word; over
            # telnet the library cuts the half step off
            volume_db = float(round(volume_db))
        self.receiver.volumes_sent[zone] = (volume_level, volume_db, self._volume_max_db())
        await self._command(f"volume {zone}", avr.async_set_volume(volume_db))

    async def _command(self, description: str, command: Any) -> None:
        """
        Run a command on the receiver, then read its state.

        :param description: What the command does, for the error message.
        :param command: The coroutine that sends the command.
        """
        try:
            await command
        except AvrCommandError as err:
            raise PlayerCommandFailed(f"{self.display_name}: {description} failed: {err}") from err
        except (*UNREACHABLE_ERRORS, DenonAvrError) as err:
            raise PlayerCommandFailed(
                f"{self.display_name}: {description} failed, the receiver does not answer: {err}"
            ) from err
        except RuntimeError as err:
            # the HTTP client was closed under the command: the provider unloads
            if not self.receiver.closed:
                raise
            raise PlayerCommandFailed(
                f"{self.display_name}: {description} failed, the connection was closed"
            ) from err
        if not self.receiver.telnet_connected:
            # without telnet nothing tells us the new state: read it back right away
            with contextlib.suppress(*UNREACHABLE_ERRORS):
                await self.receiver.async_update(settings=False)

    def _playback_input(self) -> str | None:
        """Return the input the user picked for playback from Music Assistant, if any."""
        value = self.get_config_value(CONF_PLAYBACK_INPUT, PLAYBACK_INPUT_AUTO)
        if not isinstance(value, str) or value == PLAYBACK_INPUT_AUTO:
            return None
        return value or None

    def _ip_addresses(self, protocol: PlayerProtocol) -> set[str]:
        """Return the IP addresses a protocol knows of its device."""
        addresses = {v for k, v in protocol.identifiers if k == IdentifierType.IP_ADDRESS}
        if protocol.device_info.ip_address:
            addresses.add(protocol.device_info.ip_address)
        return addresses

    def _mac_addresses(self, protocol: PlayerProtocol) -> set[str]:
        """Return the MAC addresses a protocol knows of its device, as they are compared."""
        return {
            normalize_mac_for_matching(value)
            for kind, value in protocol.identifiers
            if kind == IdentifierType.MAC_ADDRESS and is_valid_mac_address(value)
        }

    def _audio_outputs_on_other_players(self) -> list[str]:
        """Return the audio protocols of this receiver's main zone attached to other players."""
        own_macs = self._mac_addresses(self)
        host = self.receiver.host
        if self.player is None:
            return []
        found: list[str] = []
        for player in self.mass.players.iter_players(return_disabled=True):
            if player is self.player:
                continue
            for protocol_id, protocol in player.attached_protocols.items():
                if (
                    player.get_role(protocol_id) != ProtocolRole.AUDIO
                    or protocol.underlying_protocol_id is not None
                    or not (
                        own_macs & self._mac_addresses(protocol)
                        # AirPlay may name the MAC address of another network interface
                        # than the one the receiver answers on: its IP address is the same
                        or host in self._ip_addresses(protocol)
                    )
                ):
                    continue
                zones = {v for k, v in protocol.identifiers if k == IdentifierType.ZONE}
                if zones and MAIN_ZONE not in zones:
                    continue
                found.append(protocol_id)
        return found

    def _zone_stream_input(self) -> str:
        """
        Return the input a second zone plays the network stream on.

        The zone setting wins; else the zone's network input, by its name.

        :raises PlayerCommandFailed: When the zone lists no network input.
        """
        if picked := self._playback_input():
            return picked
        if found := _network_input(self.avr):
            return found
        raise PlayerCommandFailed(
            f"{self.display_name} lists no network input; pick one in the player settings"
        )

    async def _renderer(self) -> DmrDevice:
        """Return the receiver's media renderer, found on first use."""
        if self.receiver.renderer is None:
            raise PlayerCommandFailed(f"{self.display_name}: no media renderer")
        try:
            return await self.receiver.renderer.async_get_device(self._dlna_description_urls())
        except RENDERER_ERRORS as err:
            raise PlayerCommandFailed(
                f"{self.display_name}: the receiver's media renderer does not answer: {err}"
            ) from err

    async def _answering_renderer(self) -> DmrDevice:
        """
        Return the receiver's media renderer once it answered.

        A renderer found earlier may be gone or have moved: it is asked, and searched for
        again when it does not answer.

        :raises PlayerCommandFailed: When no media renderer answers.
        """
        device = await self._renderer()
        try:
            await device.async_update()
        except RENDERER_ERRORS as err:
            if is_unreadable(err):
                return device
            self._forget_renderer()
            device = await self._renderer()
        return device

    async def _awake_renderer(self, find: Callable[[], Awaitable[DmrDevice]]) -> DmrDevice:
        """
        Return the receiver's media renderer, and wake the receiver for it if need be.

        Older receivers run their renderer only while a zone is on, and it takes a while to
        start. Music Assistant switches the zone on just before it plays; a zone that is
        still off is switched on here, and off again if the renderer does not come up.

        :param find: Finds the renderer (_renderer, _answering_renderer).
        :raises PlayerCommandFailed: When no media renderer answers.
        """
        waking = self.receiver.waking
        try:
            return await find()
        except PlayerCommandFailed:
            if not waking:
                raise
        self.logger.debug("%s: waiting for the media renderer to start", self.display_name)
        if switch_on := self.avr.power != "ON":
            await self._command("power on", self.avr.async_power_on())
        give_up = time.monotonic() + RENDERER_WAKE_TIME
        while time.monotonic() < give_up:
            await asyncio.sleep(RENDERER_WAKE_DELAY)
            with contextlib.suppress(PlayerCommandFailed):
                return await self._answering_renderer()
        if switch_on:
            with contextlib.suppress(PlayerCommandFailed):
                await self._command("power off", self.avr.async_power_off())
        raise PlayerCommandFailed(
            f"{self.display_name}: the receiver's media renderer does not answer"
        )

    def _look_after_main_zone(self, was_on: bool, source: str | None, checks: int = 1) -> None:
        """
        Look soon whether the receiver took its main zone along into the music of this zone.

        :param was_on: Whether the main zone was on before the music.
        :param source: The input of the main zone before the music.
        :param checks: Which look this is, up to MAIN_ZONE_CHECKS.
        """
        self.mass.call_later(
            MAIN_ZONE_CHECK_DELAY,
            self._send_main_zone_back,
            was_on,
            source,
            checks,
            task_id=f"{self.protocol_id}_main_zone",
        )

    def _keep_main_zone(self) -> None:
        """Leave the main zone as it is from now on: the user has just switched it."""
        if self.zone == ZONE_MAIN:
            for protocol in self.receiver.protocols.values():
                self.mass.cancel_timer(f"{protocol.protocol_id}_main_zone")

    async def _send_main_zone_back(self, was_on: bool, source: str | None, checks: int) -> None:
        """
        Put the main zone back when the receiver took it along into the music of this zone.

        Receivers from before the AVR-X series (AVR-1912) switch the main zone on, to the
        network input, when their renderer starts. A main zone in the group of this zone, or
        with music of its own, stays; so does every zone when the provider is set to switch none.

        :param was_on: Whether the main zone was on before the music.
        :param source: The input of the main zone before the music.
        :param checks: Which look this is, up to MAIN_ZONE_CHECKS.
        """
        main = self.receiver.zones[ZONE_MAIN]
        protocol = self.receiver.protocols.get(ZONE_MAIN)
        if not self._streaming or not self._switches_zones():
            return
        if not self.receiver.telnet_connected:
            with contextlib.suppress(*UNREACHABLE_ERRORS):
                await self.receiver.async_update(settings=False)
        if ZONE_MAIN in self._grouped or (protocol is not None and protocol.has_music()):
            return
        if not _plays_network(main):
            if checks < MAIN_ZONE_CHECKS:
                self._look_after_main_zone(was_on, source, checks + 1)
            return
        self.logger.info("The main zone came on with the music of %s: put back", self.display_name)
        try:
            if not was_on:
                await self._command("power off Main", main.async_power_off())
            elif source and source in (main.input_func_list or []):
                await self._command(f"select {source} in Main", main.async_set_input_func(source))
        except PlayerCommandFailed as err:
            self.logger.warning("%s", err)
            return
        self._put_back_at = time.monotonic()

    def _music_ended(self) -> None:
        """
        Leave the main zone on from now on if the music ended because it was put back.

        Receivers of 2011 are said to play AirPlay in Zone 2 only while the main zone plays it
        too. Music Assistant starts a dropped stream again, and without this the main zone
        would come on and be put back again and again.
        """
        put_back_at, self._put_back_at = self._put_back_at, None
        if put_back_at is None or time.monotonic() - put_back_at > MAIN_ZONE_NEEDED_WITHIN:
            return
        self.receiver.needs_main_zone = True
        self.logger.info(
            "The music of %s ended without the main zone: the main zone stays on from now on",
            self.display_name,
        )

    async def _renderer_command(self, description: str, method: str) -> None:
        """
        Send a transport command to the receiver's media renderer.

        :param description: What the command does, for the error message.
        :param method: The name of the DmrDevice method to call.
        """
        device = await self._renderer()
        try:
            await getattr(device, method)()
        except RENDERER_ERRORS as err:
            self._forget_renderer()
            raise PlayerCommandFailed(f"{self.display_name}: {description} failed: {err}") from err

    async def _clear_renderer(self, device: DmrDevice) -> None:
        """
        Stop a renderer whose start failed: it may hold the stream, or still start it later.

        The state is read first: the library sends no Stop while the last known state does
        not allow one, and that state is from before the start.

        :param device: The media renderer that did not take the stream.
        """
        with contextlib.suppress(*RENDERER_ERRORS):
            await device.async_update()
        with contextlib.suppress(*RENDERER_ERRORS):
            await device.async_stop()

    def _forget_renderer(self) -> None:
        """Find the renderer again next time: its address or description may have changed."""
        if self.receiver.renderer is not None:
            self.receiver.renderer.forget()

    async def _read_stream_state(self) -> None:
        """Read what the renderer plays; the stream ends when the zone leaves the network input."""
        if self.receiver.renderer is None:
            return
        try:
            device = await self.receiver.renderer.async_get_device()
        except RENDERER_ERRORS:
            self._forget_renderer()
            return
        readable = True
        try:
            await device.async_update()
        except RENDERER_ERRORS as err:
            if not is_unreadable(err):
                self._forget_renderer()
                return
            # the transport state is read first; what plays (the URL) is not known
            self.logger.debug("%s: unreadable title: %s", self.display_name, err)
            readable = False
        state = device.transport_state
        if not _plays_network(self.avr, self.receiver.zones[ZONE_MAIN]):
            # someone switched the zone to another input or off: the stream is not heard.
            # Any network input counts: the receiver may report the stream under another
            # name than the input selected for it (NET, Online Music for HEOS Music).
            self._music_ended()
            self._end_stream()
            return
        uri = device.current_track_uri if readable else None
        if self._stream_url and uri and not uri.startswith(self.mass.streams.base_url):
            # another controller (the HEOS app, Spotify Connect) took the renderer
            self.logger.debug("%s: another controller took the renderer", self.display_name)
            self._end_stream()
            # the queue ends too, or Music Assistant would restart it as a lost stream;
            # the stream is marked ended first, so the stop leaves the renderer alone
            if self.player is not None:
                await self._stop_player(self.player)
            return
        if state == TransportState.PLAYING:
            self._attr_playback_state = PlaybackState.PLAYING
        elif state == TransportState.PAUSED_PLAYBACK:
            self._attr_playback_state = PlaybackState.PAUSED
        elif state in (TransportState.STOPPED, TransportState.NO_MEDIA_PRESENT):
            self._music_ended()
            self._attr_playback_state = PlaybackState.IDLE
        if readable and device.media_position is not None:
            self._attr_elapsed_time = float(device.media_position)
            self._attr_elapsed_time_last_updated = time.time()
        self.update_state()

    async def _switch_off_released(self, zone: str) -> None:
        """
        Switch off a zone taken out of the group, unless it plays music of its own now.

        :param zone: The zone that left the group.
        """
        protocol = self.receiver.protocols.get(zone)
        if zone not in self._released or protocol is None or protocol.has_music():
            return
        if self._announcing() or protocol._announcing():
            # taken out for the announcement only: Music Assistant groups the zone again
            self.mass.call_later(
                RELEASE_DELAY,
                self._switch_off_released,
                zone,
                task_id=f"{self.protocol_id}_release_{zone}",
            )
            return
        await protocol.leave_music()
        self.refresh()

    # --- around an announcement ---

    def _announcing(self) -> bool:
        """Return whether Music Assistant plays an announcement on this player right now."""
        return self.player is not None and bool(
            self.player.extra_data.get(ATTR_ANNOUNCEMENT_IN_PROGRESS)
        )

    def _remember_before_announcement(self) -> None:
        """
        Keep what the announcement on the receiver's player interrupts.

        Music Assistant puts back the volume and the power of the player, and music of its
        own; it knows nothing of the input, nor of the zone that gives up the network stream.
        """
        zone = self._music_zones()[0]
        avr = self.receiver.zones[zone]
        if (
            self._input_before is None
            and avr.power == "ON"
            and avr.input_func
            and not _plays_network(avr, self.receiver.zones[ZONE_MAIN])
        ):
            self._input_before = (zone, avr.input_func)
        self._interrupted_zones += [
            name
            for name, protocol in self.receiver.protocols.items()
            if name != ZONE_MAIN
            and protocol.has_music()
            and protocol.playback_state == PlaybackState.PLAYING
        ]
        self._watch_announcement()

    def _watch_announcement(self) -> None:
        """Look again in a moment whether the announcement is over: no event tells."""
        self.mass.call_later(
            ANNOUNCEMENT_CHECK_INTERVAL,
            self._after_announcement,
            task_id=f"{self.protocol_id}_announcement",
        )

    async def _after_announcement(self) -> None:
        """Put back the input and the music of another zone once the announcement is over."""
        if self._announcing():
            self._watch_announcement()
            return
        input_before, self._input_before = self._input_before, None
        zones, self._interrupted_zones = self._interrupted_zones, []
        self._quiet_for_announcement = False
        if (input_before or zones) and not self.receiver.telnet_connected:
            # the receiver switched to AirPlay by itself: the last poll may not know it yet
            with contextlib.suppress(*UNREACHABLE_ERRORS):
                await self.receiver.async_update(settings=False)
        self.refresh()
        if input_before:
            await self._restore_input(*input_before)
        for zone in zones:
            await self._resume_zone(zone)

    async def _restore_input(self, zone: str, source: str) -> None:
        """
        Switch a zone back to the input it was on before an announcement.

        Only while it is still on the network and nothing plays there: whoever switched the
        zone in the meantime, or started music, wins.

        :param zone: The zone the announcement played in.
        :param source: The input it was on.
        """
        avr = self.receiver.zones.get(zone)
        if (
            avr is None
            or not _plays_network(avr, self.receiver.zones[ZONE_MAIN])
            or self.has_music()
            or self._foreign_group() is not None
        ):
            return
        try:
            await self._command(f"select {source} in {zone}", avr.async_set_input_func(source))
        except PlayerCommandFailed as err:
            self.logger.warning("%s stays on the network input: %s", zone, err)
        self.refresh()

    async def _resume_zone(self, zone: str) -> None:
        """
        Go on with the music of a second zone that an announcement interrupted.

        Not when the zone was switched off or to another input in the meantime, or when
        another zone plays music now: the receiver has one network stream.

        :param zone: The zone whose music gave up the stream.
        """
        protocol = self.receiver.protocols.get(zone)
        if (
            protocol is None
            or protocol.player is None
            or not protocol.hears_network()
            or protocol._other_zone_has_music()
        ):
            return
        queues = self.mass.player_queues
        try:
            with system_auth_context():
                await queues.resume(queues.queue_id_for(protocol.player.player_id))
        except MusicAssistantError as err:
            self.logger.warning("The music in %s did not go on: %s", zone, err)

    async def _take_stream(self) -> None:
        """Take the receiver's one network stream from the other zones, for this zone's music."""
        await self._stop_receiver_music()
        for zone, protocol in list(self.receiver.protocols.items()):
            if zone not in (ZONE_MAIN, self.zone):
                await protocol.give_up_stream()
        await self._others_off_network()
        main = self.receiver.protocols.get(ZONE_MAIN)
        if (
            main is not None
            and self.receiver.renderer_needs_main_zone
            and ZONE_MAIN not in self._grouped
        ):
            await main._remember_main_zone()

    async def _stop_receiver_music(self) -> None:
        """Stop the music of the receiver's player: this zone takes the network stream."""
        main = self.receiver.protocols.get(ZONE_MAIN)
        if main is None or main.player is None or not main.has_music():
            return
        self.logger.debug(
            "%s takes the network stream from %s", self.display_name, main.display_name
        )
        await self._stop_player(main.player)

    async def _stop_player(self, player: Player) -> None:
        """
        Stop the queue of a player of this receiver, as the server: not as the user.

        The user who started music in one zone may have no access to the player of another
        zone; the stop is the provider's, not theirs. A stop that fails is logged: the
        command that led to it goes on.

        :param player: The player to stop.
        """
        try:
            with system_auth_context():
                await self.mass.players.cmd_stop(player.player_id)
        except MusicAssistantError as err:
            self.logger.warning("Could not stop %s: %s", player.name, err)

    def _other_zone_has_music(self) -> bool:
        """Return whether another zone of the receiver plays music from Music Assistant."""
        return any(
            protocol.has_music()
            for zone, protocol in self.receiver.protocols.items()
            if zone != self.zone
        )

    def _end_stream(self) -> None:
        """Mark the stream of this second zone as ended and publish it."""
        self._streaming = False
        self._stream_url = None
        self._attr_playback_state = PlaybackState.IDLE
        self._attr_current_media = None
        self._read_state()
        self.update_state()

    async def _others_off_network(self) -> None:
        """
        Let the other zones that play the network leave the music: this zone plays alone.

        They would hear its stream too, as the receiver has one; zones on another input,
        such as the TV, are not touched.
        """
        if not self._switches_zones():
            return
        for zone, protocol in list(self.receiver.protocols.items()):
            if zone != self.zone and zone not in self._grouped and not protocol._taken_along():
                try:
                    await protocol.leave_music()
                except PlayerCommandFailed as err:
                    self.logger.warning("%s did not leave the music: %s", zone, err)

    def _zone_stream_input_or_none(self) -> str | None:
        """Return the input a second zone streams on, or None if it has none."""
        try:
            return self._zone_stream_input()
        except PlayerCommandFailed:
            return None

    def _listen(self, receiver: DenonReceiver) -> Callable[[], None]:
        """Listen to the zone; the main player to every zone, as its music may play there."""
        zones = list(receiver.zones) if self.zone == ZONE_MAIN else [self.zone]
        removers = [receiver.add_listener(zone, self._on_receiver_changed) for zone in zones]

        def remove() -> None:
            for remover in removers:
                remover()

        return remove

    def _music_zone_choice(self) -> str:
        """Return the zone of the receiver the music plays in."""
        value = self.get_config_value(CONF_MUSIC_ZONE, ZONE_MAIN)
        if value in self.receiver.zones:
            return str(value)
        # a zone no longer controlled, or the former choice "all", falls back to the main zone
        return ZONE_MAIN

    def _music_zones(self, choice: str | None = None) -> list[str]:
        """Return the zones a choice plays in: the chosen zone (playing along is a group)."""
        choice = self._music_zone_choice() if choice is None else choice
        return [choice] if choice in self.receiver.zones else [ZONE_MAIN]

    async def _music_on(self, zone: str, select_input: bool = True) -> None:
        """Switch a zone on and, for music, to the input it plays the music on."""
        avr = self.receiver.zones[zone]
        if zone == ZONE_MAIN or avr.power != "ON":
            await self._command(f"power on {zone}", avr.async_power_on())
        if select_input:
            await self._select_playback_input(zone)

    async def _select_playback_input(self, zone: str) -> None:
        """
        Switch a zone to the input the music of the receiver's player arrives on.

        :param zone: The zone. The main zone takes the input set for playback, or none:
            AirPlay switches it itself. A second zone takes its network input.
        """
        avr = self.receiver.zones[zone]
        wanted = self._playback_input() if zone == ZONE_MAIN else _network_input(avr)
        if wanted and avr.input_func != wanted:
            await self._command(f"select {wanted} in {zone}", avr.async_set_input_func(wanted))

    def _plays_over_airplay(self) -> bool:
        """Return whether the receiver's player plays over AirPlay, or Sendspin, which rides on it."""
        player = self.player
        output = (
            player.attached_protocols.get(player.active_output_protocol or "") if player else None
        )
        return output is not None and output.provider.domain != DLNA_DOMAIN

    def _airplay_needs_main_zone(self, zones: list[str]) -> bool:
        """
        Return whether the main zone plays along although the music is for other zones.

        :param zones: The zones the music plays in.
        """
        return (
            ZONE_MAIN not in zones
            and self.receiver.airplay_needs_main_zone
            and self._plays_over_airplay()
        )

    async def _remember_main_zone(self) -> None:
        """
        Keep what the main zone does before the music of another zone takes it along.

        A main zone on the network keeps what was noted before: the music took it there.
        """
        await self._read_polled_zones()
        main = self.receiver.zones[ZONE_MAIN]
        if main.power != "ON":
            self._main_zone_along, self._main_zone_input = True, None
        elif not _plays_network(main):
            self._main_zone_along, self._main_zone_input = False, main.input_func

    def _forget_main_zone(self) -> None:
        """Leave the main zone as it is from now on: the user wants the music there."""
        self._main_zone_along, self._main_zone_input = False, None

    def _taken_along(self) -> bool:
        """Return whether this is the main zone, and only plays because another zone does."""
        return self._main_zone_along or self._main_zone_input is not None

    async def _give_main_zone_back(self) -> None:
        """
        Switch the main zone off, or to its input, as it was before the music of another zone.

        Only while it still plays the network: whoever switched it meanwhile wins.
        """
        if not self._taken_along():
            return
        await self._read_polled_zones()
        # read after the update: it forgets the input if the user has switched the main zone
        along, source = self._main_zone_along, self._main_zone_input
        self._forget_main_zone()
        main = self.receiver.zones[ZONE_MAIN]
        if along:
            await self._music_off(ZONE_MAIN)
        elif source and _plays_network(main) and source in (main.input_func_list or []):
            await self._command(f"select {source} in Main", main.async_set_input_func(source))

    async def _read_polled_zones(self) -> None:
        """Read the zones now if they are only polled: the last poll may be 10 seconds old."""
        if not self.receiver.telnet_connected:
            with contextlib.suppress(*UNREACHABLE_ERRORS):
                await self.receiver.async_update(settings=False)
            self.refresh()

    async def _let_receiver_start_up(self) -> None:
        """Wait with AirPlay while a receiver that cannot take it yet starts up."""
        wait = AIRPLAY_START_UP_TIME - self.receiver.awake_for
        if wait <= 0 or not self.receiver.airplay_after_start_up or not self._plays_over_airplay():
            return
        self.logger.info(
            "%s has only just come on: AirPlay starts in %.0f seconds", self.display_name, wait
        )
        await asyncio.sleep(wait)

    async def _music_off(self, zone: str) -> None:
        """Switch a zone off, but only while it plays the network: never end a film."""
        avr = self.receiver.zones[zone]
        if _plays_network(avr, self.receiver.zones[ZONE_MAIN]):
            await self._command(f"power off {zone}", avr.async_power_off())

    async def _choose_music_zone(self, choice: str) -> None:
        """Take a new choice of where the music plays; music that plays moves with it."""
        if choice not in self.receiver.zones:
            raise PlayerCommandFailed(f"{self.display_name}: unknown zone {choice}")
        before = self._music_zones()
        # only music from Music Assistant moves: a phone that plays over AirPlay stays
        playing = self.has_music() and any(
            _plays_network(self.receiver.zones[zone], self.receiver.zones[ZONE_MAIN])
            for zone in before
        )
        self.mass.config.set_protocol_value(self.protocol_id, CONF_MUSIC_ZONE, choice)
        after = self._music_zones(choice)
        if ZONE_MAIN in after:
            self._forget_main_zone()
        if playing:
            for zone in after:
                if zone not in before:
                    await self._music_on(zone)
            for zone in before:
                if zone not in after:
                    if zone == ZONE_MAIN and self._airplay_needs_main_zone(after):
                        self._main_zone_along = True
                    elif protocol := self.receiver.protocols.get(zone):
                        await protocol.leave_music()
                    else:
                        await self._music_off(zone)
        self.refresh()

    def _heos_players(self) -> list[Player]:
        """Return the enabled HEOS players of this receiver, found by its IP address."""
        host = self.receiver.host
        found: list[Player] = []
        for player in self.mass.players.iter_players():
            own = player.own_protocol
            if own is None or own.provider.domain != HEOS_DOMAIN:
                continue
            addresses = {v for k, v in own.identifiers if k == IdentifierType.IP_ADDRESS}
            if own.device_info.ip_address == host or host in addresses:
                found.append(player)
        return found

    async def _disable_heos_player_once(self) -> None:
        """
        Switch the receiver's own HEOS player off, once.

        This player plays over AirPlay, DLNA or Sendspin and controls the receiver, so the
        HEOS player would only be a second player of the same receiver. It is switched off
        once, as Denon AVR Plus does in Home Assistant; the user can switch it on again in
        the player settings, and it stays on then. A HEOS player that still carries outputs
        of other providers (the take-over failed) is left alone.
        """
        if self.player is None or self.get_config_value(CONF_HEOS_PLAYER_DISABLED, False):
            return
        players = self._heos_players()
        if not players:
            return
        done = True
        for player in players:
            if any(
                protocol is not player.own_protocol
                for protocol in player.attached_protocols.values()
            ):
                # outputs of the receiver still sit on it: try again once they moved
                done = False
                continue
            try:
                await self.mass.config.save_player_config(player.player_id, {CONF_ENABLED: False})
            except Exception as err:  # noqa: BLE001 - a refused save must not break the protocol
                self.provider.logger.warning(
                    "Could not switch off the HEOS player of %s: %s", self.display_name, err
                )
                done = False
                continue
            self.provider.logger.info(
                "Switched off %s, the HEOS player of %s; switch it on again in its settings "
                "to use HEOS groups",
                player.name,
                self.display_name,
            )
        if done:
            self.mass.config.set_protocol_value(self.protocol_id, CONF_HEOS_PLAYER_DISABLED, True)

    def _dlna_description_urls(self) -> list[str]:
        """Return the description URLs the DLNA provider knows for this receiver."""
        urls: list[str] = []
        for player in self.mass.players.iter_players(return_disabled=True):
            for protocol in player.attached_protocols.values():
                url = getattr(protocol, "description_url", None)
                if (
                    protocol.provider.domain == DLNA_DOMAIN
                    and isinstance(url, str)
                    and self.receiver.host in self._ip_addresses(protocol)
                ):
                    urls.append(url)
        return urls

    def _release_receiver(self) -> None:
        """Stop listening, call off the timers and leave the receiver's zones."""
        self._remove_listener()
        self._remove_listener = _noop
        self._remove_player_listener()
        self._remove_player_listener = _noop
        self.cancel_timers()
        if self.receiver.protocols.get(self.zone) is self:
            del self.receiver.protocols[self.zone]

    def _set_announcement_defaults_once(self, player: Player) -> None:
        """
        Give announcements levels that suit the receiver's volume scale, once.

        Music Assistant's default raises the volume by 85 % of the level: on a scale where
        each step is one decibel, that is some 30 dB at a normal level. Levels the user
        set stay; the user can change these like any other.

        :param player: The player of this zone.
        """
        if self.get_config_value(CONF_ANNOUNCE_DEFAULTS_SET, False):
            return
        config = self.mass.config
        try:
            for key, value in ANNOUNCE_DEFAULTS.items():
                if config.get_player_value(player.player_id, key) is None:
                    config.set_player_value(player.player_id, key, value)
        except KeyError:
            # no config stored for the player yet: next time
            return
        config.set_protocol_value(self.protocol_id, CONF_ANNOUNCE_DEFAULTS_SET, True)
