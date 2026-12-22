"""Collapse a stat-only walk to one entry per ``path_key`` (organize_music-mph).

Distinct relative paths that NFC-normalise and casefold to the same key
(a case-only difference, or an NFC-vs-NFD spelling, on a case-sensitive
filesystem) map to one ``files`` row, and the partial unique index on
``path_key`` admits only one: two disk entries for one key would give a
row two actions (corruption) or the second ``discovered`` insert a UNIQUE
violation (crash). :func:`dedupe_by_key` keeps one entry per key and
reports the dropped twins through the ``dropped`` out-parameter, so the
caller can surface them instead of losing them silently.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from organize_music.db.files_repo import FileRow
from organize_music.paths import path_key

if TYPE_CHECKING:
    from organize_music.scan.reconcile import DiskEntry

__all__ = ["DroppedEntry", "PATH_KEY_TAKEN", "dedupe_by_key"]

#: The reason recorded for every entry dropped for a shared ``path_key``.
PATH_KEY_TAKEN = "path_key taken"


@dataclass(frozen=True)
class DroppedEntry:
    """A disk entry dropped from reconciliation because another entry of
    the same walk owns its ``path_key``. The twin stays on disk but is
    unindexable (one ``files`` row per key); the caller must surface it
    (the ``scan`` job reports it in its result)."""

    entry: DiskEntry
    reason: str


def dedupe_by_key(
    disk: Sequence[DiskEntry],
    rows_by_key: dict[str, FileRow],
    dropped: list[DroppedEntry] | None = None,
) -> list[DiskEntry]:
    """Collapse ``disk`` to one entry per ``path_key`` and return the list.

    When a row exists for a key, the entry whose path exactly matches the
    row's path (the same file) wins the pairing; otherwise the first entry
    in path-sorted order wins (deterministic under input reordering). Every
    other entry sharing the key is appended to ``dropped`` with reason
    :data:`PATH_KEY_TAKEN` when ``dropped`` is not ``None``.
    """
    collapsed: dict[str, DiskEntry] = {}
    for entry in sorted(disk, key=lambda e: e.path):
        key = path_key(entry.path)
        keep = collapsed.get(key)
        if keep is None:
            collapsed[key] = entry
            continue
        loser = entry
        row = rows_by_key.get(key)
        if row is not None and keep.path != row.path and entry.path == row.path:
            # This entry is the row's own file: it wins the pairing.
            collapsed[key], loser = entry, keep
        if dropped is not None:
            dropped.append(DroppedEntry(loser, PATH_KEY_TAKEN))
    return list(collapsed.values())
