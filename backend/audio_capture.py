"""
Microphone capture for the Mac backend.

The MacBook's built-in mic is the Jarvis input. This module streams 16 kHz
mono audio and hands complete, *speech* utterances to the STT engine.

Speech detection is delegated to :mod:`backend.vad` — an adaptive noise floor,
a noise-shape test, a voicing test, and a stationarity test. That is what keeps
a fan, an air conditioner, a keyboard, or a hum from being transcribed. There is
no model and no network involved; see ``backend/vad.py`` for the layers and why
each one exists.

The raw 30 ms frame stream is still passed to ``on_frame`` so the wake-word
detector sees everything, including the phrase that starts an utterance.

Requires ``sounddevice`` + ``numpy``. If they're missing (or there's no mic),
the listener reports ``available = False`` and the backend keeps working with
typed input — nothing here crashes the server.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, List, Optional

import numpy as np

from backend.vad import FRAME_MS, UtteranceSegmenter, VoiceGate

log = logging.getLogger("jarvis.mic")

SAMPLE_RATE = 16000
CALIBRATION_FRAMES = 50  # ~1.5 s of room tone learned at startup


class MicListener:
    """
    Background mic listener.

    ``on_utterance(pcm_bytes)`` is called with 16-bit PCM for each accepted
    speech utterance. ``on_frame(pcm_bytes)``, if given, sees every 30 ms frame
    (the wake-word detector's feed). Runs on its own thread; call
    :meth:`start` / :meth:`stop`.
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

        self.gate = VoiceGate(sample_rate=SAMPLE_RATE)
        self.segmenter = UtteranceSegmenter(
            on_utterance=on_utterance,
            gate=self.gate,
            on_reject=self._on_reject,
            sample_rate=SAMPLE_RATE,
        )
        self._calibration: List[bytes] = []
        self._calibrated = False
        self._rejections = 0
        self._last_reject = ""

        self._check()

    def _check(self) -> None:
        try:
            import sounddevice as sd  # noqa: F401
            import numpy  # noqa: F401

            self._available = True
        except Exception as exc:
            self._available = False
            self._error = str(exc)

    # -- reactivity ----------------------------------------------------------
    def _on_reject(self, reason: str) -> None:
        self._rejections += 1
        self._last_reject = reason

    def recalibrate(self) -> None:
        """Re-learn the background noise level (do it in a quiet moment)."""
        self._calibration.clear()
        self._calibrated = False
        log.info("recalibrating noise floor…")

    # -- state ---------------------------------------------------------------
    @property
    def available(self) -> bool:
        return self._available

    @property
    def status(self) -> str:
        if not self._available:
            return f"mic unavailable ({self._error or 'sounddevice not installed'})"
        state = "calibrating" if not self._calibrated else self.gate.status
        return f"mic ready ({state})"

    @property
    def noise_status(self) -> dict:
        return {
            "noise_floor": round(self.gate.noise_floor, 1),
            "threshold": round(self.gate.threshold(), 1),
            "calibrated": self._calibrated,
            "rejected": self._rejections,
            "last_reject": self._last_reject,
        }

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
        import sounddevice as sd

        frame_len = int(SAMPLE_RATE * FRAME_MS / 1000)

        def callback(indata, frames, time_info, status):
            pcm = (indata[:, 0] * 32767).astype(np.int16).tobytes()

            # 1) Wake-word detector sees every frame, speech or not.
            if self.on_frame is not None:
                try:
                    self.on_frame(pcm)
                except Exception:
                    pass

            # 2) Learn the room for the first ~1.5 s so "quiet" is calibrated
            #    rather than guessed.
            if not self._calibrated:
                self._calibration.append(pcm)
                if len(self._calibration) >= CALIBRATION_FRAMES:
                    self.gate.calibrate(self._calibration)
                    self._calibration.clear()
                    self._calibrated = True
                return

            # 3) Everything else goes through the noise gate + segmenter.
            try:
                self.segmenter.feed(pcm)
            except Exception as exc:  # never let DSP kill the audio thread
                log.debug("segmenter error: %s", exc)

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
            log.warning("mic stream failed: %s", exc)
