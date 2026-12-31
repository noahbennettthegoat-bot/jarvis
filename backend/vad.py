"""
Noise rejection — deciding what counts as "someone talking to me".

The naive version of this project used a single energy threshold, which means a
fan, an air conditioner, a keyboard, or a TV all looked like speech. This module
replaces that with a layered gate. Each layer is deterministic DSP plus (when
available) WebRTC's VAD; there is no model and no network.

Layer 1 — adaptive noise floor
    The background level is learned at startup and tracked continuously. A frame
    must be several dB above that floor to count at all. This alone kills steady
    hiss, fans and mains hum, and it adapts if you move the laptop or the A/C
    kicks on.

Layer 2 — is it noise-shaped?
    Broadband noise (hiss, clatter, static) has a high zero-crossing rate and a
    flat spectrum. Speech is harmonic, so it has a low ZCR and strong spectral
    peaks. Measured on synthetic signals: hiss/keyboard ZCR ≈ 0.50, flatness
    ≈ 0.85; speech ZCR ≈ 0.01, flatness ≈ 0.00.

Layer 3 — is it voiced?
    Autocorrelation peak in the 70–400 Hz pitch range. Voiced speech has it;
    broadband noise does not.

Layer 4 — is it *moving* like speech?
    Machines are steady. Speech is not: loudness swings at the syllable rate.
    At the segment level we require the coefficient of variation of frame RMS to
    clear a floor. A 440 Hz tone is perfectly periodic and passes layers 1-3 but
    is dead steady (CV ≈ 0.004) — this layer rejects it.

What this will not reliably reject: music or a TV with a human-sounding voice in
it. Nothing rule-based can. That case is the wake word's job (see wake_word.py) —
Jarvis still won't act unless it hears "Hey Jarvis".

Tuning knobs (env):
    JARVIS_VAD_AGGRESSIVENESS  0-3, WebRTC aggressiveness (default 2)
    JARVIS_NOISE_MARGIN        multiple of the noise floor a frame must clear (2.2)
    JARVIS_MIN_SPEECH_SECONDS  shortest accepted utterance (0.25)
    JARVIS_HANGOVER_MS         silence that ends an utterance (700)
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Callable, List, Optional

import numpy as np

log = logging.getLogger("jarvis.vad")

SAMPLE_RATE = 16000
FRAME_MS = 30
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 480

# Thresholds, calibrated against the synthetic suite in tests/test_vad.py.
ABS_FLOOR = 120.0          # never treat anything quieter than this as speech
NOISE_MARGIN = float(os.environ.get("JARVIS_NOISE_MARGIN", "2.2"))
MAX_ZCR = 0.30             # above this = noise-like
MAX_FLATNESS = 0.42        # above this = noise-like
MAX_HF_RATIO = 0.60        # energy above 2 kHz (keyboard clatter lives here)
MIN_PITCH_STRENGTH = 0.30  # below this = unvoiced
MIN_CV = 0.12              # segment must modulate like speech
MIN_VOICED_SECONDS = float(os.environ.get("JARVIS_MIN_SPEECH_SECONDS", "0.25"))
HANGOVER_MS = int(os.environ.get("JARVIS_HANGOVER_MS", "700"))
TAIL_MS = 200              # natural-sounding tail kept after the last voiced frame
MAX_UTTERANCE_SECONDS = 15.0
PREROLL_MS = 300
START_FRAMES = 4           # voiced frames needed within the onset window
ONSET_WINDOW = 6           # sliding window used to detect the start of speech

# Speech is not a solid block of voiced frames — syllables dip, plosives go
# silent. Requiring *consecutive* voiced frames misses real speech, so onset is
# judged over a short sliding window instead.

AGGRESSIVENESS = int(os.environ.get("JARVIS_VAD_AGGRESSIVENESS", "2"))


# ---------------------------------------------------------------------------
# Frame features
# ---------------------------------------------------------------------------


@dataclass
class FrameFeatures:
    rms: float
    zcr: float
    flatness: float
    hf_ratio: float
    pitch: float

    def rejection_reason(self) -> Optional[str]:
        """Why this frame is not speech, or None if it looks fine."""
        if self.zcr > MAX_ZCR:
            return "noise-like (zcr)"
        if self.flatness > MAX_FLATNESS:
            return "noise-like (flat spectrum)"
        if self.hf_ratio > MAX_HF_RATIO:
            return "hiss/clatter (high frequency)"
        if self.pitch < MIN_PITCH_STRENGTH:
            return "unvoiced"
        return None


def analyse(samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> FrameFeatures:
    """Extract the features used for the speech decision."""
    x = np.asarray(samples, dtype=np.float64).ravel()
    if x.size == 0:
        return FrameFeatures(0.0, 0.0, 1.0, 1.0, 0.0)

    rms = float(np.sqrt(np.mean(x * x)))
    zcr = float(np.mean(np.abs(np.diff(np.signbit(x).astype(np.int8)))))

    window = np.hanning(len(x))
    spectrum = np.abs(np.fft.rfft(x * window)) + 1e-9
    flatness = float(np.exp(np.mean(np.log(spectrum))) / np.mean(spectrum))

    freqs = np.fft.rfftfreq(len(x), 1.0 / sample_rate)
    total = float(np.sum(spectrum**2)) + 1e-9
    hf_ratio = float(np.sum(spectrum[freqs > 2000] ** 2) / total)

    centred = x - x.mean()
    auto = np.correlate(centred, centred, "full")[len(centred) - 1:]
    lo, hi = int(sample_rate / 400), int(sample_rate / 70)
    segment = auto[lo:hi]
    pitch = float(np.max(segment) / (auto[0] + 1e-9)) if segment.size else 0.0

    return FrameFeatures(rms, zcr, flatness, hf_ratio, pitch)


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


class VoiceGate:
    """
    Per-frame speech/non-speech decision with an adaptive noise floor.

    ``is_voiced(pcm)`` is cheap enough to call on every 30 ms mic frame.
    """

    def __init__(
        self,
        sample_rate: int = SAMPLE_RATE,
        margin: float = NOISE_MARGIN,
        aggressiveness: int = AGGRESSIVENESS,
    ):
        self.sample_rate = sample_rate
        self.margin = margin
        self.noise_floor = 150.0
        self._calibration: List[float] = []
        self.calibrated = False
        self._vad = None
        self._last_reason = ""
        self._last_features: Optional[FrameFeatures] = None

        try:
            import webrtcvad  # type: ignore

            self._vad = webrtcvad.Vad(aggressiveness)
        except Exception:
            log.info("webrtcvad not installed — using DSP-only speech detection")

    # -- noise floor ---------------------------------------------------------
    def observe_quiet(self, rms: float) -> None:
        """Feed a frame that is *not* speech so the floor tracks the room."""
        if rms <= 0:
            return
        self.noise_floor = min(2000.0, max(40.0, 0.98 * self.noise_floor + 0.02 * rms))

    def threshold(self) -> float:
        return max(ABS_FLOOR, self.noise_floor * self.margin)

    def calibrate(self, frames: List[bytes]) -> float:
        """Learn the room from a burst of (hopefully quiet) audio."""
        levels = []
        for pcm in frames:
            samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float64)
            if samples.size:
                levels.append(float(np.sqrt(np.mean(samples**2))))
        if levels:
            self.noise_floor = float(np.median(levels))
            self.calibrated = True
            log.info("noise floor calibrated at RMS %.0f", self.noise_floor)
        return self.noise_floor

    # -- per-frame -----------------------------------------------------------
    def is_voiced(self, pcm: bytes) -> bool:
        samples = np.frombuffer(pcm, dtype=np.int16)
        if samples.size < FRAME_SAMPLES // 2:
            return False
        feats = analyse(samples, self.sample_rate)
        self._last_features = feats

        if feats.rms < self.threshold():
            self.observe_quiet(feats.rms)
            self._last_reason = "below noise floor"
            return False

        reason = feats.rejection_reason()
        if reason is not None:
            self._last_reason = reason
            return False

        # WebRTC's opinion, when we have it, is a veto but never a vote: it
        # happily calls loud broadband noise "speech".
        if self._vad is not None and len(pcm) in (640, 960, 1280):
            try:
                if not self._vad.is_speech(pcm, self.sample_rate):
                    self._last_reason = "webrtcvad says no"
                    return False
            except Exception:
                pass

        self._last_reason = "voiced"
        return True

    @property
    def status(self) -> str:
        mode = "dsp+webrtc" if self._vad is not None else "dsp"
        return f"gate {mode}, floor {self.noise_floor:.0f}, threshold {self.threshold():.0f}"


# ---------------------------------------------------------------------------
# Utterance segmentation
# ---------------------------------------------------------------------------


@dataclass
class Segment:
    pcm: bytes
    voiced_frames: int
    total_frames: int
    duration: float
    cv: float
    reason: str = ""

    @property
    def speech_ratio(self) -> float:
        return self.voiced_frames / max(1, self.total_frames)


class UtteranceSegmenter:
    """
    Turns a stream of 30 ms frames into complete speech utterances.

    * Keeps a 300 ms pre-roll so the first syllable isn't clipped.
    * Starts after START_FRAMES consecutive voiced frames (rejects clatter).
    * Ends after HANGOVER_MS of unvoiced audio.
    * Checks the finished segment for shape (duration, speech ratio, loudness
      modulation) before handing it over.
    """

    def __init__(
        self,
        on_utterance: Callable[[bytes], None],
        gate: Optional[VoiceGate] = None,
        on_reject: Optional[Callable[[str], None]] = None,
        sample_rate: int = SAMPLE_RATE,
    ):
        self.on_utterance = on_utterance
        self.on_reject = on_reject
        self.gate = gate or VoiceGate(sample_rate=sample_rate)
        self.sample_rate = sample_rate

        self._preroll: List[bytes] = []
        self._preroll_rms: List[float] = []
        self._preroll_max = max(1, PREROLL_MS // FRAME_MS)
        self._recent: List[bool] = []  # sliding onset window
        self._buffer: List[bytes] = []
        self._rms_history: List[float] = []
        self._voiced = 0
        self._frames = 0
        self._run = 0          # consecutive voiced frames
        self._silence = 0      # consecutive unvoiced frames since last voiced
        self._last_voiced = -1  # index of the last voiced frame in the buffer
        self._active = False
        self._hangover_frames = max(1, HANGOVER_MS // FRAME_MS)
        self.last_reject = ""

    # -- stats ---------------------------------------------------------------
    @property
    def status(self) -> str:
        return self.gate.status

    # -- main ----------------------------------------------------------------
    def feed(self, pcm: bytes) -> Optional[Segment]:
        """Feed one 30 ms frame. Returns a Segment when one is accepted."""
        voiced = self.gate.is_voiced(pcm)
        rms = 0.0
        samples = np.frombuffer(pcm, dtype=np.int16)
        if samples.size:
            rms = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))

        if not self._active:
            # Waiting for speech to begin.
            self._preroll.append(pcm)
            self._preroll_rms.append(rms)
            if len(self._preroll) > self._preroll_max:
                self._preroll.pop(0)
                self._preroll_rms.pop(0)
            self._recent.append(voiced)
            if len(self._recent) > ONSET_WINDOW:
                self._recent.pop(0)

            if sum(self._recent) >= START_FRAMES:
                self._active = True
                self._buffer = list(self._preroll)
                self._rms_history = list(self._preroll_rms)
                self._voiced = sum(self._recent)
                self._frames = len(self._preroll)
                self._silence = 0
                self._run = 0
                self._preroll.clear()
                self._preroll_rms.clear()
                self._recent.clear()
                log.debug("utterance started")
            return None

        # Capturing.
        self._buffer.append(pcm)
        self._rms_history.append(rms)
        self._frames += 1
        if voiced:
            self._voiced += 1
            self._silence = 0
            self._last_voiced = len(self._buffer) - 1
        else:
            self._silence += 1

        duration = len(self._buffer) * FRAME_MS / 1000.0
        if self._silence < self._hangover_frames and duration < MAX_UTTERANCE_SECONDS:
            return None

        segment = self._finish(duration)
        return segment

    def _finish(self, duration: float) -> Optional[Segment]:
        buffer, voiced = self._buffer, self._voiced
        rms_history = self._rms_history
        last_voiced = self._last_voiced
        self._buffer, self._rms_history = [], []
        self._voiced = self._frames = self._run = self._silence = 0
        self._last_voiced = -1
        self._active = False

        # The 700 ms hangover that ended capture is mostly silence. Keeping it
        # would pad the sample and drag the speech ratio down, so trim it back
        # to a short natural tail after the last voiced frame.
        tail = max(1, TAIL_MS // FRAME_MS)
        keep = len(buffer) if last_voiced < 0 else min(len(buffer), last_voiced + 1 + tail)
        buffer = buffer[:keep]
        rms_history = rms_history[:keep]
        frames = len(buffer)
        duration = frames * FRAME_MS / 1000.0

        voiced_seconds = voiced * FRAME_MS / 1000.0
        mean_rms = float(np.mean(rms_history)) if rms_history else 0.0
        cv = float(np.std(rms_history) / mean_rms) if mean_rms > 0 else 0.0
        pcm = b"".join(buffer)
        seg = Segment(pcm, voiced, frames, duration, cv)

        reason = ""
        if duration > MAX_UTTERANCE_SECONDS:
            reason = "too long"
        elif voiced_seconds < MIN_VOICED_SECONDS:
            reason = "too short"
        elif seg.speech_ratio < 0.5:
            reason = "mostly silence"
        elif cv < MIN_CV:
            reason = "stationary (machine noise)"

        if reason:
            seg.reason = reason
            self.last_reject = reason
            if self.on_reject is not None:
                try:
                    self.on_reject(reason)
                except Exception:
                    pass
            log.debug("utterance rejected: %s (%.2fs, cv=%.3f)", reason, duration, cv)
            return None

        log.debug("utterance accepted: %.2fs, %d/%d voiced, cv=%.2f",
                  duration, voiced, frames, cv)
        self.on_utterance(pcm)
        return seg
