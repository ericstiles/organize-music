"""The scan job: stat the library, reconcile, apply, and read tags (PLAN §7, §6.5).

``scan_handler`` is the ``scan`` job handler (registered on the jobs page,
P2-12). It gates on the library mount, walks the library stat-only, compares the
disk entries against the ``files`` rows (:func:`reconcile.diff`), applies the
actions (:mod:`db.files_scan`), re-reads tags for discovered/changed audio
(:func:`pipeline.read_result` + :func:`metadata.interpret`), commits every 200
files, reports progress, and yields to a queued batch or honours a cancel.
Disk entries dropped for sharing a ``path_key`` with an indexed twin
(unindexable) are reported in the job result as ``unindexed``.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from organize_music.config import Config
from organize_music.db.files_repo import FileRow, FilesRepo
from organize_music.db.files_scan import apply
from organize_music.errors import ErrorCode
from organize_music.jobs import utcnow
from organize_music.jobs.worker import JobContext, JobResult
from organize_music.metadata import interpret
from organize_music.models import FIELD_NAMES, FileRecord, RawTags, ReadResult, TrackMetadata
from organize_music.mount import unmounted_mount_point
from organize_music.pipeline import read_result
from organize_music.scan.dedupe import DroppedEntry
from organize_music.scan.reconcile import Action, DiskEntry, classify_kind, diff
from organize_music.scanner import walk_library

__all__ = ["scan_handler"]

# PLAN §6.5: scans commit every 200 files.
_COMMIT_EVERY = 200


def scan_handler(ctx: JobContext, config: Config) -> JobResult:
    """The ``scan`` job handler (PLAN §7, §6.5). See the module docstring."""
    # Gate: a declared mount point that is not mounted refuses the whole job;
    # it never marks files missing while the drive is out (PLAN §6.4 "Startup").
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

    disk = _collect_disk_entries(root)
    rows_by_id = {row.file_id: row for row in _all_rows(ctx.conn)}
    dropped: list[DroppedEntry] = []
    actions = diff(disk, list(rows_by_id.values()), dropped=dropped)
    total = len(actions)
    now = utcnow()
    for index, action in enumerate(actions, start=1):
        if ctx.cancelled():
            return JobResult(state="cancelled")
        row = rows_by_id.get(action.file_id) if action.file_id is not None else None
        file_id = apply(ctx.conn, action, row, now)
        if action.kind in ("discovered", "changed") and _is_audio(action, row):
            _read_tags(ctx.conn, root, action, file_id, config.skip_folders, now)
        if index % _COMMIT_EVERY == 0 or ctx.should_yield():
            ctx.conn.commit()
            ctx.report(index, total)
        if ctx.should_yield():
            return JobResult(state="paused")
    ctx.conn.commit()
    ctx.report(total, total)
    result: dict[str, object] = {"actions": total}
    if dropped:
        # Unindexable twins (one files row per path_key): surfaced, not lost.
        result["unindexed"] = [{"path": d.entry.path, "reason": d.reason} for d in dropped]
    return JobResult(state="succeeded", result=result)


def _collect_disk_entries(root: Path) -> list[DiskEntry]:
    """Walk the library stat-only into DiskEntry, skipping un-indexed kinds."""
    entries: list[DiskEntry] = []
    for record in walk_library(root):
        kind = classify_kind(record.ext)
        if kind is None:
            continue
        entries.append(
            DiskEntry(path=str(record.path), size=record.size, mtime_ns=record.mtime_ns, kind=kind)
        )
    return entries


def _all_rows(conn: sqlite3.Connection) -> list[FileRow]:
    """Every row in ``files`` (the diff's baseline, read before any change)."""
    repo = FilesRepo(conn)
    return repo.page(0, repo.count())


def _is_audio(action: Action, row: FileRow | None) -> bool:
    """Whether the action targets an audio file (tags are read for audio only)."""
    if action.entry is not None:
        return action.entry.kind == "audio"
    return row is not None and row.kind == "audio"


def _read_tags(
    conn: sqlite3.Connection,
    root: Path,
    action: Action,
    file_id: int | None,
    skip_folders: tuple[str, ...],
    now: str,
) -> None:
    """Re-read a discovered/changed audio file's tags and store them on the row."""
    if action.entry is None or file_id is None:
        return
    entry = action.entry
    record = FileRecord(
        path=Path(entry.path),
        size=entry.size,
        mtime_ns=entry.mtime_ns,
        ext=Path(entry.path).suffix[1:].lower(),
    )
    result = read_result(root, record)
    track = interpret(record, result, skip_folders)
    _store_tags(conn, file_id, track, result, now)


def _store_tags(
    conn: sqlite3.Connection,
    file_id: int,
    track: TrackMetadata,
    result: ReadResult,
    now: str,
) -> None:
    """Write the raw read and every interpreted field + its provenance column.

    Bumps no ``row_version``: the action that triggered the re-read already
    bumped it (PLAN §7); this update only fills the tag columns.
    """
    if isinstance(result, RawTags):
        raw_json, read_error = json.dumps(dict(result.tags)), None
        duration, bitrate = result.duration_seconds, result.bitrate_kbps
    else:  # ReadFailure
        raw_json, read_error = None, result.error
        duration, bitrate = None, None
    sets: dict[str, object] = {
        "raw_tags": raw_json,
        "read_error": read_error,
        "duration_seconds": duration,
        "bitrate_kbps": bitrate,
    }
    for name in FIELD_NAMES:
        field = getattr(track, name)
        sets[name] = field.value
        sets[f"{name}_src"] = field.source.value
    assignments = ", ".join(f"{column} = ?" for column in sets)
    conn.execute(
        f"UPDATE files SET {assignments}, updated_at = ? WHERE file_id = ?",
        [*sets.values(), now, file_id],
    )
