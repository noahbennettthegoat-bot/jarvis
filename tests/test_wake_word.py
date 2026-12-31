"""
Tests for the "Hey Jarvis" wake word.

No model weights required: the text detector is tested directly, and the
openWakeWord *audio* path is exercised with a stub model so the 80 ms
chunking, threshold, and cooldown logic are verified without downloading
anything.
"""

import numpy as np
import pytest

from backend.wake_word import FRAME_SAMPLES, WakeWord


# ---------------------------------------------------------------------------
# Phase detection (text)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "spoken, expected_command",
    [
        ("Hey Jarvis, move the mouse left", "move the mouse left"),
        ("hey jarvis click", "click"),
        ("HEY JARVIS open firefox", "open firefox"),
        ("Hey Jarvis", ""),
        ("hey jarvis.", ""),
        ("  hey   jarvis   type hello  ", "type hello"),
        ("okay jarvis, what time is it", "what time is it"),
        ("um, hey jarvis, screenshot", "screenshot"),
    ],
)
def test_strip_finds_phrase_and_returns_command(spoken, expected_command):
    w = WakeWord(mode="text")
    found, remainder = w.strip(spoken)
    assert found is True
    assert remainder == expected_command


@pytest.mark.parametrize(
    "spoken",
    [
        "move the mouse left",
        "what's the weather like",
        "jarvisian architecture",  # must not match a prefix of a longer word
        "",
    ],
)
def test_strip_ignores_speech_not_addressed_to_jarvis(spoken):
    w = WakeWord(mode="text")
    found, _ = w.strip(spoken)
    assert found is False


def test_contains_matches_strip():
    w = WakeWord(mode="text")
    assert w.contains("Hey Jarvis, click") is True
    assert w.contains("click") is False


def test_mode_off_never_requires_phrase():
    w = WakeWord(mode="off")
    assert w.mode == "off"
    assert w.requires_wake_phrase is False


def test_text_mode_requires_phrase():
    w = WakeWord(mode="text")
    assert w.mode == "text"
    assert w.requires_wake_phrase is True
    assert "hey jarvis" in w.status


# ---------------------------------------------------------------------------
# Audio detection (openWakeWord path, stubbed)
# ---------------------------------------------------------------------------


class _StubModel:
    """Mimics openwakeword.Model.predict on 1280-sample int16 frames."""

    def __init__(self, score: float):
        self.score = score
        self.frames = 0
        self.resets = 0

    def predict(self, frame):
        assert frame.dtype == np.int16
        assert frame.size == FRAME_SAMPLES, f"bad frame size {frame.size}"
        self.frames += 1
        return {"hey_jarvis": self.score}

    def reset(self):
        self.resets += 1


def _audio_wake(score: float) -> WakeWord:
    """A WakeWord in audio mode with the detector stubbed out."""
    w = WakeWord(mode="text")
    w._mode = "audio"
    w._model = _StubModel(score)
    w.threshold = 0.5
    return w


def test_audio_detector_buffers_until_a_full_80ms_frame():
    w = _audio_wake(0.9)
    chunk = np.zeros(480, dtype=np.int16).tobytes()  # 30 ms mic callback

    assert w.feed(chunk) is False  # 480 samples  — not a full frame yet
    assert w.feed(chunk) is False  # 960 samples  — still short
    assert w._model.frames == 0
    assert w.feed(chunk) is True  # 1440 -> one 1280 frame, fired
    assert w._model.frames == 1


def test_audio_detector_ignores_scores_below_threshold():
    w = _audio_wake(0.2)
    chunk = np.zeros(FRAME_SAMPLES, dtype=np.int16).tobytes()
    for _ in range(5):
        assert w.feed(chunk) is False


def test_audio_detector_cooldown_blocks_double_trigger():
    w = _audio_wake(0.9)
    chunk = np.zeros(FRAME_SAMPLES, dtype=np.int16).tobytes()
    assert w.feed(chunk) is True
    assert w.feed(chunk) is False  # same phrase, inside the 1 s cooldown


def test_reset_clears_buffer_and_model_state():
    w = _audio_wake(0.9)
    w.feed(np.zeros(FRAME_SAMPLES, dtype=np.int16).tobytes())
    w.reset()
    assert w._buffered == 0
    assert w._model.resets == 1


def test_feed_is_a_noop_outside_audio_mode():
    for mode in ("text", "off"):
        w = WakeWord(mode=mode)
        assert w.feed(np.zeros(FRAME_SAMPLES, dtype=np.int16).tobytes()) is False


def test_audio_mode_degrades_instead_of_crashing_when_model_unavailable():
    """If openWakeWord can't load, we must land on the text gate, not die."""
    w = WakeWord(mode="audio")
    assert w.mode in ("audio", "text")
    if w.mode == "text":
        assert "hey jarvis" in w.status
