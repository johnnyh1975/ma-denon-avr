# Shipped libraries

## denonavr 1.3.3

| | |
|---|---|
| Upstream | https://github.com/ol-iver/denonavr |
| Version | 1.3.3 (the release on PyPI) |
| Commit | `bc8127bc758b80d9dd615d3a8d96e1a49f3f8444` (tag `1.3.3`) |
| Patch | `ssdp.py` from [pull request 412](https://github.com/ol-iver/denonavr/pull/412) (`netifaces` → `ifaddr`), open upstream; `input.py`: one line for an empty status line, see below |
| Goal | Delete this folder and require `denonavr==x.y.z` as soon as a release contains the pull requests 412 and 451 |

[denonavr](https://github.com/ol-iver/denonavr), MIT licence (see `denonavr/LICENSE`), copied
unchanged from tag `1.3.3` except for two changes. The first: `ssdp.py` reads the network interfaces with
`ifaddr` instead of `netifaces`, exactly as
[pull request 412](https://github.com/ol-iver/denonavr/pull/412) does.

Why: `netifaces` has no wheels for Python 3.14, and the community catalog of Music Assistant
installs wheels only, so `denonavr==1.3.3` cannot be a requirement of this provider.

The second is one line in `input.py`, `_async_update_media_data`: `self._netaudio_state` is `None`
when the receiver answers with an empty first line on its network input, as an AVR-1912 does, and
`None.startswith` then ended every update of the receiver. It is read as an empty text now, as
proposed upstream in [pull request 451](https://github.com/ol-iver/denonavr/pull/451).

When a release of denonavr includes both: delete this folder, put `denonavr==<that
version>` back into the requirements in `manifest.json` (instead of the requirements of denonavr
listed there), and import `denonavr` again instead of `._vendor.denonavr`.

Linters and type checks leave this folder out: `scripts/link_into_ma.sh` adds the same mypy
override for it to a server checkout that the server has for its own vendored code.
