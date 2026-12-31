# Jarvis — Architecture

Two computers, one assistant. Each machine does what it's good at, and they
talk over plain local WiFi (no cloud, no accounts, nothing leaves the LAN).

```
┌─────────────────────────────┐          WiFi / WebSocket          ┌──────────────────────────────┐
│  MacBook (Intel, 8 GB RAM)  │  ws://<mac-ip>:8000/ws  ◄────────► │  Acer (AntiX Linux)          │
│  = BACKEND                  │                                    │  = FRONTEND                  │
│                             │                                    │                              │
│  🎤 built-in mic            │   transcript ────────────────►     │  🔊 speakers (espeak-ng)     │
│  📝 Whisper STT (tiny)      │   action  ───────────────────►     │  🖥️  web UI  :8081           │
│  🧠 Ollama qwen2.5-coder:0.5b│   response ◄─────────────────      │  ⚡ instant action engine     │
│  🔀 brain: route or ask     │   status/ping/pong                 │     (xdotool / wmctrl / …)   │
└─────────────────────────────┘                                    └──────────────────────────────┘
```

## Why the split

| Concern | Machine | Reason |
|---|---|---|
| Audio **input** | MacBook | Its mic array is decent and it's where the STT model already lives |
| Audio **output** | Acer | Speakers, and it's the machine that's in front of you |
| **AI** (Ollama) | MacBook | The 8 GB box has the models; 0.5 B qwen2.5-coder needs ~400 MB |
| **Computer control** | Acer | Mouse/keyboard/windows must be executed on the machine being driven |
| **UI** | Acer | The screen you're looking at |

The Mac never needs to see the Acer's desktop, and the Acer never needs to run a
model. If either half dies, the other degrades instead of crashing.

## The two speeds

Jarvis deliberately has **two separate paths**, and they never share state:

### 1. Instant action engine — no AI at all

`actions/parser.py` (regex/keyword → structured command) + `frontend/action_engine.py`
(subprocess to X11 tools).

```
"move mouse to top right"  →  ParsedCommand(move_mouse, {fx:0.95, fy:0.05})
                           →  xdotool mousemove 1824 54
```

* Latency: **microseconds to parse, a few ms to execute.** No model load, no tokens.
* Runs entirely on the Acer once the command is routed — and *still works if the
  Mac is asleep*, because the Acer keeps a local copy of the parser for offline use.
* Covers: mouse move/click/scroll, typing, key presses, hotkeys, opening apps,
  window minimize/maximize/close/move/switch, volume, screenshot, clipboard,
  lock screen, time/date.
* Anything it doesn't recognise returns `None` and falls through to the brain.

### 2. AI brain — Ollama on the Mac

Everything conversational: questions, explanations, code help. `backend/brain.py`
keeps a short rolling history (last 6 turns) and passes it to the model.

The model is also allowed to *delegate back* to the instant engine: its system
prompt tells it to answer `ACTION: <command>` when the user asks for computer
control. That line is re-parsed by the same regex parser, so even an AI-requested
mouse move is executed deterministically.

## Message flow

```
Mac mic ──► VAD ──► Whisper tiny ──► "click there"
                                      │
                              brain.handle()
                                      │
                     ┌────────────────┴────────────────┐
                 instant match                     no match
                     │                                 │
            ParsedCommand                      Ollama chat
                     │                                 │
                     └──────── WS: action ─────────────┘
                                      │
                              Acer frontend
                             ┌────────┴────────┐
                    action_engine.execute()   tts.speak()
                             │
                    WS: action_result ──► browser UI
```

Wire format lives in `shared/protocol.py`:

| type | direction | payload |
|---|---|---|
| `transcript` | Mac → Acer (echo) / Acer → Mac (typed) | `text`, `source` |
| `response` | Mac → Acer | `text` (spoken through Acer speakers) |
| `action` | Mac → Acer | `action`, `params`, `feedback` |
| `status` | Mac → Acer | `backend`, `ollama`, `stt`, `mic`, `frontend_clients` |
| `ping` / `pong` | both | keepalive |
| `error` | either | `message` |

Every message carries `type` and `ts`. `validate_message()` rejects anything malformed
so a stray frame can never crash a side.

## Resilience

| Failure | Behaviour |
|---|---|
| Ollama not running | Instant actions keep working; AI replies with a friendly "brain unreachable" line |
| Mac WiFi drops | Acer retries with exponential backoff (1 s → 15 s), UI shows `mac: offline` |
| No mic / no Whisper | Backend still serves; typed input from the Acer UI works |
| `xdotool` missing | Action returns `(False, "xdotool not installed")`; UI shows it in red, nothing crashes |
| No TTS engine | Replies still appear as text |
| Unknown action name | `execute()` returns an error instead of raising |

## Memory budget (Mac, 8 GB)

| Component | Approx. RAM |
|---|---|
| Ollama + qwen2.5-coder:0.5b (4-bit) | ~0.6–1.0 GB |
| faster-whisper tiny (int8, CPU) | ~0.3 GB |
| FastAPI + Python | ~0.1 GB |

Comfortable, with room to spare. Bumping the model to `qwen2.5-coder:1.5b` still
fits and is noticeably smarter if you want it.

## Files

```
backend/            runs on the Mac
  main.py           FastAPI: /health /status /command /ws
  brain.py          routing: instant engine first, then Ollama
  ollama_client.py  stdlib HTTP client for Ollama
  stt.py            faster-whisper tiny (graceful if missing)
  audio_capture.py  mic + energy VAD, utterances → STT

frontend/           runs on the Acer
  main.py           aiohttp: serves UI, owns the WS link, fans out events
  client.py         auto-reconnecting WS client to the Mac
  action_engine.py  xdotool/wmctrl/amixer executors — no AI
  tts.py            espeak-ng/spd-say/festival
  ui/               index.html, style.css, app.js (the HUD)

shared/protocol.py  the wire contract both halves import

actions/parser.py   instant command parsing (used by both sides)

scripts/            setup_mac.sh, setup_acer.sh, find_mac_ip.sh
tests/              36 tests, no network required
```
