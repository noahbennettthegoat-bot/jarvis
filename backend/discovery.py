"""
LAN discovery — how the Acer finds the Mac without being told an IP.

The backend answers a UDP broadcast; the frontend broadcasts and listens. No
mDNS daemon, no extra dependency, works on a flat home network.

    Acer  ──► UDP broadcast :8099  "JARVIS_DISCOVER_V1"
    Mac   ──► UDP unicast          {"jarvis":1,"name":"...","host":"...","port":8000}

Broadcasts don't cross subnets or most guest-WiFi isolation, which is fine: if
discovery fails, ``frontend.pair --host <ip>`` still works.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from typing import List, Optional

log = logging.getLogger("jarvis.discovery")

DISCOVERY_PORT = int(__import__("os").environ.get("JARVIS_DISCOVERY_PORT", "8099"))
MAGIC = b"JARVIS_DISCOVER_V1"
REPLY_TIMEOUT = 2.0


class DiscoveryResponder:
    """Replies to discovery broadcasts so the frontend can find this Mac."""

    def __init__(self, host: str, port: int, name: str, pairing_open: bool = True):
        self.host = host
        self.port = port
        self.name = name
        self.pairing_open = pairing_open
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()

    def start(self) -> bool:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            except OSError:
                pass
            sock.bind(("", DISCOVERY_PORT))
            sock.settimeout(0.5)
        except OSError as exc:
            log.warning("discovery unavailable on UDP %d (%s)", DISCOVERY_PORT, exc)
            return False

        self._sock = sock
        self._thread = threading.Thread(target=self._serve, daemon=True, name="discovery")
        self._thread.start()
        log.info("discovery listening on UDP %d", DISCOVERY_PORT)
        return True

    def _payload(self) -> bytes:
        return json.dumps(
            {
                "jarvis": 1,
                "name": self.name,
                "host": self.host,
                "port": self.port,
                "pairing": self.pairing_open,
                "ws_url": f"ws://{self.host}:{self.port}/ws",
            }
        ).encode()

    def _serve(self) -> None:
        while not self._stop.is_set() and self._sock is not None:
            try:
                data, addr = self._sock.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                break
            if data.strip() == MAGIC:
                try:
                    self._sock.sendto(self._payload(), addr)
                    log.debug("discovery reply sent to %s", addr[0])
                except OSError:
                    pass

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2)


def discover(timeout: float = REPLY_TIMEOUT, port: int = DISCOVERY_PORT) -> List[dict]:
    """
    Broadcast for Jarvis backends and return whoever answered.

    Returns a list of dicts with at least ``host``, ``port`` and ``name``.
    Never raises; returns [] if nothing is found.
    """
    found: List[dict] = []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.settimeout(0.4)
    except OSError as exc:
        log.warning("discovery socket failed: %s", exc)
        return []

    try:
        for target in ("255.255.255.255", "127.0.0.1"):
            try:
                sock.sendto(MAGIC, (target, port))
            except OSError:
                pass

        deadline = time.time() + timeout
        seen = set()
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                info = json.loads(data.decode())
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if not info.get("jarvis"):
                continue
            key = (info.get("host"), info.get("port"))
            if key in seen:
                continue
            seen.add(key)
            info.setdefault("host", addr[0])
            found.append(info)
    finally:
        try:
            sock.close()
        except OSError:
            pass

    return found
