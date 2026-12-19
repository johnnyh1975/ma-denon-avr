---
title: Denon & Marantz AVR
---

# Denon & Marantz AVR <img src="/assets/icons/denon-avr-icon.svg" alt="Preview image" style="width: 70px; float: right;" loading="lazy" />

Music Assistant has support for [Denon](https://www.denon.com/) and [Marantz](https://www.marantz.com/) AV receivers. The provider controls the receiver itself, zone by zone: power, volume, mute, input, sound mode and sound settings. The audio reaches the receiver over its own AirPlay or DLNA renderer, or over a Sendspin bridge on AirPlay.

!!! note
    This provider is currently in `beta`. For the main zone it does not stream audio itself: Music Assistant controls the receiver natively while the audio goes over a linked playback protocol (see [Audio playback](#audio-playback) below).

## Features

- Denon and Marantz receivers are auto detected by Music Assistant
- One player per zone: the receiver, and Zone 2 and Zone 3 as players of their own
- Native control of power, volume, mute and input of every zone, and of the sound mode of the main zone
- Sound settings of the main zone as player options: tone control with bass and treble, Dynamic EQ, Dynamic Volume, Reference Level Offset, MultEQ, and (with telnet) dimmer, sleep timer and ECO mode
- **Music plays in**: choose whether music from Music Assistant plays in the main zone, Zone 2 or Zone 3 (to let more zones play along, group them). Power, volume and mute of the receiver's player follow that choice, so music can play in Zone 2 while the TV keeps playing in the main zone
- Zone 2 and Zone 3 can also play by themselves, over the receiver's media renderer
- The volume shown is the receiver's own scale, the same number as on its display
- Turning the player off only switches off zones that still play music from the network, so it never ends a film

## Configuration

1. In Music Assistant, go to **Settings → Players → Player support**, click **Add player support** and select `Denon & Marantz AVR`.
2. Make sure `AirPlay` is added as well: it carries the audio to the main zone.
3. Your receivers will be discovered automatically and will appear in the player list, usually within a minute.

If a receiver does not appear, work through the [discovery checklist](/faq/networking/#checklist-my-players-are-not-being-discovered), or add its IP address in the provider settings.

## Audio playback

The receiver's AirPlay (and DLNA) output is linked to the receiver's player automatically, so playing to the receiver uses AirPlay while volume, power and the zone come from this provider. Music Assistant switches the receiver on before it plays; the receiver selects its network input by itself.

The receiver plays one network stream at a time. With **Music plays in** set to Zone 2, playing to the receiver switches Zone 2 on and to its network input, and the volume slider sets Zone 2. A zone's own player sends its stream to the receiver's media renderer instead; that also ends anything else the receiver played from the network.

If the receiver is already in Music Assistant through the `HEOS` provider, nothing changes by itself. To use this provider's player instead, open its settings and use "Take over from the HEOS player": the receiver's AirPlay output moves to this player and the HEOS player is switched off. Switch it on again in its settings if you use HEOS groups.

## Settings

In addition to the [Player Support Settings](/settings/player-provider/) when setting up this provider the following settings are available:

- <b>Find receivers on the network.</b> Search the network for receivers (SSDP). On by default
- <b>Receivers by IP address.</b> Add receivers by IP address when auto discovery does not work on your network
- <b>Additional zones.</b> Which zones besides the main zone get a player: Zone 2 and Zone 3 by default. A zone the receiver does not have is left out
- <b>Instant updates over telnet.</b> Advanced, off by default. Telnet reports changes at once, but most receivers accept only one telnet connection, which Home Assistant or another app often holds. Without it the provider reads the receiver over HTTP every 10 seconds

In addition to the [Individual Player Settings](/settings/individual-player/), the receiver's players have the following settings:

- <b>Input to select when Music Assistant starts playback.</b> For the main zone, only needed if your receiver does not switch to AirPlay by itself. For Zone 2 and Zone 3, the input the zone plays music on; automatic picks the zone's network input
- <b>Move AirPlay and DLNA of this receiver here.</b> Links the receiver's AirPlay and DLNA outputs to this player again, for example after they were moved away

## Known Issues / Notes

- Receivers whose port 80 redirects to HTTPS (for example AVR-S750H, AVR-S660H, AVR-X1700H, DRA-800H) are not supported yet.
- Dimmer, sleep timer and ECO mode are only shown with telnet enabled, because the receiver reports them only there.
