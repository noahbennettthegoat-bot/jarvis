"""
Jarvis brain — routing logic for the Mac backend.

Pipeline for every transcript / typed command:

    1. INSTANT ACTION ENGINE (actions/parser.py) — deterministic,
       no AI, no network. Mouse / click / type / keys / windows /
       volume / screenshot / time / date. If it matches, we return
       the action immediately and Ollama is never called.
    2. OLLAMA (qwen2.5-coder:0.5b) — everything else: chat, questions,
       explanations, code help. If Ollama replies with an
       ``ACTION: ...`` line (see SYSTEM_PROMPT), we re-parse that
       line through the instant engine so the Acer can execute it.
    3. Fallback — if Ollama is unreachable, return a friendly error
       instead of crashing. Instant actions still work offline.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from actions.parser import ParsedCommand, parse
from backend.ollama_client import OllamaClient


@dataclass
class BrainResult:
    """What the brain decided for one input."""

    text: str = ""  # spoken/displayed reply (may be empty for pure actions)
    action: Optional[ParsedCommand] = None  # instant action to execute on Acer
    source: str = "instant"  # "instant" | "ollama" | "fallback"


class Brain:
    def __init__(self, ollama: Optional[OllamaClient] = None):
        self.ollama = ollama or OllamaClient()
        self._history: List[Dict] = []

    # -- instant helpers -----------------------------------------------------
    @staticmethod
    def _instant_reply(cmd: ParsedCommand) -> str:
        if cmd.action == "get_time":
            return "It's " + datetime.datetime.now().strftime("%I:%M %p")
        if cmd.action == "get_date":
            return "Today is " + datetime.datetime.now().strftime("%A, %B %d, %Y")
        return cmd.feedback or "Done."

    # -- main entry ----------------------------------------------------------
    def handle(self, text: str) -> BrainResult:
        text = (text or "").strip()
        if not text:
            return BrainResult(text="", source="fallback")

        # 1) Instant action engine — no AI involved.
        cmd = parse(text)
        if cmd is not None:
            return BrainResult(
                text=self._instant_reply(cmd), action=cmd, source="instant"
            )

        # 2) Ollama for everything else.
        try:
            reply = self.ollama.chat(text, history=self._history)
        except Exception:
            reply = ""
        if reply:
            self._history.append({"role": "user", "content": text})
            self._history.append({"role": "assistant", "content": reply})
            self._history = self._history[-12:]

            # Ollama may delegate computer control back to us.
            m = re.search(r"ACTION:\s*(.+)", reply, re.IGNORECASE)
            if m:
                delegated = parse(m.group(1).strip())
                if delegated is not None:
                    spoken = self._instant_reply(delegated)
                    return BrainResult(
                        text=spoken or reply, action=delegated, source="ollama"
                    )
            return BrainResult(text=reply, source="ollama")

        # 3) Ollama unreachable — degrade gracefully.
        return BrainResult(
            text=(
                "I couldn't reach my AI brain just now. "
                "Instant commands like 'click', 'type hello', or "
                "'open firefox' still work without it."
            ),
            source="fallback",
        )
