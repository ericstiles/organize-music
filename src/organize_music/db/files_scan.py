"""Apply reconciliation actions to the ``files`` table of library.db (PLAN §7).

:func:`apply` turns one :class:`~organize_music.scan.reconcile.Action` into the
row mutation the scan job commits: a discovered entry inserts a fresh row
(status ``'present'``), a changed/missing/returned row updates its status (and
size/mtime where the disk entry supplies them), a moved_externally row is
repathed, ``row_version`` is bumped on every change, and one ``events`` row is
written per action except ``unchanged``. Nothing is committed: the caller owns
the transaction (the scan job commits every 200 files).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from organize_music.db.files_repo import FileRow, FilesRepo
from organize_music.models import FileRecord
from organize_music.paths import path_key
from organize_music.scan.reconcile import Action, DiskEntry

__all__ = ["apply"]


def apply(conn: sqlite3.Connection, action: Action, row: FileRow | None, now: str) -> int | None:
    """Apply one reconciliation action; return the affected ``file_id``.

    ``row`` is the :class:`FileRow` the action targets (``None`` for
    ``discovered``). ``unchanged`` is a no-op (returns ``None``, writes no
    event); every other action mutates its row and writes one ``events`` row.
    Does not commit: the caller owns the transaction.
    """
    if action.kind == "unchanged":
        return None
    if action.kind == "discovered":
        file_id = _insert_discovered(conn, action.entry, now)
    else:
        if row is None:
            raise ValueError(f"action {action.kind!r} has no target row (file_id={action.file_id})")
        file_id = _update_row(conn, action, row, now)
    _insert_event(conn, file_id, action, row, now)
    return file_id


def _insert_discovered(conn: sqlite3.Connection, entry: DiskEntry | None, now: str) -> int:
    """Insert a freshly discovered entry as a present row of its kind."""
    if entry is None:
        raise ValueError("a discovered action carries no disk entry")
    record = FileRecord(
        path=Path(entry.path), size=entry.size, mtime_ns=entry.mtime_ns, ext=_ext(entry.path)
    )
    return FilesRepo(conn).insert_scanned(record, entry.kind, now)


def _ext(path: str) -> str:
    """Lower-case extension of ``path`` (no leading dot), as ``walk_library`` yields."""
    return Path(path).suffix[1:].lower()


def _entry(action: Action) -> DiskEntry:
    """The disk entry an action that re-reads the file is driven by."""
    if action.entry is None:
        raise ValueError(f"action {action.kind!r} requires a disk entry")
    return action.entry


def _update_row(conn: sqlite3.Connection, action: Action, row: FileRow, now: str) -> int:
    """Update the row a non-discovered action targets; return its ``file_id``."""
    if action.kind == "changed":
        entry = _entry(action)
        conn.execute(
            "UPDATE files SET status = 'changed', size = ?, mtime_ns = ?, "
            "row_version = row_version + 1, updated_at = ? WHERE file_id = ?",
            (entry.size, entry.mtime_ns, now, row.file_id),
        )
    elif action.kind == "missing":
        conn.execute(
            "UPDATE files SET status = 'missing', row_version = row_version + 1, "
            "updated_at = ? WHERE file_id = ?",
            (now, row.file_id),
        )
    elif action.kind == "returned":
        entry = _entry(action)
        conn.execute(
            "UPDATE files SET status = 'present', size = ?, mtime_ns = ?, "
            "row_version = row_version + 1, updated_at = ? WHERE file_id = ?",
            (entry.size, entry.mtime_ns, now, row.file_id),
        )
    elif action.kind == "moved_externally":
        entry = _entry(action)
        conn.execute(
            "UPDATE files SET path = ?, path_key = ?, last_path = ?, size = ?, "
            "mtime_ns = ?, status = 'present', row_version = row_version + 1, "
            "updated_at = ? WHERE file_id = ?",
            (
                entry.path,
                path_key(entry.path),
                entry.path,
                entry.size,
                entry.mtime_ns,
                now,
                row.file_id,
            ),
        )
    else:
        raise ValueError(f"unknown action kind: {action.kind!r}")
    return row.file_id


def _insert_event(
    conn: sqlite3.Connection, file_id: int, action: Action, row: FileRow | None, now: str
) -> None:
    """Write one ``events`` row for the applied action (never for unchanged)."""
    conn.execute(
        "INSERT INTO events (file_id, kind, detail_json, at) VALUES (?, ?, ?, ?)",
        (file_id, action.kind, _detail_json(action, row), now),
    )


def _detail_json(action: Action, row: FileRow | None) -> str:
    """Machine detail for the event: the entry, plus the pre-move path."""
    data: dict[str, object] = {}
    entry = action.entry
    if entry is not None:
        data["path"] = entry.path
        data["size"] = entry.size
        data["mtime_ns"] = entry.mtime_ns
        data["kind"] = entry.kind
    if row is not None and row.path is not None:
        data.setdefault("path", row.path)
        if action.kind == "moved_externally":
            data["from"] = row.path
    return json.dumps(data)
