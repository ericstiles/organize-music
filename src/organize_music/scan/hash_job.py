"""The hash job: store the audio hash (and the Chromaprint fingerprint) for
stale or unhashed rows (plan C3; fingerprint step hpg).

``hash_handler`` is the ``hash`` job handler (P3-4). It gates on the library
mount, selects the existing ``audio`` and ``art`` rows (status ``'present'``
or ``'changed'``) whose audio-hash stamp ``(hash_size, hash_mtime_ns)`` no
longer matches ``(size, mtime_ns)`` (PLAN C3) — and, for ``audio`` rows,
whose fingerprint stamp ``(fingerprint_size, fingerprint_mtime_ns)`` is NULL
or differs (hpg; the fingerprint rides on the ``hash`` kind). It re-stats
each file and skips it when the disk differs from the row (the next scan
catches it), hashes with
:func:`organize_music.audiohash.hasher.audio_hash`, and writes
``audio_hash``, ``hash_kind``, ``hash_size`` and ``hash_mtime_ns`` under a
compare-and-set on the ``row_version`` seen at selection (a ``rehashed``
event when the stored hash changed). For audio rows it then runs the
fingerprint step (:func:`store_fingerprint`, hpg) under the same
compare-and-set (skipped, columns left NULL, when fpcalc is absent or fails). It
commits every 200 files, reports progress, yields to a queued batch and honours
a cancel (PLAN §6.4).
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from organize_music.audiohash.hasher import audio_hash
from organize_music.config import Config
from organize_music.errors import ErrorCode
from organize_music.jobs import utcnow
from organize_music.jobs.worker import JobContext, JobResult
from organize_music.mount import unmounted_mount_point
from organize_music.scan.fingerprint_step import store_fingerprint

__all__ = ["hash_handler"]

# PLAN §6.5: hashes commit every 200 files.
_COMMIT_EVERY = 200

# Rows the job processes (PLAN C3, hpg): audio and art rows whose audio-hash
# stamp is missing or no longer matches (size, mtime_ns) (the scan refreshed
# it, e.g. a 'changed' row) — plus, for audio rows only, rows whose
# fingerprint stamp is missing or stale (art never carries one).
_SELECT_STALE = (
    "SELECT file_id, path, ext, kind, size, mtime_ns, row_version, audio_hash,"
    " fingerprint"
    " FROM files WHERE status IN ('present', 'changed') AND kind IN ('audio', 'art')"
    " AND (audio_hash IS NULL OR hash_size IS NULL OR hash_mtime_ns IS NULL"
    "      OR hash_size <> size OR hash_mtime_ns <> mtime_ns"
    "      OR (kind = 'audio' AND (fingerprint IS NULL OR fingerprint_size IS NULL"
    "          OR fingerprint_mtime_ns IS NULL OR fingerprint_size <> size"
    "          OR fingerprint_mtime_ns <> mtime_ns)))"
    " ORDER BY file_id"
)


def hash_handler(ctx: JobContext, config: Config) -> JobResult:
    """The ``hash`` job handler (PLAN C3, fingerprint hpg). See the docstring."""
    # Gate: a declared mount point that is not mounted refuses the whole job
    # (PLAN §6.4 "Startup"); it never touches rows while the drive is out.
    if unmounted_mount_point(config.library_mount, config.library_mount_is_mount_point):
        return JobResult(
            state="failed",
            error=(
                ErrorCode.LIBRARY_NOT_MOUNTED.value,
                f"library mount point is not mounted: {config.library_mount}",
            ),
        )
    root = config.library
    if root is None:
        return JobResult(state="failed", error=(ErrorCode.INTERNAL.value, "no library configured"))

    pending = ctx.conn.execute(_SELECT_STALE).fetchall()
    total = len(pending)
    now = utcnow()
    hashed = skipped = 0
    for index, row in enumerate(pending, start=1):
        if ctx.cancelled():
            return JobResult(state="cancelled")
        if _disk_matches_row(root, row):
            digest, kind = audio_hash(root / row["path"], row["ext"])
            if _store_hash(ctx.conn, row, digest, kind, now):
                hashed += 1
                if row["audio_hash"] is not None and row["audio_hash"] != digest:
                    _insert_rehashed(ctx.conn, row, digest, now)
                # Fingerprint step (hpg): audio rows only; a missed
                # compare-and-set writes neither. Absence never fails the job.
                if row["kind"] == "audio":
                    store_fingerprint(ctx.conn, row, root / row["path"], config.fpcalc_path, now)
        else:
            # Vanished or changed since the scan: skip (PLAN C3); the next
            # scan refreshes the row and the stale stamp selects it again.
            skipped += 1
        if index % _COMMIT_EVERY == 0 or ctx.should_yield():
            ctx.conn.commit()
            ctx.report(index, total)
        if ctx.should_yield():
            return JobResult(state="paused")
    ctx.conn.commit()
    ctx.report(total, total)
    return JobResult(state="succeeded", result={"hashed": hashed, "skipped": skipped})


def _disk_matches_row(root: Path, row: sqlite3.Row) -> bool:
    """Re-stat the file; True when (size, mtime_ns) still matches the row.

    False when the file vanished or changed since the row was read, or when
    the stat fails (skip, never raise: an unreadable file must not stop the
    job, and the scan is the authority on what is on disk).
    """
    try:
        st = os.stat(root / row["path"])
    except OSError:
        return False
    return (st.st_size, st.st_mtime_ns) == (row["size"], row["mtime_ns"])


def _store_hash(
    conn: sqlite3.Connection, row: sqlite3.Row, digest: str, kind: str, now: str
) -> bool:
    """Write the hash and its stamp; True when the compare-and-set matched.

    The four hash columns are bookkeeping, so no ``row_version`` bump (the
    action that made the stamp stale already bumped it; the stamp now matches
    the row again). When the ``row_version`` changed since selection nothing
    is written: a concurrent writer won the race and its state is kept.
    """
    cur = conn.execute(
        "UPDATE files SET audio_hash = ?, hash_kind = ?, hash_size = ?,"
        " hash_mtime_ns = ?, updated_at = ?"
        " WHERE file_id = ? AND row_version = ?",
        (digest, kind, row["size"], row["mtime_ns"], now, row["file_id"], row["row_version"]),
    )
    return cur.rowcount == 1


def _insert_rehashed(conn: sqlite3.Connection, row: sqlite3.Row, digest: str, now: str) -> None:
    """One ``rehashed`` event: the stored hash changed (PLAN C3)."""
    detail = json.dumps({"path": row["path"], "from": row["audio_hash"], "to": digest})
    conn.execute(
        "INSERT INTO events (file_id, kind, detail_json, at) VALUES (?, 'rehashed', ?, ?)",
        (row["file_id"], detail, now),
    )
