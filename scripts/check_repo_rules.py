#!/usr/bin/env python3
"""Mechanically enforce the CLAUDE.md repo guardrails.

Checks across a repository root (default: this script's parent directory,
i.e. the checkout root):

* every ``*.py`` file under ``src/`` is at most ``cap`` lines, where ``cap``
  is read from the File limit settings block of ``AGENTS_LOCAL.md`` (via
  ``scripts/file_limit_config.py``); this script states no size numbers;
* every ``*.md`` file in the repo is named UPPERCASE_WITH_UNDERSCORES.md,
  i.e. its name matches ``^[A-Z0-9_]+\\.md$``.

Exemptions:

* ``tests/`` is not size-checked: the limit is a src/ code-organisation
  rule, and several test files exceed it by design.
* ``docs/reviews/`` is exempt from the markdown naming rule: its files are
  named after bead ids (e.g. ``organize_music-b8p.27.md``), which cannot be
  UPPERCASE_WITH_UNDERSCORES.
* ``.venv/``, ``.git/`` and ``node_modules/`` are never scanned: they are
  not part of the repo's own files.

Usage: ``python scripts/check_repo_rules.py [ROOT]`` (ROOT defaults to the
repo root). Exits 0 and prints nothing when every rule holds; otherwise
prints one line per violation in the form ``path: reason`` (paths relative
to ROOT) and exits 1. If the settings block is missing or malformed, prints
the reason on stderr and exits 2. Stdlib only.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path

import file_limit_config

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


def check(root: Path, limits: file_limit_config.FileLimits) -> list[str]:
    """Return one ``path: reason`` line per violated rule, sorted by path."""
    violations: list[str] = []
    for rel in walk_files(root):
        if rel.parts[0] == "src" and rel.suffix == ".py":
            n = count_lines(root / rel)
            if n > limits.cap:
                violations.append(f"{rel.as_posix()}: {n} lines (max {limits.cap})")
        elif rel.suffix == ".md" and rel.parts[:2] != REVIEW_DIR_PARTS:
            if not MD_NAME_RE.match(rel.name):
                violations.append(f"{rel.as_posix()}: {MD_NAME_RULE}")
    return sorted(violations)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="check_repo_rules.py",
        description=(
            "Check the repo guardrails: every src/**/*.py is within the "
            "File limit cap from AGENTS_LOCAL.md, and every *.md is named "
            "UPPERCASE_WITH_UNDERSCORES.md (docs/reviews/ is exempt). "
            "Prints one 'path: reason' line per violation and exits 1; "
            "prints nothing and exits 0 when clean."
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
    try:
        limits = file_limit_config.load(root)
    except file_limit_config.FileLimitConfigError as exc:
        print(f"check_repo_rules: {exc}", file=sys.stderr)
        return 2
    violations = check(root, limits)
    for line in violations:
        print(line)
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
