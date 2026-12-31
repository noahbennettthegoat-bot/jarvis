"""Tests for the shared wire protocol."""

import pytest

from shared.protocol import (
    MSG_ACTION,
    MSG_RESPONSE,
    MSG_TRANSCRIPT,
    make_message,
    validate_message,
)


def test_make_message_has_type_and_ts():
    msg = make_message(MSG_TRANSCRIPT, text="hello", source="mac_mic")
    assert msg["type"] == MSG_TRANSCRIPT
    assert msg["text"] == "hello"
    assert msg["source"] == "mac_mic"
    assert isinstance(msg["ts"], float)


def test_make_message_rejects_unknown_type():
    with pytest.raises(ValueError):
        make_message("nonsense")


def test_validate_accepts_good_messages():
    assert validate_message(make_message(MSG_TRANSCRIPT, text="hi"))
    assert validate_message(make_message(MSG_RESPONSE, text="hi"))
    assert validate_message(make_message(MSG_ACTION, action="click", params={}))


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "string",
        {},
        {"type": "unknown"},
        {"type": MSG_TRANSCRIPT},  # missing text
        {"type": MSG_ACTION},  # missing action
    ],
)
def test_validate_rejects_bad_messages(bad):
    assert validate_message(bad) is False
