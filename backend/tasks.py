"""
Multi-step tasks — "do this, then that, and report back".

This is what makes Jarvis act back-to-back instead of answering one thing at a
time. A spoken request is decomposed into an ordered plan, acknowledged out
loud ("On it, sir"), executed step by step with progress updates, and then
reported back — before going straight back to listening.

    "Hey Jarvis, can you search the web and see what's the best current AI?"
        → ack:  "On it, sir."
        → step: "Searching the web, sir."
        → done: "Here's what I found, sir. …"

    "Hey Jarvis, open firefox and then search the web for AI news"
        → 2 steps: open_app, web_search

Planning is **deterministic** — regex and keyword rules, no model call. That
keeps the plan predictable and instant, exactly like the instant action engine,
and means multi-step work still functions when Ollama is unavailable. The model
is only used to *summarise what was retrieved*, never to decide what to do.

Cancellation: any of "stop", "cancel", "never mind", "abort" (spoken or typed)
sets a flag that is checked between steps and before the report is spoken.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from actions.parser import parse
from backend import web as webmod

log = logging.getLogger("jarvis.tasks")

EmitFn = Callable[[Dict[str, Any]], Awaitable[None]]

ACKS = (
    "On it, sir.",
    "Right away, sir.",
    "Yes sir — on it.",
    "Checking now, sir.",
)

CANCEL_WORDS = {
    "stop", "stop it", "cancel", "cancel that", "never mind", "nevermind",
    "abort", "forget it", "quit that", "stand down", "belay that",
}

# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

_POLITE = re.compile(
    r"^(?:(?:and\s+)?(?:can|could|would|will|are)\s+you|please|kindly|"
    r"i\s+(?:want|need)\s+you\s+to|go\s+and|just|now)\s+",
    re.IGNORECASE,
)

# "search the web", "look it up online", "google X", "check the internet"
_WEB_VERBS = (
    "search the web", "search the internet", "search online", "search up",
    "look up", "look online", "look on the web", "google", "check online",
    "check the web", "check the internet", "find out about", "see online",
)
_WEB_HINT = re.compile(r"\b(web|online|internet)\b", re.IGNORECASE)

# Words to peel off the front of a search clause to get the actual query.
_QUERY_STRIP = [
    r"the\s+web\s+for",
    r"the\s+internet\s+for",
    r"online\s+for",
    r"the\s+web\s+(?:and\s+)?(?:see|check|find\s+out|tell\s+me|report)",
    r"the\s+web",
    r"the\s+internet",
    r"online",
    r"for",
    r"about",
    r"and\s+then\s+(?:see|check|tell\s+me|let\s+me\s+know|report(?:\s+back)?)",
    r"and\s+(?:see|check|tell\s+me|let\s+me\s+know|report(?:\s+back)?|find\s+out)",
    r"to\s+see",
    r"to\s+find\s+out",
    r"and\s+report\s+back",
]
_INTERROGATIVE = re.compile(
    r"^(?:what(?:'s|s|\s+is|\s+are)|which(?:\s+is|\s+are)?|who(?:\s+is|\s+are)?|"
    r"tell\s+me|show\s+me|the|a|an)\s+",
    re.IGNORECASE,
)


@dataclass
class Step:
    kind: str  # "web_search" | "action"
    label: str
    params: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"kind": self.kind, "label": self.label}


@dataclass
class Plan:
    text: str
    steps: List[Step]
    question: str = ""

    def as_dict(self) -> dict:
        return {"text": self.text, "steps": [s.as_dict() for s in self.steps]}


def is_cancel(text: str) -> bool:
    return (text or "").strip().lower().rstrip(".!?") in CANCEL_WORDS


def _strip_polite(text: str) -> str:
    t = text.strip()
    changed = True
    while changed:
        changed = False
        new = _POLITE.sub("", t, count=1).strip()
        if new != t:
            t, changed = new, True
    return t


def _has_web_intent(clause: str) -> bool:
    low = clause.lower()
    if any(v in low for v in _WEB_VERBS):
        return True
    # "search … web/online" in any order
    if re.search(r"\b(search|look|check|find)\w*\b", low) and _WEB_HINT.search(low):
        return True
    return False


def extract_query(clause: str) -> str:
    """
    "search the web and see what's the best current AI" -> "best current AI"
    """
    q = _strip_polite(clause).lower()
    # Drop the longest matching web verb first.
    for verb in sorted(_WEB_VERBS, key=len, reverse=True):
        if verb in q:
            q = q.replace(verb, " ", 1)
            break
    q = re.sub(r"\s+", " ", q).strip()
    for pattern in _QUERY_STRIP:
        q = re.sub(rf"^{pattern}\s+", "", q, flags=re.IGNORECASE).strip()

    # Drop a trailing request for commentary: "… and tell me what to wear".
    q = re.sub(
        r"\s+(?:and|then)\s+(?:tell|let|report|show|see|check|find)\b.*$",
        "",
        q,
        flags=re.IGNORECASE,
    ).strip()

    # Trailing web hints belong to the instruction, not the query. Only the
    # trailing edge is stripped, so "search the web for online courses" keeps
    # its meaning.
    q = re.sub(
        r"\s+(?:online|on\s+the\s+web|on\s+the\s+internet|the\s+web|the\s+internet)$",
        "",
        q,
        flags=re.IGNORECASE,
    ).strip()

    for _ in range(3):  # "what is the best" -> "best"
        new = _INTERROGATIVE.sub("", q, count=1).strip()
        if new == q:
            break
        q = new
    q = re.sub(r"^[^\w]+|[^\w]+$", "", q).strip()
    return q.strip() or _strip_polite(clause).strip()


def _web_step(clause: str) -> Step:
    query = extract_query(clause)
    return Step(
        kind="web_search",
        label=f"Search the web for “{query}”",
        params={"query": query, "question": _strip_polite(clause)},
    )


def _infer(clause: str) -> Optional[Step]:
    """Best guess at what one clause is asking for, or None."""
    if not clause.strip():
        return None
    if _has_web_intent(clause):
        return _web_step(clause)
    cmd = parse(clause)
    if cmd is not None:
        return Step(
            kind="action",
            label=cmd.feedback or cmd.action.replace("_", " "),
            params={"command": cmd},
        )
    return None


_SPLITTERS = (" and then ", " then ", " after that ", " and also ", "; ", " and ")


def _split_clauses(text: str) -> List[str]:
    """
    Split a request into clauses, but only where the split is meaningful.

    "open firefox and then search the web for news" -> 2 clauses
    "search the web for best ai and machine learning" -> 1 clause (the "and"
    belongs to the query, not to a second action)
    """
    for conn in _SPLITTERS:
        if conn not in text:
            continue
        parts = [p.strip(" ,") for p in text.split(conn)]
        parts = [p for p in parts if p]
        if len(parts) < 2:
            continue
        if conn.strip() == "and":
            # Only split if every part stands alone as a request.
            if all(_infer(p) is not None for p in parts):
                return parts
            continue
        return parts
    return [text.strip()]


def plan_task(text: str) -> Optional[Plan]:
    """
    Build a multi-step plan, or return None if this is a single instant
    command / ordinary chat (handled elsewhere).
    """
    raw = (text or "").strip()
    if not raw:
        return None
    cleaned = _strip_polite(raw.rstrip(".!? "))

    clauses = _split_clauses(cleaned)
    steps: List[Step] = []
    trailing_question = ""

    for clause in clauses:
        step = _infer(clause)
        if step is not None:
            steps.append(step)
        elif steps:
            # Not an action on its own — remember it as report context.
            trailing_question = _strip_polite(clause)

    if not steps:
        return None

    has_web = any(s.kind == "web_search" for s in steps)
    multi = len(steps) > 1
    # One plain action is the instant engine's job — no ceremony needed.
    if not has_web and not multi:
        return None

    if trailing_question:
        for step in reversed(steps):
            if step.kind == "web_search":
                step.params["question"] = (
                    step.params.get("question", "") + " " + trailing_question
                ).strip()
                break

    question = trailing_question or (
        steps[-1].params.get("question") or steps[-1].params.get("query", "") if steps else ""
    )
    return Plan(text=raw, steps=steps, question=str(question))


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------


class TaskRunner:
    """
    Executes a :class:`Plan`, emitting progress events as it goes.

    ``emit`` receives protocol-style dicts:
        {"phase": "ack"|"step"|"done"|"cancelled"|"error",
         "task_id": str, "text": str, "speak": bool, ...}
    """

    def __init__(
        self,
        ollama=None,
        emit: Optional[EmitFn] = None,
        emit_action: Optional[EmitFn] = None,
        honorific: str = "sir",
    ):
        self.ollama = ollama
        self.emit = emit
        self.emit_action = emit_action
        self.honorific = honorific
        self._cancel = threading.Event()
        self._running = False
        self._task_id: Optional[str] = None
        self._counter = 0

    # -- state ---------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._running

    @property
    def task_id(self) -> Optional[str]:
        return self._task_id

    def cancel(self) -> bool:
        """Ask the running task to stop. Returns False if nothing is running."""
        if not self._running:
            return False
        self._cancel.set()
        log.info("task %s: cancel requested", self._task_id)
        return True

    def next_task_id(self) -> str:
        """Reserve an id before the plan is announced."""
        self._counter += 1
        return f"t{self._counter}"

    # -- helpers -------------------------------------------------------------
    def _addr(self, comma: bool = True) -> str:
        if not self.honorific:
            return ""
        return ("," if comma else "") + " " + self.honorific

    async def _send(self, event: Dict[str, Any]) -> None:
        if self.emit is not None:
            try:
                await self.emit(event)
            except Exception as exc:  # a dead websocket must not kill the task
                log.warning("task emit failed: %s", exc)

    # -- main ----------------------------------------------------------------
    async def run(self, plan: Plan, task_id: Optional[str] = None) -> Dict[str, Any]:
        if task_id is None:
            task_id = self.next_task_id()
        self._task_id = task_id
        self._cancel.clear()
        self._running = True
        results: List[Dict[str, Any]] = []
        spoken_bits: List[str] = []
        ack = random.choice(ACKS)
        if self.honorific == "" :
            ack = ack.replace(", sir", "").replace(" sir", "")

        try:
            await self._send(
                {
                    "phase": "ack",
                    "task_id": self._task_id,
                    "text": ack,
                    "speak": True,
                    "plan": plan.as_dict(),
                    "index": 0,
                    "total": len(plan.steps),
                }
            )

            for i, step in enumerate(plan.steps, 1):
                if self._cancel.is_set():
                    return await self._finish_cancelled(results)

                narration = self._narration(step)
                await self._send(
                    {
                        "phase": "step",
                        "task_id": self._task_id,
                        "text": narration,
                        "speak": True,
                        "index": i,
                        "total": len(plan.steps),
                        "kind": step.kind,
                        "label": step.label,
                    }
                )

                if step.kind == "web_search":
                    outcome = await self._run_web_step(step, plan)
                    results.append(outcome)
                    if outcome["text"]:
                        spoken_bits.append(outcome["text"])
                elif step.kind == "action":
                    outcome = await self._run_action_step(step)
                    results.append(outcome)
                    if outcome.get("speak_text"):
                        spoken_bits.append(outcome["speak_text"])

            if self._cancel.is_set():
                return await self._finish_cancelled(results)

            report = self._compose_report(plan, results, spoken_bits)
            await self._send(
                {
                    "phase": "done",
                    "task_id": self._task_id,
                    "text": report,
                    "speak": True,
                    "index": len(plan.steps),
                    "total": len(plan.steps),
                    "details": results,
                }
            )
            return {"ok": True, "text": report, "details": results}
        finally:
            self._running = False

    # -- steps ---------------------------------------------------------------
    def _narration(self, step: Step) -> str:
        if step.kind == "web_search":
            query = step.params.get("query", "")
            return f"Searching the web for {query}{self._addr()}."
        return f"{step.label}{self._addr()}."

    async def _run_web_step(self, step: Step, plan: Plan) -> Dict[str, Any]:
        query = step.params.get("query", "")
        question = step.params.get("question") or query
        try:
            found = await asyncio.to_thread(webmod.search, query)
        except Exception as exc:  # to_thread already guards; belt and braces
            log.warning("search exploded: %s", exc)
            found = []

        if not found:
            return {
                "kind": "web_search",
                "query": query,
                "ok": False,
                "text": "",
                "error": "no results",
                "results": [],
            }

        summary = await asyncio.to_thread(webmod.answer, question, found, self.ollama)
        return {
            "kind": "web_search",
            "query": query,
            "ok": True,
            "text": summary.get("text", ""),
            "grounded": summary.get("grounded", False),
            "source": summary.get("source", ""),
            "results": [r.as_dict() for r in found[:5]],
        }

    async def _run_action_step(self, step: Step) -> Dict[str, Any]:
        cmd = step.params.get("command")
        if cmd is None:
            return {"kind": "action", "ok": False, "text": ""}
        if self.emit_action is not None:
            try:
                await self.emit_action(
                    {
                        "action": cmd.action,
                        "params": cmd.params,
                        "feedback": cmd.feedback,
                        "task_id": self._task_id,
                    }
                )
            except Exception as exc:
                log.warning("action emit failed: %s", exc)
        return {
            "kind": "action",
            "ok": True,
            "action": cmd.action,
            "text": "",
            "speak_text": "",  # the action engine's own feedback is enough
        }

    # -- reports -------------------------------------------------------------
    def _compose_report(
        self, plan: Plan, results: List[Dict[str, Any]], spoken_bits: List[str]
    ) -> str:
        addr = self._addr()

        failed = [r for r in results if r.get("kind") == "web_search" and not r.get("ok")]
        web_ok = [r for r in results if r.get("kind") == "web_search" and r.get("ok")]
        actions = [r for r in results if r.get("kind") == "action"]

        if failed and not web_ok:
            return (
                f"I couldn't reach the web{addr} — the connection looks down. "
                "Everything local still works."
            )

        parts: List[str] = []
        if spoke := [b for b in spoken_bits if b]:
            parts.append("Here's what I found" + addr + ". " + " ".join(spoke))

        if actions and not web_ok:
            done = ", ".join(r.get("action", "").replace("_", " ") for r in actions)
            parts.append(f"Done{addr} — {done}.")

        if web_ok:
            top = web_ok[-1]["results"][0] if web_ok[-1].get("results") else None
            if top:
                parts.append(f"Top source: {top['title']}.")

        if not parts:
            return f"All done{addr}."
        return " ".join(parts).strip()

    async def _finish_cancelled(self, results: List[Dict[str, Any]]) -> Dict[str, Any]:
        text = f"Stopped{self._addr()}."
        await self._send(
            {
                "phase": "cancelled",
                "task_id": self._task_id,
                "text": text,
                "speak": True,
                "details": results,
            }
        )
        return {"ok": False, "cancelled": True, "text": text, "details": results}
