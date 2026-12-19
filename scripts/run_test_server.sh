#!/usr/bin/env bash
# Start a Music Assistant server with this provider, for a test at the receivers.
#
# It sets up its own checkout of music-assistant/server (the commit in MA_SERVER_REF), with
# its own data folder, so it runs beside an existing Music Assistant without touching it.
# The server loads the provider straight from this repository (dev mode,
# --dev-providers-dir), so a `git pull` here is enough to test a newer state.
#
# Needs: git, uv (https://docs.astral.sh/uv/), FFmpeg 8 or later on the PATH, and a computer
# in the receivers' network (Linux or macOS; the first run downloads about 1 GB, PyTorch included).
# Usage: scripts/run_test_server.sh [folder for the test server, default ~/ma-denon-test]
# Then open http://<this computer>:8095 and finish the setup there.
set -euo pipefail
if ! ffmpeg -version 2>/dev/null | head -n1 | grep -Eq 'ffmpeg version n?([89]|[1-9][0-9])\.'; then
  echo "Music Assistant needs FFmpeg 8 or later on the PATH" >&2
  exit 1
fi
here="$(cd "$(dirname "$0")/.." && pwd)"
base="${1:-$HOME/ma-denon-test}"
ref="$(cat "${here}/MA_SERVER_REF")"
server="${base}/server"

mkdir -p "${base}"
if [[ ! -d "${server}/.git" ]]; then
  git init -q "${server}"
  git -C "${server}" remote add origin https://github.com/music-assistant/server
fi
if [[ "$(git -C "${server}" rev-parse HEAD 2>/dev/null || true)" != "${ref}" ]]; then
  git -C "${server}" fetch -q --depth 1 origin "${ref}"
  git -C "${server}" checkout -q --force FETCH_HEAD
fi

# a .venv inside the checkout also switches the server to dev mode
if [[ ! -x "${server}/.venv/bin/python" ]]; then
  uv venv -q -p 3.14 "${server}/.venv"
fi
requirements="$(
  "${server}/.venv/bin/python" - "${here}" "${server}" <<'EOF'
import json, sys
from pathlib import Path

here, server = Path(sys.argv[1]), Path(sys.argv[2])
manifests = [here / "music_assistant/providers/denon_avr/manifest.json"] + [
    server / f"music_assistant/providers/{name}/manifest.json"
    for name in ("airplay", "heos", "dlna", "sendspin")
]
reqs = []
for manifest in manifests:
    if manifest.exists():
        reqs += json.loads(manifest.read_text()).get("requirements", [])
print(" ".join(dict.fromkeys(reqs)))
EOF
)"
# shellcheck disable=SC2086 # one argument per requirement
VIRTUAL_ENV="${server}/.venv" uv pip install -q --no-config -e "${server}" ${requirements}

echo "Music Assistant ${ref:0:7} with the Denon & Marantz AVR provider from ${here}"
echo "Data in ${base}/data. Stop with Ctrl+C."
cd "${server}"
PYTHONDEVMODE=1 exec "${server}/.venv/bin/python" -m music_assistant \
  --data-dir "${base}/data" \
  --dev-providers-dir "${here}/music_assistant/providers" \
  --log-level "${LOG_LEVEL:-info}"
