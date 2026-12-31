"""
Noise rejection tests.

Signals are synthetic and deterministic, so these run anywhere with no audio
device and no model: white hiss, fan hum, a pure tone, keyboard clatter —
all of which must be ignored — versus a voiced-speech-like signal that must
get through.
"""

import numpy as np
import pytest

from backend.vad import (
    FRAME_SAMPLES,
    MAX_FLATNESS,
    MAX_ZCR,
    UtteranceSegmenter,
    VoiceGate,
    analyse,
)

SR = 16000


# ---------------------------------------------------------------------------
# Signal generators
# ---------------------------------------------------------------------------


def silence(i):
    return np.zeros(FRAME_SAMPLES, np.float32)


def hiss(i):
    rng = np.random.default_rng(i * 7 + 1)
    return (rng.standard_normal(FRAME_SAMPLES) * 300).astype(np.float32)


def fan(i):
    t = (i * FRAME_SAMPLES + np.arange(FRAME_SAMPLES)) / SR
    hum = sum(np.sin(2 * np.pi * 120 * k * t) / k for k in range(1, 6)) * 300
    return (hum + np.random.default_rng(i).standard_normal(FRAME_SAMPLES) * 60).astype(np.float32)


def tone(i):
    t = (i * FRAME_SAMPLES + np.arange(FRAME_SAMPLES)) / SR
    return (np.sin(2 * np.pi * 440 * t) * 3000).astype(np.float32)


def keyboard(i):
    """Sharp broadband transients every few frames, near-silent between."""
    rng = np.random.default_rng(i * 13 + 2)
    noise = rng.standard_normal(FRAME_SAMPLES).astype(np.float32)
    if i % 4 == 0:
        return noise * np.exp(-np.linspace(0, 18, FRAME_SAMPLES)) * 6000
    return noise * 40


def speech(i):
    """Voiced, harmonic, syllable-modulated — the shape a human voice has."""
    t = (i * FRAME_SAMPLES + np.arange(FRAME_SAMPLES)) / SR
    f0 = 120 + 10 * np.sin(2 * np.pi * 1.3 * t)
    phase = 2 * np.pi * np.cumsum(f0) / SR
    harmonics = sum(np.sin(k * phase) / (k**0.9) for k in range(1, 12))
    envelope = 0.5 + 0.5 * np.sin(2 * np.pi * 4.0 * t)  # ~4 syllables/second
    return (harmonics * envelope * 2500).astype(np.float32)


def pcm(frame):
    return frame.astype(np.int16).tobytes()


# ---------------------------------------------------------------------------
# Frame features
# ---------------------------------------------------------------------------


def test_noise_looks_noisy_and_speech_does_not():
    noise = analyse(hiss(0).astype(np.float64))
    voice = analyse(speech(0).astype(np.float64))
    assert noise.zcr > MAX_ZCR and noise.flatness > MAX_FLATNESS
    assert voice.zcr < MAX_ZCR and voice.flatness < MAX_FLATNESS
    assert voice.pitch > noise.pitch


def test_frame_rejection_reasons():
    assert analyse(hiss(0).astype(np.float64)).rejection_reason() == "noise-like (zcr)"
    assert analyse(speech(0).astype(np.float64)).rejection_reason() is None
    assert analyse(silence(0).astype(np.float64)).rejection_reason() is not None


# ---------------------------------------------------------------------------
# Per-frame gate
# ---------------------------------------------------------------------------


@pytest.fixture
def gate():
    g = VoiceGate()
    g.calibrate([pcm(hiss(i)) for i in range(20)])  # room noise ≈ 300 RMS
    return g


# A pure tone is deliberately absent from this list: frame-by-frame it is
# indistinguishable from a sustained vowel (periodic, harmonic, low ZCR).
# Only its *steadiness over time* gives it away — see the segmenter test below.
@pytest.mark.parametrize("generator", [silence, hiss, fan, keyboard])
def test_gate_ignores_background_noise(gate, generator):
    verdicts = [gate.is_voiced(pcm(generator(i))) for i in range(30)]
    assert not any(verdicts), f"{generator.__name__} was treated as speech"


def test_gate_accepts_speech_like_audio(gate):
    verdicts = [gate.is_voiced(pcm(speech(i))) for i in range(30)]
    assert sum(verdicts) > 20


def test_noise_floor_tracks_a_louder_room():
    g = VoiceGate()
    g.calibrate([pcm(hiss(i)) for i in range(10)])
    quiet_floor = g.noise_floor
    for i in range(200):  # the room gets louder
        g.is_voiced(pcm([0][0] * np.ones(FRAME_SAMPLES, np.float32)))
        g.observe_quiet(900.0)
    assert g.noise_floor > quiet_floor
    assert g.threshold() > quiet_floor


def test_threshold_never_drops_below_the_absolute_floor():
    g = VoiceGate()
    g.noise_floor = 0
    assert g.threshold() >= 120.0


# ---------------------------------------------------------------------------
# Segmenter
# ---------------------------------------------------------------------------


def _feed(segmenter, generator, n):
    out = []
    for i in range(n):
        seg = segmenter.feed(pcm(generator(i)))
        if seg is not None:
            out.append(seg)
    return out


@pytest.mark.parametrize("generator", [silence, hiss, fan, tone, keyboard])
def test_segmenter_emits_nothing_for_background_noise(generator):
    got = []
    seg = UtteranceSegmenter(on_utterance=got.append)
    seg.gate.calibrate([pcm(hiss(i)) for i in range(20)])
    _feed(seg, generator, 120)  # 3.6 seconds of it
    assert got == []


def test_segmenter_emits_one_utterance_for_an_actual_voice():
    got = []
    seg = UtteranceSegmenter(on_utterance=got.append)
    seg.gate.calibrate([pcm(hiss(i)) for i in range(20)])

    _feed(seg, lambda i: np.zeros(FRAME_SAMPLES, np.float32), 10)   # 300 ms quiet
    _feed(seg, speech, 40)                                         # ~1.2 s of speech
    _feed(seg, lambda i: np.zeros(FRAME_SAMPLES, np.float32), 40)   # long enough for hangover

    assert len(got) == 1
    assert len(got[0]) > SR * 0.5  # more than half a second of audio captured


def test_stationary_tone_is_rejected_even_though_it_is_periodic():
    """A hum/tone is perfectly voiced — only its steadiness gives it away."""
    seg = UtteranceSegmenter(on_utterance=lambda pcm_: pytest.fail("tone was treated as speech"))
    _feed(seg, tone, 400)  # 12 seconds of continuous 440 Hz
    assert seg.last_reject in ("", "stationary (machine noise)", "too long")


def test_segment_keeps_a_preroll_so_the_first_syllable_is_not_clipped():
    got = []
    seg = UtteranceSegmenter(on_utterance=got.append)
    seg.gate.calibrate([pcm(hiss(i)) for i in range(10)])
    _feed(seg, lambda i: np.full(FRAME_SAMPLES, 200, np.float32), 10)  # quiet pre-roll
    _feed(seg, speech, 40)
    _feed(seg, lambda i: np.zeros(FRAME_SAMPLES, np.float32), 40)
    assert got
    # pre-roll frames are included ahead of the detected onset
    assert len(got[0]) > 40 * FRAME_SAMPLES * 2
