"""
Pairing — the Mac shows a code, the other computer types it in.

Typing IP addresses is the worst part of setting up a two-machine system, so:

1. The backend prints a short code in the Mac's terminal (and serves it from
   ``GET /pair/info``).
2. The Acer finds the Mac automatically over UDP broadcast
   (:mod:`backend.discovery`) and asks for that code.
3. ``POST /pair`` checks it and hands back the WebSocket URL. The Acer saves it
   in ``~/.config/jarvis/config.json`` and never asks again.

Codes are single-use, expire after ``JARVIS_PAIR_TTL`` seconds, and rotate after
a handful of wrong guesses. Alphabet omits lookalikes (0/O, 1/I/L) because this
is read off a screen and typed on another keyboard.

**This is convenience, not authentication.** The LAN protocol has no auth by
design; pairing stops you typing an IP and stops a *casual* neighbour from
joining, nothing more. Don't expose the backend to the internet.
"""

from __future__ import annotations

import logging
import os
import secrets
import time
from typing import Dict, Optional

log = logging.getLogger("jarvis.pair")

ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"  # no 0/O/1/I/L (removed from the set)
CODE_LENGTH = int(os.environ.get("JARVIS_PAIR_CODE_LENGTH", "6"))
TTL_SECONDS = float(os.environ.get("JARVIS_PAIR_TTL", str(15 * 60)))
MAX_ATTEMPTS = int(os.environ.get("JARVIS_PAIR_ATTEMPTS", "8"))


def generate_code(length: int = CODE_LENGTH) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def normalise(code: str) -> str:
    """Accept "a c 7-k2q", "AC7K2Q", "ac7k2q" — all the same code."""
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())


class PairingManager:
    """Holds the current code and decides whether a pair request is allowed."""

    def __init__(self, ttl: float = TTL_SECONDS, max_attempts: int = MAX_ATTEMPTS):
        self.ttl = ttl
        self.max_attempts = max_attempts
        self._code = generate_code()
        self._issued_at = time.time()
        self._attempts = 0
        self._closed = False
        self._devices: Dict[str, float] = {}

    # -- state ---------------------------------------------------------------
    @property
    def code(self) -> str:
        self._rotate_if_expired()
        return self._code

    @property
    def pairing_open(self) -> bool:
        """
        Are we accepting pairings? A code going stale rotates it rather than
        closing the door — otherwise the Mac would quietly stop accepting new
        computers after 15 minutes, which is baffling to debug.
        """
        return not self._closed

    @property
    def expires_in(self) -> int:
        return max(0, int(self.ttl - (time.time() - self._issued_at)))

    @property
    def devices(self) -> Dict[str, float]:
        return dict(self._devices)

    def rotate(self) -> str:
        self._code = generate_code()
        self._issued_at = time.time()
        self._attempts = 0
        log.info("new pairing code issued: %s", format_code(self._code))
        return self._code

    def _rotate_if_expired(self) -> None:
        if self._closed:
            return
        if time.time() - self._issued_at >= self.ttl:
            self.rotate()

    def close(self) -> None:
        """Stop accepting pair requests (after a successful pair)."""
        self._closed = True
        self._code = ""

    def reopen(self) -> str:
        """Allow pairing again (after pairing one computer, you may want another)."""
        self._closed = False
        return self.rotate()

    # -- verify --------------------------------------------------------------
    def verify(self, code: str, device: str = "") -> bool:
        """
        Check a code. Wrong guesses are counted; too many rotates the code.
        Successful pairing is single-use.
        """
        self._rotate_if_expired()
        if not self._code:
            return False

        if normalise(code) != self._code:
            self._attempts += 1
            log.warning("pairing: wrong code from %s (%d/%d)",
                        device or "unknown", self._attempts, self.max_attempts)
            if self._attempts >= self.max_attempts:
                self.rotate()
            return False

        self._devices[device or "unknown"] = time.time()
        self.close()  # one-time use
        log.info("paired with %s", device or "unknown")
        return True

    def info(self, host: str, port: int, name: str) -> dict:
        return {
            "pairing": self.pairing_open,
            "code": self.code if self.pairing_open else "",
            "expires_in": self.expires_in,
            "host": host,
            "port": port,
            "name": name,
            "ws_url": f"ws://{host}:{port}/ws",
        }


def format_code(code: str) -> str:
    """AC7K2Q -> "AC7-K2Q" — easier to read across two screens."""
    half = len(code) // 2
    return f"{code[:half]}-{code[half:]}" if half else code


def banner(code: str, host: str, port: int) -> str:
    """The box printed in the Mac's terminal."""
    pretty = format_code(normalise(code))
    lines = [
        "JARVIS PAIRING CODE",
        "",
        pretty,
        "",
        "On the Acer / other computer, run:",
        "    python3 -m frontend.pair",
        "and type this code when it asks.",
        "",
        f"Mac: {host}:{port}",
    ]
    width = max(len(l) for l in lines) + 4
    out = ["", "  \u256d" + "\u2500" * width + "\u256e"]
    for line in lines:
        out.append("  \u2502 " + line.ljust(width - 1) + "\u2502")
    out.append("  \u2570" + "\u2500" * width + "\u256f")
    out.append("")
    return "\n".join(out)


if __name__ == "__main__":  # python3 -m backend.pairing
    print(banner(format_code(generate_code()), "192.168.1.23", 8000))
