"""
Tests for install.sh.

macOS ships bash 3.2, and this script is executed by whatever `bash` the machine
has (`curl … | bash` ignores the shebang). So the file must stay free of bash 4+
syntax — a `${choice,,}` in the device question is exactly the kind of thing that
only breaks on the user's Mac and never in CI. Hence: lint it, and run the
portable parts under a strictly POSIX shell.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "install.sh"
TEXT = SCRIPT.read_text()
ALL_SCRIPTS = sorted([SCRIPT] + list((ROOT / "scripts").glob("*.sh")))

# Constructs that exist in bash 4+ only.
BASH4_PATTERNS = {
    r"\$\{[A-Za-z_][A-Za-z0-9_]*,,?[^}]*\}": "lowercase expansion ${var,,} (bash 4+)",
    r"\$\{[A-Za-z_][A-Za-z0-9_]*\^\^[^}]*\}": "uppercase expansion ${var^^} (bash 4+)",
    r"\bdeclare\s+-A\b": "associative arrays (bash 4+)",
    r"\bmapfile\b|\breadarray\b": "mapfile/readarray (bash 4+)",
    r"\blocal\s+-n\b": "local -n nameref (bash 4.3+)",
    r"\$\{!": "indirect expansion ${!var} (bash 4+)",
    r"&>": "&> redirect (bash 4+)",
    r"<<<": "here-string (bash 3+ but not POSIX)",
}


def test_script_exists_and_is_executable():
    assert SCRIPT.is_file()
    assert os.access(SCRIPT, os.X_OK), "install.sh must be executable"


@pytest.mark.parametrize("script", ALL_SCRIPTS, ids=lambda p: p.name)
@pytest.mark.parametrize("pattern,label", list(BASH4_PATTERNS.items()))
def test_no_bash4_only_syntax(script, pattern, label):
    """Every shell script, not just install.sh — they all run under bash 3.2."""
    # Comments are exempt: the files document the forbidden syntax by name.
    hits = [
        f"{script.name} line {i}: {line.strip()}"
        for i, line in enumerate(script.read_text().splitlines(), 1)
        if not line.lstrip().startswith("#") and re.search(pattern, line)
    ]
    assert not hits, f"{label} will break on macOS bash 3.2:\n" + "\n".join(hits)


def test_setup_mac_never_aborts_on_optional_failures():
    """
    On Intel macOS 12 several components genuinely cannot install (no
    onnxruntime wheel, Homebrew is Tier 3). `set -e` there would abandon the
    whole install at the first one, leaving the user with nothing.
    """
    text = (ROOT / "scripts" / "setup_mac.sh").read_text()
    assert "set -uo pipefail" in text
    assert "set -euo pipefail" not in text
    assert "set -eu" not in text


def test_requirements_are_split_so_one_failure_cannot_block_the_rest():
    backend = ROOT / "backend"
    core = (backend / "requirements-core.txt").read_text()
    assert "fastapi" in core

    wake = (backend / "requirements-wake.txt").read_text()
    assert "onnxruntime" in wake
    # The file must explain *why* it may not install on the user's Mac.
    assert "Intel" in wake

    umbrella = (backend / "requirements.txt").read_text()
    for group in ("core", "stt", "mic", "noise", "wake"):
        assert f"-r requirements-{group}.txt" in umbrella


def test_parses_with_bash():
    result = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_has_a_posix_style_lowercase_helper():
    """The fix for the ${var,,} crash: tr-based lowercasing."""
    assert re.search(r"^lower\(\)\s*\{.*tr .*\[:upper:\].*\[:lower:\]", TEXT, re.M)


# ---------------------------------------------------------------------------
# Behaviour
# ---------------------------------------------------------------------------


def run(args, env=None, stdin=""):
    full_env = dict(os.environ)
    full_env.update(env or {})
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        input=stdin,
        env=full_env,
        cwd=str(SCRIPT.parent),
        timeout=120,
    )


def test_dry_run_backend(tmp_path):
    result = run(["--dry-run", "--role", "backend"], {"JARVIS_CONFIG_DIR": str(tmp_path / "c")})
    assert result.returncode == 0, result.stderr
    out = result.stdout + result.stderr
    assert "setup_mac.sh" in out
    assert "pairing" in out.lower()


def test_dry_run_frontend(tmp_path):
    result = run(["--dry-run", "--role", "frontend"], {"JARVIS_CONFIG_DIR": str(tmp_path / "c")})
    assert result.returncode == 0, result.stderr
    out = result.stdout + result.stderr
    assert "setup_acer.sh" in out
    assert "frontend.pair" in out


def test_role_flag_is_case_insensitive():
    result = run(["--dry-run", "--role", "Backend"])
    assert result.returncode == 0, result.stderr
    assert "backend" in (result.stdout + result.stderr).lower()


def test_unknown_role_is_rejected():
    result = run(["--dry-run", "--role", "toaster"])
    assert result.returncode != 0
    assert "backend" in result.stderr and "frontend" in result.stderr


def test_unknown_flag_is_rejected():
    result = run(["--wat"])
    assert result.returncode != 0
    assert "unknown option" in result.stderr


def test_help_works_even_when_not_run_from_a_file():
    """`curl … | bash -s -- --help` has no $0 to sed, so it must not panic."""
    result = run(["--help"])
    assert result.returncode == 0
    assert "usage" in result.stdout.lower() or "Jarvis" in result.stdout


def test_remembers_the_role_for_next_time(tmp_path):
    cfgdir = tmp_path / "cfg"
    result = subprocess.run(
        ["bash", str(SCRIPT), "--role", "frontend", "--dry-run"],
        capture_output=True,
        text=True,
        env={**os.environ, "JARVIS_CONFIG_DIR": str(cfgdir)},
        cwd=str(SCRIPT.parent),
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    # dry-run must not write; the "would set role" line is the contract here
    assert "would set role=frontend" in (result.stdout + result.stderr)


def test_saved_role_is_offered_as_the_default(tmp_path):
    cfgdir = tmp_path / "cfg"
    cfgdir.mkdir()
    (cfgdir / "config.json").write_text('{"role": "backend", "last_used": 1}\n')
    result = subprocess.run(
        ["bash", str(SCRIPT), "--dry-run"],
        capture_output=True,
        text=True,
        input="\n",  # accept the default
        env={**os.environ, "JARVIS_CONFIG_DIR": str(cfgdir)},
        cwd=str(SCRIPT.parent),
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    out = result.stdout + result.stderr
    assert "last time this machine was set up as" in out
    assert "backend" in out


# ---------------------------------------------------------------------------
# Self-update: a cached script must hand off to the checkout
# ---------------------------------------------------------------------------


def test_piped_run_hands_off_to_the_checkout_copy(tmp_path):
    """
    GitHub's raw CDN can serve a stale install.sh while `git clone` gets the
    truth. The piped copy must therefore re-run the copy it just cloned.
    """
    result = subprocess.run(
        ["bash", "-s", "--", "--dry-run"],
        input=TEXT,
        capture_output=True,
        text=True,
        cwd=str(SCRIPT.parent),
        env={**os.environ, "JARVIS_CONFIG_DIR": str(tmp_path / "c")},
        timeout=120,
    )
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert "switching to the installer in the checkout" in out
    assert out.count("switching to the installer") == 1, "re-exec must not loop"


def test_running_the_checkout_copy_does_not_hand_off(tmp_path):
    result = subprocess.run(
        ["bash", str(SCRIPT), "--dry-run"],
        capture_output=True,
        text=True,
        cwd=str(SCRIPT.parent),
        env={**os.environ, "JARVIS_CONFIG_DIR": str(tmp_path / "c")},
        timeout=120,
    )
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert "switching to the installer in the checkout" not in out


def test_bootstrap_guard_env_stops_recursion(tmp_path):
    result = subprocess.run(
        ["bash", "-s", "--", "--dry-run"],
        input=TEXT,
        capture_output=True,
        text=True,
        cwd=str(SCRIPT.parent),
        env={
            **os.environ,
            "JARVIS_CONFIG_DIR": str(tmp_path / "c"),
            "JARVIS_BOOTSTRAPPED": "1",
        },
        timeout=120,
    )
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert "switching to the installer" not in out


# ---------------------------------------------------------------------------
# The device question, under a strictly POSIX shell
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not Path("/bin/dash").exists(), reason="dash not installed")
def test_device_choice_logic_is_posix(tmp_path):
    """
    The block that crashed on macOS, run under dash (no bash extensions at
    all). If it survives dash it survives bash 3.2.
    """
    harness = tmp_path / "choice.sh"
    harness.write_text(
        """
lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
guess="backend"
for choice in 1 2 BACKEND Frontend "" "yolo"; do
  case "$(lower "$choice")" in
    1|backend|mac|macbook) ROLE="backend" ;;
    2|frontend|acer|linux) ROLE="frontend" ;;
    "")                    ROLE="$guess" ;;
    *)                     ROLE="rejected" ;;
  esac
  printf '%s -> %s\\n' "$choice" "$ROLE"
done
"""
    )
    result = subprocess.run(["/bin/dash", str(harness)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "1 -> backend" in result.stdout
    assert "2 -> frontend" in result.stdout
    assert "BACKEND -> backend" in result.stdout
    assert "Frontend -> frontend" in result.stdout
    assert " -> backend" in result.stdout          # empty -> default
    assert "yolo -> rejected" in result.stdout
