"""
Pair this computer with the Mac — enter the code it's showing.

    python3 -m frontend.pair

It broadcasts for a Jarvis backend on the LAN, asks you for the code printed in
the Mac's terminal, and saves the result to ``~/.config/jarvis/config.json`` so
``python3 -m frontend.main`` connects to the right Mac from then on.

    python3 -m frontend.pair --host 192.168.1.23   # skip discovery
    python3 -m frontend.pair --code AC7-K2Q        # non-interactive
    python3 -m frontend.pair --list                # just show what's out there

Nothing here needs the frontend to be running.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from typing import List, Optional

from backend.discovery import discover
from shared import config


def _post_json(url: str, payload: dict, timeout: float = 8.0) -> dict:
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def _get_json(url: str, timeout: float = 8.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def _print_found(found: List[dict]) -> None:
    for i, info in enumerate(found, 1):
        state = "pairing open" if info.get("pairing") else "already paired"
        print(f"  {i}. {info.get('name', '?')} at {info.get('host')}:{info.get('port')}  ({state})")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Pair this computer with a Jarvis backend")
    parser.add_argument("--host", help="Mac's IP (skips auto-discovery)")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--code", help="pairing code, e.g. AC7-K2Q")
    parser.add_argument("--list", action="store_true", help="list backends found on the LAN")
    args = parser.parse_args(argv)

    cfg = config.load()
    if cfg.get("role") and cfg.get("role") != "frontend":
        print(f"note: this computer was last used as a '{cfg['role']}'.")

    # -- find the Mac --------------------------------------------------------
    found: List[dict] = []
    if not args.host:
        print("Looking for a Jarvis backend on this network…")
        found = discover()

    if args.list:
        if not found:
            print("No backends answered. Is the Mac running `python3 -m backend.main`?")
            return 1
        _print_found(found)
        return 0

    if args.host:
        host, port = args.host, args.port
        name = ""
    else:
        if not found:
            print(
                "\nCouldn't find a Jarvis backend automatically.\n"
                "  • Is the Mac running `python3 -m backend.main`?\n"
                "  • Are both machines on the same WiFi?\n"
                "  • Some routers block broadcast — pass the IP instead:\n"
                "      python3 -m frontend.pair --host <mac-ip>\n"
            )
            return 1
        if len(found) > 1:
            print("Found several:")
            _print_found(found)
            choice = input(f"Which one? [1-{len(found)}] ").strip() or "1"
            try:
                info = found[max(0, int(choice) - 1)]
            except ValueError:
                info = found[0]
        else:
            info = found[0]
        host = info.get("host") or info.get("ws_url", "").split("//")[-1].split(":")[0]
        port = int(info.get("port") or args.port)
        name = info.get("name", "")
        print(f"Found: {name or host} at {host}:{port}")

    # -- exchange the code ---------------------------------------------------
    code = args.code
    if not code:
        try:
            current = _get_json(f"http://{host}:{port}/pair/info")
            if not current.get("pairing"):
                print("This Mac isn't accepting pairings right now.")
                print("On the Mac run:  curl -X POST http://localhost:8000/pair/new")
                return 1
            print(f"Enter the code shown in the Mac's terminal (pairing expires in "
                  f"{current.get('expires_in', 0) // 60} min).")
        except (urllib.error.URLError, OSError, json.JSONDecodeError):
            print(f"Couldn't reach http://{host}:{port} — is the backend running?")
            return 1
        code = input("Code: ")

    try:
        result = _post_json(f"http://{host}:{port}/pair", {"code": code, "device": config.device_name()})
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        print(f"Pairing failed: {exc}")
        return 1

    if not result.get("ok"):
        print(f"✗ {result.get('error', 'pairing failed')}.")
        if result.get("remaining") is not None:
            print(f"  {result['remaining']} attempt(s) left before the code changes.")
        print("  Make sure you're reading the code from the Mac's terminal.")
        return 1

    ws_url = result.get("ws_url") or f"ws://{host}:{port}/ws"
    config.remember_pairing(result.get("host", host), int(result.get("port", port)), result.get("name", name))

    print("\n✓ Paired.")
    print(f"  Mac      : {result.get('name', name) or host}")
    print(f"  Backend  : {ws_url}")
    if result.get("model"):
        print(f"  Model    : {result['model']}")
    print(f"  Saved to : {config.config_path()}")
    print("\nStart the frontend:\n    python3 -m frontend.main")
    return 0


if __name__ == "__main__":
    sys.exit(main())
