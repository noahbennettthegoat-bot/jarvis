"""Tests for the port-in-use guard and the friendly conflict message."""

from __future__ import annotations

import socket
from pathlib import Path

from shared.net import port_in_use

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_free_port_is_available():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("0.0.0.0", 0))  # ask the OS for a free port
        free_port = sock.getsockname()[1]
    assert port_in_use("0.0.0.0", free_port) is False


def test_bound_port_is_detected_as_in_use():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("0.0.0.0", 0))
        sock.listen(1)
        taken = sock.getsockname()[1]
        assert port_in_use("0.0.0.0", taken) is True


def test_error_message_points_at_pkill_and_override_port():
    text = (REPO_ROOT / "frontend" / "main.py").read_text()
    assert "pkill -f 'python3 -m frontend.main'" in text
    assert "JARVIS_UI_PORT=" in text
    assert "ss -lntp" in text
