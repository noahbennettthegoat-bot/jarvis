"""
Auto-activate the project virtualenv when you forget to.

The installer puts dependencies in ``.venv-frontend`` / ``.venv-backend``, so
running ``python3 -m frontend.main`` with the system interpreter dies with a
bare ``ModuleNotFoundError: No module named 'aiohttp'`` that says nothing about
the venv. Hitting that after a 15-minute install is a miserable way to learn
about virtualenvs, so both entry points re-exec themselves into the right
interpreter before importing anything third-party.

Set ``JARVIS_NO_VENV=1`` to opt out (e.g. if your shell already manages it).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_GUARD = "JARVIS_VENV_REEXEC"


def _module_name() -> str | None:
    """'frontend/main.py' -> 'frontend.main', so we can re-exec with -m."""
    try:
        rel = Path(sys.argv[0]).resolve().relative_to(ROOT)
    except (ValueError, OSError):
        return None
    if rel.suffix != ".py":
        return None
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts) or None


def ensure_venv(venv_dir: str) -> None:
    """Re-exec into <repo>/<venv_dir>/bin/python when that venv exists."""
    if os.environ.get(_GUARD) == "1" or os.environ.get("JARVIS_NO_VENV") == "1":
        return

    python = ROOT / venv_dir / "bin" / "python"
    if not python.exists():
        return

    # NOTE: never compare resolved paths here. A venv's bin/python is a
    # symlink to the system interpreter, so resolving both sides makes them
    # look identical and we'd wrongly conclude we're already inside the venv.
    if Path(sys.executable) == python:
        return
    try:
        if Path(sys.prefix).resolve() == (ROOT / venv_dir).resolve():
            return
    except OSError:
        pass

    module = _module_name()
    if module is None:
        return

    print(
        f"  (not using {venv_dir} — switching to it automatically)\n",
        file=sys.stderr,
        flush=True,
    )
    env = dict(os.environ)
    env[_GUARD] = "1"
    os.chdir(ROOT)
    os.execve(str(python), [str(python), "-m", module, *sys.argv[1:]], env)


def bootstrap(venv_dir: str, packages: tuple[str, ...] = ()) -> None:
    """
    Call this ONLY from an ``if __name__ == "__main__":`` block.

    Re-exec'ing at import time is a trap: any ``import backend.main`` — a test,
    or ``uvicorn backend.main:app`` — would silently replace the running
    interpreter mid-process. That broke the test suite by exec'ing pytest into
    a different venv. Entry points only.
    """
    ensure_venv(venv_dir)

    import importlib.util

    for module in packages:
        try:
            present = importlib.util.find_spec(module) is not None
        except ModuleNotFoundError:  # its parent package is missing
            present = False
        if not present:
            raise SystemExit(missing_package_hint(module, venv_dir))


def missing_package_hint(package: str, venv_dir: str) -> str:
    """A message that actually names the fix."""
    return (
        f"{package} is not installed for this interpreter\n"
        f"  ({sys.executable}).\n\n"
        f"Run Jarvis from its virtualenv:\n"
        f"    cd {ROOT} && source {venv_dir}/bin/activate\n"
        f"    python3 -m {_module_name() or 'frontend.main'}\n\n"
        f"Or rebuild it:\n"
        f"    bash scripts/setup_{'acer' if 'frontend' in venv_dir else 'mac'}.sh"
    )
