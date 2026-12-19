# Denon & Marantz AVR for Music Assistant

A [Music Assistant](https://music-assistant.io) player provider that controls Denon and Marantz
AV receivers next to AirPlay playback.

- **Every zone is a player of its own**: power, volume, mute and input of the main zone, Zone 2 and Zone 3; sound mode on the main zone.
- **Sound settings as player options** (and so as Home Assistant entities through the Music
  Assistant integration): tone control with bass and treble, Dynamic EQ, Dynamic Volume,
  reference level offset, MultEQ; with telnet also display dimmer, sleep timer and ECO mode.
- **One player per receiver**: the provider controls, AirPlay (or DLNA) plays, and a Sendspin
  bridge on AirPlay joins the same player. Music Assistant switches the receiver on before it
  plays.
- **HEOS keeps working** as a player of its own. If AirPlay was on the HEOS player before, it
  moves to the receiver's player once, by itself.
- **Works next to Home Assistant**: it talks HTTP, which takes any number of clients. Telnet,
  which most receivers allow only one client on, is an opt-in setting.

How it fits into Music Assistant is in
[the provider's README](music_assistant/providers/denon_avr/README.md).

## Layout

The folders mirror [music-assistant/server](https://github.com/music-assistant/server), so the
provider can go upstream as it is:

| Path | What |
|---|---|
| `music_assistant/providers/denon_avr/` | the provider |
| `tests/providers/denon_avr/` | its tests, on the server's scenario harness |
| `MA_SERVER_REF` | the server commit it was last tested against |
| `scripts/link_into_ma.sh` | copies (or symlinks) both into a server checkout |
| `scripts/run_test_server.sh` | starts a test server with the provider, for a test at the receivers |

## Develop and test

```bash
git clone https://github.com/music-assistant/server.git ma-server
git -C ma-server checkout "$(cat MA_SERVER_REF)"
scripts/link_into_ma.sh ma-server --symlink
cd ma-server && scripts/setup.sh && source .venv/bin/activate
pytest tests/providers/denon_avr
```

## Try it on real receivers

`scripts/run_test_server.sh` sets up its own server copy and data folder (beside an existing
Music Assistant, which it does not touch) and loads the provider straight from this repository
as one of its own providers. It needs only curl: uv, Python 3.14, the AirPlay sender and, on macOS, FFmpeg are
fetched into the test folder. No Homebrew, git or admin rights.

```bash
bash scripts/run_test_server.sh     # server in ~/ma-denon-test
```

While the repository is private, download it through the browser (Code, Download ZIP) instead of
cloning it.

Open `http://localhost:8095`, finish the setup, and add "Denon & Marantz AVR" (and
AirPlay, HEOS) under Settings, Providers.

## Library

Receiver communication uses [denonavr](https://github.com/ol-iver/denonavr) (MIT), the library
Home Assistant's own Denon integration uses.
