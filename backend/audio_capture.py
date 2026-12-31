"""
Microphone capture for the Mac backend.

The MacBook's built-in mic is the Jarvis input device. This module
streams 16 kHz mono audio, detects speech by energy (simple VAD),
and hands complete utterances to the STT engine.

Requires ``sounddevice`` + ``numpy`` (see backend/requirements.txt).
If they are missing (or no mic is present), :class:`MicListener`
degrades gracefully: ``available`` is False and the backend keeps
working through typed input. Nothing here crashes the server.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Callable, Optional

SAMPLE_RATE = 16000
FRAME_MS = 30  # 30 ms frames
SILENCE_SECONDS = float(os.environ.get("MIC_SILENCE_SECONDS", "0.8"))
MIN_SPEECH_SECONDS = float(os.environ.get("MIC_MIN_SPEECH_SECONDS", "0.4"))
ENERGY_THRESHOLD = float(os.environ.get("MIC_ENERGY_THRESHOLD", "300"))


class MicListener:
    """
    Background mic listener.

    ``on_utterance(pcm_bytes)`` is called with 16-bit PCM bytes for
    each detected utterance. ``on_frame(pcm_bytes)``, if given, is
    called for *every* 30 ms frame — that's the feed for the wake-word
    detector, which needs continuous audio, not just speech.
    Runs on its own thread; call :meth:`start` / :meth:`stop`.
    """

    def __init__(
        self,
        on_utterance: Callable[[bytes], None],
        on_frame: Optional[Callable[[bytes], None]] = None,
    ):
        self.on_utterance = on_utterance
        self.on_frame = on_frame
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._available = False
        self._error: Optional[str] = None
        self._check()

    def _check(self) -> None:
        try:
            import sounddevice as sd  # noqa: F401
            import numpy  # noqa: F401

            self._available = True
        except Exception as exc:
            self._available = False
            self._error = str(exc)

    @property
    def available(self) -> bool:
        return self._available

    @property
    def status(self) -> str:
        if self._available:
            return "mic ready"
        return f"mic unavailable ({self._error or 'sounddevice not installed'})"

    # -- lifecycle -----------------------------------------------------------
    def start(self) -> bool:
        if not self._available or self._thread is not None:
            return self._available
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="mic-listener")
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    # -- capture loop --------------------------------------------------------
    def _run(self) -> None:
        import numpy as np
        import sounddevice as sd

        frame_len = int(SAMPLE_RATE * FRAME_MS / 1000)
        buffer = bytearray()
        speaking = False
        silence_frames = 0
        speech_frames = 0
        needed_silence = max(1, int(SILENCE_SECONDS * 1000 / FRAME_MS))

        def callback(indata, frames, time_info, status):
            nonlocal speaking, silence_frames, speech_frames
            pcm = (indata[:, 0] * 32767).astype(np.int16).tobytes()
            # Wake-word detector always sees the raw stream, speaking or not.
            if self.on_frame is not None:
                try:
                    self.on_frame(pcm)
                except Exception:
                    pass
            energy = float(np.abs(indata[:, 0]).mean() * 32767)
            if energy > ENERGY_THRESHOLD:
                speaking = True
                silence_frames = 0
                speech_frames += 1
                buffer.extend(pcm)
            elif speaking:
                silence_frames += 1
                buffer.extend(pcm)
                if silence_frames >= needed_silence:
                    if speech_frames >= max(1, int(MIN_SPEECH_SECONDS * 1000 / FRAME_MS)):
                        self.on_utterance(bytes(buffer))
                    buffer.clear()
                    speaking = False
                    speech_frames = 0
                    silence_frames = 0

        try:
            with sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="float32",
                blocksize=frame_len,
                callback=callback,
            ):
                while not self._stop.is_set():
                    time.sleep(0.05)
        except Exception as exc:
            self._error = str(exc)
            self._available = False
