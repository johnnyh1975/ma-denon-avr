"""Constants for the Denon & Marantz AVR provider."""

from __future__ import annotations

from typing import Final

from music_assistant.constants import (
    CONF_ANNOUNCE_VOLUME,
    CONF_ANNOUNCE_VOLUME_MAX,
    CONF_ANNOUNCE_VOLUME_MIN,
    CONF_ANNOUNCE_VOLUME_STRATEGY,
)

DOMAIN: Final = "denon_avr"

# provider config
CONF_MANUAL_IPS: Final = "manual_discovery_ip_addresses"
CONF_SSDP_DISCOVERY: Final = "ssdp_discovery"
CONF_USE_TELNET: Final = "use_telnet"
CONF_EXTRA_ZONES: Final = "extra_zones"

# player config
CONF_PLAYBACK_INPUT: Final = "playback_input"
PLAYBACK_INPUT_AUTO: Final = "__auto__"
ACTION_TAKE_OVER_OUTPUTS: Final = "take_over_outputs"
# stored on the protocol once the outputs were taken over by themselves, so that a user who
# moves them back later is not overruled
CONF_OUTPUTS_TAKEN_OVER: Final = "outputs_taken_over"
# the receiver's own HEOS player is switched off once, after its outputs moved here
CONF_HEOS_PLAYER_DISABLED: Final = "heos_player_disabled"
# stored once the announcement levels for the receiver's volume scale were set
CONF_ANNOUNCE_DEFAULTS_SET: Final = "announce_defaults_set"
# announcement levels on the default volume scale (100 is 0 dB, one step 0.8 dB): some
# 6 dB louder than the music, never below -50 dB or above -15 dB
ANNOUNCE_DEFAULTS: Final[dict[str, str | int]] = {
    CONF_ANNOUNCE_VOLUME_STRATEGY: "relative",
    CONF_ANNOUNCE_VOLUME: 8,
    CONF_ANNOUNCE_VOLUME_MIN: 38,
    CONF_ANNOUNCE_VOLUME_MAX: 81,
}
# the receiver volume in dB that Music Assistant's 100 stands for: 0 dB (reference level)
# by default, up to the receiver's +18 dB
CONF_VOLUME_MAX_DB: Final = "volume_max_db"
VOLUME_MAX_DB_DEFAULT: Final = 0
VOLUME_MAX_DB_LIMIT: Final = 18
HEOS_DOMAIN: Final = "heos"
# the input that only receivers with HEOS list, in lower case
HEOS_INPUT: Final = "heos music"
DLNA_DOMAIN: Final = "dlna"
# where the receiver's one network stream plays: the main zone or one of the others
CONF_MUSIC_ZONE: Final = "music_zone"
# a zone taken out of the group goes off after this many seconds, unless it plays on
RELEASE_DELAY: Final = 8

# zone names as the denonavr library spells them
ZONE_MAIN: Final = "Main"
ZONE_2: Final = "Zone2"
ZONE_3: Final = "Zone3"
EXTRA_ZONES: Final = (ZONE_2, ZONE_3)

# the zone as Music Assistant matches it: the main zone is where AirPlay and DLNA play
ZONE_IDENTIFIERS: Final = {ZONE_2: "zone2", ZONE_3: "zone3"}

# Denon's volume scale: 0..98 on the display is -80 dB..+18 dB, 80 is 0 dB
VOLUME_OFFSET_DB: Final = 80.0

# HTTP poll interval while telnet does not push changes, and with telnet as a safety net
POLL_INTERVAL: Final = 10
POLL_INTERVAL_TELNET: Final = 60
# while the receiver does not answer: each try holds up the polls of the other players
POLL_INTERVAL_OFFLINE: Final = 30
# how often a running announcement is checked for its end
ANNOUNCEMENT_CHECK_INTERVAL: Final = 1
# the sound settings (tone control, Audyssey) are slow to read: every this many polls only
SETTINGS_POLL_EVERY: Final = 6
# how often receivers that could not be reached are tried again
REDISCOVERY_INTERVAL: Final = 300
# and sooner in the first minutes: a receiver that was busy or asleep while the server
# started must not be missing for the whole interval
REDISCOVERY_FIRST_DELAYS: Final = (30, 60, 120)
# a receiver that is still booting answers without its description: how often and how soon
# it is asked again before it is taken as it is
DESCRIPTION_RETRIES: Final = 3
DESCRIPTION_RETRY_DELAY: Final = 30
# how long a discovery waits for the SSDP search before it goes on with the manual addresses
SSDP_TIMEOUT: Final = 20

# older receivers (AVR-1912) run their media renderer only while a zone is on: how long after
# the first zone came on it may still be starting, and how long and how often it is asked
WAKING_TIME: Final = 60
RENDERER_WAKE_TIME: Final = 40
RENDERER_WAKE_DELAY: Final = 3
# receivers from before the AVR-X series also switch the main zone on, to the network input,
# when the renderer starts: how often and how soon the main zone is looked at after music
# started in a second zone alone
MAIN_ZONE_CHECKS: Final = 3
MAIN_ZONE_CHECK_DELAY: Final = 3
# music that ends this soon (in seconds) after the main zone was put back ended because of it
MAIN_ZONE_NEEDED_WITHIN: Final = 15
# these receivers play AirPlay in another zone only while the main zone plays it too, says an
# owners' FAQ (avsforum.com, thread 1550945); an AVR-1912 switches its main zone on for it
AIRPLAY_NEEDS_MAIN_ZONE: Final = ("1912", "2112", "2312", "3311", "3312", "4311", "991")
# these receivers play the stream of their media renderer in Zone 2 only along with the main
# zone: an AVR-1912 dropped it a second after the main zone was put back (issue 19)
RENDERER_NEEDS_MAIN_ZONE: Final = ("1912",)
# AirPlay that starts while these receivers still start up can hang: an AVR-1912 took it 2
# seconds after it was switched on, left it 6 seconds later, and then refused every sender
# (RTSP 453) until it was cut from the mains (issue 19)
AIRPLAY_AFTER_START_UP: Final = ("1912",)
# how long the receiver is given, in seconds after its first zone came on; an estimate: a start
# after 24 worked
AIRPLAY_START_UP_TIME: Final = 20

# inputs over which a stream arrives from the network: Music Assistant's own audio paths
# (AirPlay, DLNA, Sendspin via AirPlay) land on one of these, so they are no foreign source.
# Bluetooth, USB, Spotify Connect and internet radio are sources of their own: reported as
# such, and never switched off or grouped as Music Assistant's music
NETWORK_INPUTS: Final = frozenset(
    {
        "airplay",
        "heos music",
        "media server",
        "net",
        "net/usb",
        "network",
        "online music",
        "server",
    }
)

# what a zone does when it leaves the music: taken out of a group, or another zone plays alone
CONF_LEAVE_ACTION: Final = "leave_action"
LEAVE_OFF: Final = "off"
LEAVE_INPUT: Final = "input"
LEAVE_KEEP: Final = "keep"
CONF_LEAVE_INPUT: Final = "leave_input"
# what a second zone does when the receiver's player takes the network stream from it
CONF_ON_TAKEN_OVER: Final = "on_taken_over"
# on the receiver's player: whether the provider switches zones off or to another input
# by itself (when a zone leaves the music, or another zone starts music of its own)
CONF_SWITCH_ZONES: Final = "switch_zones"
TAKEN_OVER_LISTEN: Final = "listen"
TAKEN_OVER_LEAVE: Final = "leave"

# the input of a second zone that plays whatever the main zone plays
ZONE_FOLLOWS_MAIN: Final = "source"

# the inputs a second zone plays the receiver's network stream on, most specific first
ZONE_STREAM_INPUTS: Final = (
    "heos music",
    "online music",
    "net",
    "network",
    "media server",
    "server",
    "net/usb",
)

# player option keys
OPT_TONE_CONTROL: Final = "tone_control"
OPT_BASS: Final = "bass"
OPT_TREBLE: Final = "treble"
OPT_DYNAMIC_EQ: Final = "dynamic_eq"
OPT_DYNAMIC_VOLUME: Final = "dynamic_volume"
OPT_REFERENCE_LEVEL: Final = "reference_level_offset"
OPT_MULTI_EQ: Final = "multi_eq"
OPT_DIMMER: Final = "dimmer"
OPT_SLEEP: Final = "sleep"
OPT_ECO_MODE: Final = "eco_mode"
OPT_MUSIC_ZONE: Final = "music_zone"
# the main zone's own controls, while the player's power and volume are those of another zone
OPT_MAIN_ZONE_POWER: Final = "main_zone_power"
OPT_MAIN_ZONE_VOLUME: Final = "main_zone_volume"
# settings of the whole receiver, shown on the receiver's player (telnet reports them)
OPT_SPEAKER_PRESET: Final = "speaker_preset"
OPT_CINEMA_EQ: Final = "cinema_eq"
OPT_CENTER_SPREAD: Final = "center_spread"
OPT_NEURAL_X: Final = "neural_x"
OPT_LOUDNESS_MANAGEMENT: Final = "loudness_management"
OPT_DIALOG_ENHANCER: Final = "dialog_enhancer"
OPT_SUBWOOFER: Final = "subwoofer"
OPT_LFE: Final = "lfe"
OPT_BASS_SYNC: Final = "bass_sync"
OPT_DIRAC_FILTER: Final = "dirac_filter"
OPT_HDMI_OUTPUT: Final = "hdmi_output"
# shown only: what the receiver decodes right now (Dolby Atmos, DTS:X, Multi Ch In, ...)
OPT_DECODER: Final = "decoder"

# the sleep timer values the receiver offers in its menu, in minutes (0 = off)
SLEEP_CHOICES: Final = (0, 15, 30, 60, 90)
