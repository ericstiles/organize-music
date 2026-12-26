"""Selection snapshots: fix a library selection at preview time (PLAN §9.5).

"Select all N matching" is resolved once, at preview time: the selected or
matching ``file_id``s are stored as a snapshot in the scratch database
(opened by :func:`~organize_music.db.drafts_db.open_drafts`), and later
operations (the batch preview, P4-6) read the frozen list back — they never
re-evaluate the filter, so a scan between preview and confirm cannot change
what was selected.

Snapshots live in ``state_dir/drafts.db``, never in ``library.db`` (PLAN
§6.4: ``library.db`` keeps exactly one writer, the job worker). ``create``
therefore takes the scratch connection as ``conn``; a
:class:`~organize_music.db.files_query.FileQuery` is resolved through a
separate ``library`` reader connection, because the scratch database
carries no ``files`` table. The single-connection shape of the P4-3 issue
cannot carry both the ``files`` table and the scratch write target in one
database; ``library`` is the one extra argument that makes the ``fq`` case
work without ever writing the library.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Sequence

from organize_music.db.files_query import FileQuery, file_ids

# The default snapshot size cap (PLAN §9.5: "all 3,214 matching" fits).
DEFAULT_CAP = 20000


def create(
    conn: sqlite3.Connection,
    now: str,
    ids: Sequence[int] | None = None,
    fq: FileQuery | None = None,
    cap: int = DEFAULT_CAP,
    *,
    library: sqlite3.Connection | None = None,
) -> str:
    """Store one selection snapshot in the scratch database; return its id.

    Exactly one of ``ids`` or ``fq`` must be given (both or neither raise
    ``ValueError``). ``ids`` is stored as given, in the given order. ``fq``
    is resolved against the ``files`` table of ``library`` (a reader
    connection to ``library.db``; required with ``fq``) into every matching
    file_id. The resolved list must not exceed ``cap`` rows (a strict
    over-cap raises ``ValueError``), and it must not repeat a file id.

    ``now`` is the snapshot's ``created_at`` (ISO-8601 UTC). The snapshot
    id is a ``uuid4`` hex string.
    """
    if (ids is None) == (fq is None):
        raise ValueError("exactly one of ids or fq is required")
    if fq is not None:
        if library is None:
            raise ValueError("a FileQuery snapshot requires the library connection")
        resolved = file_ids(library, fq)
    else:
        resolved = [int(file_id) for file_id in ids]
    if len(resolved) > cap:
        raise ValueError(f"selection of {len(resolved)} files exceeds the snapshot cap of {cap}")
    if len(set(resolved)) != len(resolved):
        raise ValueError("duplicate file ids in the selection")
    snapshot_id = uuid.uuid4().hex
    conn.execute("BEGIN")
    try:
        conn.executemany(
            "INSERT INTO selections (snapshot_id, file_id, created_at) VALUES (?, ?, ?)",
            [(snapshot_id, file_id, now) for file_id in resolved],
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return snapshot_id


def ids(conn: sqlite3.Connection, snapshot_id: str) -> list[int]:
    """The snapshot's file_ids in stored (insertion) order; empty when absent."""
    rows = conn.execute(
        "SELECT file_id FROM selections WHERE snapshot_id = ? ORDER BY rowid",
        (snapshot_id,),
    ).fetchall()
    return [int(row[0]) for row in rows]


def prune(conn: sqlite3.Connection, older_than: str) -> int:
    """Delete every snapshot created strictly before ``older_than``.

    A snapshot is dropped whole or kept whole: its rows share the snapshot's
    ``created_at``. Returns the number of rows deleted. Timestamps are
    ISO-8601 UTC strings, so lexicographic comparison is chronological.
    """
    cur = conn.execute("DELETE FROM selections WHERE created_at < ?", (older_than,))
    conn.commit()
    return cur.rowcount
