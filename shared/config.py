"""
Per-machine Jarvis config — remembers what this device is.

Lives at ``~/.config/jarvis/config.json`` (override with ``JARVIS_CONFIG_DIR``).
The installer reads it to default the "which device is this?" question to the
role this machine used last time, and the frontend reads it so a paired machine
reconnects to the right Mac without being told again.

    {
      "role": "backend",                 // "backend" (Mac) | "frontend" (Acer)
      "device_name": "noahs-macbook",
      "backend_url": "ws://192.168.1.23:8000/ws",
      "backend_host": "192.168.1.23",
      "backend_port": 8000,
      "backend_name": "noahs-macbook.local",
      "paired_at": 1767225600.0,
      "last_used": 1767225600.0
    }
"""

from __future__ import annotations

import json
import os
import socket
import time
from pathlib import Path
from typing import Any, Dict


def config_dir() -> Path:
    override = os.environ.get("JARVIS_CONFIG_DIR")
    return Path(override) if override else Path.home() / ".config" / "jarvis"


def config_path() -> Path:
    return config_dir() / "config.json"


def device_name() -> str:
    return os.environ.get("JARVIS_DEVICE_NAME") or socket.gethostname().split(".")[0]


def load() -> Dict[str, Any]:
    """Read the config, or an empty dict if there isn't one yet."""
    try:
        with open(config_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def save(cfg: Dict[str, Any]) -> bool:
    """Write the config atomically. Never raises."""
    try:
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2, sort_keys=True)
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return True
    except OSError:
        return False


def update(**fields: Any) -> Dict[str, Any]:
    cfg = load()
    cfg.update(fields)
    cfg.setdefault("device_name", device_name())
    save(cfg)
    return cfg


def remember_role(role: str) -> Dict[str, Any]:
    """Mark what this machine is, and when it was last used."""
    return update(role=role, device_name=device_name(), last_used=time.time())


def remember_pairing(host: str, port: int, name: str = "") -> Dict[str, Any]:
    return update(
        role="frontend",
        backend_host=host,
        backend_port=port,
        backend_url=f"ws://{host}:{port}/ws",
        backend_name=name,
        paired_at=time.time(),
        last_used=time.time(),
    )


def backend_url(default: str = "ws://127.0.0.1:8000/ws") -> str:
    """The paired Mac's WebSocket URL, if we've paired with one."""
    return load().get("backend_url") or default


if __name__ == "__main__":  # python3 -m shared.config
    print(f"config: {config_path()}")
    print(json.dumps(load(), indent=2, sort_keys=True))
