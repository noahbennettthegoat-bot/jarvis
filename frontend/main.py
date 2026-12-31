"""
Jarvis frontend — runs on the Acer (AntiX Linux).

Responsibilities:
    * Wi-Fi link to the Mac backend (WebSocket client).
    * Executes instant actions locally via frontend/action_engine.py
      (mouse / click / type / keys / windows / volume / screenshot).
    * Speaks replies through the Acer speakers via frontend/tts.py.
    * Serves the web UI on port 8081 so you can also type commands
      and watch the transcript from a browser on the LAN.

Run on the Acer::

    python3 -m frontend.main
    # env: JARVIS_BACKEND=ws://192.168.1.23:8000/ws  JARVIS_UI_PORT=8081

Then open http://<acer-lan-ip>:8081 on the Acer, or
http://localhost:8081 if you're on the Acer itself.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Set

# Before any third-party import: hop into .venv-frontend if we were started
# with the system interpreter (a plain "python3 -m frontend.main" otherwise
# dies on the aiohttp import with no hint about the venv).
from shared.venv import bootstrap

# Entry point only: never at import time (see shared/venv.bootstrap).
if __name__ == "__main__":
    bootstrap(".venv-frontend", ("aiohttp", "websockets"))

from aiohttp import WSMsgType, web

from frontend import action_engine, tts
from shared import config
from frontend.client import BackendLink
from shared.protocol import (
    MSG_ACTION,
    MSG_CANCEL,
    MSG_ERROR,
    MSG_PROGRESS,
    MSG_RESPONSE,
    MSG_STATUS,
    MSG_TASK,
    MSG_TRANSCRIPT,
    make_message,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("jarvis.frontend")

# A paired Mac (python3 -m frontend.pair) wins; env var overrides it.
BACKEND_URL = os.environ.get("JARVIS_BACKEND") or config.backend_url()
UI_PORT = int(os.environ.get("JARVIS_UI_PORT", "8081"))
UI_HOST = os.environ.get("JARVIS_UI_HOST", "0.0.0.0")
SPEAK_REPLIES = os.environ.get("JARVIS_SPEAK", "1") == "1"
EXECUTE_ACTIONS = os.environ.get("JARVIS_EXECUTE_ACTIONS", "1") == "1"

UI_DIR = os.path.join(os.path.dirname(__file__), "ui")

# Browsers watching the UI; each gets a copy of every event.
_browsers: Set[web.WebSocketResponse] = set()
_backend_status: dict = {"backend": "connecting", "url": BACKEND_URL}
_last_reply: str = ""


# ---------------------------------------------------------------------------
# Fan-out to browser UIs
# ---------------------------------------------------------------------------


async def broadcast(event: dict) -> None:
    dead = []
    for ws in list(_browsers):
        try:
            await ws.send_json(event)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _browsers.discard(ws)


# ---------------------------------------------------------------------------
# Event handling from the Mac backend
# ---------------------------------------------------------------------------


async def on_backend_event(msg: dict) -> None:
    global _last_reply, _backend_status
    mtype = msg.get("type")

    if mtype == "link":
        _backend_status["backend"] = "online" if msg.get("connected") else "offline"
        await broadcast({"type": "link", **msg})
        return

    if mtype == MSG_STATUS:
        _backend_status = msg
        await broadcast({"type": MSG_STATUS, **msg})
        return

    if mtype == MSG_TASK:
        steps = [s.get("label", "") for s in msg.get("steps", [])]
        log.info("task plan: %s", " -> ".join(steps))
        await broadcast({"type": MSG_TASK, "steps": steps})
        return

    if mtype == MSG_PROGRESS:
        phase = msg.get("phase", "step")
        text = msg.get("text", "")
        log.info("task[%s] %s: %s", msg.get("task_id"), phase, text)
        await broadcast(
            {
                "type": MSG_PROGRESS,
                "phase": phase,
                "text": text,
                "index": msg.get("index", 0),
                "total": msg.get("total", 0),
                "details": msg.get("details"),
            }
        )
        # Ack, step narration, the report and "stopped" are all spoken here.
        if SPEAK_REPLIES and msg.get("speak", True) and text:
            await asyncio.to_thread(tts.speak, text)
        return

    if mtype == MSG_TRANSCRIPT:
        log.info("heard: %s", msg.get("text"))
        await broadcast({"type": MSG_TRANSCRIPT, "text": msg.get("text", ""), "source": msg.get("source", "")})
        return

    if mtype == MSG_ACTION:
        action = msg.get("action", "")
        params = msg.get("params") or {}
        if EXECUTE_ACTIONS:
            ok, detail = action_engine.execute(action, params)
        else:
            ok, detail = True, f"(dry run) {action}"
        log.info("action %s -> %s (%s)", action, ok, detail)
        await broadcast(
            {
                "type": "action_result",
                "action": action,
                "ok": ok,
                "detail": detail,
                "feedback": msg.get("feedback", ""),
            }
        )
        return

    if mtype == MSG_RESPONSE:
        text = msg.get("text", "")
        _last_reply = text
        log.info("reply: %s", text)
        await broadcast({"type": MSG_RESPONSE, "text": text})
        if SPEAK_REPLIES:
            # Keep the loop responsive while espeak talks.
            await asyncio.to_thread(tts.speak, text)
        return

    if mtype == MSG_ERROR:
        await broadcast({"type": MSG_ERROR, "message": msg.get("message", "")})
        return

    await broadcast(msg)


# ---------------------------------------------------------------------------
# HTTP routes
# ---------------------------------------------------------------------------


async def index(_request: web.Request) -> web.StreamResponse:
    return web.FileResponse(os.path.join(UI_DIR, "index.html"))


async def health(_request: web.Request) -> web.Response:
    return web.json_response(
        {
            "frontend": "online",
            "ui_port": UI_PORT,
            "backend_url": BACKEND_URL,
            "backend": _backend_status.get("backend", "unknown"),
            "tts": tts.status(),
            "missing_tools": action_engine.missing_tools(),
            "browsers": len(_browsers),
        }
    )


async def command(request: web.Request) -> web.Response:
    """Typed command from the UI -> forwarded to the Mac backend."""
    body = await request.json()
    text = str(body.get("text", "")).strip()
    if not text:
        return web.json_response({"ok": False, "error": "empty text"}, status=400)
    ok = await app["link"].send_text(text)
    if not ok:
        # Backend unreachable — still try instant actions locally.
        from actions.parser import parse

        cmd = parse(text)
        if cmd is not None:
            a_ok, detail = action_engine.execute(cmd.action, cmd.params)
            await broadcast({"type": "action_result", "action": cmd.action, "ok": a_ok, "detail": detail})
            return web.json_response({"ok": True, "queued": False, "local": True, "detail": detail})
        return web.json_response({"ok": False, "error": "backend offline"}, status=503)
    return web.json_response({"ok": True, "queued": True})


async def cancel(request: web.Request) -> web.Response:
    """Stop the running task (UI button / curl)."""
    ok = await app["link"].send(make_message(MSG_CANCEL))
    return web.json_response({"ok": ok})


async def ws_ui(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=25)
    await ws.prepare(request)
    _browsers.add(ws)
    await ws.send_json({"type": "hello", "backend": _backend_status, "tts": tts.status()})
    try:
        async for raw in ws:
            if raw.type != WSMsgType.TEXT:
                continue
            try:
                data = json.loads(raw.data)
            except json.JSONDecodeError:
                continue
            if data.get("type") == "command":
                await app["link"].send_text(str(data.get("text", "")))
            elif data.get("type") == MSG_CANCEL:
                await app["link"].send(make_message(MSG_CANCEL))
            elif data.get("type") == "clipboard":
                action_engine.execute("clipboard_set", {"text": _last_reply})
    finally:
        _browsers.discard(ws)
    return ws


# ---------------------------------------------------------------------------
# App wiring
# ---------------------------------------------------------------------------


async def _startup(application: web.Application) -> None:
    link = BackendLink(BACKEND_URL, on_backend_event)
    application["link"] = link
    application["link_task"] = asyncio.create_task(link.run())
    log.info("frontend UI on http://%s:%s  ->  backend %s", UI_HOST, UI_PORT, BACKEND_URL)
    if not config.load().get("backend_url") and not os.environ.get("JARVIS_BACKEND"):
        log.info("not paired yet — run `python3 -m frontend.pair` to find the Mac")


async def _cleanup(application: web.Application) -> None:
    link: BackendLink = application["link"]
    link.stop()
    application["link_task"].cancel()


def create_app() -> web.Application:
    application = web.Application()
    application.router.add_get("/", index)
    application.router.add_get("/health", health)
    application.router.add_post("/command", command)
    application.router.add_post("/cancel", cancel)
    application.router.add_get("/ws", ws_ui)
    application.router.add_static("/static", UI_DIR)
    application.on_startup.append(_startup)
    application.on_cleanup.append(_cleanup)
    return application


app = create_app()


if __name__ == "__main__":
    import sys

    from shared.net import port_in_use

    def _port_conflict_message() -> str:
        return (
            f"\nerror: port {UI_PORT} is already in use — something else is \
listening there.\n\n"
            "If this is an older Jarvis frontend still running:\n"
            "    pkill -f 'python3 -m frontend.main'\n\n"
            "see what owns it:\n"
            f"    ss -lntp | grep {UI_PORT}        # or: sudo lsof -iTCP:{UI_PORT}\n\n"
            "or run Jarvis on another port:\n"
            f"    JARVIS_UI_PORT=8082 python3 -m frontend.main\n"
        )

    if port_in_use(UI_HOST, UI_PORT):
        print(_port_conflict_message(), file=sys.stderr)
        raise SystemExit(1)

    try:
        web.run_app(app, host=UI_HOST, port=UI_PORT, print=None)
    except OSError as exc:  # lost the bind race — stay readable
        import errno

        if exc.errno == errno.EADDRINUSE:
            print(_port_conflict_message(), file=sys.stderr)
            raise SystemExit(1) from exc
        raise
