# Denon & Marantz AVR provider

Controls Denon and Marantz AV receivers from Music Assistant: power, volume, mute, input and sound
mode of each zone, and the sound settings of the main zone as player options. It plays no audio
itself. Music Assistant plays to the receiver over the receiver's own AirPlay (preferred) or DLNA
renderer, or over a Sendspin bridge that rides on AirPlay.

## One player per zone

Every zone is one `DenonZonePlayer`. It reports the receiver's
IP address, its MAC address (which the players controller also resolves by ARP) and its zone
(`main`, `zone2`, `zone3`). The players controller puts the protocols of the receiver on the
player of its main zone, because AirPlay and DLNA report no zone:

| Protocol | Role | Lands on |
|---|---|---|
| this provider, main zone | control, stands for the receiver | the receiver's player |
| AirPlay, DLNA | audio | the main zone's player (matched by MAC) |
| Sendspin bridge | audio, rides on AirPlay | the player of the AirPlay receiver |
| this provider, zone 2/3 | native, stands for its zone | a player of its own (power, volume, input) |
| HEOS | native, stands for the receiver | a player of its own |

The main zone is a `CONTROL` protocol: the receiver's player plays over its AirPlay or DLNA
output. Zone 2 and Zone 3 have no audio protocol of their own; as control protocols their players
would count as unreachable and take no command, so they attach as `NATIVE` protocols without
`PLAY_MEDIA`. They are shown by default; a zone the receiver does not have reports no power state
and is left out.

`default_output_protocol_domain` is `airplay`, so playback goes over AirPlay unless the user picks
another output. Volume, mute and power go to this protocol, so the receiver's own level is the
player's level, also while AirPlay plays.

## HEOS

HEOS and this provider both stand for the receiver and rank the same (`NATIVE_PRIORITY`), so the
controller never puts them on one player. HEOS keeps its own player and keeps working, for example
in HEOS groups. In an install that had HEOS before this provider, AirPlay and DLNA of the receiver
already sit on the HEOS player. Once, 20 seconds after the main zone is attached for the first
time, the protocol moves them to its own player with the public `unlink_protocol` and
`merge_players` commands; a Sendspin bridge on AirPlay moves along. It stores that it did, so an
output the user moves back stays there. The action "Move AirPlay and DLNA of this receiver here"
in the player settings does the same on demand.

## Connection

All reads and commands go over the receiver's HTTP interface (`denonavr`: AppCommand.xml on
2016 and later models, the status XML before), which takes any number of clients. One read covers
every zone and notifies all zone protocols. Telnet pushes changes at once, but most receivers take
only one telnet client, which Home Assistant often holds. So telnet is an advanced, opt-in setting;
without it, or while it is not connected, each zone polls every 10 seconds, with it every 60.

Some settings are only known over telnet (dimmer, sleep timer, ECO mode): their options appear
once telnet reported them. Tone control and the Audyssey settings are read over HTTP.

## Power and input for playback

Music Assistant switches the zone on through this protocol before it plays. The receiver selects
AirPlay or the network input by itself when a stream arrives. For a receiver that does not, the
zone setting "Input to select when Music Assistant starts playback" names an input: it is selected
only on a power on for playback (`prepare_play_media`), never on a power on by hand.

A network input (AirPlay, NET, HEOS Music, ...) is never reported as the active source, so Music
Assistant does not read its own AirPlay stream as another app taking over. Other inputs (TV,
Phono, ...) are reported.

## Discovery

SSDP (`denonavr.async_discover`) plus the IP addresses in the settings, at load and every five
minutes. A receiver that is off or away is tried again then. The protocol id is made of the
receiver's serial number (else its MAC address, else its host) and the zone.
