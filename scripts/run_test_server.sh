#!/usr/bin/env bash
# Start a Music Assistant server with this provider, for a test at the receivers.
#
# It sets up its own copy of music-assistant/server (the commit in MA_SERVER_REF) and its own
# data folder, so it runs beside an existing Music Assistant without touching it. The server
# loads the provider straight from this repository, linked in as one of its own providers.
#
# Needs only curl and a computer (macOS or Linux) in the receivers' network: uv, Python 3.14
# and, on macOS, FFmpeg are fetched into the test folder when they are missing. No Homebrew,
# no git and no admin rights. The first run downloads about 1 GB, PyTorch included.
#
# Usage: scripts/run_test_server.sh [folder for the test server, default ~/ma-denon-test]
# Then open http://localhost:8095 and finish the setup there.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
base="${1:-$HOME/ma-denon-test}"
ref="$(cat "${here}/MA_SERVER_REF")"
server="${base}/server"
bin="${base}/bin"
mkdir -p "${bin}"
export PATH="${bin}:${PATH}"
os="$(uname -s)"
arch="$(uname -m)"
[[ "${arch}" == "arm64" ]] && arch="aarch64"

ffmpeg_ok() {
  ffmpeg -version 2>/dev/null | head -n1 | grep -Eq 'ffmpeg version n?([89]|[1-9][0-9])\.'
}

# uv, the Python installer the server uses
if ! command -v uv >/dev/null; then
  case "${os}" in
    Darwin) target="${arch}-apple-darwin" ;;
    Linux) target="${arch}-unknown-linux-gnu" ;;
    *) echo "Unsupported system: ${os}" >&2; exit 1 ;;
  esac
  echo "Fetching uv ..."
  curl -fsSL "https://github.com/astral-sh/uv/releases/latest/download/uv-${target}.tar.gz" |
    tar -xz -C "${bin}" --strip-components 1
fi

# the server, as a source archive of the pinned commit
if [[ "$(cat "${server}/.ref" 2>/dev/null || true)" != "${ref}" ]]; then
  echo "Fetching Music Assistant ${ref:0:7} ..."
  rm -rf "${server:?}"
  mkdir -p "${server}"
  curl -fsSL "https://github.com/music-assistant/server/archive/${ref}.tar.gz" |
    tar -xz -C "${server}" --strip-components 1
  echo "${ref}" > "${server}/.ref"
fi

# a .venv inside the server folder also switches the server to dev mode
if [[ ! -x "${server}/.venv/bin/python" ]]; then
  uv venv -q -p 3.14 "${server}/.venv"
fi
py="${server}/.venv/bin/python"
requirements="$(
  "${py}" -I - "${here}" "${server}" <<'EOF'
import json, sys
from pathlib import Path

here, server = Path(sys.argv[1]), Path(sys.argv[2])
manifests = [here / "denon_avr/manifest.json"] + [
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
echo "Installing the server and its players (the first time 5 to 15 minutes) ..."
export URLLIB3_NO_OVERRIDE=1
# The server pins aiolibdatachannel (remote access only) to a git commit, which needs OpenSSL
# headers to build; the released wheel is enough for a test server.
overrides="${base}/overrides.txt"
echo "aiolibdatachannel==2026.12.18" > "${overrides}"
# shellcheck disable=SC2086 # one argument per requirement
VIRTUAL_ENV="${server}/.venv" uv pip install -q --override "${overrides}" -e "${server}" ${requirements}

# the AirPlay sender, a binary the server does not ship in its source
if ! ls "${server}"/music_assistant/providers/airplay/bin/cliairplay-* >/dev/null 2>&1; then
  echo "Fetching the AirPlay sender ..."
  (cd "${server}" && "${py}" -m scripts.fetch_airplay_cli) ||
    echo "AirPlay sender not available: AirPlay will not play" >&2
fi

# FFmpeg 8 or later; on macOS without it, static builds from PyPI into the test folder
if ! ffmpeg_ok && [[ "${os}" == "Darwin" ]]; then
  echo "Fetching FFmpeg ..."
  tools="${base}/tools"
  [[ -x "${tools}/bin/python" ]] || uv venv -q -p 3.14 "${tools}"
  VIRTUAL_ENV="${tools}" uv pip install -q "imageio-ffmpeg==0.8.2" "ffmpeg-binaries==1.1.0"
  ln -sf "$("${tools}/bin/python" -I -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')" \
    "${bin}/ffmpeg"
  ln -sf "$("${tools}/bin/python" -I -c 'import pathlib, ffmpeg; print(pathlib.Path(ffmpeg.__file__).parent / "binaries/ffprobe")')" \
    "${bin}/ffprobe"
  chmod +x "$(readlink "${bin}/ffmpeg")" "$(readlink "${bin}/ffprobe")"
fi
if ! ffmpeg_ok; then
  echo "Music Assistant needs FFmpeg 8 or later on the PATH" >&2
  exit 1
fi

echo
echo "Music Assistant ${ref:0:7} with the Denon & Marantz AVR provider from ${here}"
echo "Open http://localhost:8095. Data in ${base}/data. Stop with Ctrl+C."
if [[ "${os}" == "Darwin" ]]; then
  echo "macOS may ask whether Terminal may find devices on the local network and whether"
  echo "python may accept incoming connections: allow both, or no receiver is found or plays."
fi
# The provider goes in as one of the server's own providers (a link, so a newer state of this
# repository is used at the next start). As a community provider it would not load: the
# community catalog installs wheels only, and denonavr needs netifaces, which has none for
# Python 3.14.
ln -sfn "${here}/denon_avr" \
  "${server}/music_assistant/providers/denon_avr"
cd "${server}"
# The labels of the settings come from the translation files; the server's own copies do not
# know this provider yet: build them from its strings.json (English) and add the German texts.
"${py}" -m scripts.build_translations >/dev/null
"${py}" - "${here}/denon_avr/translations" "${server}/music_assistant/translations" <<'PY'
import json
import sys
from pathlib import Path


def flat(texts, prefix):
    for key, value in texts.items():
        if isinstance(value, dict):
            yield from flat(value, f"{prefix}.{key}")
        else:
            yield f"{prefix}.{key}", value


ours, theirs = Path(sys.argv[1]), Path(sys.argv[2])
for source in ours.glob("*.json"):
    target = theirs / source.name
    merged = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
    texts = json.loads(source.read_text(encoding="utf-8"))
    merged.update(dict(flat(texts, "provider.denon_avr")))
    target.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
PY
PYTHONDEVMODE=1 exec "${py}" -m music_assistant \
  --data-dir "${base}/data" \
  --log-level "${LOG_LEVEL:-info}"
