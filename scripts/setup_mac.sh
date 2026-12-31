#!/usr/bin/env bash
# Setup the backend on the MacBook.
#
# Deliberately does NOT use `set -e`: on old Intel Macs Homebrew is Tier 3 and
# some pieces genuinely cannot be installed (there is no onnxruntime wheel for
# Intel macOS 12, for instance). Aborting the whole install because an optional
# component failed leaves you with nothing; installing what works and clearly
# reporting the rest leaves you with a working Jarvis. Core failures still stop.
#
# Idempotent — safe to re-run.

set -uo pipefail

cd "$(dirname "$0")/.." || exit 1

BOLD=""; DIM=""; GREEN=""; YELLOW=""; RED=""; RESET=""
if [ -t 1 ]; then
  BOLD=$(printf '\033[1m'); DIM=$(printf '\033[2m'); GREEN=$(printf '\033[32m')
  YELLOW=$(printf '\033[33m'); RED=$(printf '\033[31m'); RESET=$(printf '\033[0m')
fi

say()  { printf '%s\n' "$*"; }
step() { printf '\n%s==>%s %s\n' "$BOLD" "$RESET" "$*"; }
ok()   { printf '%s  ok%s %s\n' "$GREEN" "$RESET" "$*"; }
warn() { printf '%s  !!%s %s\n' "$YELLOW" "$RESET" "$*"; }
bad()  { printf '%s  xx%s %s\n' "$RED" "$RESET" "$*"; }

# What we could and couldn't do, printed at the end.
GOOD_STT=0; GOOD_MIC=0; GOOD_NOISE=0; GOOD_WAKE=0; GOOD_OLLAMA=0
NOTES=""

note() { NOTES="${NOTES}  - $1
"; }

step "Checking this machine"
say "   macOS   : $(sw_vers -productVersion 2>/dev/null || echo unknown)"
say "   arch    : $(uname -m)"
if ! command -v python3 >/dev/null 2>&1; then
  bad "python3 is required. Run: xcode-select --install"
  exit 1
fi
PY_VER=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo "?")
say "   python  : $PY_VER ($(command -v python3))"

# --- virtualenv ------------------------------------------------------------
step "Creating the virtual environment"
if ! python3 -m venv .venv-backend; then
  bad "could not create a venv — install the Command Line Tools: xcode-select --install"
  exit 1
fi
# shellcheck disable=SC1091
source .venv-backend/bin/activate || exit 1
pip install --quiet --upgrade pip 2>/dev/null

# --- python packages, one group at a time ----------------------------------
pip_group() {                       # pip_group <label> <requirements file> <flag var>
  local label="$1" file="$2"
  say "   installing $label …"
  if pip install --quiet -r "$file" >/tmp/jarvis-pip.log 2>&1; then
    ok "$label"
    return 0
  fi
  warn "$label failed"
  tail -3 /tmp/jarvis-pip.log | sed 's/^/      /'
  return 1
}

step "Installing Python packages"

if ! pip install --quiet -r backend/requirements-core.txt >/tmp/jarvis-pip.log 2>&1; then
  bad "core dependencies failed — cannot continue"
  tail -10 /tmp/jarvis-pip.log | sed 's/^/      /'
  exit 1
fi
ok "core (fastapi, numpy)"

if pip_group "speech-to-text (faster-whisper)" backend/requirements-stt.txt; then
  GOOD_STT=1
else
  note "No speech-to-text: Jarvis won't hear you, but typed commands still work."
fi

if pip_group "noise rejection (webrtcvad)" backend/requirements-noise.txt; then
  GOOD_NOISE=1
else
  note "No webrtcvad: noise rejection runs DSP-only (still ignores fans and hum)."
fi

# --- PortAudio: needed by sounddevice, and this is where Homebrew hurts -----
step "Microphone support (PortAudio)"
HAVE_PORTAUDIO=0
for lib in /usr/local/lib/libportaudio*.dylib /opt/homebrew/lib/libportaudio*.dylib; do
  [ -e "$lib" ] && HAVE_PORTAUDIO=1 && break
done

if [ "$HAVE_PORTAUDIO" -eq 1 ]; then
  ok "PortAudio already present"
else
  if command -v brew >/dev/null 2>&1; then
    say "   trying: brew install portaudio (may compile from source on old macOS)"
    if HOMEBREW_NO_AUTO_UPDATE=1 brew install portaudio >/tmp/jarvis-brew.log 2>&1; then
      HAVE_PORTAUDIO=1
      ok "PortAudio installed"
    else
      warn "brew install portaudio failed"
      if grep -q "not writable by your user" /tmp/jarvis-brew.log 2>/dev/null; then
        warn "Homebrew's directories aren't writable — run this, then re-run the installer:"
        say "      sudo chown -R \$(whoami) /usr/local/lib /usr/local/share /usr/local/Cellar"
      fi
      tail -3 /tmp/jarvis-brew.log | sed 's/^/      /'
    fi
  else
    warn "Homebrew not installed"
  fi
fi

if [ "$HAVE_PORTAUDIO" -eq 1 ]; then
  if pip_group "microphone (sounddevice)" backend/requirements-mic.txt; then
    GOOD_MIC=1
  fi
else
  # sounddevice installs fine without the dylib; it just can't open a stream.
  pip install --quiet sounddevice >/dev/null 2>&1 || true
  note "Microphone needs PortAudio: brew install portaudio (Jarvis runs without it, typed only)."
fi

# --- audio wake word: usually impossible on Intel macOS --------------------
step "Audio wake word (optional)"
GOOD_WAKE=0
if pip_group "wake word (openwakeword + onnxruntime)" backend/requirements-wake.txt; then
  python3 - <<'PYEOF' || GOOD_WAKE=-1
try:
    from openwakeword.utils import download_models
    download_models(model_names=["hey_jarvis"])
    print("      hey_jarvis model ready")
except Exception as exc:
    print("      skipped:", exc)
    raise SystemExit(1)
PYEOF
  if [ "$GOOD_WAKE" -eq 1 ]; then
    ok "audio wake word ready"
  else
    warn "packages installed, but the hey_jarvis model couldn't be downloaded"
    note "The wake-word model didn't download (needs internet once) — Jarvis uses the text gate: it transcribes and requires \"hey jarvis\". Same behaviour, a bit more CPU."
  fi
else
  note "No audio wake word (onnxruntime ships no Intel-macOS-12 build) — Jarvis uses the text gate instead: it transcribes and requires \"hey jarvis\". Same behaviour, just more CPU."
fi

# --- Ollama: the AI brain --------------------------------------------------
step "Ollama (local AI)"
if command -v ollama >/dev/null 2>&1; then
  ok "ollama found: $(command -v ollama)"
  GOOD_OLLAMA=1
else
  say "   ollama not installed."
  if command -v brew >/dev/null 2>&1; then
    say "   note: 'brew install ollama' compiles from source on macOS 12 Intel and can"
    say "         take a long time. The official build is much faster:"
  fi
  say "         https://ollama.com/download/mac   (Intel build, macOS 12+)"
  note "Ollama missing: AI answers are off, but instant commands, actions and deterministic web search still work. Install it from https://ollama.com/download/mac then re-run this script."
fi

if [ "$GOOD_OLLAMA" -eq 1 ]; then
  step "Pulling qwen2.5-coder:0.5b (~400 MB)"
  (ollama serve >/tmp/jarvis-ollama.log 2>&1 &) || true
  sleep 3
  if ollama pull qwen2.5-coder:0.5b; then ok "model ready"; else
    warn "pull failed — start 'ollama serve' yourself, then: ollama pull qwen2.5-coder:0.5b"
    note "Run 'ollama serve' in another tab, then: ollama pull qwen2.5-coder:0.5b"
  fi
fi

# --- summary ---------------------------------------------------------------
step "Summary"
[ "$GOOD_STT"   -eq 1 ] && ok "speech-to-text"      || warn "speech-to-text unavailable"
[ "$GOOD_MIC"   -eq 1 ] && ok "microphone"          || warn "microphone unavailable (typing still works)"
[ "$GOOD_NOISE" -eq 1 ] && ok "noise rejection"     || warn "noise rejection (DSP-only)"
[ "$GOOD_WAKE"  -eq 1 ] && ok "audio wake word"     || warn "wake word via text gate"
[ "$GOOD_OLLAMA" -eq 1 ] && ok "AI model"           || warn "AI model unavailable"

if [ -n "${NOTES}" ]; then
  say ""
  say "   What that means:"
  printf '%s' "$NOTES"
fi

LAN_IP=$(ipconfig getifaddr en0 2>/dev/null || echo "<run: ipconfig getifaddr en0>")
cat <<EOF

Start the backend with:
    cd $(pwd) && source .venv-backend/bin/activate && python3 -m backend.main

It prints a pairing code; on the Acer run:  python3 -m frontend.pair
LAN address: $LAN_IP

macOS will ask for Microphone permission on first run — allow it.
Say "Hey Jarvis, …" (Jarvis ignores background noise), or type into the HUD.
EOF
