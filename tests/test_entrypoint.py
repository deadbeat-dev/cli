"""The wrapper nothing else covers: `python -m deadbeat` and the console
script both have to exist and both have to pass the exit code through."""

from __future__ import annotations

import subprocess
import sys


def test_module_invocation_works():
    done = subprocess.run(
        [sys.executable, "-m", "deadbeat", "--version"], capture_output=True, text=True
    )
    assert done.returncode == 0
    assert done.stdout.startswith("deadbeat ")


def test_the_module_wrapper_passes_a_failure_exit_code_through(tmp_path):
    """SystemExit from main has to reach the shell. `python -m deadbeat` with
    no arguments prints help and refuses."""
    done = subprocess.run(
        [sys.executable, "-m", "deadbeat"], capture_output=True, text=True, cwd=tmp_path
    )
    assert done.returncode == 1


def test_the_console_script_is_installed_and_runs():
    from pathlib import Path

    script = Path(sys.executable).parent / "deadbeat"
    assert script.exists(), "the deadbeat entry point is not installed in this venv"
    done = subprocess.run([str(script), "--version"], capture_output=True, text=True)
    assert done.returncode == 0
    assert done.stdout.startswith("deadbeat ")
