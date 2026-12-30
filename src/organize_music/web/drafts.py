"""The scratch database's ``batches``/``operations`` tables (PLAN §6.4).

Confirmed drafts run as batch jobs: the confirm (P4-6,
:mod:`~organize_music.web.rename_confirm_batch`) copies the draft's units
into ``state_dir/drafts.db`` — beside ``library.db``, which keeps exactly
one writer (plan revised 2026-11-17) — as ``batches`` and ``operations``
rows in the ``'draft'`` state, and the batch job handler
(:mod:`~organize_music.ops.batch_handler`) reads them back by id and copies
them into ``library.db`` when it runs.

The two tables below mirror ``batches`` and ``operations`` from migration
``0001_initial.sql`` -- keep them in sync if that migration ever changes.
The scratch database carries no ``files`` table and is opened with foreign
keys off: a draft op is a snapshot of a library.db row, and the real
reference checks happen when a confirmed draft is copied into
``library.db``. ``db/drafts_db.py`` creates the ``selections`` and
``drafts`` tables of the same file; every table is an idempotent
``CREATE TABLE IF NOT EXISTS``, so either module may open the file first.

The rename tracer's single-op draft CRUD (``Draft``, ``save_draft``,
``load_draft``, ``delete_draft``) went with the tracer
(organize_music-dnl.14.4): only the schema and :func:`open_drafts` remain.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

# The scratch database file, beside library.db in state_dir.
NAME = "drafts.db"

# Must stay in sync with the batches and operations tables of
# db/migrations/0001_initial.sql (the schema of PLAN §5).
_SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
  batch_id     INTEGER PRIMARY KEY AUTOINCREMENT,
  kind         TEXT NOT NULL CHECK (kind IN ('rename','edit','undo','quarantine')),
  state        TEXT NOT NULL CHECK (state IN ('draft','confirmed','running','completed',
                 'completed_with_errors','stopped','cancelled','discarded')),
  description  TEXT NOT NULL,
  request_json TEXT NOT NULL,     -- the validated request that produced the preview
  undo_of      INTEGER REFERENCES batches(batch_id),
  total INTEGER NOT NULL DEFAULT 0, succeeded INTEGER NOT NULL DEFAULT 0,
  failed INTEGER NOT NULL DEFAULT 0, skipped INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, confirmed_at TEXT, finished_at TEXT
);

CREATE TABLE IF NOT EXISTS operations (
  op_id         INTEGER PRIMARY KEY AUTOINCREMENT,
  batch_id      INTEGER NOT NULL REFERENCES batches(batch_id),
  file_id       INTEGER NOT NULL REFERENCES files(file_id),
  unit_seq      INTEGER NOT NULL,
  step_seq      INTEGER NOT NULL,
  kind          TEXT NOT NULL CHECK (kind IN ('move','retag')),
  state         TEXT NOT NULL CHECK (state IN ('planned','intent','staged','parked','applied',
                  'committed','failed','skipped','needs_attention')),
  expect_path TEXT NOT NULL, expect_size INTEGER NOT NULL,
  expect_mtime_ns INTEGER NOT NULL, expect_row_version INTEGER NOT NULL,
  params_json   TEXT NOT NULL,
  result_json   TEXT,
  error_code    TEXT, error_detail TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE (batch_id, unit_seq, step_seq)
);
"""


def open_drafts(state_dir: Path) -> sqlite3.Connection:
    """Open the scratch database at ``state_dir``, creating it when missing.

    No ``foreign_keys=ON``: draft ops reference library.db rows, which this
    scratch database does not hold.
    """
    path = state_dir / NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn
