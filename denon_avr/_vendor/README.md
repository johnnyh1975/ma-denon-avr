# Shipped libraries

## denonavr 1.3.3

[denonavr](https://github.com/ol-iver/denonavr), MIT licence (see `denonavr/LICENSE`), copied
unchanged from tag `1.3.3` except for one change: `ssdp.py` reads the network interfaces with
`ifaddr` instead of `netifaces`, exactly as
[pull request 412](https://github.com/ol-iver/denonavr/pull/412) does.

Why: `netifaces` has no wheels for Python 3.14, and the community catalog of Music Assistant
installs wheels only, so `denonavr==1.3.3` cannot be a requirement of this provider.

When a release of denonavr includes pull request 412: delete this folder, put `denonavr==<that
version>` back into the requirements in `manifest.json` (instead of the requirements of denonavr
listed there), and import `denonavr` again instead of `._vendor.denonavr`.

Linters and type checks leave this folder out: `scripts/link_into_ma.sh` adds the same mypy
override for it to a server checkout that the server has for its own vendored code.
