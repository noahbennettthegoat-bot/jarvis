# Jarvis

A **two-computer AI assistant** that runs entirely on your own hardware and your
own local WiFi. No cloud, no accounts, no telemetry.

```
MacBook (Intel, 8 GB)  = BACKEND      Acer (AntiX Linux) = FRONTEND
─────────────────────                 ─────────────────────
🎤 mic + "Hey Jarvis" wake word        🔊 speakers (TTS)
🧠 Ollama qwen2.5-coder:0.5b          ⚡ instant action engine
🔀 router / brain                     🖥️  HUD at http://<acer>:8081
                                      (xdotool, wmctrl, amixer, …)
        └────────── ws://<mac-ip>:8000/ws ──────────┘
```

The Mac listens — but only *acts* when it hears **"Hey Jarvis"**. The Acer
speaks, shows, and *does*: moving the mouse, clicking, typing, and controlling
windows through a **separate instant action engine that never touches the AI**.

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

## Install — one command

On **each** machine:

```bash
curl -fsSL https://raw.githubusercontent.com/noahbennettthegoat-bot/jarvis/main/install.sh | bash
```

It asks one question — *"Which computer is this?"* — and **defaults to whatever
this machine was last used as**, so re-running it is a no-op update:

```
   1) MacBook        — the brain: microphone, speech-to-text, AI model, pairing code
   2) Acer / other   — the hands and voice: speakers, screen, mouse/keyboard control
```

Then it installs everything for that role and starts Jarvis.

Piped like that there's no terminal for the script to prompt on, so it takes the
platform default — MacBook on macOS, Acer on Linux. Say it explicitly if you want
otherwise:

```bash
… | bash -s -- --role frontend
```

The script is POSIX-friendly on purpose: macOS still ships bash 3.2, and
`tests/test_install_script.py` fails the build if bash 4-only syntax creeps in.

### Pairing — a code on the Mac, typed on the other computer

No IP addresses to copy. The Mac prints a box in its terminal:

```
  ╭──────────────────────────────────────╮
  │ JARVIS PAIRING CODE                  │
  │                                      │
  │ 8K8-ETY                              │
  │                                      │
  │ On the Acer / other computer, run:   │
  │     python3 -m frontend.pair         │
  │ and type this code when it asks.     │
  ╰──────────────────────────────────────╯
```

On the Acer, `python3 -m frontend.pair` **finds the Mac by itself** (UDP
broadcast on port 8099) and asks for that code. If it succeeds it saves the
address to `~/.config/jarvis/config.json` and never asks again:

```
✓ Paired.
  Mac      : macbook
  Backend  : ws://192.168.1.23:8000/ws
  Model    : qwen2.5-coder:0.5b
  Saved to : ~/.config/jarvis/config.json
```

Codes are 6 characters, single-use, expire after 15 minutes, and rotate after
8 wrong guesses. Alphabet skips `0/O/1/I/L` because you're reading one screen
and typing on another.

Lost the code? `curl -X POST http://localhost:8000/pair/new` in the Mac's
terminal prints a fresh one. Broadcast blocked on your router?

```bash
python3 -m frontend.pair --host 192.168.1.23   # skip discovery, use the IP
python3 -m frontend.pair --list                # see what's on the network
```

> **Pairing is convenience, not security.** It saves you typing an IP; it is not
> authentication. Don't expose the backend to the internet.

### Installer flags

| Flag | Effect |
|---|---|
| `--role backend\|frontend` | skip the question |
| `--yes` | take defaults, no prompts |
| `--no-start` | install only |
| `--dry-run` | show what it would do, change nothing |

---

## Ignoring background noise

Jarvis doesn't transcribe everything the mic hears. Each 30 ms frame has to get
past four layers before it counts as someone talking — no model, no network:

| Layer | Rejects | Measured separation |
|---|---|---|
| **Adaptive noise floor** — learned in the first 1.5 s, tracked continuously | fans, A/C, mains hum, hiss | floor auto-adjusts if the room changes |
| **Noise-shape test** — zero-crossing rate + spectral flatness | hiss, static, keyboard clatter | hiss ZCR ≈ 0.50, flatness ≈ 0.85 vs speech ≈ 0.01 / 0.00 |
| **Voicing test** — autocorrelation in the 70–400 Hz pitch range | broadband noise, clatter | speech pitch strength ≈ 0.7 |
| **Stationarity test** — loudness must modulate at the syllable rate | hums, tones, machinery | a 440 Hz tone has CV ≈ 0.004; speech ≈ 0.65 |

Plus WebRTC's VAD as a veto when `webrtcvad-wheels` is installed, and a 300 ms
pre-roll so the first syllable is never clipped. Onset is judged over a sliding
window rather than run-of-consecutive-frames, because real speech dips between
syllables.

**What it can't do:** reliably reject music or a TV with a human voice in it.
Nothing rule-based can. That's the wake word's job — Jarvis still won't act
unless it hears "Hey Jarvis".

The room changed? Teach it the new baseline:

```bash
curl -X POST http://localhost:8000/calibrate     # stay quiet for two seconds
curl -s http://localhost:8000/health | grep -A5 noise
```

Knobs: `JARVIS_NOISE_MARGIN` (2.2), `JARVIS_MIN_SPEECH_SECONDS` (0.25),
`JARVIS_HANGOVER_MS` (700), `JARVIS_VAD_AGGRESSIVENESS` (2).

---

## Working back-to-back

Ask for more than one thing and Jarvis acknowledges, does it, and reports back —
then stays listening, so you can keep going without repeating the wake word.

> **"Hey Jarvis, can you search the web and see what's the best current AI?"**
>
> *"Checking now, sir."*
> *"Searching the web for best current AI, sir."*
> *"Here's what I found, sir. GPT-5 leads most public benchmarks, with Claude and
> Gemini within a few points… Top source: Frontier model roundup."*

And it chains:

> **"Hey Jarvis, open firefox and then search the web for AI news"**
>
> *"On it, sir."* → *"Opening firefox, sir."* → *"Searching the web for ai news, sir."* → report

Say **"stop"**, **"cancel"**, **"never mind"** — or press **Esc** / the **Stop**
button in the HUD — and it stops between steps and says *"Stopped, sir."*

**How it decides:** planning is deterministic (regex + keyword rules, no model
call), so plans are instant and predictable, and multi-step work still runs when
Ollama is unavailable. The steps are shown in the HUD as a checklist that ticks
off as they complete.

Single commands stay ceremony-free — `"click"` or `"what time is it"` run
directly with no "on it, sir" preamble.

### Web search

`"search the web for X"`, `"look up X online"`, `"google X"`, `"check the internet
for X"` — Jarvis fetches real results and **summarises only those results**, so
answers are grounded rather than invented. It tries:

1. **SearxNG** — set `JARVIS_SEARX_URL=http://your-searx` (best: private, self-hosted, no rate limits)
2. **DuckDuckGo** — the HTML endpoint, no API key, no account

If the model is unavailable the report falls back to reading the top snippets
verbatim. If the web is unreachable it says so and keeps local commands working.

This is the **only** feature that leaves your LAN. Turn it off entirely with
`JARVIS_WEB=0` (then "search the web" politely fails and everything else is
unaffected).

No internet handy? `python3 scripts/fake_searx.py` serves canned results so you
can exercise the whole chain offline:

```bash
python3 scripts/fake_searx.py &
JARVIS_SEARX_URL=http://127.0.0.1:8888 python3 -m backend.main
```

---

## "Hey Jarvis"

Jarvis does not act on everything it hears. A command has to start with the wake
phrase:

> **"Hey Jarvis, move the mouse to the top right"**
> **"Hey Jarvis, what's a Python decorator?"**
> **"Hey Jarvis."** … then, a second later, **"take a screenshot."**

Two detectors, chosen automatically:

| Mode | What runs | Why |
|---|---|---|
| `audio` *(preferred)* | openWakeWord's pretrained **`hey_jarvis`** ONNX model on 80 ms audio frames | ~2 ms per frame, and **Whisper never runs until the wake word fires** — no CPU burn, no accidental actions |
| `text` *(fallback)* | Whisper transcribes everything; the transcript must start with the phrase | Works with no extra download; heavier, since every utterance is transcribed |
| `off` | Always listening (old behaviour) | Debugging only |

Check which one is live:

```bash
curl -s http://localhost:8000/health | python3 -m json.tool | grep wake
# "wake": "'hey jarvis' via openWakeWord hey_jarvis"
# "wake_mode": "audio"
```

The HUD's `wake: "hey jarvis"` pill shows it too — green for the audio detector,
amber for the text gate.

The phrase is stripped first, so what reaches the brain is just
`move the mouse to the top right`. **Typed commands in the HUD don't need the
wake word** (typing is already intent), though they tolerate it.

Tuning (backend env vars):

| Var | Default | Meaning |
|---|---|---|
| `JARVIS_WAKE_WORD` | `hey jarvis` | phrase used for display + text matching |
| `JARVIS_WAKE_MODE` | `auto` | `auto` / `audio` / `text` / `off` |
| `JARVIS_WAKE_THRESHOLD` | `0.5` | detector score cutoff — raise it if it fires on its own |
| `JARVIS_WAKE_GATE` | `10` | seconds the follow-up window stays open after the phrase |

---

## Manual start (if you skipped the installer)

```bash
# Mac
source .venv-backend/bin/activate && python3 -m backend.main

# Acer
source .venv-frontend/bin/activate && python3 -m frontend.main
# → HUD at http://localhost:8081
```

Both halves read `~/.config/jarvis/config.json`, so once paired neither needs an
IP address or any env vars. `JARVIS_BACKEND=ws://…` still overrides.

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

**Multi-step tasks** — acknowledge, work, report (see above)

| Say | Does |
|---|---|
| `search the web for X` / `look up X online` / `google X` | searches, summaries what it found, cites the top source |
| `open firefox and then search the web for X` | chains an action with a search |
| `search the web for X then take a screenshot` | chains any steps in order |
| `stop` / `cancel` / `never mind` | aborts the running task |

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
| `JARVIS_NOISE_MARGIN` | `2.2` | how far above the noise floor a frame must be |
| `JARVIS_MIN_SPEECH_SECONDS` | `0.25` | shortest accepted utterance |
| `JARVIS_HANGOVER_MS` | `700` | silence that ends an utterance |
| `JARVIS_VAD_AGGRESSIVENESS` | `2` | WebRTC VAD strictness (0–3) |
| `JARVIS_WAKE_WORD` | `hey jarvis` | wake phrase |
| `JARVIS_WAKE_MODE` | `auto` | `auto` / `audio` / `text` / `off` |
| `JARVIS_WAKE_THRESHOLD` | `0.5` | wake-word score cutoff |
| `JARVIS_WAKE_GATE` | `10` | follow-up window after the phrase (s) |

**Frontend (Acer)**

| Var | Default | Meaning |
|---|---|---|
| `JARVIS_BACKEND` | `ws://127.0.0.1:8000/ws` | the Mac's WebSocket URL |
| `JARVIS_UI_PORT` | `8081` | HUD port |
| `JARVIS_SPEAK` | `1` | speak replies out loud |
| `JARVIS_EXECUTE_ACTIONS` | `1` | set `0` for a dry run (log only) |
| `JARVIS_SEARX_URL` | *(unset)* | SearxNG base URL — used instead of DuckDuckGo |
| `JARVIS_WEB` | `1` | `0` disables all outbound web access |
| `JARVIS_WEB_RESULTS` | `6` | how many results to collect |
| `JARVIS_WEB_TIMEOUT` | `10` | seconds per web request |
| `JARVIS_HONORIFIC` | `sir` | how Jarvis addresses you (`""` to drop it) |
| `JARVIS_VOICE` | `en-us` | espeak voice |
| `JARVIS_SPEECH_SPEED` | `165` | words per minute |

---

## Testing

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install pytest
python -m pytest          # 146 tests, no network, no X11, no model needed
```

The suite covers the instant parser (including the "don't type a question
literally" traps), the wire protocol, the action registry (every action the
parser can emit must have an executor), the wake-word gate (Whisper never runs
before "Hey Jarvis"), the task planner and runner, web result parsing, pairing
and discovery over real UDP, and the noise gate — fed synthetic hiss, fan hum, a
pure tone and keyboard clatter that must all be ignored, and a voiced-speech
signal that must not be.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| HUD says `mac: offline` | Check the Mac is running `python3 -m backend.main` and that `curl http://<mac-ip>:8000/health` works from the Acer |
| `ollama: offline` pill | `ollama serve`, then `ollama pull qwen2.5-coder:0.5b` |
| Actions say `xdotool not installed` | Re-run `scripts/setup_acer.sh` |
| `ModuleNotFoundError: No module named 'aiohttp'` (or `fastapi`) | Historically: you ran the system `python3` instead of the project venv. Both entry points now detect this and re-exec into `.venv-frontend`/`.venv-backend` automatically. If the venv itself is missing, re-run `bash scripts/setup_acer.sh` (or `setup_mac.sh`). Opt out with `JARVIS_NO_VENV=1` |
| `mic unavailable` | Needs PortAudio: `brew install portaudio`. Grant mic permission in System Settings → Privacy → Microphone |
| Homebrew "not writable by your user" on macOS | `sudo chown -R $(whoami) /usr/local/lib /usr/local/share /usr/local/Cellar`, then re-run the installer |
| Homebrew says "Tier 3" / no bottles (macOS 12 Intel) | Expected — it builds from source instead. `portaudio` is small and fine; **don't** `brew install ollama`, use https://ollama.com/download/mac |
| No audio wake word on an Intel Mac | `onnxruntime` stopped shipping Intel-macOS wheels (and the last universal2 builds need macOS 13). Jarvis uses the text gate automatically — same behaviour, more CPU |
| `stt unavailable` | `pip install faster-whisper` (first run downloads ~75 MB) |
| Cycle `Cannot open display` in action errors | Run the frontend *inside* the AntiX desktop session (`DISPLAY=:0`), not from a bare TTY or SSH |
| Nothing is heard | Check `curl -s localhost:8000/health` → `noise`; run `/calibrate` somewhere quiet, and lower `JARVIS_NOISE_MARGIN` to ~1.6 |
| Clicks/fans still trigger it | `pip install webrtcvad-wheels`, then `POST /calibrate` |
| `bad substitution` on macOS | GitHub's raw CDN briefly caches `install.sh`. Your clone is fine — run it directly: `bash ~/jarvis/install.sh` |
| "Couldn't find a Jarvis backend" | Same WiFi? Router blocking broadcast? Use `python3 -m frontend.pair --host <mac-ip>` |
| "wrong or expired code" | Codes are single-use and last 15 min — `curl -X POST localhost:8000/pair/new` for a new one |
| "I couldn't reach the web, sir" | Check `curl -s localhost:8000/health` → `web`. No internet, or `JARVIS_WEB=0`; DuckDuckGo may also rate-limit — set `JARVIS_SEARX_URL` |
| Web answers look pulled from thin air | They aren't: the model only sees retrieved snippets. If results are junk the answer will be too — try a more specific query |
| Says "I'm still on the last one, sir" | A task is already running; say "stop" or wait for the report |
| Says "Hey Jarvis", nothing happens | `curl localhost:8000/health` → read `wake_mode`. Lower `JARVIS_WAKE_THRESHOLD` to `0.35`; if it says `text`, install the detector: `pip install openwakeword onnxruntime` |
| Fires when nobody asked | Raise `JARVIS_WAKE_THRESHOLD` to `0.6`–`0.7` |
| Wake model won't download | Setup needs internet once; offline, Jarvis falls back to the text gate automatically |
| Only one machine on hand? | Point `JARVIS_BACKEND` at `ws://127.0.0.1:8000/ws` and run both halves locally |

## Notes & limits

* **X11 only** — AntiX ships X11, which is what `xdotool` and `wmctrl` need.
  Wayland is not supported.
* **Same LAN required.** Everything is plain `ws://` on your local network; don't
  port-forward it to the internet (there's no auth, by design — it's a personal
  appliance behind your router). The pairing code gets you connected, it does not
  secure the connection.
* **Old Intel Macs degrade, they don't break.** On a 2017 Air running macOS 12,
  Homebrew is Tier 3 and `onnxruntime` has no wheel. The installer installs what
  works, reports what doesn't, and Jarvis runs with the text-gate wake word.
  `scripts/setup_mac.sh` deliberately does not use `set -e` for this reason.
* **Noise rejection has limits.** Rule-based DSP reliably drops fans, hum, hiss and
  keyboard clatter. Music or a TV with a human voice in it will get past the noise
  gate — that's what the wake word is for.
* **Wake word is required.** Jarvis only acts after hearing **"Hey Jarvis"**
  (unless you set `JARVIS_WAKE_MODE=off` on purpose). The Mac does listen
  continuously, but nothing is transcribed or executed until the phrase fires.
* The model is **`qwen2.5-coder:0.5b`**, as specified — small and fast, and it
  leaves room on the 8 GB Mac for Whisper and the wake-word model at the same time.
