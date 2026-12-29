"""Tests for the emptied-folder cleanup (PLAN §6.6, catalogue P4-5).

A committed move empties its source folder; :func:`cleanup_parents` removes
such folders best effort, walking from ``rel_dir`` up to (not including)
the library root through the injectable :class:`FsOps`.  A folder that
holds only info files (`.nfo`, `.txt`, `.m3u`) stays and is named by
:func:`kept_info_dir` so the batch result can list it (PLAN §6.6: those
folders stay and are listed).  No file is ever deleted here.
"""

from __future__ import annotations

import errno
import logging
from pathlib import Path

import pytest

from organize_music.fsops.protocol import RealFs
from organize_music.ops.dirs import cleanup_parents, kept_info_dir, kept_message


class _RmdirErrorFs(RealFs):
    """A RealFs whose ``rmdir_if_empty`` raises a plain OSError (EIO)."""

    def rmdir_if_empty(self, path: Path) -> bool:
        raise OSError(errno.EIO, "simulated I/O error during rmdir")


def test_nested_empty_chain_removed_up_to_first_nonempty_parent(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    (root / "a/b/c").mkdir(parents=True)
    (root / "a/kept.mp3").write_bytes(b"audio")  # a real file keeps 'a'

    removed = cleanup_parents(root, "a/b/c", RealFs())

    assert removed == ["a/b/c", "a/b"]  # bottom-up
    assert (root / "a/kept.mp3").is_file()  # the walk stopped at 'a'
    assert not (root / "a/b").exists()
    assert not (root / "a/b/c").exists()
    assert kept_info_dir(root, "a/b/c") is None  # 'a' holds a real file


def test_root_never_removed(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    (root / "a").mkdir(parents=True)
    (root / "b").mkdir(parents=True)

    removed = cleanup_parents(root, "a", RealFs())

    assert removed == ["a"]
    assert root.is_dir()  # the walk stops at the root; it is never removed
    assert (root / "b").is_dir()


def test_folder_holding_info_nfo_stays_and_is_reported(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    (root / "a").mkdir(parents=True)
    (root / "a/info.nfo").write_text("release notes", encoding="utf-8")

    assert cleanup_parents(root, "a", RealFs()) == []  # non-empty: stays
    assert (root / "a/info.nfo").is_file()
    assert kept_info_dir(root, "a") == "a"
    assert kept_message("a") == "kept folder a: holds only .nfo, .txt, .m3u"


def test_hidden_file_keeps_folder(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    (root / "a").mkdir(parents=True)
    (root / "a/.keep").write_bytes(b"hidden")

    assert cleanup_parents(root, "a", RealFs()) == []  # any entry keeps it
    assert (root / "a/.keep").is_file()
    assert kept_info_dir(root, "a") is None  # a hidden file is not an info file


def test_raised_rmdir_error_is_logged_and_stops_the_walk(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A raised ``rmdir`` error is logged at WARNING before stopping (PLAN §6.2
    "best effort, logged", carried from the inline move cleanup); the walk
    stops at the failing folder and never fails the caller."""
    root = tmp_path / "lib"
    (root / "a/b").mkdir(parents=True)

    with caplog.at_level(logging.WARNING, logger="organize_music.ops.dirs"):
        removed = cleanup_parents(root, "a/b", _RmdirErrorFs())

    assert removed == []  # the walk stopped at the first folder
    assert (root / "a/b").is_dir() and (root / "a").is_dir()
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any(str(root / "a/b") in m for m in warnings)


def test_nonempty_refusal_is_not_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The normal ENOTEMPTY ``False`` return stops the walk silently."""
    root = tmp_path / "lib"
    (root / "a").mkdir(parents=True)
    (root / "a/one.mp3").write_bytes(b"audio")

    with caplog.at_level(logging.WARNING, logger="organize_music.ops.dirs"):
        assert cleanup_parents(root, "a", RealFs()) == []

    assert [r for r in caplog.records if r.name == "organize_music.ops.dirs"] == []


def test_file_directly_in_root_removes_nothing(tmp_path: Path) -> None:
    """An empty ``rel_dir`` (a file at the library root) has no folder to walk."""
    root = tmp_path / "lib"
    (root / "a").mkdir(parents=True)
    (root / "one.mp3").write_bytes(b"root-level")

    assert cleanup_parents(root, "", RealFs()) == []
    assert (root / "a").is_dir()
    assert kept_info_dir(root, "") is None


def test_folder_holding_only_info_files_of_every_suffix_is_reported(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    (root / "a").mkdir(parents=True)
    for name in ("album.nfo", "notes.txt", "playlist.m3u"):
        (root / "a" / name).write_text("x", encoding="utf-8")

    assert kept_info_dir(root, "a") == "a"


def test_uppercase_info_suffix_counts(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    (root / "a").mkdir(parents=True)
    (root / "a/INFO.NFO").write_text("x", encoding="utf-8")

    assert kept_info_dir(root, "a") == "a"


def test_a_real_file_disqualifies_the_report(tmp_path: Path) -> None:
    """A folder that keeps info files *and* real files is not listed (it only
    applies when the folder keeps *only* info files)."""
    root = tmp_path / "lib"
    (root / "a").mkdir(parents=True)
    (root / "a/info.nfo").write_text("x", encoding="utf-8")
    (root / "a/one.mp3").write_bytes(b"audio")

    assert kept_info_dir(root, "a") is None


def test_a_subdirectory_disqualifies_the_report(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    (root / "a/sub").mkdir(parents=True)
    (root / "a/info.nfo").write_text("x", encoding="utf-8")

    assert kept_info_dir(root, "a") is None
    assert cleanup_parents(root, "a", RealFs()) == []  # a subdirectory is an entry too


def test_kept_dir_walks_up_to_the_first_folder_that_still_exists(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    (root / "a/b/c").mkdir(parents=True)
    (root / "a/info.nfo").write_text("x", encoding="utf-8")

    assert cleanup_parents(root, "a/b/c", RealFs()) == ["a/b/c", "a/b"]
    # The walk stopped at 'a'; reporting the chain from 'a/b/c' still names it.
    assert kept_info_dir(root, "a/b/c") == "a"


def test_kept_dir_is_none_when_the_walk_reached_root(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    (root / "a/b").mkdir(parents=True)

    assert cleanup_parents(root, "a/b", RealFs()) == ["a/b", "a"]
    assert kept_info_dir(root, "a/b") is None
    assert root.is_dir()
