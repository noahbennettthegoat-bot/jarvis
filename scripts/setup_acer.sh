#!/usr/bin/env bash
# Setup the frontend on the Acer (AntiX Linux).
# Idempotent — safe to re-run.
set -euo pipefail

cd "$(dirname "$0")/.."
echo "==> Jarvis frontend setup (Acer / AntiX)"

SUDO=""
if [ "$(id -u)" -ne 0 ]; then SUDO="sudo"; fi

echo "==> Installing system tools (xdotool, wmctrl, xclip, scrot, espeak-ng)"
$SUDO apt-get update -qq
$SUDO apt-get install -y --no-install-recommends \
  xdotool wmctrl x11-utils xclip scrot imagemagick \
  alsa-utils espeak-ng python3-venv python3-pip

echo "==> Creating virtualenv"
python3 -m venv .venv-frontend
# shellcheck disable=SC1091
source .venv-frontend/bin/activate

echo "==> Installing Python deps"
pip install --quiet --upgrade pip
pip install --quiet -r frontend/requirements.txt

cat <<'EOF'

==> Done.
Start the frontend with:

    source .venv-frontend/bin/activate
    JARVIS_BACKEND=ws://<MAC-LAN-IP>:8000/ws python3 -m frontend.main

Then open  http://localhost:8081  on the Acer.

Find the Mac's IP on the Mac with:  ipconfig getifaddr en0
Quick connectivity test from the Acer:  curl http://<MAC-LAN-IP>:8000/health
EOF
