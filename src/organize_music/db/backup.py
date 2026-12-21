"""Online backups of library.db with retention pruning (PLAN C1, catalogue P2-13).

Plan C1 keeps nightly backups of library.db, 14 of them, plus one copy on
the SSD. ``backup`` copies a database through sqlite3's online backup API
(``Connection.backup``), which reads pages without the writer lock, so it
is safe while the server runs. The copy lands in a managed backups
directory as ``library-<now>.db``; afterwards the directory is pruned to
the newest ``keep`` backup files.

Retention prunes *only* files named ``library-*.db`` in the directory it
manages (DB backups are not library files); everything else is never
touched.
"""

from __future__ import annotations

import re
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

from organize_music.config import Config
from organize_music.db.connection import open_reader

__all__ = ["backup", "run_backup"]

EXIT_OK = 0
EXIT_USAGE = 2
# PLAN C1: nightly backups, keep 14.
KEEP = 14
_DB_NAME = "library.db"
_BACKUPS_DIR = "backups"

# Prune candidates: files named library-*.db are DB backups (nightly
# ``library-<now>.db`` or pre-migration ``library-v<N>-<now>.db``), never
# library files.
_BACKUP_FILE = re.compile(r"^library-.*\.db$")


def backup(conn: sqlite3.Connection, dest_dir: Path, now: str, keep: int = KEEP) -> Path:
    """Online-back ``conn``'s database into ``dest_dir`` and prune it.

    The copy is written with the sqlite3 online backup API to
    ``dest_dir/library-<now>.db`` (``dest_dir`` is created if missing).
    Afterwards the directory is pruned to the newest ``keep`` files named
    ``library-*.db``: sorted by name (names embed a timestamp, so name
    order is chronological), the oldest files beyond ``keep`` are deleted.
    Returns the new backup's path.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"library-{now}.db"
    target = sqlite3.connect(dest)
    try:
        conn.backup(target)
        target.commit()
    finally:
        target.close()
    _prune(dest_dir, keep)
    return dest


def _prune(dest_dir: Path, keep: int) -> list[Path]:
    """Delete the oldest ``library-*.db`` files beyond ``keep`` by name order.

    A missing directory is left alone, and files that do not match
    ``library-*.db`` (including directories) are never touched: the
    deleted files are DB backups in the directory this module manages,
    never library files. Returns the deleted paths, oldest first.
    """
    if not dest_dir.is_dir():
        return []
    backups = sorted(p for p in dest_dir.iterdir() if p.is_file() and _BACKUP_FILE.match(p.name))
    if len(backups) <= keep:
        return []
    excess = backups[: len(backups) - keep]
    for path in excess:
        path.unlink()
    return excess


def _utcnow() -> str:
    """A UTC timestamp (second resolution) for a backup file name."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def _say(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def run_backup(config: Config, also: Path | None = None) -> int:
    """CLI implementation of ``organize-music db backup [--also DIR]``.

    Opens a *new read-only* connection to ``library.db`` (no writer lock is
    taken, so the command is safe while the server runs) and writes an
    online backup to ``state_dir/backups``. When ``also`` is given, a
    second backup with the same timestamp lands in that directory (e.g. an
    SSD ``work_dir/db_backups``). Exits 2 when the database is missing or
    cannot be opened, or when a backup fails.
    """
    db_path = config.state_dir / _DB_NAME
    try:
        conn = open_reader(db_path)
    except sqlite3.Error as exc:
        _say(f"error: cannot open {db_path}: {exc}")
        return EXIT_USAGE
    try:
        now = _utcnow()
        _say(f"backup: {backup(conn, config.state_dir / _BACKUPS_DIR, now)}")
        if also is not None:
            _say(f"backup: {backup(conn, also, now)}")
    except sqlite3.Error as exc:
        _say(f"error: backup failed: {exc}")
        return EXIT_USAGE
    finally:
        conn.close()
    return EXIT_OK
