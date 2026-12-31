"""
Instant action engine — executes commands on the Acer (AntiX Linux).

Deliberately deterministic: no AI, no network, no model load. Every
function is a thin wrapper around a battle-tested X11 / desktop CLI tool,
so latency is milliseconds and it works even when the Mac backend's
Ollama is busy or offline (the backend still routes the command here).

Required tools on AntiX (all in Debian/AntiX repos):

    sudo apt install xdotool x11-utils wmctrl xclip imagemagick alsa-utils
    # optional: xfce4-screenshooter / scrot, thunar, xfce4-terminal

Notes
-----
* Display vars must be set (AntiX desktop session does this):
  ``DISPLAY=:0`` and, for wmctrl/xdotool under X11, optionally
  ``XAUTHORITY``. The engine inherits them from the environment.
* Every executor returns ``(ok: bool, message: str)`` so the UI can
  show what happened and failures never crash the frontend.
* Wayland is not supported — AntiX ships X11, which is what we target.
"""

from __future__ import annotations

import datetime
import os
import shutil
import subprocess
import time
from typing import Callable, Dict, List, Tuple

Result = Tuple[bool, str]


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------


def _have(tool: str) -> bool:
    return shutil.which(tool) is not None


def _run(cmd: List[str], timeout: float = 3.0, input_text: str | None = None) -> Result:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            input=input_text,
        )
        if proc.returncode == 0:
            return True, proc.stdout.strip()
        return False, (proc.stderr or proc.stdout or "command failed").strip()
    except FileNotFoundError:
        return False, f"{cmd[0]} not installed"
    except subprocess.TimeoutExpired:
        return False, f"{cmd[0]} timed out"
    except Exception as exc:  # pragma: no cover - defensive
        return False, str(exc)


def _screen_size() -> Tuple[int, int]:
    ok, out = _run(["xdotool", "getdisplaygeometry"])
    if ok and out:
        parts = out.split()
        if len(parts) == 2:
            try:
                return int(parts[0]), int(parts[1])
            except ValueError:
                pass
    return 1920, 1080


def _mouse_pos() -> Tuple[int, int]:
    ok, out = _run(["xdotool", "getmouselocation", "--shell"])
    x = y = 0
    if ok:
        for line in out.splitlines():
            if line.startswith("X="):
                x = int(line[2:] or 0)
            elif line.startswith("Y="):
                y = int(line[2:] or 0)
    return x, y


# ---------------------------------------------------------------------------
# Action executors — each takes the parsed params dict
# ---------------------------------------------------------------------------


def move_mouse(params: Dict) -> Result:
    if "dx" in params or "dy" in params:
        ok, out = _run(
            ["xdotool", "mousemove_relative", "--",
             str(int(params.get("dx", 0))), str(int(params.get("dy", 0)))]
        )
        return (True, "Mouse moved") if ok else (False, out)
    if "x" in params and "y" in params:
        return _ok(_run(["xdotool", "mousemove", str(int(params["x"])), str(int(params["y"]))]), "Mouse moved")
    fw, fh = _screen_size()
    fx = float(params.get("fx", 0.5))
    fy = float(params.get("fy", 0.5))
    ok, out = _run(["xdotool", "mousemove", str(int(fw * fx)), str(int(fh * fy))])
    return (True, "Mouse moved") if ok else (False, out)


def click(_params: Dict) -> Result:
    return _ok(_run(["xdotool", "click", "1"]), "Clicked")


def double_click(_params: Dict) -> Result:
    return _ok(_run(["xdotool", "click", "--repeat", "2", "--delay", "120", "1"]), "Double clicked")


def right_click(_params: Dict) -> Result:
    return _ok(_run(["xdotool", "click", "3"]), "Right clicked")


def scroll(params: Dict) -> Result:
    steps = int(params.get("steps", 3))
    button = "4" if params.get("direction", "down") == "up" else "5"
    return _ok(
        _run(["xdotool", "click", "--repeat", str(steps), "--delay", "60", button]),
        f"Scrolled {params.get('direction', 'down')}",
    )


def type_text(params: Dict) -> Result:
    text = str(params.get("text", ""))
    if not text:
        return False, "nothing to type"
    # --clearmodifiers avoids sticky Ctrl/Alt from previous hotkeys.
    return _ok(_run(["xdotool", "type", "--clearmodifiers", "--delay", "12", text], timeout=15), f"Typed: {text}")


def press_key(params: Dict) -> Result:
    key = str(params.get("key", ""))
    if not key:
        return False, "no key given"
    return _ok(_run(["xdotool", "key", "--clearmodifiers", key]), f"Pressed {key}")


def hotkey(params: Dict) -> Result:
    keys = params.get("keys") or []
    if not keys:
        return False, "no keys given"
    combo = "+".join(str(k) for k in keys)
    return _ok(_run(["xdotool", "key", "--clearmodifiers", combo]), f"Pressed {combo}")


def open_app(params: Dict) -> Result:
    exe = str(params.get("exe", params.get("app", "")))
    if not exe:
        return False, "no app given"
    # Detach so the frontend never blocks on a GUI app.
    try:
        parts = exe.split()
        subprocess.Popen(
            parts,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True, f"Opened {params.get('app', exe)}"
    except FileNotFoundError:
        return False, f"{parts[0]} not installed"
    except Exception as exc:
        return False, str(exc)


def close_window(_params: Dict) -> Result:
    return _ok(_run(["xdotool", "key", "--clearmodifiers", "alt+F4"]), "Window closed")


def minimize_window(_params: Dict) -> Result:
    if _have("xdotool"):
        ok, wid = _run(["xdotool", "getactivewindow"])
        if ok and wid:
            return _ok(_run(["xdotool", "windowminimize", wid]), "Window minimized")
    return _ok(_run(["wmctrl", "-b", "add,hidden"]), "Window minimized")


def maximize_window(_params: Dict) -> Result:
    ok, out = _run(["wmctrl", "-b", "add,maximized_vert,maximized_horz"])
    if ok:
        return True, "Window maximized"
    return _ok(_run(["xdotool", "key", "--clearmodifiers", "super+Up"]), "Window maximized")


def switch_window(_params: Dict) -> Result:
    return _ok(_run(["xdotool", "key", "--clearmodifiers", "alt+Tab"]), "Switched window")


def move_window(params: Dict) -> Result:
    fw, fh = _screen_size()
    ok, wid = _run(["xdotool", "getactivewindow"])
    if not ok or not wid:
        return False, "no active window"
    fx = float(params.get("fx", 0.5))
    fy = float(params.get("fy", 0.5))
    return _ok(
        _run(["xdotool", "windowmove", wid, str(int(fw * fx)), str(int(fh * fy))]),
        "Window moved",
    )


def volume_up(_params: Dict) -> Result:
    return _ok(_run(["amixer", "-q", "sset", "Master", "5%+"]), "Volume up")


def volume_down(_params: Dict) -> Result:
    return _ok(_run(["amixer", "-q", "sset", "Master", "5%-"]), "Volume down")


def volume_mute(_params: Dict) -> Result:
    return _ok(_run(["amixer", "-q", "sset", "Master", "mute"]), "Muted")


def volume_unmute(_params: Dict) -> Result:
    return _ok(_run(["amixer", "-q", "sset", "Master", "unmute"]), "Unmuted")


def screenshot(_params: Dict) -> Result:
    path = os.path.expanduser(f"~/Pictures/jarvis-{datetime.datetime.now():%Y%m%d-%H%M%S}.png")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if _have("xfce4-screenshooter"):
        ok, out = _run(["xfce4-screenshooter", "-f", "-s", path], timeout=10)
    elif _have("scrot"):
        ok, out = _run(["scrot", "-z", path], timeout=10)
    elif _have("import"):
        ok, out = _run(["import", "-window", "root", path], timeout=10)
    else:
        return False, "no screenshot tool (install scrot)"
    return (True, f"Saved {path}") if ok else (False, out)


def _clipboard_set(text: str) -> Result:
    if _have("xclip"):
        return _run(["xclip", "-selection", "clipboard"], input_text=text)
    if _have("xsel"):
        return _run(["xsel", "-b", "-i"], input_text=text)
    return False, "xclip not installed"


def _clipboard_get() -> Result:
    if _have("xclip"):
        return _run(["xclip", "-selection", "clipboard", "-o"])
    if _have("xsel"):
        return _run(["xsel", "-b", "-o"])
    return False, "xclip not installed"


def copy(_params: Dict) -> Result:
    return _ok(_run(["xdotool", "key", "--clearmodifiers", "ctrl+c"]), "Copied")


def paste(_params: Dict) -> Result:
    return _ok(_run(["xdotool", "key", "--clearmodifiers", "ctrl+v"]), "Pasted")


def cut(_params: Dict) -> Result:
    return _ok(_run(["xdotool", "key", "--clearmodifiers", "ctrl+x"]), "Cut")


def select_all(_params: Dict) -> Result:
    return _ok(_run(["xdotool", "key", "--clearmodifiers", "ctrl+a"]), "Selected all")


def undo(_params: Dict) -> Result:
    return _ok(_run(["xdotool", "key", "--clearmodifiers", "ctrl+z"]), "Undid")


def redo(_params: Dict) -> Result:
    return _ok(_run(["xdotool", "key", "--clearmodifiers", "ctrl+shift+z"]), "Redid")


def lock_screen(_params: Dict) -> Result:
    for cmd in (
        ["xflock4"],
        ["light-locker-command", "-l"],
        ["dm-tool", "lock"],
        ["loginctl", "lock-session"],
    ):
        if _have(cmd[0]):
            ok, out = _run(cmd)
            if ok:
                return True, "Screen locked"
    return False, "no lock tool found"


def get_time(_params: Dict) -> Result:
    return True, "It's " + datetime.datetime.now().strftime("%I:%M %p")


def get_date(_params: Dict) -> Result:
    return True, "Today is " + datetime.datetime.now().strftime("%A, %B %d, %Y")


def copy_text_to_clipboard(params: Dict) -> Result:
    """Used by the frontend to put the last reply on the clipboard."""
    return _clipboard_set(str(params.get("text", "")))


# ---------------------------------------------------------------------------
# Registry + dispatch
# ---------------------------------------------------------------------------

REGISTRY: Dict[str, Callable[[Dict], Result]] = {
    "move_mouse": move_mouse,
    "click": click,
    "double_click": double_click,
    "right_click": right_click,
    "scroll": scroll,
    "type_text": type_text,
    "press_key": press_key,
    "hotkey": hotkey,
    "open_app": open_app,
    "close_window": close_window,
    "minimize_window": minimize_window,
    "maximize_window": maximize_window,
    "switch_window": switch_window,
    "move_window": move_window,
    "volume_up": volume_up,
    "volume_down": volume_down,
    "volume_mute": volume_mute,
    "volume_unmute": volume_unmute,
    "screenshot": screenshot,
    "copy": copy,
    "paste": paste,
    "cut": cut,
    "select_all": select_all,
    "undo": undo,
    "redo": redo,
    "lock_screen": lock_screen,
    "get_time": get_time,
    "get_date": get_date,
    "clipboard_set": copy_text_to_clipboard,
}


def _ok(result: Result, success_message: str) -> Result:
    ok, out = result
    return (True, success_message) if ok else (False, out)


def execute(action: str, params: Dict | None = None) -> Result:
    """Execute one action. Never raises. Returns (ok, message)."""
    params = params or {}
    fn = REGISTRY.get(action)
    if fn is None:
        return False, f"unknown action: {action}"
    try:
        return fn(params)
    except Exception as exc:  # pragma: no cover - defensive
        return False, f"{action} failed: {exc}"


def missing_tools() -> List[str]:
    """Tools the engine wants but the system doesn't have (for /health UI)."""
    wanted = ["xdotool", "wmctrl", "xclip", "amixer"]
    return [t for t in wanted if not _have(t)]


if __name__ == "__main__":  # quick self-test: python3 -m frontend.action_engine
    print("screen:", _screen_size(), "mouse:", _mouse_pos())
    print("missing:", missing_tools() or "none")
    for a in ("get_time", "get_date"):
        print(a, "->", execute(a))
