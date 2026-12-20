"""Tests for scripts/platform_checks.py (issue organize_music-b8p.38).

The script prints one JSON object with the five platform checks that
organize_music-b8p.35 also records (kernel, renameat2_noreplace,
fsync_dir, fts5, config_index_path), so a container run and the Pi's
exFAT run are directly comparable.  It is run as a subprocess with the
venv python (``sys.executable``) so the project package is importable,
exactly as the Docker image and the Pi run it.
"""

import errno
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "platform_checks.py"


def run_script(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the script with the venv python, capturing its output."""
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=60,
    )


def parse(result: subprocess.CompletedProcess[str]) -> dict[str, object]:
    """Assert the script succeeded and parse its single JSON object."""
    assert result.returncode == 0, f"exit {result.returncode}\n{result.stderr}"
    return json.loads(result.stdout)


def test_output_has_the_five_keys() -> None:
    data = parse(run_script())
    assert set(data) == {
        "kernel",
        "renameat2_noreplace",
        "fsync_dir",
        "fts5",
        "config_index_path",
    }


@pytest.mark.skipif(sys.platform != "linux", reason="renameat2 probe is Linux-only")
def test_renameat2_noreplace_reports_eexist_on_linux(tmp_path: Path) -> None:
    data = parse(run_script(str(tmp_path)))
    probe = data["renameat2_noreplace"]
    assert isinstance(probe, dict)
    assert probe["supported"] is True
    assert probe["errno"] == errno.EEXIST
    assert isinstance(probe["filesystem"], str) and probe["filesystem"]


def test_fsync_dir_ok_on_tmp_path(tmp_path: Path) -> None:
    data = parse(run_script(str(tmp_path)))
    fsync = data["fsync_dir"]
    assert isinstance(fsync, dict)
    assert fsync["ok"] is True
    assert fsync["error"] is None


def test_fts5_reports_a_bool() -> None:
    data = parse(run_script())
    assert isinstance(data["fts5"], bool)


def test_exit_code_zero(tmp_path: Path) -> None:
    result = run_script(str(tmp_path))
    assert result.returncode == 0
