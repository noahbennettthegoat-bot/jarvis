# Jarvis

A **two-computer AI assistant** that runs entirely on your own hardware and your
own local WiFi. No cloud, no accounts, no telemetry.

```
MacBook (Intel, 8 GB)  = BACKEND      Acer (AntiX Linux) = FRONTEND
─────────────────────                 ─────────────────────
🎤 mic + Whisper STT                  🔊 speakers (TTS)
🧠 Ollama qwen2.5-coder:0.5b          ⚡ instant action engine
🔀 router / brain                     🖥️  HUD at http://<acer>:8081
                                      (xdotool, wmctrl, amixer, …)
        └────────── ws://<mac-ip>:8000/ws ──────────┘
```

The Mac listens and thinks. The Acer speaks, shows, and *does* — moving the
mouse, clicking, typing, and controlling windows through a **separate instant
action engine that never touches the AI**.

Read [`ARCHITECTURE.md`](ARCHITECTURE.md) for the design and the wire protocol.

---

## Why two engines

| You say… | Engine | Speed |
|---|---|---|
| "move mouse to center", "click", "type hello world", "open firefox", "volume up" | **instant** (regex → xdotool) | ~1 ms, works offline |
| "explain how a websocket handshake works", "write me a bash loop" | **Ollama** (qwen2.5-coder:0.5b) | ~1–3 s |

Computer control never waits on a language model, and the language model never
breaks when it's not running.

---

## Quick start

### 1. MacBook — backend

```bash
git clone <this repo> jarvis && cd jarvis
bash scripts/setup_mac.sh
source .venv-backend/bin/activate
python3 -m backend.main
```

Then find the address to give the Acer:

```bash
bash scripts/find_mac_ip.sh
# Mac LAN IP : 192.168.1.23
# WebSocket  : ws://192.168.1.23:8000/ws
```

macOS will ask for **Microphone** permission the first time — allow it.
If Ollama isn't running yet: `ollama serve` in another terminal, and
`ollama pull qwen2.5-coder:0.5b` once.

Check it: `curl http://localhost:8000/health`

### 2. Acer — frontend

```bash
bash scripts/setup_acer.sh
source .venv-frontend/bin/activate
JARVIS_BACKEND=ws://192.168.1.23:8000/ws python3 -m frontend.main
```

Then open **http://localhost:8081** on the Acer (or `http://<acer-ip>:8081` from
anything else on the WiFi).

That's it. Say *"Jarvis, move the mouse to the top right"* near the Mac, or type
into the HUD.

---

## What it can do

**Instant — no AI**

| Say | Does |
|---|---|
| `move mouse to center` / `to top right` / `to 500,300` / `up by 200` | moves the cursor |
| `click`, `double click`, `right click` | clicks |
| `scroll down 5` | scrolls |
| `type hello world` / `type "quoted text"` | types it |
| `press enter`, `press ctrl c`, `press alt tab` | key / hotkey |
| `open firefox`, `open terminal`, `open code`, … | launches |
| `minimize window`, `maximize window`, `close window`, `switch window`, `move window to left` | window control |
| `volume up`, `volume down`, `mute`, `unmute` | ALSA |
| `take a screenshot` | saves to `~/Pictures` |
| `copy`, `paste`, `cut`, `select all`, `undo`, `redo` | clipboard/edit keys |
| `lock screen` | locks the Acer |
| `what time is it`, `what day is today` | answered instantly |

Everything else goes to Ollama. If ask for computer control in a sentence
("can you move the mouse left a bit?"), the model can hand it back to the
instant engine itself via an `ACTION:` line.

---

## Configuration

Both halves read environment variables — nothing is hard-coded to an IP.

**Backend (Mac)**

| Var | Default | Meaning |
|---|---|---|
| `JARVIS_HOST` | `0.0.0.0` | bind address |
| `JARVIS_PORT` | `8000` | port |
| `JARVIS_AUTO_MIC` | `1` | start the mic listener on boot |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | Ollama daemon |
| `OLLAMA_MODEL` | `qwen2.5-coder:0.5b` | model name |
| `WHISPER_MODEL` | `tiny` | `tiny` / `base` / `small` |
| `WHISPER_LANGUAGE` | `en` | STT language |
| `MIC_ENERGY_THRESHOLD` | `300` | VAD sensitivity (raise in a noisy room) |
| `MIC_SILENCE_SECONDS` | `0.8` | pause that ends an utterance |

**Frontend (Acer)**

| Var | Default | Meaning |
|---|---|---|
| `JARVIS_BACKEND` | `ws://127.0.0.1:8000/ws` | the Mac's WebSocket URL |
| `JARVIS_UI_PORT` | `8081` | HUD port |
| `JARVIS_SPEAK` | `1` | speak replies out loud |
| `JARVIS_EXECUTE_ACTIONS` | `1` | set `0` for a dry run (log only) |
| `JARVIS_VOICE` | `en-us` | espeak voice |
| `JARVIS_SPEECH_SPEED` | `165` | words per minute |

---

## Testing

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install pytest
python -m pytest          # 36 tests, no network, no X11, no model needed
```

The suite covers the instant parser (including the "don't type a question
literally" traps), the wire protocol, and the action registry — every action the
parser can emit must have an executor.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| HUD says `mac: offline` | Check the Mac is running `python3 -m backend.main` and that `curl http://<mac-ip>:8000/health` works from the Acer |
| `ollama: offline` pill | `ollama serve`, then `ollama pull qwen2.5-coder:0.5b` |
| Actions say `xdotool not installed` | Re-run `scripts/setup_acer.sh` |
| `mic unavailable` | `brew install portaudio`, then reinstall requirements; grant mic permission in System Settings → Privacy |
| `stt unavailable` | `pip install faster-whisper` (first run downloads ~75 MB) |
| Cycle `Cannot open display` in action errors | Run the frontend *inside* the AntiX desktop session (`DISPLAY=:0`), not from a bare TTY or SSH |
| Nothing is heard | Lower `MIC_ENERGY_THRESHOLD` to ~150; speak within ~2 m of the Mac |
| Only one machine on hand? | Point `JARVIS_BACKEND` at `ws://127.0.0.1:8000/ws` and run both halves locally |

## Notes & limits

* **X11 only** — AntiX ships X11, which is what `xdotool` and `wmctrl` need.
  Wayland is not supported.
* **Same LAN required.** Everything is plain `ws://` on your local network; don't
  port-forward it to the internet (there's no auth, by design — it's a personal
  appliance behind your router).
* **No wake word model.** "Jarvis" is stripped as a prefix if present, but speech
  is always captured — the Mac listens continuously. Add a wake-word engine later
  if you want it to ignore everything else.
* The 0.5 B model is fast and a bit dim; swap `OLLAMA_MODEL` for
  `qwen2.5-coder:1.5b` when you want better answers (still fits in 8 GB).
