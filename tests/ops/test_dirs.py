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
from support.faulty_fs import FaultyFs, SimulatedCrash, count_calls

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


# --------------------------------------------------------------------------- #
# crash matrix: every rmdir point of the cleanup walk is swept before/after
# (FaultyFs, PLAN §11).  A mid-chain crash is behaviorally inert -- the walk
# runs post-commit, writes no DB rows, and ``os.rmdir`` is atomic -- so these
# tests pin the partial-removal postcondition: the removed folders are exactly
# a bottom-up prefix, the survivors and the library root remain, the info
# folder and its file survive, and the walk touched only directories.
# --------------------------------------------------------------------------- #


class _RecordingRmdirFs(RealFs):
    """A RealFs that records every path ``rmdir_if_empty`` is invoked on.

    ``cleanup_parents`` issues one ``rmdir_if_empty`` per folder, bottom-up, and
    no other fs call, so recording those paths proves the walk "touched" exactly
    the chain's directories and never a file (the invariant the bead asks for).
    """

    def __init__(self) -> None:
        super().__init__()
        self.rmdir_paths: list[Path] = []

    def rmdir_if_empty(self, path: Path) -> bool:
        self.rmdir_paths.append(path)
        return super().rmdir_if_empty(path)


def _crash_points_for(n_calls: int) -> list[tuple[int, str]]:
    """Every (crash_at, when) over ``n_calls`` fs calls, before and after."""
    return [(crash_at, when) for crash_at in range(1, n_calls + 1) for when in ("before", "after")]


def _build_chain(root: Path, chain: list[str]) -> None:
    """Create the fully nested folders of ``chain`` under ``root``.

    ``chain`` is bottom-up (deepest first); the deepest path is an ancestor of
    every other entry, so a single ``parents=True`` mkdir materialises them all.
    """
    (root / chain[0]).mkdir(parents=True)


def _crash_sweep(root: Path, chain: list[str], crash_at: int, when: str) -> _RecordingRmdirFs:
    """Run ``cleanup_parents`` against a FaultyFs cutting at (crash_at, when).

    ``SimulatedCrash`` is a ``BaseException``, not an ``OSError``, so the
    walk's ``except OSError`` does not swallow it: it propagates out of
    ``cleanup_parents`` and is caught here.  Returns the recording fs so the
    caller can inspect which directories the walk actually attempted to remove.
    """
    recording = _RecordingRmdirFs()
    fault = FaultyFs(recording, crash_at=crash_at, when=when)
    try:
        cleanup_parents(root, chain[0], fault)
    except SimulatedCrash:
        pass
    except Exception:  # noqa: BLE001 - a non-crash error means a real bug
        raise
    return recording


@pytest.mark.parametrize(
    "chain",
    [
        ["a/b", "a"],  # depth 2
        ["a/b/c", "a/b", "a"],  # depth 3
    ],
    ids=["depth-2", "depth-3"],
)
def test_cleanup_parents_crash_at_every_point(tmp_path: Path, chain: list[str]) -> None:
    """Sweep an all-empty chain at every crash point (before/after).

    The removed folders are exactly the bottom-up prefix the walk completed;
    the survivors and the library root still exist; and the walk touched only
    the chain's directories, never a file.
    """
    # First pass (no crash) to learn how many fs calls the walk makes.
    mroot = tmp_path / "measure"
    _build_chain(mroot, chain)
    n = count_calls(lambda fs: cleanup_parents(mroot, chain[0], fs), RealFs())
    assert n == len(chain), "an all-empty chain of d folders makes exactly d rmdir calls"
    points = _crash_points_for(n)
    assert points, "the walk must make at least one fs call"

    for crash_at, when in points:
        root = tmp_path / f"crash-{crash_at}-{when}"
        _build_chain(root, chain)
        recording = _crash_sweep(root, chain, crash_at, when)

        # A 'before' crash skips the crash_at-th call, an 'after' crash runs it,
        # so ``completed`` rmdirs actually executed; in an all-empty chain each
        # removed its folder.  That is both the removed prefix (on disk) and the
        # set of paths the walk touched (recorded).
        completed = crash_at - 1 if when == "before" else crash_at
        completed = max(0, min(completed, len(chain)))
        removed = chain[:completed]
        survivors = chain[completed:]

        for rel in removed:
            assert not (root / rel).exists(), (crash_at, when, rel)
        for rel in survivors:
            assert (root / rel).is_dir(), (crash_at, when, rel)
        assert root.is_dir()  # the root is never removed

        # The walk touched only the chain's directories, in bottom-up order.
        assert recording.rmdir_paths == [root / rel for rel in removed], (
            crash_at,
            when,
            [p.as_posix() for p in recording.rmdir_paths],
        )


def test_cleanup_parents_crash_keeps_nonempty_folder(tmp_path: Path) -> None:
    """Sweep a chain whose middle folder holds info.nfo at every crash point.

    The middle folder's ``rmdir_if_empty`` returns ``False`` (it is not empty),
    so the walk stops there; no crash may remove the info folder or its file,
    nor touch the folder above it.
    """
    chain = ["a/b/c", "a/b", "a"]  # bottom-up; the middle 'a/b' holds info.nfo
    info_rel, info_file = "a/b", "info.nfo"

    mroot = tmp_path / "measure"
    _build_chain(mroot, chain)
    (mroot / info_rel / info_file).write_text("x", encoding="utf-8")
    n = count_calls(lambda fs: cleanup_parents(mroot, chain[0], fs), RealFs())
    assert n == len(chain) - 1, "the walk stops at the non-empty middle: d-1 rmdir calls"
    points = _crash_points_for(n)
    assert points

    for crash_at, when in points:
        root = tmp_path / f"crash-{crash_at}-{when}"
        _build_chain(root, chain)
        (root / info_rel / info_file).write_text("x", encoding="utf-8")
        recording = _crash_sweep(root, chain, crash_at, when)

        attempted = crash_at - 1 if when == "before" else crash_at
        attempted = max(0, min(attempted, n))

        # The info folder and its file survive every crash point; the folder
        # above it is never touched either.
        assert (root / info_rel).is_dir(), (crash_at, when)
        assert (root / info_rel / info_file).is_file(), (crash_at, when)
        assert (root / chain[-1]).is_dir(), (crash_at, when)
        # The deepest empty folder is gone exactly when the first call ran.
        assert (root / chain[0]).exists() == (attempted == 0), (crash_at, when)

        # The walk attempted exactly the bottom-up prefix of directories and
        # never descended past the non-empty middle into 'a'.
        assert recording.rmdir_paths == [root / rel for rel in chain[:attempted]], (
            crash_at,
            when,
            [p.as_posix() for p in recording.rmdir_paths],
        )
