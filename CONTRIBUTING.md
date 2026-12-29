# Contributing to Denon & Marantz AVR for Music Assistant

Bug reports, receiver tests, and pull requests are welcome.

| I want to | Do this |
|---|---|
| report a problem | Look into [known issues](README.md#known-issues) first, then [open an issue](https://github.com/johnnyh1975/ma-denon-avr/issues) |
| report a problem in Home Assistant | That is [Denon AVR Plus](https://github.com/johnnyh1975/ha_denonavr_plus), a project of its own |
| say how my receiver works | [Open an issue](https://github.com/johnnyh1975/ma-denon-avr/issues) with the model, the version, and what you tried |
| report a vulnerability | Privately, as [SECURITY.md](SECURITY.md) says |
| change the code | Follow [Change the code](#change-the-code) |

## Change the code

| Page | What it settles |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | How it is built, with a diagram, and where a change belongs |
| [AGENTS.md](AGENTS.md) | The rules for code, tests, texts, and docs, for people and coding agents alike |

1. **Talk about it first** if it is larger than a fix: open an issue.
2. **Work on a branch**, one topic per pull request. Never restructure and fix in the same one.
3. **Write the test** that fails without your change. Start from what a receiver really sent.
4. **Run the tests** as below.
5. **Open the pull request** and fill in the template. The maintainer reviews and squash-merges it.

### Change a text or a setting

Many read them on a phone, and only once. [AGENTS.md](AGENTS.md) has the rules (11 and 17 to 20), in short:

- **A setting:** one sentence on what it does. The details go in [denon_avr/README.md](denon_avr/README.md).
- **An error:** first what to do, then why.
- **Something that changes another player:** say what changes, and how to go back.
- **The pull request:** pictures of the setting at phone width, light and dark, with example data.

## Run the tests

The tests use the scenario harness of the server's own test suite, so they run inside a checkout of
[music-assistant/server](https://github.com/music-assistant/server):

```bash
git clone https://github.com/music-assistant/server.git ma-server
git -C ma-server checkout "$(cat MA_SERVER_REF)"
scripts/link_into_ma.sh ma-server --symlink
cd ma-server && scripts/setup.sh && source .venv/bin/activate
pytest tests/providers/denon_avr
```

CI also runs the checks of the community catalog on every push, and once a week against the
server's dev branch. CodeQL scans the provider and the workflows; Dependabot keeps the pinned
actions current.

## Try it on real receivers

`scripts/run_test_server.sh` sets up its own server copy and data folder (beside an existing Music
Assistant, which it does not touch) and loads the provider straight from this repository. It needs
only curl: uv, Python 3.14, the AirPlay sender and, on macOS, FFmpeg are fetched into the test
folder. No Homebrew, git or admin rights.

```bash
bash scripts/run_test_server.sh     # server in ~/ma-denon-test
```

Open `http://localhost:8095`, finish the setup, and add "Denon & Marantz AVR" (and AirPlay, HEOS)
under Settings, Providers.

## Release (maintainer)

1. Add `release-notes/vX.Y.Z.md` through a pull request: its text becomes the release body, which the marketplace
   shows as "What's new".
2. Actions tab → **Release** → **Run workflow** → enter the tag (`v0.1.0`). The workflow checks the
   tag, runs the full CI (catalog checks included) as a gate, and creates the release and its tag
   on the tested commit. A tag such as `v0.2.0b1` becomes a pre-release, which the catalog does
   not offer.
