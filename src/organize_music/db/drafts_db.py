"""The web process's scratch database (PLAN §6.4/§9.5, organize_music-dnl.9).

Selection snapshots and preview drafts are scratch data owned by the web
process. They live in a separate file, ``state_dir/drafts.db``, never in
``library.db`` (which keeps exactly one writer, the job worker).

:func:`open_drafts` creates two tables when missing:

- ``selections``: one row per selected file, keyed by snapshot id (P4-3,
  :mod:`~organize_music.db.selections`);
- ``drafts``: preview drafts for the batch flow (used by P4-6).

The rename tracer's ``batches``/``operations`` tables (see
:mod:`~organize_music.web.drafts`) live in the same file and are created by
that module's own ``open_drafts``; every table is an idempotent
``CREATE TABLE IF NOT EXISTS``, so either module may open the file first.

The scratch database carries no ``files`` table and is opened with foreign
keys off: a draft op is a snapshot of a ``library.db`` row, and the real
reference checks happen when a confirmed draft is copied into
``library.db``.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

# The scratch database file, beside library.db in state_dir.
NAME = "drafts.db"

# The two scratch tables of this module (PLAN §6.4).
_SCHEMA = """
CREATE TABLE IF NOT EXISTS selections (
  snapshot_id TEXT NOT NULL,
  file_id     INTEGER NOT NULL,
  created_at  TEXT NOT NULL,
  PRIMARY KEY (snapshot_id, file_id)
);

CREATE TABLE IF NOT EXISTS drafts (
  draft_id     TEXT PRIMARY KEY,
  kind         TEXT,
  request_json TEXT,
  units_json   TEXT,
  created_at   TEXT
);
"""


def open_drafts(path: Path) -> sqlite3.Connection:
    """Open the scratch database at ``path``, creating it when missing.

    ``path`` is the database file (``state_dir/drafts.db``); the parent
    directory is created when missing. No ``foreign_keys=ON``: scratch rows
    reference ``library.db`` rows, which this database does not hold.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn
