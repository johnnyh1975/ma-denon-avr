# Denon & Marantz AVR provider

Controls Denon and Marantz AV receivers from Music Assistant: power, volume, mute, input and sound
mode of each zone, and the sound settings of the main zone as player options. Music Assistant
plays to the receiver over the receiver's own AirPlay (preferred) or DLNA renderer, or over a
Sendspin bridge that rides on AirPlay. Zone 2 and Zone 3 can also play a stream themselves, over
the receiver's media renderer (see "Music in other zones").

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
| this provider, zone 2/3 | native, stands for its zone | a player of its own (power, volume, input, playback) |
| HEOS | native, stands for the receiver | a player of its own (switched off only on request) |

The main zone is a `CONTROL` protocol: the receiver's player plays over its AirPlay or DLNA
output. Zone 2 and Zone 3 have no audio protocol of their own; as control protocols their players
would count as unreachable and take no command, so they attach as `NATIVE` protocols. They are
shown by default; a zone the receiver does not have reports no power state
and is left out.

`default_output_protocol_domain` is `airplay`, so playback goes over AirPlay unless the user picks
another output. Volume, mute and power go to this protocol, so the receiver's own level is the
player's level, also while AirPlay plays.

## Music in other zones

The receiver plays one network stream at a time (AirPlay, DLNA and HEOS share it). Zone 2 can play
it alone while the main zone stays on the TV (tested with the HEOS app on an AVR-X2600H). The
provider follows the same rule as the Home Assistant integration Denon AVR Plus, so both behave
alike:

- **Music plays in** (an option of the receiver's player, offered with more than one zone): the
  main zone, Zone 2 or Zone 3. The choice is stored and kept after a restart. To let more zones
  play along, group them with the receiver's player (see below).
- **Power** of the receiver's player stands for the chosen zone. On switches it on; for
  playback a second zone is also switched to its network input (HEOS Music, Online Music or NET).
  Off switches it off only while it still plays the network, so music never ends a film.
  - Receivers of 2011 (`AIRPLAY_NEEDS_MAIN_ZONE`) play AirPlay in another zone only while the main
    zone plays it too, says an owners' FAQ (avsforum.com, thread 1550945). An AVR-1912 switches its
    main zone on for it by itself. Off then switches that zone off as well, if it was off before the
    music and still plays the network. If it was on another input, such as the TV, off switches it
    back there, unless it was switched meanwhile. Only off does this: when the music just stops, the
    main zone stays on the network input.
  - An AVR-1912 (`AIRPLAY_AFTER_START_UP`) gets 20 seconds to start up before AirPlay starts. With
    AirPlay 2 seconds after it was switched on, it took the stream, left it after 6 seconds
    (`device-prevent-playback=1`) and then answered every sender with RTSP 453 until it was cut from
    the mains. The same start worked another time, so this does not always happen. Why the receiver
    leaves the stream is not known; the 20 seconds are an estimate. With them, six starts of six
    worked there.
- **Volume** and **mute** follow the chosen zone, not the main zone that AirPlay would set.
- While the choice is not the main zone, that zone has no player that controls it. The options
  **Main zone on** and **Main zone volume** (`_main_zone_options`) do, next to "Music plays in". The
  volume has the scale of the player's own volume and shows only while the main zone is on. Switching
  the main zone here is the user's own choice: off is sent whatever it plays, and the provider does
  not undo it when the music ends.
- Changing the choice while music plays moves the music: the new zone starts it, the old one
  stops it if it still plays the network. On receivers of 2011 the main zone stays on, as it plays along there.

A zone's own player can also play by itself: it switches the zone on and to its network input and
sends the stream to the receiver's UPnP media renderer (`renderer.py`, found through the DLNA
provider or an SSDP search). Tested on an AVR-X2600H: Zone 2 plays alone, the main zone stays on
the TV.

Receivers from before the AVR-X series switch the main zone on, to the network input, when the
renderer starts. The provider puts it back a few seconds later. An AVR-1912
(`RENDERER_NEEDS_MAIN_ZONE`) then drops the music, so there the main zone stays on and plays along.
Other receivers are treated the same once their music has ended that way. A main zone that only
plays along is not shown in the group of the zone, and off gives it back what it did before: off,
or its input.

The DLNA provider watches the same renderer for the receiver's player. While a zone streams, it
sees that stream too; as long as DLNA is not what the receiver's player plays over, this changes
nothing there (tested). If the receiver's player plays over DLNA, the rule below applies: the zone
stops the receiver's player before it takes the renderer, and the other way round.

As there is one stream, the last start wins, and the provider tells Music Assistant so:

- Music on the receiver's player ends the stream of a zone that played its own; that zone's queue
  ends instead of being restarted as a lost stream.
- Music on a zone's own player stops the receiver's player, or the music of the other second zone,
  first.

A second zone that hears the receiver's music (switched to its network input by hand, on the
receiver or in another app) shows in Music Assistant as **synced** to the receiver's player: the
same music, and play, pause and next go to the receiver's queue. Grouping the zone with the
receiver's player in Music Assistant does the same from the other side: the zone is switched on
and to its network input. Ungrouping switches it off a moment later, but only while it still
plays the network. Taking the receiver's player itself out of the group hands the music to the
zone (Music Assistant moves the queue): the zone plays on over the renderer and the main zone goes
off if it played the network. A zone's own playback switches off the other zones on the network,
as they would hear its stream too, unless they are grouped with it.

Bluetooth, USB, Spotify Connect and internet radio count as sources of their own, not as the
network stream: a zone on them is never switched off or grouped as Music Assistant's music. The
provider reports such inputs (and TV, Phono and the like) as the player's source and trusts them.
The main zone's protocol is a control protocol, which reports no playback state of its own, so
Music Assistant can not see a takeover there by itself: when the zone of the receiver's player goes
from a network input to another input while that player plays Music Assistant's music by itself,
the provider stops the player's queue (only that change counts, so music that starts while the TV
still plays goes on). As a member of another player's group, the player leaves that group on the
same change, and the music of the others plays on. A
second zone on an input of its own reports that input as playing, so Music Assistant treats it as a
takeover, does not power the zone off as idle, and ends the zone's queue. When another app (the
HEOS app, Spotify Connect) takes the renderer that a zone streams to, the provider sees another URI
there (one that is not on Music Assistant's stream server) and ends the zone's queue without
stopping the app.

An announcement to a second zone plays over the renderer like other media, but it neither stops
the receiver's player nor switches other zones off; while another zone plays music from Music
Assistant it is refused, as it would take that zone's stream and Music Assistant restores only the
announced zone afterwards.

An announcement on the receiver's player does take the stream. Music Assistant puts back the volume,
the power and the music of that player; the provider puts back the rest once the announcement is
over (`_after_announcement`): the input the zone was on, if it is still on the network, and the
music of a second zone, if nobody switched that zone or started other music. A zone that Music
Assistant takes out of a group for the clip is not switched off meanwhile.

A second zone on "Source" plays what the main zone plays: while that is the network, it shows
synced to the receiver's player too.

Settings per zone, in the section "Zones playing together" (offered with more than one zone),
modelled on Yamaha MusicCast:

- **When this zone stops playing along**: switch off (default), switch to an input (only inputs
  that do not use the network are offered), or do nothing. Used when a zone is taken out of a
  group, when another zone starts music of its own, and when "Music plays in" moves away. Only a
  zone that is still on the network input is touched.
- **When the receiver's player starts other music** (Zone 2/3, advanced): play along (default,
  the zone shows grouped) or stop playing along as set above.
- **Sample rate** (Zone 2/3), as for DLNA players: the zones stream to the renderer.
- **Playback quality** (Zone 2/3) starts at "Lossless, compressed" (FLAC): receivers with HEOS end
  an endless WAV stream after 2 GiB, some three hours of music at 44.1 kHz/16 bit
  ([support#7635](https://github.com/music-assistant/support/issues/7635)). For who picks WAV, the
  zones of a receiver with HEOS ask for a header they do not stop at (`default_playback_quirks`; on
  2.11.3 `requires_zero_wav_data_size`), on servers that know it.

Pause in a second zone stops its stream and resumes it where it was (`stops_on_pause`): a paused
UPnP stream would stall.

Volume: 0..100 in Music Assistant is -80 dB up to the "Volume at 100" of the zone (advanced,
0 dB by default, up to +18 dB), in steps of 0.5 dB (whole dB in Zone 2/3, and over telnet). While a
zone is at the volume last sent to it, the level that was asked for is shown: read back from the
coarser steps it could be one off, and volume up or down would stick. A volume above it, set
on the receiver itself, shows as 100. To cap the volume further, use Music Assistant's own
"Maximum volume" setting of the player; it also clamps changes made on the receiver's knob.

Switching the main zone on while Zone 2 plays: if the main zone is on its network input it hears
Zone 2's music and shows synced to it, and play on the receiver's player goes to Zone 2.

It works the other way round as well: while Zone 2 plays its own music, grouping the receiver's
player with Zone 2 (or switching the main zone to its network input by hand) lets the main zone
hear Zone 2's music, and the receiver's player shows as synced to Zone 2.
The zones chosen in "Music plays in" are part of the receiver's player itself and are not shown as
synced.

## HEOS

HEOS and this provider both stand for the receiver and rank the same (`NATIVE_PRIORITY`), so the
controller never puts them on one player. In an install that had HEOS before this provider,
AirPlay and DLNA of the receiver already sit on the HEOS player. Nothing changes by itself, so
users of the HEOS provider are not surprised. The action "Take over from the HEOS player" in the
player settings moves AirPlay and DLNA to this player with the public `unlink_protocol` and
`merge_players` commands (a Sendspin bridge on AirPlay moves along), and then switches the
receiver's HEOS player (found by its IP address) off once, as it would only be a second player of
the same receiver. If HEOS finds the receiver later, it is switched off then. Other HEOS devices
are not touched, and a HEOS player that still carries outputs of other providers is left alone.
Whoever uses HEOS groups switches the player on again in its settings; it stays on then.

## Connection: HTTP, not telnet

The provider stays on HTTP because most receivers allow only one telnet connection, which Home
Assistant (or Denon AVR Plus) usually holds. All reads and commands go over the receiver's HTTP interface (`denonavr`: AppCommand.xml on
2016 and later models, the status XML before), which takes any number of clients. One read covers
every zone and notifies all zone protocols. Telnet pushes changes at once, but most receivers take
only one telnet client, which Home Assistant often holds. So telnet is an advanced, opt-in setting;
without it, or while it is not connected, the receiver's player polls every 10 seconds for all zones, with
it every 60; a second zone polls only the renderer while it plays music of its own, every 10 seconds
either way. A receiver that does not answer is asked every 30 seconds. The slow sound
settings (tone control, Audyssey) are read on every sixth poll only, and right after a command
that changes them; a command reads the zones back, not the settings.

Some settings are only known over telnet (dimmer, sleep timer, ECO mode): their options appear
once telnet reported them. Tone control and the Audyssey settings are read over HTTP.

Settings of the whole receiver show on the receiver's player only, as Yamaha MusicCast does:
speaker preset, Cinema EQ, Center Spread, Dialog Enhancer, Neural:X, loudness management,
subwoofer, LFE and Bass Sync (-10..0 dB), Dirac Live filter and HDMI output. `denonavr` learns them
over telnet, so each shows once the receiver reported it. The decoder the receiver uses right now
(`sound_mode_raw`, such as Dolby Atmos or Multi Ch In) is a read-only option while the receiver is
on.

"Switch zones automatically" on the receiver's player (advanced, on by default) is the safety line
for receivers that behave differently: off, `leave_music` and the switching off of other zones on
the network do nothing, so the provider never switches a zone by itself.

All receivers share one `httpx.AsyncClient`, made in a worker thread when the provider starts and
closed when it unloads: without it, `denonavr` makes a new client, and loads the SSL certificates
in the event loop, for every request. The SSDP search runs in a worker thread with an event loop of
its own, as it reads the network adapters and makes its own client. A zone the receiver does not
have (it reports no power) is dropped after the first read: it is neither polled nor offered.

## Lifecycle

A zone protocol joins its receiver (listeners, the list of zones that share the stream) in
`on_attach` and leaves it in `on_detach`, so a zone player that is switched off takes no part in
the music of the others, and a provider reload leaves nothing behind. A discovery registers every
zone of a known receiver that has no protocol and is wanted again, so a zone player switched on
again comes back without a reload. The same receiver under two addresses (a host name and its IP)
keeps the connection that works; a receiver at a new address takes over its protocols once the old
one no longer answers. A discovery that runs while the provider unloads sets nothing up and does
not reschedule itself. A host name in the settings is resolved first, as AirPlay, DLNA and the
renderer are matched by IP address. A receiver that answers without its description (it is still
booting) is asked again three times, 30 seconds apart, before it is taken without a serial number:
the serial number is in the ids of its players.

Stops the provider gives other players of the receiver (the last start wins the stream) run as the
server, not as the user who pressed play, and a failed stop is logged without breaking the command
that led to it. On first attach each zone player gets announcement levels for the receiver's dB
scale (relative +8, 38 to 81); values the user set stay.

## Power and input for playback

Music Assistant switches the zone on through this protocol before it plays. The receiver selects
AirPlay or the network input by itself when a stream arrives. For a receiver that does not, the
zone setting "Input for playback" names an input: it is selected when playback starts
(`prepare_play_media`, for a zone that is on; the power on that follows, for one in standby), never
on a power on by hand. A zone that is on a network input already stays there.

A network input (AirPlay, NET, HEOS Music, ...) is never reported as the active source, so Music
Assistant does not read its own AirPlay stream as another app taking over. Other inputs (TV,
Phono, ...) are reported.

## Discovery

SSDP (`denonavr.async_discover`) plus the IP addresses in the settings, at load and every five
minutes. A receiver that is off or away is tried again then. The protocol id is made of the
receiver's serial number (else its MAC address, else its host) and the zone.
