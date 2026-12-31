#!/usr/bin/env bash
#
# Jarvis — one command to install everything.
#
#   curl -fsSL https://raw.githubusercontent.com/noahbennettthegoat-bot/jarvis/main/install.sh | bash
#
# It will:
#   1. Work out (or ask) which computer this is — the Mac (backend) or the
#      Acer/other (frontend) — defaulting to whatever this machine was last used as.
#   2. Install everything for that role.
#   3. For the Mac: print a pairing code in this terminal and start Jarvis.
#      For the other computer: find the Mac on the LAN and ask you for that code.
#
# Flags:
#   --role backend|frontend   skip the question
#   --yes                     accept defaults, no prompts
#   --no-start                install only, don't launch
#   --dry-run                 show what would happen, change nothing
#
# Re-running is safe: it updates the checkout and reinstalls in place.

set -euo pipefail

# The self-update handoff below re-runs this script in a new process, so the
# original arguments have to survive the parse loop (which shifts them away).
ORIG_ARGS=("$@")

# NOTE: macOS still ships bash 3.2. Nothing in this file may use bash 4+
# syntax — no ${var,,} / ${var^^}, no associative arrays, no mapfile.
# `tests/test_install_script.py` enforces that.

REPO_URL="${JARVIS_REPO:-https://github.com/noahbennettthegoat-bot/jarvis.git}"
REPO_BRANCH="${JARVIS_BRANCH:-main}"
INSTALL_DIR="${JARVIS_DIR:-$HOME/jarvis}"

ROLE=""
ASSUME_YES=0
NO_START=0
DRY_RUN=0

# ---------------------------------------------------------------- presentation
if [ -t 1 ]; then
  BOLD=$(printf '\033[1m'); DIM=$(printf '\033[2m'); CYAN=$(printf '\033[36m')
  GREEN=$(printf '\033[32m'); YELLOW=$(printf '\033[33m'); RED=$(printf '\033[31m')
  RESET=$(printf '\033[0m')
else
  BOLD=""; DIM=""; CYAN=""; GREEN=""; YELLOW=""; RED=""; RESET=""
fi

say()  { printf '%s\n' "$*"; }
step() { printf '\n%s==>%s %s\n' "$CYAN" "$RESET" "$*"; }
warn() { printf '%s!!%s %s\n' "$YELLOW" "$RESET" "$*"; }
die()  { printf '%sxx%s %s\n' "$RED" "$RESET" "$*" >&2; exit 1; }

run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '%s   would run:%s %s\n' "$DIM" "$RESET" "$*"
  else
    "$@"
  fi
}

# ---------------------------------------------------------------------- args
while [ $# -gt 0 ]; do
  case "$1" in
    --role)     ROLE="${2:-}"; shift 2 ;;
    --role=*)   ROLE="${1#*=}"; shift ;;
    --yes|-y)   ASSUME_YES=1; shift ;;
    --no-start) NO_START=1; shift ;;
    --dry-run)  DRY_RUN=1; shift ;;
    --help|-h)
      if [ -f "$0" ]; then
        sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'
      else
        printf 'usage: install.sh [--role backend|frontend] [--yes] [--no-start] [--dry-run]\n'
      fi
      exit 0 ;;
    *)          die "unknown option: $1 (try --help)" ;;
  esac
done

# ------------------------------------------------------------------- helpers
have() { command -v "$1" >/dev/null 2>&1; }

# bash 3.2 has no ${var,,}; tr is POSIX and everywhere.
lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }

prompt() {                       # prompt <question> <default>
  local question="$1" default="${2:-}" answer
  if [ "$ASSUME_YES" -eq 1 ]; then printf '%s' "$default"; return; fi
  if [ ! -t 0 ]; then printf '%s' "$default"; return; fi
  printf '%s' "$question" >&2
  read -r answer || true
  printf '%s' "${answer:-$default}"
}

load_saved_role() {              # reads ~/.config/jarvis/config.json without python deps
  local cfg="${JARVIS_CONFIG_DIR:-$HOME/.config/jarvis}/config.json"
  [ -f "$cfg" ] || return 1
  sed -n 's/.*"role"[[:space:]]*:[[:space:]]*"\([a-z]*\)".*/\1/p' "$cfg" | head -1
}

# ------------------------------------------------------------- locate checkout
step "Locating the Jarvis checkout"
if [ -f "./backend/main.py" ] && [ -f "./install.sh" ]; then
  PROJECT_DIR="$(pwd)"
  say "   using current directory: $PROJECT_DIR"
elif [ -f "$INSTALL_DIR/backend/main.py" ]; then
  PROJECT_DIR="$INSTALL_DIR"
  say "   using existing install: $PROJECT_DIR"
  if have git; then
    if ! run git -C "$PROJECT_DIR" pull --ff-only --quiet; then
      warn "couldn't update the existing checkout — it may be out of date."
      warn "If something misbehaves, start clean with:"
      warn "    rm -rf \"$PROJECT_DIR\" && re-run this command"
    fi
  fi
else
  say "   cloning into $INSTALL_DIR"
  have git || die "git is required (install it, then re-run)"
  run git clone --depth 1 --branch "$REPO_BRANCH" "$REPO_URL" "$INSTALL_DIR"
  PROJECT_DIR="$INSTALL_DIR"
fi
cd "$PROJECT_DIR"

# --- self-update ---------------------------------------------------------
# The copy you `curl` can be minutes stale: GitHub's raw CDN caches it, while
# `git clone`/`git pull` below always gets the truth. So this piped copy only
# bootstraps — once the checkout is current, re-run the installer from the
# checkout and let the cached one step aside. Otherwise a stale installer can
# die on a bug that was already fixed upstream.
running_self="$0"
if [ -f "$running_self" ]; then
  running_self="$(cd "$(dirname "$running_self")" && pwd)/$(basename "$running_self")"
else
  running_self=""   # piped from curl: there is no file
fi
local_self="$PROJECT_DIR/install.sh"

if [ "${JARVIS_BOOTSTRAPPED:-0}" != "1" ] && [ -f "$local_self" ] && [ "$running_self" != "$local_self" ]; then
  say "   switching to the installer in the checkout (the downloaded copy may be cached)"
  # ${arr[@]+...} keeps `set -u` happy on bash 3.2 when there are no args.
  exec env JARVIS_BOOTSTRAPPED=1 bash "$local_self" ${ORIG_ARGS[@]+"${ORIG_ARGS[@]}"}
fi

if ! have python3; then
  die "python3 is required. On macOS run 'xcode-select --install' (or install Python from python.org), then re-run this script."
fi

# ------------------------------------------------------------------ which box
step "Which computer is this?"
saved_role="$(load_saved_role || true)"
if [ -n "$saved_role" ]; then
  say "   last time this machine was set up as: ${BOLD}${saved_role}${RESET}"
fi

if [ -z "$ROLE" ]; then
  os="$(uname -s)"
  guess="frontend"
  [ "$os" = "Darwin" ] && guess="backend"
  [ -n "$saved_role" ] && guess="$saved_role"

  say ""
  say "   1) ${BOLD}MacBook${RESET}   — the brain: microphone, speech-to-text, AI model, pairing code"
  say "   2) ${BOLD}Acer / other${RESET} — the hands and voice: speakers, screen, mouse/keyboard control"
  say ""
  if [ ! -t 0 ]; then
    say "   (no terminal to ask on, so using the default: $guess — pass --role to override)"
  fi
  choice="$(prompt "Choose [1/2] (default: $guess) > " "")"
  case "$(lower "$choice")" in
    1|backend|mac|macbook) ROLE="backend" ;;
    2|frontend|acer|linux) ROLE="frontend" ;;
    "")                    ROLE="$guess" ;;
    *)                     die "didn't understand '$choice' (use 1 or 2)" ;;
  esac
fi

ROLE="$(lower "$ROLE")"
case "$ROLE" in backend|frontend) ;; *) die "role must be 'backend' or 'frontend'" ;; esac
say "   → ${BOLD}${ROLE}${RESET}"

# --------------------------------------------------------------- install role
if [ "$ROLE" = "backend" ]; then
  [ "$(uname -s)" = "Darwin" ] || warn "the backend is tuned for macOS; continuing anyway"
  step "Installing the backend (mic, speech-to-text, Ollama, wake word)"
  run bash scripts/setup_mac.sh
else
  [ "$(uname -s)" = "Linux" ] || warn "the frontend is tuned for Linux/AntiX; continuing anyway"
  step "Installing the frontend (speakers, X11 tools, web UI)"
  run bash scripts/setup_acer.sh
fi

# ------------------------------------------------------------- remember role
step "Remembering this machine as the ${ROLE}"
if [ "$DRY_RUN" -eq 1 ]; then
  say "   would set role=$ROLE in ${JARVIS_CONFIG_DIR:-$HOME/.config/jarvis}/config.json"
else
  mkdir -p "${JARVIS_CONFIG_DIR:-$HOME/.config/jarvis}"
  cfg="${JARVIS_CONFIG_DIR:-$HOME/.config/jarvis}/config.json"
  if [ -f "$cfg" ]; then
    # keep existing keys, just swap the role
    python3 - "$cfg" "$ROLE" <<'PY'
import json, sys, time
path, role = sys.argv[1], sys.argv[2]
try:
    with open(path) as fh:
        data = json.load(fh)
except Exception:
    data = {}
data["role"] = role
data.setdefault("device_name", __import__("socket").gethostname().split(".")[0])
data["last_used"] = time.time()
with open(path, "w") as fh:
    json.dump(data, fh, indent=2, sort_keys=True)
PY
  else
    printf '{\n  "role": "%s",\n  "last_used": %s\n}\n' "$ROLE" "$(date +%s)" > "$cfg"
  fi
  chmod 600 "$cfg" 2>/dev/null || true
  say "   saved: $cfg"
fi

# ------------------------------------------------------------------- handover
if [ "$ROLE" = "backend" ]; then
  step "Starting Jarvis"
  cat <<EOF

  A pairing code will appear below. On the other computer, run:

      python3 -m frontend.pair

  and type the code when asked. Nothing else to configure.

EOF
  if [ "$NO_START" -eq 1 ] || [ "$DRY_RUN" -eq 1 ]; then
    say "   Start it with:  cd $PROJECT_DIR && source .venv-backend/bin/activate && python3 -m backend.main"
    exit 0
  fi
  # shellcheck disable=SC1091
  source .venv-backend/bin/activate
  exec python3 -m backend.main
else
  step "Pairing with the Mac"
  cat <<EOF

  Make sure the Mac is running its backend (it shows a code).
  Then enter that code below.

EOF
  if [ "$DRY_RUN" -eq 1 ]; then
    say "   would run: python3 -m frontend.pair"
    exit 0
  fi
  # shellcheck disable=SC1091
  source .venv-frontend/bin/activate
  # When this script is piped (curl | bash), stdin is the script itself, so an
  # interactive pairing prompt would read EOF. Hand it back to the user instead.
  if [ -t 0 ]; then
    python3 -m frontend.pair || warn "pairing skipped — run 'python3 -m frontend.pair' when ready"
  else
    say "   Non-interactive shell, so pairing needs one more step."
    say "   When this finishes, run:  python3 -m frontend.pair"
  fi

  if [ "$NO_START" -eq 1 ]; then
    say "\n   Start the frontend with: cd $PROJECT_DIR && source .venv-frontend/bin/activate && python3 -m frontend.main"
    exit 0
  fi
  step "Starting the frontend"
  say "   Open the HUD at http://localhost:8081 on this machine."
  exec python3 -m frontend.main
fi
