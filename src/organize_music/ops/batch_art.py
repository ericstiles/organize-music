"""Art-unit gating for the batch runner (organize_music-dnl.10.3).

"Art follows audio": an art unit must only run when the audio it belongs to was
moved.  A unit's source folder groups it with the audio units of that folder
(the planner appends a folder's art after its audio, PLAN §6.8), so an art unit
runs only if every audio unit from its source folder committed.  This module
classifies a batch's units (audio vs art, by the file's ``kind``) and indexes
the audio units by source folder so ``run_batch`` can decide, per art unit,
whether to run it or skip it.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from organize_music.ops.oplog_repo import Operation
from organize_music.paths import path_key

_ART = "art"
_AUDIO = "audio"


@dataclass(frozen=True)
class ArtGate:
    """A precomputed view of which units are art and how the audio is grouped.

    ``art`` is the set of art ``unit_seq``s, ``folder`` maps every ``unit_seq``
    to its source folder's exFAT collision key, and ``audio`` maps each folder
    key to the audio ``unit_seq``s that live there.
    """

    art: frozenset[int]
    folder: dict[int, str]
    audio: dict[str, frozenset[int]]

    def may_run(self, unit_seq: int, committed_audio: set[int]) -> bool:
        """Whether ``unit_seq`` should run given the committed audio units.

        Non-art units always run.  An art unit runs only if every audio unit in
        its source folder is in ``committed_audio`` (an art unit whose folder
        holds no audio in the batch runs: the condition is vacuous).
        """
        if unit_seq not in self.art:
            return True
        return all(s in committed_audio for s in self.audio.get(self.folder[unit_seq], frozenset()))


def _folder(rel_path: str) -> str:
    """The source folder of a relative path, as a collision key ('' at root)."""
    i = rel_path.rfind("/")
    if i < 0:
        return ""
    return path_key(rel_path[:i])


def _file_kinds(conn: sqlite3.Connection, file_ids: list[int]) -> dict[int, str]:
    """Map each ``file_id`` to its file's kind ('audio' or 'art')."""
    if not file_ids:
        return {}
    placeholders = ",".join("?" for _ in file_ids)
    query = f"SELECT file_id, kind FROM files WHERE file_id IN ({placeholders})"
    return {row["file_id"]: row["kind"] for row in conn.execute(query, file_ids)}


def classify_units(conn: sqlite3.Connection, units: list[tuple[int, list[Operation]]]) -> ArtGate:
    """Classify each unit as audio or art and index the audio by source folder.

    ``units`` is ``run_batch``'s ``_planned_units`` grouping (``unit_seq`` to its
    ops).  A unit's kind is taken from the file its ops reference.
    """
    folders: dict[int, str] = {}
    art: set[int] = set()
    audio: dict[str, set[int]] = {}
    unit_file: list[tuple[int, int]] = []
    for unit_seq, ops in units:
        first = ops[0]
        folder = _folder(first.expect_path)
        folders[unit_seq] = folder
        unit_file.append((unit_seq, first.file_id))
    kinds = _file_kinds(conn, [file_id for _unit_seq, file_id in unit_file])
    for unit_seq, file_id in unit_file:
        folder = folders[unit_seq]
        if kinds.get(file_id, _AUDIO) == _ART:
            art.add(unit_seq)
        else:
            audio.setdefault(folder, set()).add(unit_seq)
    return ArtGate(
        art=frozenset(art),
        folder=folders,
        audio={folder: frozenset(unit_seqs) for folder, unit_seqs in audio.items()},
    )
