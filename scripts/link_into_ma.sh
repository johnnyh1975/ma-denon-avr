#!/usr/bin/env bash
# Copy the provider and its tests into a checkout of music-assistant/server, so that the
# server's own tools (tests, ruff, mypy, pre-commit checks, the dev server) run on them.
# Usage: scripts/link_into_ma.sh /path/to/music-assistant-server [--symlink]
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
ma="${1:?path to a music-assistant/server checkout}"
mode="${2:-}"
# this repository's folder, and where the server keeps it
for pair in denon_avr:music_assistant/providers/denon_avr \
            tests/providers/denon_avr:tests/providers/denon_avr; do
  ours="${pair%%:*}"
  theirs="${pair#*:}"
  rm -rf "${ma:?}/${theirs}"
  if [[ "$mode" == "--symlink" ]]; then
    ln -s "${here}/${ours}" "${ma}/${theirs}"
  else
    cp -r "${here}/${ours}" "${ma}/${theirs}"
  fi
done
echo "Provider and tests are in ${ma}. Tested against server commit $(cat "${here}/MA_SERVER_REF")."
