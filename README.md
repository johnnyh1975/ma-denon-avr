# Denon & Marantz AVR for Music Assistant

A community player provider for [Music Assistant](https://music-assistant.io) that controls Denon
and Marantz AV receivers, zone by zone, while the audio goes over the receiver's own AirPlay or
DLNA renderer (or a Sendspin bridge on AirPlay).

## Features

- **One player per zone**: the receiver (main zone), and Zone 2 and Zone 3 as players of their own,
  each with power, volume, mute and input; sound mode on the main zone.
- **Music plays in**: an option of the receiver's player. Choose the main zone, Zone 2 or Zone 3;
  power, volume and mute follow that zone. Music can play in Zone 2 while the TV keeps playing in
  the main zone, and the volume slider sets Zone 2, not the main zone that AirPlay would set.
  The main zone keeps a power switch and a volume of its own in the player's options
  ([how to set this up](#tv-in-the-main-zone-synced-music-in-zone-2)).
- **Zones play together as groups**: group Zone 2 with the receiver's player to hear the same
  music there, ungroup it to stop. The receiver has one network stream, so the zones share it; the
  last player to start wins it.
- **Zone 2 and Zone 3 can play by themselves**, over the receiver's media renderer.
- **AirPlay or full quality**: the receiver's player plays over AirPlay by default, so it joins
  groups with HomePods and other AirPlay speakers without a gap. For lossless up to 192 kHz/24 bit
  when it plays alone, add the DLNA player provider and pick DLNA as the player's preferred output
  (player settings, "Preferred output protocol"). In a group, Music Assistant then switches to a
  protocol all members share (AirPlay, or Sendspin), which takes a few seconds.
- **Sound settings as player options**: tone control with bass and treble, Dynamic EQ, Dynamic
  Volume, reference level offset, MultEQ; with telnet also display dimmer, sleep timer and ECO
  mode.
- **Receiver settings as player options** (on the receiver's player, with telnet): speaker preset,
  Cinema EQ, Center Spread, Dialog Enhancer, Neural:X, loudness management, subwoofer, LFE and
  Bass Sync levels, Dirac Live filter, HDMI output. A setting shows once the receiver reports it.
  The current decoder (for example Dolby Atmos) is shown as information.
- **Never ends a film**: switching a player off only switches off zones that still play music
  from the network. The other way round, switching the receiver to the TV while its player plays
  Music Assistant's music by itself ends that queue; as a member of another player's group it
  leaves the group and the others play on. A zone on the TV or another input of its own shows as
  playing that input.
- **No +18 dB by accident**: 100 in Music Assistant is the reference level, 0 dB (80 on the
  receiver's display), and 0 is -80 dB. The advanced player setting "Volume at 100" raises that up
  to the receiver's +18 dB. A volume set louder on the receiver itself shows as 100.
- **Announcements at a sensible level**: the receiver's volume scale is in decibels, so Music
  Assistant's default (85 % louder) would be far too loud. Each zone player starts with
  announcements 8 steps (some 6 dB) above the music, between 38 (-50 dB) and 81 (-15 dB); change
  it in the player's announcement settings. After an announcement on the receiver's player, the
  receiver goes back to the TV or the input it was on, and music that Zone 2 or Zone 3 played by
  itself goes on.
- **Works next to Home Assistant**: it talks HTTP, which takes any number of clients. Telnet is an
  opt-in setting.

## Install

1. In Music Assistant, open the **Marketplace**, enable the community catalog (admin only) and
   install **Denon & Marantz AVR**.
2. Make sure the **AirPlay** player provider is added as well: it carries the audio to the main
   zone. Add **DLNA** too for full quality (see Features).
3. Receivers are found on the network and appear in the player list, usually within a minute. If a
   receiver does not appear, add its IP address in the provider settings.

### If you use the HEOS provider

Nothing changes by itself. The receiver's HEOS player stays and keeps playing, and the receiver
shows up twice in the player list: the HEOS player, and this provider's player, greyed out as not
available. That is expected: the receiver's AirPlay and DLNA output are still on the HEOS player,
so this one has nothing to play through.

To use this provider's player instead, open the settings of the greyed-out player and use **Take
over from the HEOS player**: the receiver's AirPlay and DLNA output move to this player and the
HEOS player is switched off. Automations that use the HEOS player need the new player then. Switch
the HEOS player on again in its settings if you use HEOS groups; it stays on then.

## TV in the main zone, synced music in Zone 2

The TV plays in the living room, and the speakers on Zone 2 play the same music as the other rooms,
in step with AirPlay or Sendspin players. AirPlay belongs to the receiver's own player, so use that
one, not the player of Zone 2:

1. Open the options of the receiver's player and set **Music plays in** to **Zone 2**. Power, volume
   and mute of this player are those of Zone 2 from now on.
2. Group this player with the others, or add it to a sync group.
3. If its name is misleading now, rename it in its settings, for example to "Patio".

The main zone stays on the TV. Its power and volume are in the same options then: **Main zone on** and
**Main zone volume**. To hear the music there too, switch the receiver to its network input (for
example HEOS Music), on the receiver or with its remote.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/main-zone-options-dark.png">
  <img src="docs/images/main-zone-options-light.png" width="390" alt="The options of the receiver's player with Music plays in set to Zone 2: Main zone on and Main zone volume">
</picture>

The player of Zone 2 is for music in Zone 2 alone. It plays over the receiver's media renderer, which
cannot play in step with other rooms. The receiver takes one stream at a time, so the two players
cannot play different music.

Receivers of 2011 cannot do this: they play AirPlay in Zone 2 only together with the main zone.

## Settings

Provider settings:

- **Find receivers on the network**: search with SSDP. On by default.
- **Receivers by IP address**: for receivers that are not found on their own. A host name works too.
- **Additional zones**: which zones besides the main zone get a player. Zone 2 and Zone 3 by
  default; a zone the receiver does not have is left out.
- **Instant updates over telnet** (advanced): telnet reports changes at once, but many receivers
  take only one telnet connection, which Home Assistant often holds. Without it the provider reads
  the receiver over HTTP every 10 seconds.

Player settings, under **Receiver**:

- **Input for playback**: the input a zone switches to when Music Assistant starts playback, unless
  it is on a network input already. Automatic is right for most receivers.
- **Take over from the HEOS player**: see above.

Player settings of each zone, under **Zones playing together** (on receivers with more than one
zone):

- **Switch zones automatically** (receiver's player, advanced): on by default. Off, the provider
  never switches a zone off or to another input by itself; grouping and power still work.

- **When this zone stops playing along**: switch off, switch to an input, or do nothing. Only a zone
  still on the network input is touched. This also applies to the main zone, for example when
  Zone 2 starts music of its own: the receiver has one network stream, so the main zone would hear
  it too.
- **When the receiver's player starts other music** (Zone 2 and Zone 3): play along, or stop
  playing along.

## Known issues

- Receivers whose port 80 redirects to HTTPS (for example AVR-S750H, AVR-S660H, AVR-X1700H,
  DRA-800H) are not supported yet.
- Dimmer, sleep timer and ECO mode are shown only with telnet, because the receiver reports them
  only there.
- Switching the receiver's player off while the main zone plays the TV or another input of its own
  leaves the receiver on, on purpose: music never ends a film.
- The receiver plays AirPlay from a phone, Spotify Connect and Music Assistant on the same network
  input and does not say which is which. A zone that starts music of its own switches the other
  zones on that input off (or as set above), whoever plays there.
- Receivers of 2011 (AVR-1912, AVR-2112CI, AVR-2312CI, AVR-3312CI, and AVR-3311CI, AVR-4311CI)
  play AirPlay in Zone 2 only while the main zone plays it too,
  [an owners' FAQ](https://www.avsforum.com/threads/denon-2011-and-2012-avr-faq-setup-and-troubleshooting-guide.1550945/)
  says. An AVR-1912 switches its main zone on for it: mute the main zone to hear Zone 2 alone.
  If the main zone plays the TV, it changes to the network input and the TV sound stops. Off in
  Music Assistant gives the main zone its input back.
- On an AVR-1912, play music in Zone 2 on the receiver's player, with **Music plays in** set to
  Zone 2. Zone 2's own player uses the receiver's media renderer, which often does not answer there.
- An AVR-1912 can hang when AirPlay starts while it still starts up: it then refuses every AirPlay
  sender until it is cut from the mains for a few minutes. From standby, music starts about 20
  seconds later there, to avoid this.
- An announcement to Zone 2 or Zone 3 while another zone plays music from Music Assistant is
  refused: it would take the receiver's one network stream. Announce on the receiver's player: the
  music pauses for it and goes on afterwards.
- On Music Assistant 2.11.2, 2.12.0b2 and older, music without a break in Zone 2 or Zone 3 can stop
  after two to three hours with the playback quality "Lossless, uncompressed": several devices with
  HEOS end such a stream [after 2 GiB](https://github.com/music-assistant/support/issues/7635). The
  default is "Lossless, compressed"; in version 0.2.0 and older, set it yourself.

Tested on an AVR-X2600H (with HEOS) and an AVR-X2000 (without HEOS). Questions and problems:
[issues](https://github.com/johnnyh1975/ma-denon-avr/issues).

## Develop

How it is built, with a diagram, is in [ARCHITECTURE.md](ARCHITECTURE.md); how it behaves in detail is in
[the provider's README](denon_avr/README.md).

| Path | What |
|---|---|
| `denon_avr/` | the provider, as the community catalog installs it |
| `denon_avr/translations/` | texts in other languages (English is in `strings.json`) |
| `tests/providers/denon_avr/` | its tests, on the server's scenario harness |
| `MA_SERVER_REF` | the server commit it was last tested against |
| `scripts/link_into_ma.sh` | copies (or symlinks) provider and tests into a server checkout |
| `scripts/run_test_server.sh` | starts a test server with the provider, for a test at the receivers |

How to contribute, run the tests, try it on a receiver and release it is in [CONTRIBUTING.md](CONTRIBUTING.md),
the rules are in [AGENTS.md](AGENTS.md).

## Library

Receiver communication uses [denonavr](https://github.com/ol-iver/denonavr) (MIT), the library Home
Assistant's own Denon integration uses. Version 1.3.3 ships in `denon_avr/_vendor/` with two changes:
`ifaddr` instead of `netifaces`, which has no wheels for Python 3.14 (denonavr's pull request 412),
and one line for an empty status line of older receivers (pull request 451). Once a denonavr release
has both, the provider uses the package again; `denon_avr/_vendor/README.md` says how.

## Licence

MIT, see [LICENSE](LICENSE).
