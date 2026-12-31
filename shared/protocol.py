"""
Wire protocol for Jarvis — Mac backend <-> Acer frontend over local WiFi.

Transport: WebSocket (ws://<mac-lan-ip>:8000/ws). JSON text frames.
All messages are plain dicts with a "type" field. See ARCHITECTURE.md.

Message types
-------------
transcript : {"type":"transcript","text":str,"source":"mac_mic"|"acer_ui"|"api"}
response   : {"type":"response","text":str}
action     : {"type":"action","action":str,"params":dict,"feedback":str}
status     : {"type":"status","backend":str,"ollama":str,"mic":str,"clients":int}
ping/pong  : {"type":"ping"} / {"type":"pong"}
error      : {"type":"error","message":str}
"""

from __future__ import annotations

import time
from typing import Any, Dict

MSG_TRANSCRIPT = "transcript"
MSG_RESPONSE = "response"
MSG_ACTION = "action"
MSG_STATUS = "status"
MSG_PING = "ping"
MSG_PONG = "pong"
MSG_ERROR = "error"

VALID_TYPES = {
    MSG_TRANSCRIPT,
    MSG_RESPONSE,
    MSG_ACTION,
    MSG_STATUS,
    MSG_PING,
    MSG_PONG,
    MSG_ERROR,
}


def make_message(msg_type: str, **fields: Any) -> Dict[str, Any]:
    """Build a protocol message dict with a timestamp."""
    if msg_type not in VALID_TYPES:
        raise ValueError(f"Unknown message type: {msg_type!r}")
    msg: Dict[str, Any] = {"type": msg_type, "ts": time.time()}
    msg.update(fields)
    return msg


def validate_message(msg: Any) -> bool:
    """Return True if *msg* looks like a valid protocol message."""
    if not isinstance(msg, dict):
        return False
    t = msg.get("type")
    if t not in VALID_TYPES:
        return False
    if t == MSG_TRANSCRIPT and not isinstance(msg.get("text"), str):
        return False
    if t == MSG_RESPONSE and not isinstance(msg.get("text"), str):
        return False
    if t == MSG_ACTION and not isinstance(msg.get("action"), str):
        return False
    return True
