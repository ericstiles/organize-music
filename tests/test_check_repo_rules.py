"""Tests for scripts/check_repo_rules.py (organize_music-c6s).

The script enforces the CLAUDE.md guardrails mechanically: every ``*.py``
under ``src/`` is at most 200 lines, and every ``*.md`` in the repo (outside
``.venv/``, ``.git/``, ``node_modules/`` and ``docs/reviews/``) is named
``UPPERCASE_WITH_UNDERSCORES.md``.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "check_repo_rules.py"


def run_checker(root: Path) -> subprocess.CompletedProcess[str]:
    """Run the shipped script against ``root`` and capture its output."""
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(root)],
        capture_output=True,
        text=True,
        check=False,
    )


def write_lines(path: Path, count: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"x = {i}\n" for i in range(count)))


def test_src_file_over_200_lines_is_reported(tmp_path: Path) -> None:
    write_lines(tmp_path / "src" / "mod.py", 201)
    result = run_checker(tmp_path)
    assert result.returncode == 1
    assert "src/mod.py" in result.stdout


def test_src_file_of_200_lines_passes(tmp_path: Path) -> None:
    write_lines(tmp_path / "src" / "mod.py", 200)
    result = run_checker(tmp_path)
    assert result.returncode == 0
    assert result.stdout == ""


def test_lowercase_markdown_name_is_reported(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "notes.md").write_text("hi\n")
    result = run_checker(tmp_path)
    assert result.returncode == 1
    assert "docs/notes.md" in result.stdout


def test_hyphenated_markdown_name_is_reported(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "my-file.md").write_text("hi\n")
    result = run_checker(tmp_path)
    assert result.returncode == 1
    assert "docs/my-file.md" in result.stdout


def test_docs_reviews_and_venv_are_exempt(tmp_path: Path) -> None:
    reviews = tmp_path / "docs" / "reviews"
    reviews.mkdir(parents=True)
    (reviews / "organize_music-b8p.27.md").write_text("review\n")
    venv_pkg = tmp_path / ".venv" / "lib" / "site-packages" / "some-pkg"
    venv_pkg.mkdir(parents=True)
    (venv_pkg / "readme.md").write_text("package docs\n")
    node_pkg = tmp_path / "node_modules" / "pkg"
    node_pkg.mkdir(parents=True)
    (node_pkg / "another-doc.md").write_text("js docs\n")
    write_lines(tmp_path / "src" / "ok.py", 10)
    result = run_checker(tmp_path)
    assert result.returncode == 0
    assert result.stdout == ""


def test_clean_tree_exits_zero(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# repo\n")
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "PLAN.md").write_text("plan\n")
    write_lines(tmp_path / "src" / "small.py", 5)
    result = run_checker(tmp_path)
    assert result.returncode == 0
    assert result.stdout == ""


def test_repo_itself_passes() -> None:
    result = run_checker(REPO_ROOT)
    assert result.returncode == 0, result.stdout
    assert result.stdout == ""
