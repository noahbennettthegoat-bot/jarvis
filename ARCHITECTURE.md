# Jarvis — Architecture

Two computers, one assistant. Each machine does what it's good at, and they
talk over plain local WiFi (no cloud, no accounts, nothing leaves the LAN).

```
┌─────────────────────────────┐          WiFi / WebSocket          ┌──────────────────────────────┐
│  MacBook (Intel, 8 GB RAM)  │  ws://<mac-ip>:8000/ws  ◄────────► │  Acer (AntiX Linux)          │
│  = BACKEND                  │                                    │  = FRONTEND                  │
│                             │                                    │                              │
│  🎤 built-in mic            │   transcript ────────────────►     │  🔊 speakers (espeak-ng)     │
│  👂 "Hey Jarvis" wake word  │   action  ───────────────────►     │  🖥️  web UI  :8081           │
│  📝 Whisper STT (tiny)      │   response ◄─────────────────      │                              │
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

## Noise gate

The mic feeds a layered speech detector (`backend/vad.py`) before anything else
sees audio. It exists because a single energy threshold treats a fan as speech.

| Layer | Question | Signal it uses |
|---|---|---|
| Adaptive floor | is this louder than the room? | EMA of non-speech frame RMS, calibrated 1.5 s at boot |
| Noise shape | does it look like noise? | zero-crossing rate, spectral flatness, energy above 2 kHz |
| Voicing | is a human making it? | autocorrelation peak at 70–400 Hz |
| Stationarity | is it *moving* like speech? | coefficient of variation of frame RMS over the segment |

Plus WebRTC VAD as a veto (it is not trusted as a vote — it calls loud broadband
noise "speech"). Onset uses a sliding window, not consecutive frames, because
syllables dip. The 700 ms hangover that ends an utterance is trimmed back to a
200 ms tail so padding doesn't dilute the speech ratio.

```
mic ──► on_frame ──────────────────────────────► wake word (sees everything)
     └─► VoiceGate.is_voiced ──► UtteranceSegmenter ──► STT ──► brain
                │                        │
         (adaptive floor,          reject: too short / mostly silent /
          noise shape,             stationary machine noise
          voicing)                 accept: trimmed speech + 300 ms pre-roll
```

## Setup and pairing

```
install.sh ──► "which computer is this?" (default: last role from config.json)
           ──► role-specific install
           ──► remember role ──► start

backend: prints a 6-char code (single-use, 15 min TTL, rotates after 8 misses)
         answers UDP :8099 broadcasts

frontend: frontend.pair ──► UDP discover ──► POST /pair {code} ──► ws_url
                        ──► ~/.config/jarvis/config.json ──► main.py reads it
```

`shared/config.py` is the memory: role, paired Mac, timestamps. That's what makes
"default to the last machine to use it" work, and why a paired frontend needs no
arguments to start.

## The wake word gate

Nothing reaches the AI or the action engine until the user addresses Jarvis.

```
mic ──► on_frame (every 30 ms) ──► WakeWord.feed()  ──► 80 ms ONNX frames
                                          │
                                    score >= 0.5
                                          ▼
                                    gate opens (10 s)
                                          ▼
             on_utterance ──► Whisper ──► strip "hey jarvis" ──► brain
```

* **`audio` mode** — openWakeWord's pretrained `hey_jarvis` model scores each
  80 ms frame. While the gate is closed the utterance is dropped **before**
  Whisper runs, so idle listening costs a couple of milliseconds of ONNX
  inference per frame and nothing else.
* **`text` mode** — if the ONNX model can't load, transcripts are checked for the
  phrase instead. Same experience, more CPU.
* Saying just "Hey Jarvis" opens the gate without a command so a follow-up
  sentence ("…take a screenshot") still works for `JARVIS_WAKE_GATE` seconds.
* One wake → one command; the gate closes as soon as an utterance is handled.
* Typed input (HUD / `POST /command`) bypasses the gate — typing is already intent.
* `WakeWord.strip()` removes the phrase, so the brain only sees the command.

## Multi-step tasks

A request that needs more than one thing done (or a web lookup) becomes a
**Plan** instead of a single reply:

```
"can you search the web and see what's the best current ai"
        │
   plan_task()            deterministic regex/keyword planner — no model call
        │
   Plan[ web_search(query="best current ai") ]
        │
   ack "Checking now, sir." ─────────────► Acer speaks it
   step "Searching the web…" ────────────► Acer speaks it
        │  web.search() ──► results ──► web.answer() (Ollama grounded on snippets)
   done "Here's what I found, sir. …" ──► Acer speaks it, HUD shows sources
        │
   wake gate reopened ──► ready for the next command back-to-back
```

Design rules:

* **Planning never calls the model.** Decomposition is `backend/tasks.py`:
  clause splitting on `and then` / `then` / `after that` / `and`, then intent
  detection per clause. That makes plans instant, predictable, and available
  when Ollama is down. ("best ai **and** machine learning" stays one query
  because neither half stands alone as a command.)
* **The model only summarises what was retrieved.** `web.answer()` puts the
  actual snippets in the prompt and falls back to reading them verbatim if the
  model is unavailable — so a web answer is always grounded.
* **Single commands never become tasks.** One instant action or one chat
  question keeps the old, ceremony-free path.
* **Cancellation is checked between steps** (`threading.Event`), so "stop"
  aborts before the next step and before the report is spoken.
* **One task at a time.** A second task while one is running is refused
  politely rather than clobbering the runner's state.
* Task events are protocol messages (`task`, `progress`, `cancel`), so the Acer
  owns the voices and the HUD owns the checklist.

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
| Noisy room | `/calibrate` re-learns the floor; `JARVIS_NOISE_MARGIN` tunes strictness |
| Broadcast blocked | `python3 -m frontend.pair --host <mac-ip>` |
| Wake model won't download | Falls back to the text gate automatically; `wake_mode` reports `text` |
| Web unreachable / disabled | Task reports "couldn't reach the web"; local commands unaffected |
| Ollama down mid-task | Report falls back to verbatim snippets — still grounded |
| `xdotool` missing | Action returns `(False, "xdotool not installed")`; UI shows it in red, nothing crashes |
| No TTS engine | Replies still appear as text |
| Unknown action name | `execute()` returns an error instead of raising |

## Memory budget (Mac, 8 GB)

| Component | Approx. RAM |
|---|---|
| Ollama + qwen2.5-coder:0.5b (4-bit) | ~0.6–1.0 GB |
| openWakeWord `hey_jarvis` (ONNX) | ~0.05 GB |
| faster-whisper tiny (int8, CPU) | ~0.3 GB |
| FastAPI + Python | ~0.1 GB |

Comfortable, with room to spare. The model is **`qwen2.5-coder:0.5b`** by design —
it leaves headroom for Whisper and the wake-word model on the same 8 GB machine.

## Files

```
backend/            runs on the Mac
  main.py           FastAPI: /health /status /command /ws
  brain.py          routing: instant engine first, then Ollama
  ollama_client.py  stdlib HTTP client for Ollama
  tasks.py          multi-step planner + runner (ack, steps, report, cancel)
  web.py            search + page fetch + grounded summarisation (LAN's only exit)
  wake_word.py      "hey jarvis": openWakeWord ONNX + text-gate fallback
  vad.py            noise gate: adaptive floor, noise shape, voicing, stationarity
  pairing.py        6-char pairing codes (single-use, TTL, rotate on misses)
  discovery.py      UDP :8099 discovery responder
  stt.py            faster-whisper tiny (graceful if missing)
  audio_capture.py  mic + energy VAD, utterances → STT

frontend/           runs on the Acer
  main.py           aiohttp: serves UI, owns the WS link, fans out events
  client.py         auto-reconnecting WS client to the Mac
  action_engine.py  xdotool/wmctrl/amixer executors — no AI
  tts.py            espeak-ng/spd-say/festival
  ui/               index.html, style.css, app.js (the HUD)

shared/protocol.py  the wire contract both halves import
shared/config.py    ~/.config/jarvis/config.json — role + paired Mac

install.sh          the one command: asks which device, installs, pairs, starts
frontend/pair.py    UDP discovery + code entry (python3 -m frontend.pair)

actions/parser.py   instant command parsing (used by both sides)

scripts/            setup_mac.sh, setup_acer.sh, find_mac_ip.sh,
                    fake_searx.py (offline search provider)
tests/              146 tests, no network required
```
