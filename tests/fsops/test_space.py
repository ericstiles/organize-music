"""Tests for the free-space check in :mod:`organize_music.fsops.space`.

``shutil.disk_usage`` is monkeypatched so the boundary is exercised without a
real filesystem: exactly enough free space passes, and one byte short raises
``OUT_OF_SPACE`` with ``needed`` and ``free`` in the detail.
"""

import shutil
from pathlib import Path

import pytest

from organize_music.errors import USER_MESSAGE, AppError, ErrorCode
from organize_music.fsops.space import RESERVE_BYTES, free_bytes, require_free

# A 12 MiB file; its decimal digits share nothing with the free values below,
# so asserting on ``str(needed)`` and ``str(free)`` cannot match by accident.
_FILE_SIZE = 12 * 1024 * 1024


class _Usage:
    """Stand-in for the ``shutil.disk_usage`` result; only ``.free`` is read."""

    def __init__(self, free: int) -> None:
        self.total = free
        self.used = free
        self.free = free


def _patch_disk_usage(monkeypatch: pytest.MonkeyPatch, free: int) -> list[Path]:
    """Point ``shutil.disk_usage`` at a fixed ``free``; return the paths seen."""
    calls: list[Path] = []

    def fake(path: Path) -> _Usage:
        calls.append(path)
        return _Usage(free)

    monkeypatch.setattr(shutil, "disk_usage", fake)
    return calls


def test_reserve_bytes_is_256_mib() -> None:
    assert RESERVE_BYTES == 256 * 1024 * 1024


def test_free_bytes_returns_disk_usage_free(monkeypatch: pytest.MonkeyPatch, fs_dir: Path) -> None:
    calls = _patch_disk_usage(monkeypatch, 42)
    assert free_bytes(fs_dir) == 42
    assert calls == [fs_dir]


def test_require_free_passes_when_exactly_enough(
    monkeypatch: pytest.MonkeyPatch, fs_dir: Path
) -> None:
    # free == needed + reserve is exactly enough (plan §6.3: >= passes).
    _patch_disk_usage(monkeypatch, _FILE_SIZE + RESERVE_BYTES)
    require_free(fs_dir, _FILE_SIZE)  # must not raise


def test_require_free_raises_one_byte_short(monkeypatch: pytest.MonkeyPatch, fs_dir: Path) -> None:
    free = _FILE_SIZE + RESERVE_BYTES - 1
    _patch_disk_usage(monkeypatch, free)
    with pytest.raises(AppError) as excinfo:
        require_free(fs_dir, _FILE_SIZE)
    err = excinfo.value
    assert err.code is ErrorCode.OUT_OF_SPACE
    assert err.message == USER_MESSAGE[ErrorCode.OUT_OF_SPACE]
    assert str(_FILE_SIZE) in err.detail
    assert str(free) in err.detail


def test_require_free_passes_when_ample(monkeypatch: pytest.MonkeyPatch, fs_dir: Path) -> None:
    _patch_disk_usage(monkeypatch, _FILE_SIZE + RESERVE_BYTES + 10 * 1024 * 1024)
    require_free(fs_dir, _FILE_SIZE)  # must not raise


def test_require_free_respects_a_custom_reserve(
    monkeypatch: pytest.MonkeyPatch, fs_dir: Path
) -> None:
    reserve = 4 * 1024 * 1024
    _patch_disk_usage(monkeypatch, _FILE_SIZE + reserve)  # exactly enough
    require_free(fs_dir, _FILE_SIZE, reserve=reserve)  # must not raise

    _patch_disk_usage(monkeypatch, _FILE_SIZE + reserve - 1)  # one byte short
    with pytest.raises(AppError) as excinfo:
        require_free(fs_dir, _FILE_SIZE, reserve=reserve)
    assert excinfo.value.code is ErrorCode.OUT_OF_SPACE


def test_require_free_with_zero_reserve_checks_only_needed(
    monkeypatch: pytest.MonkeyPatch, fs_dir: Path
) -> None:
    _patch_disk_usage(monkeypatch, _FILE_SIZE)  # exactly needed, no reserve
    require_free(fs_dir, _FILE_SIZE, reserve=0)  # must not raise

    _patch_disk_usage(monkeypatch, _FILE_SIZE - 1)
    with pytest.raises(AppError):
        require_free(fs_dir, _FILE_SIZE, reserve=0)


def test_require_free_returns_none_on_success(
    monkeypatch: pytest.MonkeyPatch, fs_dir: Path
) -> None:
    _patch_disk_usage(monkeypatch, _FILE_SIZE + RESERVE_BYTES)
    assert require_free(fs_dir, _FILE_SIZE) is None
