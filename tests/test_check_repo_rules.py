"""Tests for scripts/check_repo_rules.py (organize_music-c6s).

The script enforces the CLAUDE.md guardrails mechanically: every ``*.py``
under ``src/`` is at most the ``cap`` from the File limit settings block of
``AGENTS_LOCAL.md`` (read by ``scripts/file_limit_config.py``), and every
``*.md`` in the repo (outside ``.venv/``, ``.git/``, ``node_modules/`` and
``docs/reviews/``) is named ``UPPERCASE_WITH_UNDERSCORES.md``.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "check_repo_rules.py"

SETTINGS_TEMPLATE = "```\nnew_max = 200\ncap = {cap}\ngrowth_pct = 10\ngrowth_min = 15\n```\n"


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


def write_agents_local(root: Path, cap: int = 300) -> None:
    """Write a minimal AGENTS_LOCAL.md with the File limit settings block."""
    (root / "AGENTS_LOCAL.md").write_text(
        "# rules\n\n## File limit\n\n```\nsrc/**/*.py\n```\n\n" + SETTINGS_TEMPLATE.format(cap=cap),
        encoding="utf-8",
    )


def test_src_file_over_cap_is_reported(tmp_path: Path) -> None:
    write_agents_local(tmp_path, cap=300)
    write_lines(tmp_path / "src" / "mod.py", 301)
    result = run_checker(tmp_path)
    assert result.returncode == 1
    assert "src/mod.py" in result.stdout


def test_src_file_at_cap_passes(tmp_path: Path) -> None:
    write_agents_local(tmp_path, cap=300)
    write_lines(tmp_path / "src" / "mod.py", 300)
    result = run_checker(tmp_path)
    assert result.returncode == 0
    assert result.stdout == ""


def test_cap_comes_from_agents_local(tmp_path: Path) -> None:
    write_agents_local(tmp_path, cap=250)
    write_lines(tmp_path / "src" / "mod.py", 251)
    result = run_checker(tmp_path)
    assert result.returncode == 1
    assert "src/mod.py" in result.stdout
    write_lines(tmp_path / "src" / "mod.py", 250)
    result = run_checker(tmp_path)
    assert result.returncode == 0
    assert result.stdout == ""


def test_lowercase_markdown_name_is_reported(tmp_path: Path) -> None:
    write_agents_local(tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "notes.md").write_text("hi\n")
    result = run_checker(tmp_path)
    assert result.returncode == 1
    assert "docs/notes.md" in result.stdout


def test_hyphenated_markdown_name_is_reported(tmp_path: Path) -> None:
    write_agents_local(tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "my-file.md").write_text("hi\n")
    result = run_checker(tmp_path)
    assert result.returncode == 1
    assert "docs/my-file.md" in result.stdout


def test_docs_reviews_and_venv_are_exempt(tmp_path: Path) -> None:
    write_agents_local(tmp_path)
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
    write_agents_local(tmp_path)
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


PROSE_FILES = (
    "CLAUDE.md",
    "AGENTS_LOCAL.md",
    "scripts/check_repo_rules.py",
    "tests/test_file_length.py",
)


def test_no_file_size_number_outside_the_settings_block() -> None:
    # organize_music-p7m acceptance criterion, run verbatim:
    # grep -rnE '\b(200|300)\b.*lines' against the four files in scope must
    # find nothing — the File limit settings block of AGENTS_LOCAL.md is the
    # only place in the repo that states a size number.
    offenders = []
    for name in PROSE_FILES:
        path = REPO_ROOT / name
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"\b(200|300)\b.*lines", line):
                offenders.append(f"{name}:{line_no}: {line.strip()}")
    assert not offenders, (
        "file-size number stated outside the settings block:\n"
        + "\n".join(offenders)
    )
