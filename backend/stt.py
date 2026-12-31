"""
Speech-to-text for the Mac backend (mic input lives on the Mac).

Primary engine: ``faster-whisper`` with the ``tiny`` model — runs fine
on an Intel MacBook with 8 GB RAM on CPU, no GPU needed. The model is
downloaded once (~75 MB) and cached locally.

Fallback: if faster-whisper is not installed, :class:`STT` reports
``available=False`` and the backend still works via typed input from
the Acer UI / ``POST /command``. Install with::

    pip install faster-whisper

Audio format expected: 16 kHz mono float32 (or int16) PCM — exactly
what backend/audio_capture.py produces.
"""

from __future__ import annotations

import os
from typing import Optional

MODEL_SIZE = os.environ.get("WHISPER_MODEL", "tiny")
LANGUAGE = os.environ.get("WHISPER_LANGUAGE", "en")


class STT:
    def __init__(self, model_size: str = MODEL_SIZE, language: str = LANGUAGE):
        self.model_size = model_size
        self.language = language
        self._model = None
        self._load_error: Optional[str] = None
        self._try_load()

    def _try_load(self) -> None:
        try:
            from faster_whisper import WhisperModel  # type: ignore

            self._model = WhisperModel(self.model_size, device="cpu", compute_type="int8")
        except Exception as exc:  # ImportError or model download failure
            self._load_error = str(exc)
            self._model = None

    @property
    def available(self) -> bool:
        return self._model is not None

    @property
    def status(self) -> str:
        if self.available:
            return f"whisper-{self.model_size} ready"
        return f"STT unavailable ({self._load_error or 'not installed'}) — typed input only"

    def transcribe_pcm(self, pcm_bytes: bytes, sample_rate: int = 16000) -> str:
        """Transcribe raw 16-bit PCM bytes. Returns '' on failure/silence."""
        if not self.available or not pcm_bytes:
            return ""
        import numpy as np

        audio = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        if len(audio) < sample_rate // 2:  # < 0.5 s — too short to be speech
            return ""
        try:
            segments, _info = self._model.transcribe(
                audio, language=self.language, beam_size=1, vad_filter=True
            )
            text = "".join(seg.text for seg in segments).strip()
            return text
        except Exception:
            return ""

    def transcribe_wav(self, wav_path: str) -> str:
        """Transcribe a WAV file on disk (handy for tests / debugging)."""
        if not self.available:
            return ""
        try:
            segments, _info = self._model.transcribe(
                wav_path, language=self.language, beam_size=1, vad_filter=True
            )
            return "".join(seg.text for seg in segments).strip()
        except Exception:
            return ""
