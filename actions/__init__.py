"""Instant action engine — deterministic, no AI, no network, no Ollama."""

from .parser import ParsedCommand, parse, is_instant_command

__all__ = ["ParsedCommand", "parse", "is_instant_command"]
