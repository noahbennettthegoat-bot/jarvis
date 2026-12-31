"""
Jarvis backend — runs on the Intel MacBook.

Responsibilities:
    * Owns the microphone (built-in Mac mic) + Whisper STT.
    * Owns the AI brain (Ollama qwen2.5-coder:0.5b) and the instant
      action router.
    * Serves the Acer frontend over local WiFi via WebSocket.

Run on the Mac::

    cd backend && python3 -m backend.main
    # or: uvicorn backend.main:app --host 0.0.0.0 --port 8000

Endpoints:
    GET  /health     — liveness + component status (JSON)
    GET  /status     — same, human-friendly alias
    POST /command    — {"text": "..."} typed command (Acer UI / curl)
    WS   /ws         — frontend WebSocket (transcripts, actions, replies)

The Acer connects to ws://<mac-lan-ip>:8000/ws — find the Mac's LAN IP
with ``ipconfig getifaddr en0`` (see scripts/find_mac_ip.sh).
"""

from __future__ import annotations

import asyncio
import os
import socket
import time
from contextlib import asynccontextmanager
from typing import Set

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from backend.audio_capture import MicListener
from backend.brain import Brain
from backend.ollama_client import OllamaClient
from backend import tasks as taskmod
from backend import web as webmod
from backend.stt import STT
from backend.wake_word import build_wake_word
from shared.protocol import (
    MSG_ACTION,
    MSG_CANCEL,
    MSG_PROGRESS,
    MSG_RESPONSE,
    MSG_STATUS,
    MSG_TASK,
    MSG_TRANSCRIPT,
    make_message,
    validate_message,
)

HOST = os.environ.get("JARVIS_HOST", "0.0.0.0")
PORT = int(os.environ.get("JARVIS_PORT", "8000"))
AUTO_MIC = os.environ.get("JARVIS_AUTO_MIC", "1") == "1"

mic: MicListener | None = None

# "Hey Jarvis" gate -------------------------------------------------------
WAKE_GATE_SECONDS = float(os.environ.get("JARVIS_WAKE_GATE", "10"))
wake = build_wake_word()
_gate_until = 0.0  # monotonic deadline; 0 == closed


def _gate_open() -> bool:
    return time.monotonic() < _gate_until


def _open_gate() -> None:
    global _gate_until
    _gate_until = time.monotonic() + WAKE_GATE_SECONDS


def _close_gate() -> None:
    global _gate_until
    _gate_until = 0.0


async def _startup() -> None:
    global mic, _loop
    _loop = asyncio.get_running_loop()
    mic = MicListener(_on_utterance, _on_frame)
    if AUTO_MIC:
        mic.start()


async def _shutdown() -> None:
    if mic is not None:
        mic.stop()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await _startup()
    try:
        yield
    finally:
        await _shutdown()


app = FastAPI(title="Jarvis Backend (Mac)", version="1.0.0", lifespan=lifespan)


ollama = OllamaClient()
brain = Brain(ollama)
stt = STT()

HONORIFIC = os.environ.get("JARVIS_HONORIFIC", "sir")


async def _emit_task_event(event: dict) -> None:
    """Turn a task progress event into protocol messages for the Acer."""
    payload = dict(event)
    await broadcast(make_message(MSG_PROGRESS, **payload))


async def _emit_task_action(payload: dict) -> None:
    await broadcast(
        make_message(
            MSG_ACTION,
            action=payload.get("action", ""),
            params=payload.get("params", {}),
            feedback=payload.get("feedback", ""),
        )
    )


runner = taskmod.TaskRunner(
    ollama=ollama,
    emit=_emit_task_event,
    emit_action=_emit_task_action,
    honorific=HONORIFIC,
)
_clients: Set[WebSocket] = set()
_loop: asyncio.AbstractEventLoop | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def lan_ip() -> str:
    """Best-effort LAN IP of this Mac (for display / docs)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def status_payload() -> dict:
    return {
        "backend": "online",
        "mac_lan_ip": lan_ip(),
        "port": PORT,
        "ollama": "online" if ollama.is_available() else "offline",
        "ollama_model": ollama.model,
        "ollama_models": ollama.list_models(),
        "stt": stt.status,
        "mic": mic.status if mic else "not started",
        "wake": wake.status,
        "wake_mode": wake.mode,
        "wake_phrase": wake.phrase,
        "web": webmod.status(),
        "task_running": runner.running,
        "frontend_clients": len(_clients),
    }


async def broadcast(msg: dict) -> None:
    dead = set()
    for ws in list(_clients):
        try:
            await ws.send_json(msg)
        except Exception:
            dead.add(ws)
    _clients.difference_update(dead)


async def handle_text(text: str, source: str) -> None:
    """
    Run one transcript/command: multi-step task first, then brain.

    Tasks are handled here (not in Brain) because they need to stream
    progress to the Acer while they run — an acknowledgement, per-step
    narration, then the report — which a blocking brain call cannot do.
    """
    text = (text or "").strip()
    if not text:
        return

    await broadcast(make_message(MSG_TRANSCRIPT, text=text, source=source))

    if taskmod.is_cancel(text):
        stopped = runner.cancel()
        if stopped:
            return
        await broadcast(make_message(MSG_RESPONSE, text=f"Nothing to stop{HONORIFIC and ', ' + HONORIFIC}."))
        return

    plan = taskmod.plan_task(text)
    if plan is not None:
        if runner.running:
            await broadcast(
                make_message(
                    MSG_RESPONSE,
                    text=f"I'm still on the last one{HONORIFIC and ', ' + HONORIFIC} — say stop to interrupt me.",
                )
            )
            return
        task_id = runner.next_task_id()
        await broadcast(
            make_message(MSG_TASK, task_id=task_id, steps=[s.as_dict() for s in plan.steps])
        )
        await runner.run(plan, task_id=task_id)
        # Stay open for a follow-up so commands can be given back-to-back.
        _open_gate()
        return

    result = await asyncio.to_thread(brain.handle, text)
    if result.action is not None:
        await broadcast(
            make_message(
                MSG_ACTION,
                action=result.action.action,
                params=result.action.params,
                feedback=result.action.feedback,
            )
        )
    if result.text:
        await broadcast(make_message(MSG_RESPONSE, text=result.text))


def _on_frame(pcm_bytes: bytes) -> None:
    """Every 30 ms of mic audio — feed the wake-word detector."""
    if wake.feed(pcm_bytes):
        _open_gate()


def _on_utterance(pcm_bytes: bytes) -> None:
    """
    One detected utterance (background thread) -> gate -> STT -> brain.

    With the audio detector, nothing is transcribed until "hey jarvis"
    is heard — that's the whole point. With the text detector, we must
    transcribe first and then check the phrase.
    """
    if wake.uses_audio_detector and not _gate_open():
        return  # not addressed to Jarvis — don't even run Whisper

    text = stt.transcribe_pcm(pcm_bytes)
    if not text:
        return

    found, remainder = wake.strip(text)
    if found:
        if not remainder:
            # Just "hey jarvis" — stop listening for the command.
            _open_gate()
            wake.reset()
            return
        text = remainder
        _close_gate()
    elif not _gate_open():
        return  # wake phrase required and absent
    else:
        _close_gate()

    wake.reset()
    _dispatch(text, "mac_mic")


def _dispatch(text: str, source: str) -> None:
    """Hand a finished command to the async side (mic runs on a thread)."""
    if _loop is not None:
        asyncio.run_coroutine_threadsafe(handle_text(text, source), _loop)


def _clean_typed(text: str) -> str:
    """
    Typed input (Acer UI / HTTP) never needs the wake word, but strip it
    if the user types it anyway: "hey jarvis click" -> "click".
    """
    found, remainder = wake.strip(text or "")
    return remainder if found else (text or "").strip()


# ---------------------------------------------------------------------------
# HTTP endpoints
# ---------------------------------------------------------------------------


@app.get("/health")
async def health():
    return JSONResponse(status_payload())


@app.get("/status")
async def status():
    return JSONResponse(status_payload())


class CommandIn(BaseModel):
    text: str


@app.post("/command")
async def command(body: CommandIn):
    """Typed command — used by the Acer UI input box and by curl."""
    text = _clean_typed(body.text)
    if not text:
        return {"ok": False, "error": "nothing to do after the wake word"}
    asyncio.create_task(handle_text(text, "api"))
    return {"ok": True, "text": text}


@app.post("/cancel")
async def cancel():
    """Stop whatever Jarvis is doing right now."""
    stopped = runner.cancel()
    if not stopped:
        return {"ok": False, "error": "nothing running"}
    return {"ok": True, "cancelled": True}


@app.get("/", response_class=HTMLResponse)
async def index():
    s = status_payload()
    return f"""<!doctype html><title>Jarvis Backend</title>
<h1>Jarvis Backend — online</h1>
<p>Mac LAN IP: <b>{s['mac_lan_ip']}</b> &middot; Port: <b>{s['port']}</b></p>
<p>Ollama: {s['ollama']} ({s['ollama_model']}) &middot; STT: {s['stt']} &middot; Mic: {s['mic']}</p>
<p>Wake word: <b>{s['wake']}</b> &middot; Web: {s['web']}</p>
<p>Frontend clients connected: {s['frontend_clients']}</p>
<p>Acer frontend should connect to <code>ws://{s['mac_lan_ip']}:{s['port']}/ws</code></p>
"""


# ---------------------------------------------------------------------------
# WebSocket — Acer frontend link
# ---------------------------------------------------------------------------


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    _clients.add(ws)
    try:
        await ws.send_json(make_message(MSG_STATUS, **status_payload()))
        while True:
            data = await ws.receive_json()
            if not validate_message(data):
                continue
            t = data.get("type")
            if t == MSG_TRANSCRIPT:
                # Frontend sent a typed/spoken command.
                text = _clean_typed(str(data.get("text", "")))
                if text:
                    asyncio.create_task(handle_text(text, "acer_ui"))
            elif t == MSG_CANCEL:
                runner.cancel()
            elif t == "ping":
                await ws.send_json(make_message("pong"))
    except WebSocketDisconnect:
        pass
    finally:
        _clients.discard(ws)


if __name__ == "__main__":
    import uvicorn

    print(f"Jarvis backend on http://{lan_ip()}:{PORT}  (Acer: ws://{lan_ip()}:{PORT}/ws)")
    uvicorn.run(app, host=HOST, port=PORT)
