#!/usr/bin/env python3
"""Read the File limit settings block from ``AGENTS_LOCAL.md``.

The File limit section of ``AGENTS_LOCAL.md`` holds two fenced blocks: the
first lists the globs ``hermes-file-limit`` checks, the second is the
settings block: four ``<key> = <integer>`` lines, one each for ``new_max``
(a new file's maximum), ``cap`` (the hard ceiling), ``growth_pct`` and
``growth_min`` (an existing file's growth budget).

That block is the single source of truth for every file-size number in the
repo: the CI check (``scripts/check_repo_rules.py``) and the length test
(``tests/test_file_length.py``) read it through :func:`load`, and the
harness's ``hermes-file-limit`` reads the same block. No other file states
a size number.

Stdlib only.
"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

HEADING = "## File limit"
SETTINGS_KEYS = ("new_max", "cap", "growth_pct", "growth_min")


class FileLimitConfigError(ValueError):
    """The File limit settings block is missing or malformed."""


class FileLimits(NamedTuple):
    """The four file-size numbers from the settings block."""

    new_max: int
    cap: int
    growth_pct: int
    growth_min: int


def _section_lines(text: str) -> list[str] | None:
    """Return the lines of the File limit section, or None if absent.

    The section runs from the ``## File limit`` heading to the next ``## ``
    heading or end of file.
    """
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.strip().startswith(HEADING):
            start = i + 1
            break
    if start is None:
        return None
    section: list[str] = []
    for line in lines[start:]:
        if line.startswith("## "):
            break
        section.append(line)
    return section


def _fenced_blocks(section: list[str]) -> list[list[str]]:
    """Return the fenced blocks of the section, inner lines only."""
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for line in section:
        if line.strip().startswith("```"):
            if current is None:
                current = []
            else:
                blocks.append(current)
                current = None
        elif current is not None:
            current.append(line)
    if current is not None:
        blocks.append(current)
    return blocks


def _parse_block(path: Path, block: list[str]) -> dict[str, int]:
    """Parse ``key = value`` lines into a dict, one entry per settings key."""
    values: dict[str, int] = {}
    for line in block:
        stripped = line.strip()
        if not stripped:
            continue
        key, sep, value = stripped.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or key not in SETTINGS_KEYS:
            raise FileLimitConfigError(
                f"{path}: settings line {stripped!r} is not one of "
                f"{' / '.join(SETTINGS_KEYS)} as '<key> = <integer>'"
            )
        try:
            values[key] = int(value)
        except ValueError:
            raise FileLimitConfigError(
                f"{path}: setting {key!r} has a non-integer value: {value!r}"
            ) from None
    for key in SETTINGS_KEYS:
        if key not in values:
            raise FileLimitConfigError(f"{path}: the File limit settings block is missing {key!r}")
    return values


def load(root: Path) -> FileLimits:
    """Return the four file-size numbers from ``root``'s AGENTS_LOCAL.md.

    Raises :class:`FileLimitConfigError` when the file, the File limit
    section, the second fenced block, or any of the four values is missing
    or malformed; it never falls back to a default.
    """
    path = Path(root) / "AGENTS_LOCAL.md"
    if not path.is_file():
        raise FileLimitConfigError(f"{path}: no AGENTS_LOCAL.md found")
    section = _section_lines(path.read_text(encoding="utf-8"))
    if section is None:
        raise FileLimitConfigError(f"{path}: no {HEADING!r} section found")
    blocks = _fenced_blocks(section)
    if len(blocks) < 2:
        raise FileLimitConfigError(
            f"{path}: the File limit section has {len(blocks)} fenced block(s); "
            "it needs a second one with the settings"
        )
    values = _parse_block(path, blocks[1])
    return FileLimits(*[values[key] for key in SETTINGS_KEYS])
