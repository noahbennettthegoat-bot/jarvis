"""Shared protocol between Jarvis backend (Mac) and frontend (Acer)."""

from .protocol import (
    MSG_TRANSCRIPT,
    MSG_RESPONSE,
    MSG_ACTION,
    MSG_STATUS,
    MSG_PING,
    MSG_PONG,
    MSG_ERROR,
    make_message,
)

__all__ = [
    "MSG_TRANSCRIPT",
    "MSG_RESPONSE",
    "MSG_ACTION",
    "MSG_STATUS",
    "MSG_PING",
    "MSG_PONG",
    "MSG_ERROR",
    "make_message",
]
