"""
Text-to-speech for the Acer frontend (speakers live on the Acer).

Uses whatever speech engine AntiX has, via subprocess — no Python deps:

    1. ``espeak-ng`` / ``espeak``   (light, always available on AntiX)
    2. ``spd-say``                  (speech-dispatcher)
    3. ``festival``

If none is installed, ``speak()`` is a no-op that reports the problem,
and the UI still shows replies as text.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import Optional

VOICE = os.environ.get("JARVIS_VOICE", "en-us")
SPEED = os.environ.get("JARVIS_SPEECH_SPEED", "165")  # words per minute
PITCH = os.environ.get("JARVIS_SPEECH_PITCH", "45")


def _engine() -> Optional[str]:
    for name in ("espeak-ng", "espeak", "spd-say", "festival"):
        if shutil.which(name):
            return name
    return None


def available() -> bool:
    return _engine() is not None


def status() -> str:
    e = _engine()
    return f"tts ready ({e})" if e else "tts unavailable (install espeak-ng)"


def speak(text: str, block: bool = False) -> bool:
    """Speak *text* through the Acer speakers. Returns True if queued."""
    text = (text or "").strip()
    if not text:
        return False
    engine = _engine()
    if engine is None:
        return False

    if engine in ("espeak-ng", "espeak"):
        cmd = [engine, "-v", VOICE, "-s", SPEED, "-p", PITCH, text]
    elif engine == "spd-say":
        cmd = [engine, "-w", "-r", "0", text]
    else:  # festival
        cmd = [engine, "--tts"]

    try:
        if block or engine == "festival":
            subprocess.run(
                cmd,
                input=text if engine == "festival" else None,
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=120,
            )
        else:
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        return True
    except Exception:
        return False
