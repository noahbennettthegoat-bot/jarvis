"""
Instant action parser — Jarvis's "without AI" fast path.

This module turns spoken/typed text into a structured command using pure
regex + keyword matching. No LLM, no network, no model. Typical latency
is well under 1 ms, so mouse/keyboard/window commands feel instant even
on the Acer (AntiX) frontend.

If :func:`parse` returns ``None``, the caller should fall through to the
Ollama brain (backend/brain.py). If it returns a :class:`ParsedCommand`,
execute it immediately and skip the AI entirely.

Supported actions (see frontend/action_engine.py for executors):
    move_mouse, click, double_click, right_click, scroll,
    type_text, press_key, hotkey, open_app, close_window,
    minimize_window, maximize_window, switch_window,
    volume_up, volume_down, volume_mute, volume_unmute,
    screenshot, copy, paste, cut, select_all, undo, redo,
    move_window, lock_screen, get_time, get_date

Examples
--------
>>> parse("Jarvis, move mouse to center").action
'move_mouse'
>>> parse("click there").action
'click'
>>> parse("type hello world").params
{'text': 'hello world'}
>>> parse("what's the weather like") is None
True
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Optional

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class ParsedCommand:
    action: str
    params: Dict = field(default_factory=dict)
    raw: str = ""
    feedback: str = ""
    confidence: float = 1.0

    def to_dict(self) -> dict:
        return {
            "action": self.action,
            "params": self.params,
            "raw": self.raw,
            "feedback": self.feedback,
            "confidence": self.confidence,
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_WAKE_WORDS = ("jarvis", "hey jarvis", "ok jarvis", "okay jarvis")

# Screen-position presets -> fractional (x, y) of screen size.
_POSITIONS = {
    "center": (0.5, 0.5),
    "middle": (0.5, 0.5),
    "top left": (0.05, 0.05),
    "top-left": (0.05, 0.05),
    "upper left": (0.05, 0.05),
    "top right": (0.95, 0.05),
    "top-right": (0.95, 0.05),
    "upper right": (0.95, 0.05),
    "bottom left": (0.05, 0.95),
    "bottom-left": (0.05, 0.95),
    "lower left": (0.05, 0.95),
    "bottom right": (0.95, 0.95),
    "bottom-right": (0.95, 0.95),
    "lower right": (0.95, 0.95),
    "top": (0.5, 0.05),
    "bottom": (0.5, 0.95),
    "left": (0.05, 0.5),
    "right": (0.95, 0.5),
}

# App name aliases -> executable / xdg target.
_APPS = {
    "firefox": "firefox",
    "chrome": "google-chrome",
    "chromium": "chromium",
    "terminal": "xfce4-terminal",
    "console": "xfce4-terminal",
    "file manager": "thunar",
    "files": "thunar",
    "file explorer": "thunar",
    "vs code": "code",
    "vscode": "code",
    "code": "code",
    "text editor": "mousepad",
    "editor": "mousepad",
    "gedit": "gedit",
    "vlc": "vlc",
    "music": "vlc",
    "spotify": "spotify",
    "discord": "discord",
    "calculator": "bc",
    "calc": "bc",
    "settings": "xfce4-settings-manager",
    "browser": "firefox",
    "web browser": "firefox",
    "image viewer": "ristretto",
    "photos": "ristretto",
    "pdf viewer": "evince",
    "evince": "evince",
    "libreoffice": "libreoffice",
    "writer": "libreoffice --writer",
    "thunderbird": "thunderbird",
    "email": "thunderbird",
    "mail": "thunderbird",
    "task manager": "xfce4-taskmanager",
    "system monitor": "xfce4-taskmanager",
    "screenshot app": "xfce4-screenshooter",
}

# Key name aliases -> xdotool key name.
_KEYS = {
    "enter": "Return",
    "return": "Return",
    "escape": "Escape",
    "esc": "Escape",
    "space": "space",
    "spacebar": "space",
    "tab": "Tab",
    "backspace": "BackSpace",
    "delete": "Delete",
    "del": "Delete",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "home": "Home",
    "end": "End",
    "page up": "Prior",
    "page down": "Next",
    "pageup": "Prior",
    "pagedown": "Next",
    "insert": "Insert",
    "caps lock": "Caps_Lock",
    "capslock": "Caps_Lock",
    "print screen": "Print",
    "printscreen": "Print",
    "super": "Super_L",
    "windows": "Super_L",
    "command": "Super_L",
    "meta": "Super_L",
    "menu": "Menu",
    "f1": "F1", "f2": "F2", "f3": "F3", "f4": "F4", "f5": "F5",
    "f6": "F6", "f7": "F7", "f8": "F8", "f9": "F9", "f10": "F10",
    "f11": "F11", "f12": "F12",
}

_MODIFIERS = {
    "ctrl": "ctrl", "control": "ctrl",
    "alt": "alt", "option": "alt",
    "shift": "shift",
    "super": "Super_L", "windows": "Super_L", "command": "Super_L", "meta": "Super_L",
}


def _normalize(text: str) -> str:
    t = text.strip().lower()
    # Strip wake word prefix.
    for w in sorted(_WAKE_WORDS, key=len, reverse=True):
        if t == w:
            return ""
        if t.startswith(w + " "):
            t = t[len(w):].strip()
            break
        if t.startswith(w + ","):
            t = t[len(w):].lstrip(", ").strip()
            break
    # Strip trailing punctuation (keep quotes for type_text extraction).
    t = t.rstrip(".!?")
    return t.strip()


def _extract_quoted(text: str) -> Optional[str]:
    m = re.search(r"""['"“](.+?)['"”]""", text)
    return m.group(1) if m else None


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def parse(text: str) -> Optional[ParsedCommand]:
    """
    Parse *text* into a :class:`ParsedCommand`, or return ``None`` if the
    text is not an instant action (caller should use the AI brain instead).
    """
    if not text or not text.strip():
        return None
    raw = text.strip()
    t = _normalize(text)
    if not t:
        return None

    # -- type text (check early: payload may contain keywords) --------------
    # "type" / "input" / "enter" are unambiguous literal-typing verbs.
    # "write" and "say" are ambiguous ("write a python function"), so they
    # only count as typing when the payload is explicitly quoted.
    m = re.match(r"^(?:please\s+)?(type|input|enter)\s+(.+)$", t)
    payload = None
    if m:
        payload = m.group(2).strip()
    else:
        m = re.match(r"^(?:please\s+)?(?:write|say)\s+(.+)$", t)
        if m:
            payload = _extract_quoted(m.group(1)) or None
    if payload:
        quoted = _extract_quoted(payload)
        if quoted is not None:
            payload = quoted
        else:
            # Drop leading filler words.
            payload = re.sub(r"^(the\s+words?|text|message)\s+", "", payload)
        if payload:
            return ParsedCommand("type_text", {"text": payload}, raw, f"Typing: {payload}")

    # -- move mouse ----------------------------------------------------------
    m = re.match(r"^(?:please\s+)?move\s+(?:the\s+)?mouse\s+to\s+(.+)$", t)
    if m:
        target = m.group(1).strip()
        # Absolute pixel coords: "500 300" / "500,300" / "x=500 y=300"
        coords = re.search(r"(\d{2,5})\s*[, ]\s*(\d{2,5})", target)
        if coords:
            return ParsedCommand(
                "move_mouse",
                {"x": int(coords.group(1)), "y": int(coords.group(2))},
                raw, "Moving mouse",
            )
        for name, (fx, fy) in _POSITIONS.items():
            if target == name or target.startswith(name):
                return ParsedCommand(
                    "move_mouse", {"fx": fx, "fy": fy}, raw, f"Moving mouse to {name}"
                )
        # Unknown target — still a mouse move, let executor centre it.
        return ParsedCommand("move_mouse", {"fx": 0.5, "fy": 0.5}, raw, "Moving mouse")

    m = re.match(
        r"^(?:please\s+)?move\s+(?:the\s+)?mouse\s+(up|down|left|right)"
        r"(?:\s+by\s+(\d+))?$",
        t,
    )
    if m:
        direction = m.group(1)
        dist = int(m.group(2)) if m.group(2) else 100
        dx, dy = {"up": (0, -dist), "down": (0, dist), "left": (-dist, 0), "right": (dist, 0)}[direction]
        return ParsedCommand(
            "move_mouse", {"dx": dx, "dy": dy}, raw, f"Moving mouse {direction}"
        )

    if re.match(r"^(?:please\s+)?mouse\s+(up|down|left|right)$", t):
        direction = re.match(r"^(?:please\s+)?mouse\s+(up|down|left|right)$", t).group(1)
        dx, dy = {"up": (0, -100), "down": (0, 100), "left": (-100, 0), "right": (100, 0)}[direction]
        return ParsedCommand("move_mouse", {"dx": dx, "dy": dy}, raw, f"Moving mouse {direction}")

    # -- clicks --------------------------------------------------------------
    if re.match(r"^(?:please\s+)?(?:double\s+)?click(?:\s+(?:there|it|that|here))?$", t) or t in (
        "click", "left click", "click there", "click it",
    ):
        if "double" in t:
            return ParsedCommand("double_click", {}, raw, "Double clicking")
        return ParsedCommand("click", {}, raw, "Clicking")
    if "right click" in t or "right-click" in t:
        return ParsedCommand("right_click", {}, raw, "Right clicking")
    if "double click" in t or "double-click" in t:
        return ParsedCommand("double_click", {}, raw, "Double clicking")
    if re.match(r"^(?:please\s+)?click\s+(?:there|it|that|here|the\s+\w+)$", t):
        return ParsedCommand("click", {}, raw, "Clicking")

    # -- scroll --------------------------------------------------------------
    m = re.match(r"^(?:please\s+)?scroll\s+(up|down)(?:\s+(\d+))?$", t)
    if m:
        direction = m.group(1)
        steps = int(m.group(2)) if m.group(2) else 3
        return ParsedCommand(
            "scroll", {"direction": direction, "steps": steps}, raw, f"Scrolling {direction}"
        )

    # -- press key / hotkey --------------------------------------------------
    m = re.match(r"^(?:please\s+)?(?:press|hit|push)\s+(.+)$", t)
    if m:
        rest = m.group(1).strip()
        # Hotkey: "ctrl c", "alt tab", "ctrl shift t", "super l"
        parts = rest.split()
        if len(parts) >= 2 and parts[0] in _MODIFIERS:
            mods = []
            for p in parts[:-1]:
                if p in _MODIFIERS:
                    mods.append(_MODIFIERS[p])
            key_part = parts[-1]
            key = _KEYS.get(key_part, key_part)
            if mods:
                return ParsedCommand(
                    "hotkey", {"keys": mods + [key]}, raw, f"Pressing {'+'.join(mods + [key])}"
                )
        key = _KEYS.get(rest, rest)
        # Single char keys: "press a", "press 5"
        if len(rest) == 1:
            key = rest
        return ParsedCommand("press_key", {"key": key}, raw, f"Pressing {key}")

    # -- open app ------------------------------------------------------------
    m = re.match(r"^(?:please\s+)?(?:open|launch|start|run)\s+(.+)$", t)
    if m:
        app_name = m.group(1).strip()
        exe = _APPS.get(app_name)
        if exe is None:
            # Try substring match ("open my firefox browser").
            for alias, candidate in _APPS.items():
                if alias in app_name:
                    exe = candidate
                    app_name = alias
                    break
        if exe is not None:
            return ParsedCommand("open_app", {"app": app_name, "exe": exe}, raw, f"Opening {app_name}")

    # -- window controls -----------------------------------------------------
    if re.match(r"^(?:please\s+)?close\s+(?:this\s+|the\s+)?window$", t) or t in (
        "close window", "close this window",
    ):
        return ParsedCommand("close_window", {}, raw, "Closing window")
    if "minimize" in t and "window" in t:
        return ParsedCommand("minimize_window", {}, raw, "Minimizing window")
    if "maximize" in t and "window" in t:
        return ParsedCommand("maximize_window", {}, raw, "Maximizing window")
    if "switch window" in t or "alt tab" in t or "next window" in t:
        return ParsedCommand("switch_window", {}, raw, "Switching window")
    m = re.match(r"^(?:please\s+)?move\s+(?:the\s+)?window\s+to\s+(.+)$", t)
    if m:
        target = m.group(1).strip()
        for name, (fx, fy) in _POSITIONS.items():
            if target == name or target.startswith(name):
                return ParsedCommand(
                    "move_window", {"fx": fx, "fy": fy}, raw, f"Moving window to {name}"
                )

    # -- volume --------------------------------------------------------------
    if (
        re.match(r"^(?:please\s+)?(?:turn\s+)?(?:the\s+)?(?:volume\s+)?(?:up|louder)$", t)
        or re.match(r"^(?:please\s+)?(?:turn\s+)?(?:it|the volume)\s+up$", t)
        or "volume up" in t
        or "turn it up" in t
    ):
        return ParsedCommand("volume_up", {}, raw, "Volume up")
    if (
        re.match(r"^(?:please\s+)?(?:turn\s+)?(?:the\s+)?(?:volume\s+)?(?:down|quieter)$", t)
        or re.match(r"^(?:please\s+)?(?:turn\s+)?(?:it|the volume)\s+down$", t)
        or "volume down" in t
        or "turn it down" in t
    ):
        return ParsedCommand("volume_down", {}, raw, "Volume down")
    if t in ("unmute", "unmute volume", "unmute audio") or t.startswith("unmute"):
        return ParsedCommand("volume_unmute", {}, raw, "Unmuted")
    if t in ("mute", "mute volume", "silence") or re.search(r"\bmute\b", t):
        return ParsedCommand("volume_mute", {}, raw, "Muted")

    # -- screenshot ----------------------------------------------------------
    if "screenshot" in t or "screen shot" in t or "take a picture of the screen" in t:
        return ParsedCommand("screenshot", {}, raw, "Taking a screenshot")

    # -- clipboard / editing -------------------------------------------------
    _EDIT = {
        "copy": ("copy", "Copying"),
        "paste": ("paste", "Pasting"),
        "cut": ("cut", "Cutting"),
        "select all": ("select_all", "Selecting all"),
        "undo": ("undo", "Undoing"),
        "redo": ("redo", "Redoing"),
    }
    for phrase, (action, feedback) in _EDIT.items():
        if t == phrase or t == f"please {phrase}":
            return ParsedCommand(action, {}, raw, feedback)

    # -- lock screen ---------------------------------------------------------
    if "lock screen" in t or "lock the screen" in t or t == "lock":
        return ParsedCommand("lock_screen", {}, raw, "Locking screen")

    # -- time / date (instant, no AI needed) ---------------------------------
    if re.match(r"^(?:what(?:'s| is)|tell me)\s+(?:the\s+)?time(?:\s+is\s+it)?$", t) or t in (
        "what time is it", "what's the time", "tell me the time", "current time",
    ):
        return ParsedCommand("get_time", {}, raw, "")
    if re.match(r"^(?:what(?:'s| is)|tell me)\s+(?:the\s+)?(?:date|day)(?:\s+is\s+(?:it|today))?$", t) or t in (
        "what date is it", "what's the date", "what day is it", "what day is today",
    ):
        return ParsedCommand("get_date", {}, raw, "")

    return None


def is_instant_command(text: str) -> bool:
    """True if *text* can be handled by the instant engine (no AI)."""
    return parse(text) is not None
