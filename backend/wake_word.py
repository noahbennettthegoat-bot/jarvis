"""
Wake word — "Hey Jarvis".

Jarvis should not act on every sentence spoken near the Mac. This module
decides when the user is actually *talking to it*.

Two detectors, picked automatically:

1. ``audio`` — **openWakeWord**'s pretrained ``hey_jarvis`` model (ONNX,
   ~1 MB). Runs on 80 ms PCM frames, costs a couple of ms per frame, and
   lets the backend skip Whisper entirely until the wake word is heard.
   This is the good path: no transcription, no CPU burn, no accidental
   actions.

2. ``text`` — fallback if openWakeWord/onnxruntime isn't installed or the
   model can't be fetched. The backend transcribes as usual and simply
   ignores any transcript that doesn't start with the wake phrase.

3. ``off`` — always awake (useful when debugging).

Configuration
-------------
    JARVIS_WAKE_WORD=hey jarvis     # the phrase (display + text matching)
    JARVIS_WAKE_MODE=auto           # auto | audio | text | off
    JARVIS_WAKE_THRESHOLD=0.5       # openWakeWord score cutoff (0.1–0.9)

The phrase is always *stripped* from the transcript, so
"hey jarvis, move the mouse left" becomes the command "move the mouse left".
"""

from __future__ import annotations

import logging
import os
import re
import time
from typing import Optional, Tuple

log = logging.getLogger("jarvis.wake")

DEFAULT_PHRASE = "hey jarvis"
# openWakeWord ships exactly one model that matches our phrase.
OWW_MODEL_NAME = "hey_jarvis"
FRAME_SAMPLES = 1280  # 80 ms @ 16 kHz — openWakeWord's native chunk size
SAMPLE_RATE = 16000

# Leading words people put in front of "jarvis". Used by the text detector.
_LEAD = r"(?:hey|hi|hello|ok|okay|yo|ay|a)"


def _normalize(text: str) -> str:
    t = text.strip().lower()
    t = re.sub(r"[^\w\s']", " ", t)  # commas/periods -> spaces
    t = re.sub(r"\s+", " ", t).strip()
    return t


class WakeWord:
    def __init__(
        self,
        phrase: Optional[str] = None,
        mode: Optional[str] = None,
        threshold: Optional[float] = None,
    ):
        self.phrase = (phrase or os.environ.get("JARVIS_WAKE_WORD", DEFAULT_PHRASE)).strip().lower()
        self.requested_mode = (mode or os.environ.get("JARVIS_WAKE_MODE", "auto")).strip().lower()
        self.threshold = float(threshold or os.environ.get("JARVIS_WAKE_THRESHOLD", "0.5"))

        self._mode = "off"
        self._model = None
        self._buffer: list = []  # pending float/int16 samples
        self._buffered = 0
        self._last_hit = 0.0
        self._cooldown = 1.0  # seconds; avoids double-triggering on one phrase
        self._detail = ""

        self._setup()

    # -- setup ---------------------------------------------------------------
    def _setup(self) -> None:
        if self.requested_mode == "off":
            self._mode = "off"
            self._detail = "disabled"
            return

        if self.requested_mode in ("auto", "audio"):
            if self._can_use_openwakeword():
                try:
                    self._load_audio_model()
                    self._mode = "audio"
                    self._detail = f"openWakeWord {OWW_MODEL_NAME}"
                    log.info("wake word: audio detector ready (%s)", OWW_MODEL_NAME)
                    return
                except Exception as exc:  # download/load failure
                    log.warning("wake word: audio detector unavailable (%s)", exc)
                    if self.requested_mode == "audio":
                        # Explicitly requested audio-only — degrade but say so.
                        log.warning("wake word: falling back to text detection")
            else:
                log.warning("wake word: openwakeword not installed — using text detection")

        if self.requested_mode in ("auto", "audio", "text"):
            self._mode = "text"
            self._detail = "text gate (transcript must start with the phrase)"
            return

        self._mode = "off"
        self._detail = "disabled"

    @staticmethod
    def _can_use_openwakeword() -> bool:
        try:
            import openwakeword  # noqa: F401
            import numpy  # noqa: F401

            return True
        except Exception:
            return False

    def _load_audio_model(self) -> None:
        import openwakeword
        from openwakeword.model import Model
        from openwakeword.utils import download_models

        # Ensure the hey_jarvis weights are on disk (downloaded once, ~1 MB).
        have_onnx = any(
            OWW_MODEL_NAME in p and p.endswith(".onnx")
            for p in openwakeword.get_pretrained_model_paths("onnx")
            if os.path.exists(p)
        )
        if not have_onnx:
            download_models(model_names=[OWW_MODEL_NAME])

        # ONNX works on Intel Macs and Linux via onnxruntime.
        self._model = Model(wakeword_models=[OWW_MODEL_NAME], inference_framework="onnx")
        self._warm_up()

    def _warm_up(self) -> None:
        """Feed a second of silence so the first real frame is meaningful."""
        import numpy as np

        silence = np.zeros(FRAME_SAMPLES, dtype=np.int16)
        for _ in range(16000 // FRAME_SAMPLES):
            try:
                self._model.predict(silence)
            except Exception:
                break

    # -- state ---------------------------------------------------------------
    @property
    def mode(self) -> str:
        """'audio' | 'text' | 'off'."""
        return self._mode

    @property
    def uses_audio_detector(self) -> bool:
        return self._mode == "audio"

    @property
    def requires_wake_phrase(self) -> bool:
        """True when the transcript itself must contain the wake phrase."""
        return self._mode != "off"

    @property
    def status(self) -> str:
        if self._mode == "off":
            return "off (always listening)"
        return f"{self.phrase!r} via {self._detail}"

    # -- audio detector ------------------------------------------------------
    def feed(self, pcm: bytes) -> bool:
        """
        Feed 16-bit mono PCM. Returns True when the wake word was just heard.

        Accumulates into 80 ms chunks because openWakeWord expects 1280
        samples per prediction. Safe to call on every mic callback.
        """
        if self._mode != "audio" or self._model is None or not pcm:
            return False
        import numpy as np

        samples = np.frombuffer(pcm, dtype=np.int16)
        if samples.size:
            self._buffer.append(samples)
            self._buffered += samples.size
        if self._buffered < FRAME_SAMPLES:
            return False

        audio = np.concatenate(self._buffer)
        self._buffer = []
        self._buffered = 0

        hit = False
        # Predict on whole 80 ms frames; carry any remainder to next call.
        usable = (audio.size // FRAME_SAMPLES) * FRAME_SAMPLES
        for start in range(0, usable, FRAME_SAMPLES):
            frame = audio[start:start + FRAME_SAMPLES]
            try:
                scores = self._model.predict(frame)
            except Exception as exc:  # pragma: no cover - defensive
                log.debug("wake predict failed: %s", exc)
                continue
            if scores and max(scores.values()) >= self.threshold:
                hit = True
        if usable < audio.size:
            self._buffer.append(audio[usable:])
            self._buffered = audio.size - usable

        if hit:
            now = time.monotonic()
            if now - self._last_hit < self._cooldown:
                return False
            self._last_hit = now
            log.info("wake word detected")
        return hit

    def reset(self) -> None:
        """Clear buffered audio (call after handling an utterance)."""
        self._buffer = []
        self._buffered = 0
        if self._model is not None:
            try:
                self._model.reset()
            except Exception:
                pass

    # -- text detector -------------------------------------------------------
    def strip(self, text: str) -> Tuple[bool, str]:
        """
        Is the wake phrase in *text*? Returns ``(found, remainder)``.

        ``"Hey Jarvis, move the mouse left"`` -> ``(True, "move the mouse left")``
        ``"Hey Jarvis"``                      -> ``(True, "")``
        ``"move the mouse left"``             -> ``(False, <unchanged>)``
        """
        if not text:
            return False, ""
        norm = _normalize(text)
        if not norm:
            return False, ""

        # "hey jarvis", "hey jarvis,...", "jarvis", "okay jarvis"
        m = re.search(rf"^(?:{_LEAD}[\s,]*)?jarvis\b[,\s]*(.*)$", norm)
        if m:
            return True, m.group(1).strip()

        # Phrase not at the start — e.g. "um, hey jarvis, click".
        m = re.search(rf"(?:^|[,\s]){_LEAD}[\s,]*jarvis\b[,\s]*(.*)$", norm)
        if m:
            return True, m.group(1).strip()

        return False, text.strip()

    def contains(self, text: str) -> bool:
        return self.strip(text)[0]


def build_wake_word() -> WakeWord:
    """Factory used by the backend; never raises."""
    try:
        return WakeWord()
    except Exception as exc:  # pragma: no cover - defensive
        log.error("wake word init failed (%s) — running always-awake", exc)
        return WakeWord(mode="off")
