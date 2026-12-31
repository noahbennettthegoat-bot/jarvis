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
from contextlib import asynccontextmanager
from typing import Set

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from backend.audio_capture import MicListener
from backend.brain import Brain
from backend.ollama_client import OllamaClient
from backend.stt import STT
from shared.protocol import (
    MSG_ACTION,
    MSG_RESPONSE,
    MSG_STATUS,
    MSG_TRANSCRIPT,
    make_message,
    validate_message,
)

HOST = os.environ.get("JARVIS_HOST", "0.0.0.0")
PORT = int(os.environ.get("JARVIS_PORT", "8000"))
AUTO_MIC = os.environ.get("JARVIS_AUTO_MIC", "1") == "1"

mic: MicListener | None = None


async def _startup() -> None:
    global mic, _loop
    _loop = asyncio.get_running_loop()
    mic = MicListener(_on_utterance)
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
    """Run one transcript/command through the brain and broadcast results."""
    await broadcast(make_message(MSG_TRANSCRIPT, text=text, source=source))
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


def _on_utterance(pcm_bytes: bytes) -> None:
    """Mic callback (background thread) -> STT -> brain (async)."""
    text = stt.transcribe_pcm(pcm_bytes)
    if not text:
        return
    if _loop is not None:
        asyncio.run_coroutine_threadsafe(handle_text(text, "mac_mic"), _loop)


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
    asyncio.create_task(handle_text(body.text, "api"))
    return {"ok": True, "text": body.text}


@app.get("/", response_class=HTMLResponse)
async def index():
    s = status_payload()
    return f"""<!doctype html><title>Jarvis Backend</title>
<h1>Jarvis Backend — online</h1>
<p>Mac LAN IP: <b>{s['mac_lan_ip']}</b> &middot; Port: <b>{s['port']}</b></p>
<p>Ollama: {s['ollama']} ({s['ollama_model']}) &middot; STT: {s['stt']} &middot; Mic: {s['mic']}</p>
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
                asyncio.create_task(handle_text(str(data.get("text", "")), "acer_ui"))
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
