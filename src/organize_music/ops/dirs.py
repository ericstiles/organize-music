"""Cleanup of folders emptied by committed moves (PLAN §6.6, catalogue P4-5).

The move op (``ops/move.py``) empties its source folders when it commits;
this module removes them best effort and reports the ones that could not
go.  PLAN §6.6: after commit, ``rmdir_if_empty`` fails on any entry, and
"folders still holding ``.nfo``, ``.txt``, or ``.m3u`` stay and are listed
in the batch result."  Nothing here ever deletes a file -- only empty
directories, and the removals go through the injectable :class:`FsOps`.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from organize_music.fsops.protocol import FsOps

__all__ = ["INFO_SUFFIXES", "cleanup_parents", "kept_info_dir", "kept_message"]

_log = logging.getLogger(__name__)

# PLAN §6.6: the suffixes a folder may still hold and yet be listed in the
# batch result.  Compared case-insensitively (``.NFO`` counts on exFAT).
INFO_SUFFIXES: tuple[str, ...] = (".nfo", ".txt", ".m3u")


def cleanup_parents(root: Path, rel_dir: str, fs: FsOps) -> list[str]:
    """Remove ``rel_dir`` and its emptied parents, up to (excluding) ``root``.

    Calls ``fs.rmdir_if_empty`` on each folder from ``rel_dir`` upward:
    the first non-empty folder (the primitive's ``False``) stops the walk
    silently, ``root`` is never removed, and a raised ``rmdir`` error is
    logged at WARNING before stopping (PLAN §6.2 "best effort, logged") --
    cleanup never fails the op.  Returns the removed folders' relative
    paths, bottom-up (``rel_dir`` first); ``[]`` when nothing was removed.
    """
    removed: list[str] = []
    parent = root / rel_dir if rel_dir else root
    while parent != root and parent.is_relative_to(root):
        try:
            ok = fs.rmdir_if_empty(parent)
        except OSError as exc:
            _log.warning("best-effort cleanup of %s failed: %s", parent, exc)
            break
        if not ok:
            break
        removed.append(parent.relative_to(root).as_posix())
        parent = parent.parent
    return removed


def kept_info_dir(root: Path, rel_dir: str) -> str | None:
    """Name the folder a cleanup walk stopped at, when it holds only info files.

    Walks up from ``rel_dir`` to (excluding) ``root`` and takes the first
    folder that still exists -- the one :func:`cleanup_parents` stopped at
    (a non-empty refusal, a raised error, or nothing below it).  When that
    folder holds entries and every one of them is a file whose suffix is in
    :data:`INFO_SUFFIXES` (a hidden file, a subdirectory, a symlink or any
    other entry disqualifies), its relative path is returned so the batch
    result can list it (PLAN §6.6); otherwise ``None``.  The check is a
    read: it never removes anything.
    """
    parent = root / rel_dir if rel_dir else root
    while parent != root:
        if parent.is_dir():
            return parent.relative_to(root).as_posix() if _info_only(parent) else None
        parent = parent.parent
    return None  # the walk reached the root; the root is never reported


def kept_message(rel: str) -> str:
    """The batch-result line for a folder kept because it holds info files."""
    return f"kept folder {rel}: holds only {', '.join(INFO_SUFFIXES)}"


def _info_only(folder: Path) -> bool:
    """True when ``folder`` holds entries and only info-suffix files."""
    try:
        with os.scandir(folder) as it:
            entries = list(it)
    except OSError:
        return False  # gone underneath us: nothing to report
    if not entries:
        return False  # empty: cleanup removes it; nothing to report
    return all(
        entry.is_file(follow_symlinks=False) and Path(entry.name).suffix.lower() in INFO_SUFFIXES
        for entry in entries
    )
