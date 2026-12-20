#!/usr/bin/env python3
"""Mechanically enforce the CLAUDE.md repo guardrails.

Checks across a repository root (default: this script's parent directory,
i.e. the checkout root):

* every ``*.py`` file under ``src/`` has at most 200 lines;
* every ``*.md`` file in the repo is named UPPERCASE_WITH_UNDERSCORES.md,
  i.e. its name matches ``^[A-Z0-9_]+\\.md$``.

Exemptions:

* ``tests/`` is exempt from the 200-line limit: several test files exceed
  200 lines by design, and the limit is a src/ code-organisation rule.
* ``docs/reviews/`` is exempt from the markdown naming rule: its files are
  named after bead ids (e.g. ``organize_music-b8p.27.md``), which cannot be
  UPPERCASE_WITH_UNDERSCORES.
* ``.venv/``, ``.git/`` and ``node_modules/`` are never scanned: they are
  not part of the repo's own files.

Usage: ``python scripts/check_repo_rules.py [ROOT]`` (ROOT defaults to the
repo root). Exits 0 and prints nothing when every rule holds; otherwise
prints one line per violation in the form ``path: reason`` (paths relative
to ROOT) and exits 1. Stdlib only.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path

MAX_SRC_LINES = 200
MD_NAME_RE = re.compile(r"^[A-Z0-9_]+\.md$")
MD_NAME_RULE = "markdown file name must match ^[A-Z0-9_]+.md$"
EXCLUDED_DIR_NAMES = frozenset({".venv", ".git", "node_modules"})
REVIEW_DIR_PARTS = ("docs", "reviews")


def count_lines(path: Path) -> int:
    """Count a file's lines, counting a final unterminated line too."""
    data = path.read_bytes()
    if not data:
        return 0
    lines = data.count(b"\n")
    if not data.endswith(b"\n"):
        lines += 1
    return lines


def walk_files(root: Path) -> Iterator[Path]:
    """Yield every file under ``root`` repo-relative, skipping
    ``.venv/``, ``.git/`` and ``node_modules/`` wherever they occur."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_DIR_NAMES)
        base = Path(dirpath)
        for name in sorted(filenames):
            yield (base / name).relative_to(root)


def check(root: Path) -> list[str]:
    """Return one ``path: reason`` line per violated rule, sorted by path."""
    violations: list[str] = []
    for rel in walk_files(root):
        if rel.parts[0] == "src" and rel.suffix == ".py":
            n = count_lines(root / rel)
            if n > MAX_SRC_LINES:
                violations.append(f"{rel.as_posix()}: {n} lines (max {MAX_SRC_LINES})")
        elif rel.suffix == ".md" and rel.parts[:2] != REVIEW_DIR_PARTS:
            if not MD_NAME_RE.match(rel.name):
                violations.append(f"{rel.as_posix()}: {MD_NAME_RULE}")
    return sorted(violations)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="check_repo_rules.py",
        description=(
            "Check the repo guardrails: every src/**/*.py has at most "
            f"{MAX_SRC_LINES} lines, and every *.md is named UPPERCASE_WITH_UNDERSCORES.md "
            "(docs/reviews/ is exempt). Prints one 'path: reason' line per violation "
            "and exits 1; prints nothing and exits 0 when clean."
        ),
    )
    parser.add_argument(
        "root",
        nargs="?",
        default=None,
        help="repo root to check (default: the checkout this script lives in)",
    )
    return parser.parse_args(argv[1:])


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    if args.root is not None:
        root = Path(args.root).resolve()
    else:
        root = Path(__file__).resolve().parent.parent
    violations = check(root)
    for line in violations:
        print(line)
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
