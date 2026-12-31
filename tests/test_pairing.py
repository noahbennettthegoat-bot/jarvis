"""
Pairing, discovery and config-memory tests.

Discovery is exercised over real UDP on loopback, so a broken socket setup
surfaces here rather than on the user's kitchen table.
"""

import json
import time

import pytest

from backend import discovery, pairing
from shared import config


# ---------------------------------------------------------------------------
# Codes
# ---------------------------------------------------------------------------


def test_code_shape_avoids_lookalikes():
    for _ in range(50):
        code = pairing.generate_code()
        assert len(code) == pairing.CODE_LENGTH
        assert not set(code) & set("01OIL"), f"{code} contains a lookalike character"
        assert set(code) <= set(pairing.ALPHABET)


def test_normalise_accepts_how_people_type_it():
    assert pairing.normalise("ac7-k2q") == "AC7K2Q"
    assert pairing.normalise("A C 7 K 2 Q") == "AC7K2Q"
    assert pairing.normalise(" ac7k2q ") == "AC7K2Q"


def test_format_code_is_readable():
    assert pairing.format_code("AC7K2Q") == "AC7-K2Q"


def test_banner_shows_the_formatted_code():
    text = pairing.banner(pairing.format_code("AC7K2Q"), "192.168.1.23", 8000)
    assert "AC7-K2Q" in text
    assert "192.168.1.23" in text
    assert "frontend.pair" in text


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------


def test_correct_code_pairs_once():
    pm = pairing.PairingManager()
    code = pm.code
    assert pm.verify(code, "acer") is True
    assert pm.devices.keys() == {"acer"}
    # single use
    assert pm.verify(code, "someone else") is False


def test_wrong_code_is_rejected_without_burning_the_real_one():
    pm = pairing.PairingManager()
    assert pm.verify("WRONG1", "acer") is False
    assert pm.verify(pm.code, "acer") is True


def test_typing_style_does_not_matter():
    pm = pairing.PairingManager()
    code = pm.code
    messy = "-".join(code.lower())
    assert pm.verify(messy, "acer") is True


def test_code_rotates_after_too_many_guesses():
    pm = pairing.PairingManager(max_attempts=3)
    original = pm.code
    for _ in range(3):
        pm.verify("XXXXXX", "attacker")
    assert pm.code != original


def test_stale_code_rotates_instead_of_closing_the_door():
    pm = pairing.PairingManager(ttl=0.01)
    original = pm.code
    time.sleep(0.05)
    assert pm.pairing_open is True           # still accepting new computers
    assert pm.code != original               # but the old code is dead
    assert pm.verify(original, "acer") is False
    assert pm.verify(pm.code, "acer") is True


def test_close_stops_pairing_until_reopened():
    pm = pairing.PairingManager()
    code = pm.code
    pm.verify(code, "acer")
    assert pm.pairing_open is False
    assert pm.verify(code, "second-computer") is False
    pm.reopen()
    assert pm.pairing_open is True


def test_info_payload_has_what_a_client_needs():
    pm = pairing.PairingManager()
    info = pm.info("192.168.1.23", 8000, "mac")
    assert info["ws_url"] == "ws://192.168.1.23:8000/ws"
    assert info["pairing"] is True
    assert pairing.normalise(info["code"]) == pm.code


# ---------------------------------------------------------------------------
# Discovery over real UDP
# ---------------------------------------------------------------------------


@pytest.fixture
def port():
    """A free-ish UDP port so tests don't collide with a real backend."""
    import socket as s

    sock = s.socket(s.AF_INET, s.SOCK_DGRAM)
    sock.bind(("", 0))
    p = sock.getsockname()[1]
    sock.close()
    return p


def test_discovery_round_trip(port, monkeypatch):
    monkeypatch.setattr(discovery, "DISCOVERY_PORT", port)
    responder = discovery.DiscoveryResponder("127.0.0.1", 8000, "test-mac")
    assert responder.start() is True
    try:
        found = discovery.discover(timeout=2.0, port=port)
    finally:
        responder.stop()

    assert found, "no backend answered the broadcast"
    assert found[0]["name"] == "test-mac"
    assert found[0]["port"] == 8000
    assert found[0]["ws_url"] == "ws://127.0.0.1:8000/ws"


def test_discovery_returns_empty_when_nobody_listens(port):
    assert discovery.discover(timeout=0.6, port=port) == []


def test_responder_ignores_junk_packets(port):
    import socket as s

    responder = discovery.DiscoveryResponder("127.0.0.1", 8000, "test-mac")
    responder.start()
    try:
        sock = s.socket(s.AF_INET, s.SOCK_DGRAM)
        sock.settimeout(0.6)
        sock.sendto(b"not a jarvis beacon", ("127.0.0.1", port))
        with pytest.raises(s.timeout):
            sock.recvfrom(2048)
        sock.close()
    finally:
        responder.stop()


# ---------------------------------------------------------------------------
# Config memory — "default to the last computer to use it"
# ---------------------------------------------------------------------------


@pytest.fixture
def cfgdir(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_CONFIG_DIR", str(tmp_path / "jarvis"))
    return tmp_path / "jarvis"


def test_config_round_trip(cfgdir):
    assert config.load() == {}
    config.remember_role("backend")
    assert config.load()["role"] == "backend"


def test_role_is_remembered_for_next_time(cfgdir):
    config.remember_role("frontend")
    assert config.load()["role"] == "frontend"
    config.remember_role("backend")
    assert config.load()["role"] == "backend"


def test_pairing_is_remembered_and_reused(cfgdir):
    assert config.backend_url() == "ws://127.0.0.1:8000/ws"  # unpaired default
    config.remember_pairing("192.168.1.23", 8000, "mac")
    assert config.backend_url() == "ws://192.168.1.23:8000/ws"
    saved = config.load()
    assert saved["role"] == "frontend"
    assert saved["backend_host"] == "192.168.1.23"


def test_config_is_valid_json_on_disk(cfgdir):
    config.remember_role("frontend")
    with open(config.config_path()) as fh:
        assert json.load(fh)["role"] == "frontend"
