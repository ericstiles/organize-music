"""The fingerprint step of the ``hash`` job (hpg): store the Chromaprint fingerprint.

The fingerprint rides on the existing ``hash`` job kind (a new
``fingerprint`` job kind is forbidden by the no-DROP guardrail on the
``jobs`` table's ``kind`` CHECK).  :func:`store_fingerprint` is the
per-row step called by ``scan/hash_job.py`` for audio rows after the
audio-hash write: it computes the Chromaprint fingerprint with
:func:`organize_music.fingerprint.fingerprint` and stores
``fingerprint`` plus its ``(fingerprint_size, fingerprint_mtime_ns)``
validity stamp under the same compare-and-set on ``row_version`` as
``_store_hash``.  It is split out of ``hash_job.py`` to keep that file
inside the repo's file-limit growth budget.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from organize_music.fingerprint import fingerprint

__all__ = ["store_fingerprint"]


def store_fingerprint(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    file_path: Path,
    fpcalc_path: str,
    now: str,
) -> bool:
    """Compute and store the Chromaprint fingerprint for one row.

    ``fingerprint()`` returns ``(None, None)`` for a non-audio
    extension (without invoking fpcalc), when fpcalc is absent, when it
    exits non-zero, times out, or prints unparseable JSON: then nothing
    is written, the fingerprint columns stay NULL, and the job keeps
    going (absence is not a failure).  ``OSError`` propagates: an
    unreadable file is a real error, mirroring ``audio_hash``.

    The write is a compare-and-set on the ``row_version`` seen at
    selection, mirroring ``_store_hash``: the three fingerprint columns
    are bookkeeping, so no ``row_version`` bump (the action that made
    the stamp stale already bumped it; the stamp now matches the row
    again), and when the ``row_version`` changed since selection
    nothing is written.

    Returns:
        True when the fingerprint was stored; False when no usable
        fingerprint came back or the compare-and-set missed.
    """
    value, _duration = fingerprint(file_path, row["ext"], fpcalc_path)
    if value is None:
        return False
    cur = conn.execute(
        "UPDATE files SET fingerprint = ?, fingerprint_size = ?,"
        " fingerprint_mtime_ns = ?, updated_at = ?"
        " WHERE file_id = ? AND row_version = ?",
        (value, row["size"], row["mtime_ns"], now, row["file_id"], row["row_version"]),
    )
    return cur.rowcount == 1
