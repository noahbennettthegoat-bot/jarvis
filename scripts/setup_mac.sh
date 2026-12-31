#!/usr/bin/env bash
# Setup the backend on the Intel MacBook (8 GB RAM).
# Idempotent — safe to re-run.
set -euo pipefail

cd "$(dirname "$0")/.."
echo "==> Jarvis backend setup (Mac)"

command -v python3 >/dev/null 2>&1 || { echo "python3 is required"; exit 1; }
PY_VER=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
echo "    python $PY_VER"

if ! command -v brew >/dev/null 2>&1; then
  echo "!! Homebrew not found. Install it from https://brew.sh, then re-run."
  echo "   (Needed for portaudio + ollama.)"
else
  echo "==> Installing portaudio + ollama via brew"
  brew list portaudio >/dev/null 2>&1 || brew install portaudio
  brew list ollama    >/dev/null 2>&1 || brew install ollama
fi

echo "==> Creating virtualenv"
python3 -m venv .venv-backend
# shellcheck disable=SC1091
source .venv-backend/bin/activate

echo "==> Installing Python deps"
pip install --quiet --upgrade pip
pip install --quiet -r backend/requirements.txt

echo "==> Fetching the 'hey jarvis' wake-word model (once, ~1 MB)"
python3 - <<'PYEOF' || echo "!! Wake-word download failed — Jarvis will fall back to text-gate detection"
try:
    from openwakeword.utils import download_models
    download_models(model_names=["hey_jarvis"])
    print("    wake word model ready: hey_jarvis")
except Exception as exc:
    print("    skipped:", exc)
PYEOF

echo "==> Pulling the local model (qwen2.5-coder:0.5b, ~400 MB)"
if command -v ollama >/dev/null 2>&1; then
  (ollama serve >/dev/null 2>&1 &) || true
  sleep 3
  ollama pull qwen2.5-coder:0.5b || echo "!! Pull failed — start 'ollama serve' and run: ollama pull qwen2.5-coder:0.5b"
else
  echo "!! ollama not on PATH — install it, then: ollama pull qwen2.5-coder:0.5b"
fi

cat <<'EOF'

==> Done.
Start the backend with:
    source .venv-backend/bin/activate
    python3 -m backend.main

Your Mac's LAN IP (give it to the Acer):
    ipconfig getifaddr en0

macOS will ask for Microphone permission on first run — allow it.

Jarvis ignores background noise (fans, keyboards, hum) and only acts when it
hears "Hey Jarvis", e.g.:
    "Hey Jarvis, move the mouse to the top right"
    "Hey Jarvis, what's a Python decorator?"

If the room noise changes, teach it the new baseline:
    curl -X POST http://localhost:8000/calibrate
EOF
