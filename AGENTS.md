# Working on Denon & Marantz AVR for Music Assistant

For people and coding agents alike. This is a community player provider for
[Music Assistant](https://music-assistant.io). It controls Denon and Marantz
receivers, zone by zone; the audio goes over the receiver's AirPlay, DLNA or
media renderer.

This page has the rules. How the parts fit together, with a diagram, and
where a change belongs is in `ARCHITECTURE.md`; how to contribute is in
`CONTRIBUTING.md`. The rule itself is written here; the other two may sum
it up.

## Layout

| What | Where |
|---|---|
| The provider, as the community catalog installs it | `denon_avr/` |
| How it behaves, in detail | `denon_avr/README.md` |
| The receiver library, a copy with two changes | `denon_avr/_vendor/`, its README says which |
| Its texts (English source) and translations | `denon_avr/strings.json`, `denon_avr/translations/` |
| Tests | `tests/providers/denon_avr/` |
| Recorded receivers for tests, and how to serve them | `tests/providers/denon_avr/fixtures/`, `recordings.py` beside it |
| The server commit it is tested against | `MA_SERVER_REF`, and the same in `.github/workflows/ci.yml` |
| Tools: into a server checkout, a test server | `scripts/` |
| Release notes, one file per version | `release-notes/` |
| The pictures of the docs | `docs/images/` |
| How to report a vulnerability, what the provider talks to | `SECURITY.md`, `disclosure.yaml` |

## Before you open a pull request

The tests run inside a checkout of the Music Assistant server.
`CONTRIBUTING.md` has the commands. The CI runs them against the commit in
`MA_SERVER_REF` and against the server's dev branch, with the server's own
checks and those of the community catalog.

## Rules

1. **Every fix comes with a test that fails without it.** Run the test with
   the fix reverted and say in the pull request that it failed. What a
   value from the receiver means is expected as the receiver (a recording, a
   report) or its documentation says; everything else, such as discovery and
   grouping, as it is meant to behave. Never copy an expectation from a run
   of the code.
2. **Tests start at the receiver.** Prefer what a receiver really sent.
   The denonavr project has recordings of many models in its `tests/xml`
   (MIT). A test with made-up answers says so, and why.
3. **Zero, missing and unknown are three things.** `None` means that the
   receiver has not reported it. Ask `is None`, not `if value:` or
   `value or 0`, where 0, False or an empty text can be a real value.
4. **One rule, one place.** What a value means is decided in one function.
   If a second place needs the rule, it calls the first.
5. **Never restructure and fix in the same pull request.** A move of code
   changes no behaviour, and a fix is small enough to read.
6. **Music never ends a film.** By itself, the provider switches a zone off
   or moves it only while that zone still plays from the network. What the
   user asks for is done: switching a zone off, or starting music in it. A
   change near this has a test for a zone on
   the TV.
7. **The event loop does not wait.** Blocking work goes in a thread. A
   background task catches what it can expect, such as an unreachable
   receiver.
8. **`denon_avr/_vendor/` stays a copy.** A fix goes to denonavr first. A
   change here is described in its README, with the upstream pull request.
9. **No private data**, not in code, tests, logs or docs: no real address,
   MAC, serial number or account. Use placeholders such as `192.0.2.x` and
   `aa:bb:cc:dd:ee:ff`.
10. **Protocol facts say where they come from**: a receiver, with its model,
    or a document. What is not confirmed says so. No texts or images copied
    from Denon or Marantz apps or manuals.
11. **Texts go in `strings.json` and every file in `translations/`.**
12. **Comments say why the code is as it is today**, history is in Git.
13. **Docs say how things are now.** Behaviour goes in `denon_avr/README.md`,
    what users need in `README.md`.
14. **Large modules take on no new topics.** A new topic gets a module of its own
    (`ARCHITECTURE.md`, "Size"). Do not split one only because it is long.
15. **Leave releases to the maintainer**: no release and no tag.
16. **Nothing goes to `main` directly**, no release notes or docs either: a
    branch, a pull request, a squash merge.
17. **Short in the settings, complete in the docs.** The description of a
    setting says what it does in one sentence, up to about 15 words in English.
    What would surprise the user stays, such as "switches the HEOS player off".
    The details go in `denon_avr/README.md`. Longer descriptions from before are
    shortened when they are changed anyway.
18. **A message says first what to do, then why.** An error names the next step.
19. **What takes something over says so first.** A setting that changes another
    player, or several things at once, says what changes and how to go back.
20. **Show a new or changed setting before it is merged**: pictures of it in
    Music Assistant in the pull request, at phone width, light and dark, with
    example data.

## Pull requests

Say which receiver you tested on, or that you ran the tests only, and whether
a coding assistant helped. Both are fine; the maintainer reviews either way.
