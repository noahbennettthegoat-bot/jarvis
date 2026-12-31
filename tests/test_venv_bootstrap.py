"""
Tests for the venv auto-switch.

The bug these lock down: a venv's ``bin/python`` is a *symlink* to the system
interpreter, so comparing ``Path(sys.executable).resolve()`` against the venv's
python makes them look identical. The first version of this check therefore
concluded "we're already in the venv" while running on the system interpreter,
and the user still got ``ModuleNotFoundError: No module named 'aiohttp'``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from shared import venv as venvmod

REPO_ROOT = Path(__file__).resolve().parent.parent


def _fake_venv(tmp_path: Path, name: str = ".venv-frontend") -> Path:
    """A venv-shaped dir whose bin/python symlinks to the real interpreter."""
    bin_dir = tmp_path / name / "bin"
    bin_dir.mkdir(parents=True)
    link = bin_dir / "python"
    link.symlink_to(sys.executable)
    return tmp_path / name


@pytest.fixture
def outside_venv(monkeypatch):
    """Pretend we're the system interpreter, not a venv."""
    monkeypatch.setattr(sys, "prefix", "/usr")
    monkeypatch.setattr(sys, "executable", "/usr/bin/python3")
    monkeypatch.delenv("JARVIS_VENV_REEXEC", raising=False)
    monkeypatch.delenv("JARVIS_NO_VENV", raising=False)


@pytest.fixture
def recorded_exec(monkeypatch):
    calls = []

    def fake_execve(path, argv, env):
        calls.append({"path": path, "argv": argv, "env": env})
        raise SystemExit(0)  # stand in for the process being replaced

    monkeypatch.setattr(os, "execve", fake_execve)
    monkeypatch.setattr(os, "chdir", lambda _p: None)
    return calls


def test_reexecs_even_though_venv_python_is_a_symlink_to_system_python(
    tmp_path, monkeypatch, outside_venv, recorded_exec
):
    _fake_venv(tmp_path)
    monkeypatch.setattr(venvmod, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "frontend" / "main.py")])

    with pytest.raises(SystemExit):
        venvmod.ensure_venv(".venv-frontend")

    assert recorded_exec, "should have re-exec'd, symlinked interpreter or not"
    call = recorded_exec[0]
    assert call["path"].endswith(".venv-frontend/bin/python")
    assert call["argv"][1:3] == ["-m", "frontend.main"]
    assert call["env"]["JARVIS_VENV_REEXEC"] == "1"


def test_does_not_reexec_when_already_inside_the_venv(
    tmp_path, monkeypatch, outside_venv, recorded_exec
):
    venv_dir = _fake_venv(tmp_path)
    monkeypatch.setattr(venvmod, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "prefix", str(venv_dir))
    monkeypatch.setattr(sys, "executable", str(venv_dir / "bin" / "python"))
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "frontend" / "main.py")])

    venvmod.ensure_venv(".venv-frontend")
    assert not recorded_exec


def test_no_reexec_when_venv_does_not_exist(
    tmp_path, monkeypatch, outside_venv, recorded_exec
):
    monkeypatch.setattr(venvmod, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "frontend" / "main.py")])

    venvmod.ensure_venv(".venv-frontend")
    assert not recorded_exec


def test_guard_variable_stops_a_loop(
    tmp_path, monkeypatch, outside_venv, recorded_exec
):
    _fake_venv(tmp_path)
    monkeypatch.setattr(venvmod, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "frontend" / "main.py")])
    monkeypatch.setenv("JARVIS_VENV_REEXEC", "1")

    venvmod.ensure_venv(".venv-frontend")
    assert not recorded_exec, "must not re-exec twice"


def test_opt_out_env_var(tmp_path, monkeypatch, outside_venv, recorded_exec):
    _fake_venv(tmp_path)
    monkeypatch.setattr(venvmod, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "frontend" / "main.py")])
    monkeypatch.setenv("JARVIS_NO_VENV", "1")

    venvmod.ensure_venv(".venv-frontend")
    assert not recorded_exec


def test_forwards_extra_arguments(tmp_path, monkeypatch, outside_venv, recorded_exec):
    _fake_venv(tmp_path, ".venv-backend")
    monkeypatch.setattr(venvmod, "ROOT", tmp_path)
    monkeypatch.setattr(
        sys, "argv", [str(tmp_path / "backend" / "main.py"), "--port", "9000"]
    )

    with pytest.raises(SystemExit):
        venvmod.ensure_venv(".venv-backend")

    assert recorded_exec[0]["argv"][1:] == ["-m", "backend.main", "--port", "9000"]


@pytest.mark.parametrize(
    "argv0,expected",
    [
        ("frontend/main.py", "frontend.main"),
        ("backend/main.py", "backend.main"),
        ("shared/__init__.py", "shared"),
        ("scripts/thing.sh", None),
    ],
)
def test_module_name_derivation(monkeypatch, argv0, expected):
    monkeypatch.setattr(venvmod, "ROOT", Path("/repo"))
    monkeypatch.setattr(sys, "argv", [f"/repo/{argv0}"])
    assert venvmod._module_name() == expected


def test_hint_names_the_activation_command():
    hint = venvmod.missing_package_hint("aiohttp", ".venv-frontend")
    assert "aiohttp" in hint
    assert ".venv-frontend/bin/activate" in hint


@pytest.mark.parametrize("entry", ["frontend/main.py", "backend/main.py"])
def test_entry_points_switch_venv_before_third_party_imports(entry):
    """A venv switch after `import aiohttp` would be too late to help."""
    text = (REPO_ROOT / entry).read_text()
    switch = text.index("bootstrap(")
    for third_party in ("from aiohttp", "from fastapi", "import websockets"):
        if third_party in text:
            assert switch < text.index(third_party), (
                f"{entry}: {third_party!r} is imported before the venv switch"
            )


@pytest.mark.parametrize("entry", ["frontend/main.py", "backend/main.py"])
def test_venv_switch_only_happens_at_entry_point(entry):
    """
    Regression: an unguarded switch re-exec'd the interpreter during *import*,
    which hijacked pytest and would break `uvicorn backend.main:app`.
    """
    text = (REPO_ROOT / entry).read_text()
    guard = text.index('if __name__ == "__main__":')
    assert text.index("bootstrap(") > guard


def test_importing_backend_main_does_not_replace_the_interpreter(tmp_path, monkeypatch):
    """Importing the module must be a no-op, even with .venv-backend present."""
    import subprocess

    fake = tmp_path / ".venv-backend" / "bin"
    fake.mkdir(parents=True)
    (fake / "python").symlink_to(sys.executable)

    code = (
        "import builtins, os, sys;"
        "called=[];"
        "os.execve=lambda *a: called.append(a);"
        "import backend.main;"
        "print('EXEC_CALLS', len(called))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
    )
    assert "EXEC_CALLS 0" in out.stdout, out.stdout + out.stderr
