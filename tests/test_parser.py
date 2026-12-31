"""Tests for the instant action parser — no network, no AI, no deps beyond pytest."""

import pytest

from actions.parser import is_instant_command, parse


def test_wake_word_is_stripped():
    cmd = parse("Jarvis, click there")
    assert cmd is not None
    assert cmd.action == "click"


def test_click_variants():
    assert parse("click").action == "click"
    assert parse("click there").action == "click"
    assert parse("double click").action == "double_click"
    assert parse("right click").action == "right_click"


def test_move_mouse_absolute():
    cmd = parse("move mouse to 500,300")
    assert cmd.action == "move_mouse"
    assert cmd.params == {"x": 500, "y": 300}


def test_move_mouse_named_position():
    cmd = parse("jarvis move mouse to top right")
    assert cmd.action == "move_mouse"
    assert cmd.params["fx"] == pytest.approx(0.95)
    assert cmd.params["fy"] == pytest.approx(0.05)


def test_move_mouse_relative():
    cmd = parse("move mouse up by 250")
    assert cmd.action == "move_mouse"
    assert cmd.params == {"dx": 0, "dy": -250}


def test_type_text_with_quotes():
    cmd = parse('type "hello world"')
    assert cmd.action == "type_text"
    assert cmd.params["text"] == "hello world"


def test_type_text_keeps_keywords_inside_payload():
    cmd = parse("type click the button")
    assert cmd.action == "type_text"
    assert cmd.params["text"] == "click the button"


def test_press_single_key():
    cmd = parse("press enter")
    assert cmd.action == "press_key"
    assert cmd.params["key"] == "Return"


def test_hotkey():
    cmd = parse("press ctrl c")
    assert cmd.action == "hotkey"
    assert cmd.params["keys"] == ["ctrl", "c"]


def test_open_known_app():
    cmd = parse("open firefox")
    assert cmd.action == "open_app"
    assert cmd.params["exe"] == "firefox"


def test_open_unknown_app_falls_through_to_ai():
    assert parse("open up about your feelings") is None


def test_window_controls():
    assert parse("minimize window").action == "minimize_window"
    assert parse("maximize window").action == "maximize_window"
    assert parse("close window").action == "close_window"
    assert parse("switch window").action == "switch_window"


def test_volume():
    assert parse("volume up").action == "volume_up"
    assert parse("turn it down").action == "volume_down"
    assert parse("quieter").action == "volume_down"
    assert parse("mute").action == "volume_mute"
    assert parse("unmute").action == "volume_unmute"
    # A sentence that merely mentions volume is *not* an instant command.
    assert parse("why is the volume control broken") is None


def test_screenshot():
    assert parse("take a screenshot").action == "screenshot"


def test_scroll():
    cmd = parse("scroll down 5")
    assert cmd.action == "scroll"
    assert cmd.params == {"direction": "down", "steps": 5}


def test_edit_commands():
    assert parse("copy").action == "copy"
    assert parse("paste").action == "paste"
    assert parse("select all").action == "select_all"
    assert parse("undo").action == "undo"
    assert parse("redo").action == "redo"


def test_time_and_date_are_instant():
    assert parse("what time is it").action == "get_time"
    assert parse("what day is today").action == "get_date"


@pytest.mark.parametrize(
    "text",
    [
        "what's the weather like",
        "explain how a websocket handshake works",
        "write a python function to reverse a list",
        "",
        "   ",
    ],
)
def test_non_commands_return_none(text):
    assert parse(text) is None
    assert is_instant_command(text) is False
