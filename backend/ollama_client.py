"""
Ollama client for the Mac backend.

Talks to a local Ollama daemon (default http://127.0.0.1:11434) running
``qwen2.5-coder:0.5b`` — small enough to run comfortably in 8 GB RAM on
an Intel MacBook alongside Whisper-tiny STT.

Uses only the standard library (urllib) so there are no extra pip deps
for this module. All calls are synchronous with a timeout; the brain
calls them from a thread pool so the event loop never blocks.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import List, Optional

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5-coder:0.5b")
OLLAMA_TIMEOUT = float(os.environ.get("OLLAMA_TIMEOUT", "60"))

SYSTEM_PROMPT = (
    "You are Jarvis, a helpful local AI assistant running on the user's "
    "own computers. Answer concisely and naturally. "
    "You do NOT control the mouse, keyboard, or windows directly — "
    "the user has a separate instant action engine for that. "
    "If the user asks you to move the mouse, click, type, press keys, "
    "open apps, or control windows, reply with exactly one line in this "
    "format and nothing else: ACTION: <the user's request rephrased as a "
    "short command>. Otherwise just answer the question normally."
)


class OllamaClient:
    def __init__(
        self,
        host: str = OLLAMA_HOST,
        model: str = OLLAMA_MODEL,
        timeout: float = OLLAMA_TIMEOUT,
    ):
        self.host = host.rstrip("/")
        self.model = model
        self.timeout = timeout

    # -- low level -----------------------------------------------------------
    def _post(self, path: str, payload: dict) -> dict:
        url = f"{self.host}{path}"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _get(self, path: str) -> dict:
        url = f"{self.host}{path}"
        with urllib.request.urlopen(url, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    # -- public API ----------------------------------------------------------
    def is_available(self) -> bool:
        try:
            self._get("/api/tags")
            return True
        except Exception:
            return False

    def list_models(self) -> List[str]:
        try:
            data = self._get("/api/tags")
            return [m.get("name", "") for m in data.get("models", [])]
        except Exception:
            return []

    def chat(self, user_text: str, history: Optional[List[dict]] = None) -> str:
        """Send one user turn to the model and return the reply text."""
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        if history:
            messages.extend(history[-6:])
        messages.append({"role": "user", "content": user_text})
        data = self._post(
            "/api/chat",
            {"model": self.model, "messages": messages, "stream": False},
        )
        return data.get("message", {}).get("content", "").strip()

    def generate(self, prompt: str) -> str:
        data = self._post(
            "/api/generate",
            {"model": self.model, "prompt": prompt, "stream": False},
        )
        return data.get("response", "").strip()
