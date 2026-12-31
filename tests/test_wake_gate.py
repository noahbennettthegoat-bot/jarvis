"""
End-to-end tests for the wake-word gate in the backend pipeline.

Simulates microphone utterances by stubbing the STT layer, and records what
the backend would actually forward to the brain. This is the behaviour the
user asked for: Jarvis ignores speech that isn't addressed to it.
"""

import numpy as np
import pytest

from backend import main
from backend.wake_word import FRAME_SAMPLES, WakeWord


class _StubModel:
    def __init__(self, score=0.9):
        self.score = score

    def predict(self, frame):
        return {"hey_jarvis": self.score}

    def reset(self):
        pass


@pytest.fixture
def dispatch(monkeypatch):
    """Capture whatever the mic pipeline forwards to the brain."""
    said = []

    def fake_dispatch(text, source):
        said.append((text, source))

    monkeypatch.setattr(main, "_dispatch", fake_dispatch)
    monkeypatch.setattr(main, "_loop", None)
    return said


@pytest.fixture
def hear(monkeypatch):
    """Make the STT layer return a scripted transcript."""
    state = {"text": ""}

    def fake_transcribe(pcm_bytes, sample_rate=16000):
        return state["text"]

    monkeypatch.setattr(main.stt, "transcribe_pcm", fake_transcribe)
    return state


def _utterance(text, hear):
    hear["text"] = text
    main._on_utterance(np.zeros(1600, dtype=np.int16).tobytes())


def test_ignores_ordinary_speech_when_wake_word_required(monkeypatch, dispatch, hear):
    monkeypatch.setattr(main, "wake", WakeWord(mode="text"))
    main._close_gate()

    _utterance("what's the weather like", hear)
    _utterance("move the mouse left", hear)
    assert dispatch == []


def test_runs_the_command_after_the_phrase(monkeypatch, dispatch, hear):
    monkeypatch.setattr(main, "wake", WakeWord(mode="text"))
    main._close_gate()

    _utterance("hey jarvis, move the mouse to top right", hear)
    assert dispatch == [("move the mouse to top right", "mac_mic")]


def test_phrase_alone_opens_the_gate_for_a_followup(monkeypatch, dispatch, hear):
    monkeypatch.setattr(main, "wake", WakeWord(mode="text"))
    main._close_gate()

    _utterance("hey jarvis", hear)  # wake only — nothing to run yet
    assert dispatch == []

    _utterance("take a screenshot", hear)  # follow-up, no phrase needed
    assert dispatch == [("take a screenshot", "mac_mic")]


def test_gate_closes_after_one_command(monkeypatch, dispatch, hear):
    monkeypatch.setattr(main, "wake", WakeWord(mode="text"))
    main._close_gate()

    _utterance("hey jarvis click", hear)
    _utterance("something unrelated entirely", hear)
    assert dispatch == [("click", "mac_mic")]


def test_audio_mode_skips_transcription_while_asleep(monkeypatch, dispatch, hear):
    wake = WakeWord(mode="text")
    wake._mode = "audio"
    wake._model = _StubModel()
    monkeypatch.setattr(main, "wake", wake)
    main._close_gate()

    calls = []
    monkeypatch.setattr(
        main.stt, "transcribe_pcm",
        lambda pcm, sample_rate=16000: calls.append(1) or "click",
    )

    _utterance("click", hear)
    assert calls == [], "Whisper must not run before the wake word"
    assert dispatch == []


def test_audio_detection_opens_the_gate(monkeypatch, dispatch, hear):
    wake = WakeWord(mode="text")
    wake._mode = "audio"
    wake._model = _StubModel()
    monkeypatch.setattr(main, "wake", wake)
    main._close_gate()

    # The detector sees audio directly from the mic stream.
    main._on_frame(np.zeros(FRAME_SAMPLES, dtype=np.int16).tobytes())
    assert main._gate_open() is True

    _utterance("open firefox", hear)
    assert dispatch == [("open firefox", "mac_mic")]


def test_typed_input_never_needs_the_wake_word(monkeypatch):
    monkeypatch.setattr(main, "wake", WakeWord(mode="text"))
    assert main._clean_typed("click there") == "click there"
    assert main._clean_typed("hey jarvis, click there") == "click there"
    assert main._clean_typed("Hey Jarvis") == ""
