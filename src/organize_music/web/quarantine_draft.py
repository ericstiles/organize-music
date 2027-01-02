"""The quarantine draft: the request, the planner inputs and the scratch row.

Slice 2 of 3 of the duplicates quarantine flow (organize_music-cpc.3,
QUARANTINE_PLAN.md plan C4): the preview route
(:mod:`~organize_music.web.quarantine_preview`) validates the form
(:class:`QuarantineForm`), loads the requested group from ``library.db``
(:func:`load_group`), computes the taken quarantine-side collision keys
(C5, :func:`taken_keys`) and plans the group with the pure planner (cpc.2);
this module then saves the units as one row of the scratch ``drafts`` table
in ``state_dir/drafts.db`` — kind ``'quarantine'``, never ``library.db``
(PLAN §6.4) — with :func:`save_draft`. The ``drafts`` table has no column
for the draft's description, the keeper's path or the group's reclaimable
bytes, so those preview-time plan values travel in ``request_json`` beside
the validated request: the confirm (slice 3, cpc.8) reads them from there.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Mapping, Sequence

from pydantic import BaseModel, Field
from starlette.datastructures import FormData

from organize_music.db.files_repo import FileRow
from organize_music.ops.plan_quarantine import QuarantineGroup
from organize_music.ops.plan_types import PlannedUnit
from organize_music.paths import path_key

# The scratch ``drafts``-table kind of a quarantine preview (the batches
# kind CHECK already includes 'quarantine', db/drafts_db.py).
KIND = "quarantine"


class QuarantineForm(BaseModel):
    """The validated ``POST /dupes/quarantine`` form (one group per request).

    ``page`` is the ``/dupes`` page the group was chosen on (carried back in
    the validated request); ``keeper`` is the group member the owner keeps
    (a ``file_id``). A structural failure (a non-integer keeper, empty
    fields) is a 422 through the PLAN §8 validation handler.
    """

    page: int = Field(default=1, ge=1)
    hash_kind: str = Field(min_length=1)
    audio_hash: str = Field(min_length=1)
    keeper: int = Field(ge=1)


def form_fields(form: FormData) -> dict[str, str]:
    """The form fields the :class:`QuarantineForm` model validates."""
    return {k: str(form.get(k, "") or "") for k in ("page", "hash_kind", "audio_hash", "keeper")}


# SQLite binds at most 999 parameters on older versions; chunk IN lists so a
# group with hundreds of copies cannot overflow the limit.
_IN_CHUNK = 500
# The members of one group by ``(hash_kind, audio_hash)`` (the files columns
# FileRow projects; the files_hash index serves the filter).
_MEMBERS = (
    "SELECT file_id, path, path_key, last_path, status, kind, size, mtime_ns, "
    "ext, row_version, artist, album, title, track_number, audio_hash, "
    "updated_at FROM files "
    "WHERE kind = 'audio' AND status <> 'gone' AND audio_hash IS NOT NULL "
    "AND hash_kind = ? AND audio_hash = ? ORDER BY path_key, file_id"
)


def _to_member(row: sqlite3.Row) -> FileRow:
    """Map a ``files`` row to a :class:`FileRow` (projected columns, by name)."""
    return FileRow(
        file_id=row["file_id"],
        path=row["path"],
        path_key=row["path_key"],
        last_path=row["last_path"],
        status=row["status"],
        kind=row["kind"],
        size=row["size"],
        mtime_ns=row["mtime_ns"],
        ext=row["ext"],
        row_version=row["row_version"],
        artist=row["artist"],
        album=row["album"],
        title=row["title"],
        track_number=row["track_number"],
        audio_hash=row["audio_hash"],
        updated_at=row["updated_at"],
    )


def load_group(conn: sqlite3.Connection, hash_kind: str, audio_hash: str) -> QuarantineGroup | None:
    """The duplicate group at ``(hash_kind, audio_hash)``, for the planner.

    The group is the group's ``files`` rows (ordered by ``path_key``, like
    :mod:`organize_music.db.dupes_query`) plus its stats (``reclaimable``
    is ``total_size - max(size)``), wrapped in the planner's
    :class:`QuarantineGroup`. ``None`` when no live file carries the hash:
    a group that does not exist (or a single copy) is not quarantinable, so
    the caller answers 422.
    """
    rows = conn.execute(_MEMBERS, (hash_kind, audio_hash)).fetchall()
    if len(rows) < 2:
        return None
    sizes = [row["size"] for row in rows]
    return QuarantineGroup(
        hash_kind=hash_kind,
        audio_hash=audio_hash,
        copies=len(rows),
        total_size=sum(sizes),
        reclaimable=sum(sizes) - max(sizes),
        members=tuple(_to_member(row) for row in rows),
    )


def taken_keys(conn: sqlite3.Connection, group: QuarantineGroup, keeper: int) -> set[str]:
    """The taken quarantine-side collision keys of the planned moves (C5).

    One small query: the live ``files.path_key``s (``status <> 'gone'``)
    colliding with the planned destinations — the non-keeper members' own
    mirrored paths (``dst`` equals ``src`` pre-C5) — excluding the moving
    members themselves: a quarantined file leaves the library (its key is
    yielded on parking), so its own key is not a collision. A remaining hit
    is another live file holding the same exFAT key (a case-only variant),
    whose destination a no-replace move cannot occupy.
    """
    moving = [m for m in group.members if m.file_id != keeper and m.path is not None]
    if not moving:
        return set()
    keys = sorted({path_key(m.path) for m in moving})
    moving_ids = [m.file_id for m in moving]
    taken: set[str] = set()
    for start in range(0, len(keys), _IN_CHUNK):
        marks = ", ".join("?" for _ in keys[start : start + _IN_CHUNK])
        rows = conn.execute(
            f"SELECT path_key FROM files WHERE status <> 'gone' "
            f"AND file_id NOT IN ({', '.join('?' for _ in moving_ids)}) "
            f"AND path_key IN ({marks})",
            [*moving_ids, *keys[start : start + _IN_CHUNK]],
        ).fetchall()
        taken.update(pk for pk in (row["path_key"] for row in rows) if pk is not None)
    return taken


def unit_values(unit: PlannedUnit, row: FileRow) -> dict[str, object]:
    """One unit's stored values: the plan plus the captured preconditions.

    ``expect_path``/``size``/``mtime``/``row_version`` are the member row's
    values at preview time (the confirm job re-checks them at run time); the
    same shape the pattern draft stores, so the confirm's op-row mapping
    reuses it (slice 3).
    """
    return {
        "file_id": unit.file_id,
        "status": unit.status,
        "current": unit.current,
        "proposed": unit.proposed,
        "message": unit.message,
        "steps": [{"kind": step.kind, "params": dict(step.params)} for step in unit.steps],
        "expect_path": row.path,
        "size": row.size,
        "mtime": row.mtime_ns,
        "row_version": row.row_version,
    }


def save_draft(
    dconn: sqlite3.Connection,
    *,
    description: str,
    request: Mapping[str, object],
    units: Sequence[PlannedUnit],
    preconds: Mapping[int, FileRow],
    now: str,
) -> str:
    """Save the preview's units as one ``drafts`` row; return the draft id.

    ``dconn`` is the scratch database: one INSERT with a fresh ``uuid4`` hex
    ``draft_id``, kind ``'quarantine'``, ``request_json`` (the validated
    request plus the preview-time plan values it carries — the keeper's
    path, the group's reclaimable bytes and the description; the table has
    no column for them) and ``units_json``. A failure rolls the
    transaction back.
    """
    draft_id = uuid.uuid4().hex
    request_json = json.dumps({**request, "description": description})
    units_json = json.dumps([unit_values(unit, preconds[unit.file_id]) for unit in units])
    dconn.execute("BEGIN")
    try:
        dconn.execute(
            "INSERT INTO drafts (draft_id, kind, request_json, units_json, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (draft_id, KIND, request_json, units_json, now),
        )
        dconn.commit()
    except BaseException:
        dconn.rollback()
        raise
    return draft_id
