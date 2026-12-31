"""
WiFi link: Acer frontend -> Mac backend WebSocket.

Connects to ``ws://<mac-ip>:8000/ws``, sends transcripts/commands,
receives actions + replies, auto-reconnects with backoff if the Mac
sleeps or the WiFi drops. Pure ``websockets`` client (one pip dep).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Awaitable, Callable, Optional

import websockets

log = logging.getLogger("jarvis.frontend.client")

OnEvent = Callable[[dict], Awaitable[None]]


class BackendLink:
    def __init__(self, url: str, on_event: OnEvent):
        self.url = url
        self.on_event = on_event
        self._ws: Optional[websockets.WebSocketClientProtocol] = None
        self._connected = asyncio.Event()
        self._stop = asyncio.Event()
        self._backoff = 1.0

    @property
    def connected(self) -> bool:
        return self._ws is not None and self._connected.is_set()

    async def run(self) -> None:
        """Maintain the connection forever (until :meth:`stop`)."""
        while not self._stop.is_set():
            try:
                async with websockets.connect(
                    self.url, ping_interval=20, ping_timeout=20, max_size=2**20
                ) as ws:
                    self._ws = ws
                    self._connected.set()
                    self._backoff = 1.0
                    log.info("connected to backend %s", self.url)
                    await self.on_event({"type": "link", "connected": True, "url": self.url})
                    async for raw in ws:
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        await self.on_event(msg)
            except Exception as exc:
                log.warning("backend link down: %s", exc)
            finally:
                self._ws = None
                self._connected.clear()
                await self.on_event({"type": "link", "connected": False, "url": self.url})

            if self._stop.is_set():
                break
            await asyncio.sleep(self._backoff)
            self._backoff = min(self._backoff * 1.7, 15.0)

    async def send(self, msg: dict) -> bool:
        """Send one message; returns False if the link is down."""
        ws = self._ws
        if ws is None:
            return False
        try:
            await ws.send(json.dumps(msg))
            return True
        except Exception:
            return False

    async def send_text(self, text: str) -> bool:
        from shared.protocol import MSG_TRANSCRIPT, make_message

        return await self.send(make_message(MSG_TRANSCRIPT, text=text, source="acer_ui"))

    async def wait_connected(self, timeout: float = 5.0) -> bool:
        try:
            await asyncio.wait_for(self._connected.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False

    def stop(self) -> None:
        self._stop.set()
