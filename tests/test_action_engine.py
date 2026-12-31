"""
Tests for the Acer action engine.

These run without X11 / xdotool: they check dispatch behaviour and that
unknown actions fail *safely* instead of raising.
"""

from frontend import action_engine


def test_registry_covers_every_parser_action():
    from actions.parser import _POSITIONS  # noqa: F401  (import kept explicit)

    # Every action the parser can emit must have an executor.
    parser_actions = {
        "move_mouse", "click", "double_click", "right_click", "scroll",
        "type_text", "press_key", "hotkey", "open_app", "close_window",
        "minimize_window", "maximize_window", "switch_window", "move_window",
        "volume_up", "volume_down", "volume_mute", "volume_unmute",
        "screenshot", "copy", "paste", "cut", "select_all", "undo", "redo",
        "lock_screen", "get_time", "get_date",
    }
    missing = parser_actions - set(action_engine.REGISTRY)
    assert not missing, f"parser emits actions with no executor: {missing}"


def test_unknown_action_is_safe():
    ok, msg = action_engine.execute("definitely_not_an_action", {})
    assert ok is False
    assert "unknown action" in msg


def test_time_and_date_work_offline():
    ok, msg = action_engine.execute("get_time")
    assert ok is True and len(msg) > 3
    ok, msg = action_engine.execute("get_date")
    assert ok is True and len(msg) > 3


def test_type_text_with_empty_payload_fails_cleanly():
    ok, msg = action_engine.execute("type_text", {"text": ""})
    assert ok is False
    assert "nothing to type" in msg


def test_missing_tools_returns_list():
    assert isinstance(action_engine.missing_tools(), list)
