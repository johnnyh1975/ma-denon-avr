"""
The control protocol of one zone of a Denon or Marantz AV receiver.

The protocol controls the zone (power, volume, mute, input, sound mode and the sound
settings as player options) but carries no audio: Music Assistant plays to the receiver
over AirPlay (preferred), DLNA or a protocol that rides on one of them, such as Sendspin.
The players controller puts these protocols of the receiver on one player, matched by
the receiver's MAC address; see README.md of this provider.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any, cast

from denonavr.exceptions import AvrCommandError, DenonAvrError
from music_assistant_models.config_entries import (
    ConfigActionResult,
    ConfigEntry,
    ConfigValueOption,
)
from music_assistant_models.enums import (
    ConfigEntryType,
    IdentifierType,
    PlayerFeature,
    ProtocolRole,
)
from music_assistant_models.errors import PlayerCommandFailed
from music_assistant_models.player import (
    DeviceInfo,
    PlayerOption,
    PlayerOptionEntry,
    PlayerOptionType,
    PlayerOptionValueType,
    PlayerSoundMode,
    PlayerSource,
)

from music_assistant.constants import MAIN_ZONE
from music_assistant.helpers.util import is_valid_mac_address, normalize_mac_for_matching
from music_assistant.models.player_protocol import PlayerProtocol

from .constants import (
    ACTION_TAKE_OVER_OUTPUTS,
    CONF_OUTPUTS_TAKEN_OVER,
    CONF_PLAYBACK_INPUT,
    NETWORK_INPUTS,
    OPT_BASS,
    OPT_DIMMER,
    OPT_DYNAMIC_EQ,
    OPT_DYNAMIC_VOLUME,
    OPT_ECO_MODE,
    OPT_MULTI_EQ,
    OPT_REFERENCE_LEVEL,
    OPT_SLEEP,
    OPT_TONE_CONTROL,
    OPT_TREBLE,
    PLAYBACK_INPUT_AUTO,
    POLL_INTERVAL,
    POLL_INTERVAL_TELNET,
    SLEEP_CHOICES,
    TAKE_OVER_DELAY,
    VOLUME_MAX_LEVEL,
    ZONE_IDENTIFIERS,
    ZONE_MAIN,
)
from .receiver import UNREACHABLE_ERRORS, db_from_level, level_from_db

if TYPE_CHECKING:
    from denonavr import DenonAVR

    from music_assistant.models.player import Player

    from .provider import DenonAvrProvider
    from .receiver import DenonReceiver

# the receiver's choices for the select options, as the denonavr library names them
DYNAMIC_VOLUME_CHOICES = ("Off", "Light", "Medium", "Heavy")
REFERENCE_LEVEL_CHOICES = ("0dB", "+5dB", "+10dB", "+15dB")
MULTI_EQ_CHOICES = ("Off", "Flat", "L/R Bypass", "Reference")
DIMMER_CHOICES = ("Off", "Dark", "Dim", "Bright")
ECO_CHOICES = ("Off", "On", "Auto")

# bass and treble: the library counts 0..12, the receiver shows -6..+6 dB
TONE_OFFSET = 6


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
        self._remove_listener = receiver.add_listener(zone, self._on_receiver_changed)
        self._playback_pending = False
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
        if is_main:
            features |= {PlayerFeature.SELECT_SOUND_MODE, PlayerFeature.OPTIONS}
        self._attr_supported_features = features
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
        """Poll over HTTP; with telnet only now and then, as a safety net."""
        return True

    @property
    def poll_interval(self) -> int:
        """Return the poll interval: short without telnet, long with it."""
        return POLL_INTERVAL_TELNET if self.receiver.telnet_connected else POLL_INTERVAL

    @property
    def default_output_protocol_domain(self) -> str | None:
        """Play over AirPlay by default: every network receiver of these brands has it."""
        return "airplay"

    async def get_config_entries(self) -> list[ConfigEntry]:
        """Return the settings of this zone."""
        inputs = list(self.avr.input_func_list or [])
        return [
            ConfigEntry(
                key=CONF_PLAYBACK_INPUT,
                type=ConfigEntryType.STRING,
                default_value=PLAYBACK_INPUT_AUTO,
                required=False,
                options=[
                    ConfigValueOption(title=PLAYBACK_INPUT_AUTO, value=PLAYBACK_INPUT_AUTO),
                    *(ConfigValueOption(title=f"{source}", value=source) for source in inputs),
                ],
            ),
            *(
                [
                    ConfigEntry(
                        key=ACTION_TAKE_OVER_OUTPUTS,
                        type=ConfigEntryType.ACTION,
                        action=ACTION_TAKE_OVER_OUTPUTS,
                    )
                ]
                if self.zone == ZONE_MAIN
                else []
            ),
        ]

    async def handle_config_action(
        self, action: str
    ) -> list[ConfigEntry] | ConfigActionResult | None:
        """Move the receiver's AirPlay and DLNA outputs from another player to this one."""
        if action != ACTION_TAKE_OVER_OUTPUTS:
            return await super().handle_config_action(action)
        moved = await self.take_over_audio_outputs()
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
        """Read the state of the receiver over HTTP."""
        with contextlib.suppress(*UNREACHABLE_ERRORS):
            await self.receiver.async_update()

    def attach_receiver(self, receiver: DenonReceiver) -> None:
        """
        Take the new connection of a receiver that was away and came back.

        :param receiver: The receiver object that replaces the old one.
        """
        self._remove_listener()
        self.receiver = receiver
        self._remove_listener = receiver.add_listener(self.zone, self._on_receiver_changed)
        self.refresh()

    def refresh(self) -> None:
        """Re-read the state of the zone from the receiver object and publish it."""
        self._read_state()
        if self.player is not None:
            self.update_state()

    # --- commands ---

    @contextlib.asynccontextmanager
    async def prepare_play_media(self) -> AsyncIterator[None]:
        """Mark that the power on that may follow is for playback from Music Assistant."""
        self._playback_pending = True
        try:
            yield
        finally:
            self._playback_pending = False

    async def power(self, powered: bool) -> None:
        """Switch the zone on or to standby."""
        if powered:
            await self._command("power on", self.avr.async_power_on())
            playback_input = self._playback_input()
            if self._playback_pending and playback_input:
                await self._command(
                    f"select {playback_input}", self.avr.async_set_input_func(playback_input)
                )
        else:
            await self._command("power off", self.avr.async_power_off())

    async def volume_set(self, volume_level: int) -> None:
        """Set the volume of the zone (0..100 is the receiver's 0..98 scale)."""
        volume_db = db_from_level(volume_level, VOLUME_MAX_LEVEL)
        await self._command("volume", self.avr.async_set_volume(volume_db))

    async def volume_mute(self, muted: bool) -> None:
        """Mute or unmute the zone."""
        await self._command("mute", self.avr.async_mute(muted))

    async def select_source(self, source: str) -> None:
        """Switch the zone to an input."""
        await self._command(f"select {source}", self.avr.async_set_input_func(source))

    async def select_sound_mode(self, sound_mode: str) -> None:
        """Select a sound mode of the main zone."""
        await self._command(f"sound mode {sound_mode}", self.avr.async_set_sound_mode(sound_mode))

    async def set_option(self, option_key: str, option_value: PlayerOptionValueType) -> None:
        """Change a sound setting of the receiver."""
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
            case "sleep":
                minutes = int(cast("int", option_value))
                command = avr.async_sleep("OFF" if minutes <= 0 else min(minutes, 119))
            case _:
                raise PlayerCommandFailed(f"{self.display_name}: unknown option {option_key}")
        await self._command(description, command)
        # the receiver needs a moment for tone control and Audyssey; read them back
        if not self.receiver.telnet_connected:
            with contextlib.suppress(*UNREACHABLE_ERRORS, DenonAvrError):
                await self.receiver.avr.async_update_tonecontrol()
            self.refresh()

    # --- the receiver plays nothing itself: playback goes over its audio protocols ---

    async def play(self) -> None:
        """Do nothing: the audio protocol of the receiver plays."""

    async def stop(self) -> None:
        """Do nothing: the audio protocol of the receiver plays."""

    # --- lifecycle ---

    async def on_attach(self, player: Player) -> None:
        """Publish the state the receiver had when it was found."""
        await super().on_attach(player)
        self.refresh()
        if self.zone == ZONE_MAIN and not self.get_config_value(CONF_OUTPUTS_TAKEN_OVER, False):
            self.mass.call_later(
                TAKE_OVER_DELAY,
                self._take_over_once,
                task_id=f"{self.protocol_id}_take_over_outputs",
            )

    async def on_remove(self) -> None:
        """Stop listening to the receiver when the protocol is removed for good."""
        self._remove_listener()
        await super().on_remove()

    def _on_receiver_changed(self) -> None:
        """Telnet reported a change of this zone: the library already applied it."""
        self._read_state()
        if self.player is not None:
            self.update_state()

    def _read_state(self) -> None:
        """Copy the state the denonavr library holds into the reported values."""
        avr = self.avr
        self._attr_powered = None if avr.power is None else avr.power == "ON"
        self._attr_volume_level = level_from_db(avr.volume)
        self._attr_volume_muted = avr.muted
        self._attr_source_list = [
            PlayerSource(id=source, name=source, passive=False, is_input=True)
            for source in avr.input_func_list or []
        ]
        # a network input is how Music Assistant's own audio arrives: never report it as a
        # foreign source, or MA would read its own AirPlay stream as a takeover
        current = avr.input_func
        if current and current.lower() not in NETWORK_INPUTS:
            self._attr_active_source = current
        else:
            self._attr_active_source = None
        if self.zone == ZONE_MAIN:
            self._attr_sound_mode_list = [
                PlayerSoundMode(id=mode, name=mode) for mode in avr.sound_mode_list or []
            ]
            self._attr_active_sound_mode = avr.sound_mode
            self._attr_options = self._build_options()

    def _build_options(self) -> list[PlayerOption]:
        """Return the sound settings the receiver reported, as player options."""
        avr = self.avr
        options: list[PlayerOption] = []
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
        return options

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
        if not self.receiver.telnet_connected:
            # without telnet nothing tells us the new state: read it back right away
            with contextlib.suppress(*UNREACHABLE_ERRORS):
                await self.receiver.async_update()

    def _playback_input(self) -> str | None:
        """Return the input the user picked for playback from Music Assistant, if any."""
        value = self.get_config_value(CONF_PLAYBACK_INPUT, PLAYBACK_INPUT_AUTO)
        if not isinstance(value, str) or value == PLAYBACK_INPUT_AUTO:
            return None
        return value or None

    async def _take_over_once(self) -> None:
        """Take the outputs over by themselves once, the first time the receiver is found."""
        if self.player is None:
            return
        try:
            await self.take_over_audio_outputs()
        except Exception as err:  # noqa: BLE001 - a refused merge must not break the protocol
            self.provider.logger.warning(
                "Could not move the AirPlay output of %s to its player: %s. Merge the "
                "players by hand in the player settings.",
                self.display_name,
                err,
            )
        self.mass.config.set_protocol_value(self.protocol_id, CONF_OUTPUTS_TAKEN_OVER, True)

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
        if not own_macs or self.player is None:
            return []
        found: list[str] = []
        for player in self.mass.players.iter_players(return_disabled=True):
            if player is self.player:
                continue
            for protocol_id, protocol in player.attached_protocols.items():
                if (
                    player.get_role(protocol_id) != ProtocolRole.AUDIO
                    or protocol.underlying_protocol_id is not None
                    or not own_macs & self._mac_addresses(protocol)
                ):
                    continue
                zones = {v for k, v in protocol.identifiers if k == IdentifierType.ZONE}
                if zones and MAIN_ZONE not in zones:
                    continue
                found.append(protocol_id)
        return found
