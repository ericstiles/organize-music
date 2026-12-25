"""Tests for scripts/file_limit_config.py (organize_music-p7m).

``load(root)`` reads the four file-size numbers from the second fenced block
of the File limit section of ``AGENTS_LOCAL.md`` (the first block holds the
globs hermes-file-limit checks).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "file_limit_config", REPO_ROOT / "scripts" / "file_limit_config.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


file_limit_config = _load_module()

SETTINGS = "```\nnew_max = 200\ncap = 300\ngrowth_pct = 10\ngrowth_min = 15\n```\n"

GLOBS = "```\nsrc/**/*.py\n```\n"


def write_agents_local(tmp_path: Path, body: str) -> None:
    (tmp_path / "AGENTS_LOCAL.md").write_text(
        "# rules\n\n## File limit\n\n" + body, encoding="utf-8"
    )


def test_load_reads_the_four_numbers(tmp_path: Path) -> None:
    write_agents_local(tmp_path, GLOBS + "\n" + SETTINGS)
    assert file_limit_config.load(tmp_path) == (200, 300, 10, 15)


def test_load_reads_a_changed_value(tmp_path: Path) -> None:
    body = "```\nnew_max = 200\ncap = 250\ngrowth_pct = 10\ngrowth_min = 15\n```\n"
    write_agents_local(tmp_path, GLOBS + "\n" + body)
    limits = file_limit_config.load(tmp_path)
    assert limits.cap == 250
    assert (limits.new_max, limits.growth_pct, limits.growth_min) == (200, 10, 15)


def test_load_raises_when_block_missing(tmp_path: Path) -> None:
    write_agents_local(tmp_path, "The section has no fenced blocks at all.\n")
    with pytest.raises(file_limit_config.FileLimitConfigError):
        file_limit_config.load(tmp_path)


def test_load_raises_on_non_integer_value(tmp_path: Path) -> None:
    body = "```\nnew_max = 200\ncap = lots\ngrowth_pct = 10\ngrowth_min = 15\n```\n"
    write_agents_local(tmp_path, GLOBS + "\n" + body)
    with pytest.raises(file_limit_config.FileLimitConfigError):
        file_limit_config.load(tmp_path)


def test_first_fenced_block_is_not_mistaken_for_settings(tmp_path: Path) -> None:
    # Only the globs block: the parser must take the second block and fail
    # loudly rather than reading the globs as settings.
    write_agents_local(tmp_path, GLOBS)
    with pytest.raises(file_limit_config.FileLimitConfigError):
        file_limit_config.load(tmp_path)
