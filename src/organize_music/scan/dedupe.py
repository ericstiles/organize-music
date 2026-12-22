"""Collapse a stat-only walk to one entry per ``path_key`` (organize_music-mph).

Distinct relative paths that NFC-normalise and casefold to the same key
(a case-only difference, or an NFC-vs-NFD spelling, on a case-sensitive
filesystem) map to one ``files`` row, and the partial unique index on
``path_key`` admits only one: two disk entries for one key would give a
row two actions (corruption) or the second ``discovered`` insert a UNIQUE
violation (crash). :func:`dedupe_by_key` keeps one entry per key and
reports the dropped twins through the ``dropped`` out-parameter, so the
caller can surface them instead of losing them silently.

When a key's twins hold more than one plausible file, the kept entry is
chosen by :func:`organize_music.scan.twin_rank.pick_winner`, which ranks
them so the file that is really the indexed or moved one wins (see that
module for the ranking).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from organize_music.db.files_repo import FileRow
from organize_music.paths import path_key
from organize_music.scan.twin_rank import pick_winner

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
    *,
    candidates: Sequence[FileRow] | None = None,
) -> list[DiskEntry]:
    """Collapse ``disk`` to one entry per ``path_key`` and return the list.

    Each key's kept entry is chosen by :func:`~organize_music.scan.twin_rank.
    pick_winner`; every other twin is appended to ``dropped`` with reason
    :data:`PATH_KEY_TAKEN` when it is not ``None``. ``candidates`` are the
    vanished rows (same size and kind) a no-row key may match; pass the
    caller's ``moved_externally`` candidates in rather than recomputing
    them. The result is the same for any input order.
    """
    groups: dict[str, list[DiskEntry]] = {}
    for entry in sorted(disk, key=lambda e: e.path):
        groups.setdefault(path_key(entry.path), []).append(entry)

    collapsed: dict[str, DiskEntry] = {}
    for key, twins in groups.items():
        winner = pick_winner(twins, rows_by_key.get(key), candidates)
        collapsed[key] = winner
        if dropped is not None:
            for loser in twins:
                if loser is not winner:
                    dropped.append(DroppedEntry(loser, PATH_KEY_TAKEN))
    return list(collapsed.values())
