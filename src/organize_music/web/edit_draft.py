"""The edit draft: the request, the planner inputs and the scratch row.

The preview route (edit_preview) validates :class:`EditForm`, plans the rows
with the pure planner (``ops.plan_edit``) and saves them as one ``drafts``
row (kind ``'edit'``, never ``library.db``); plus :func:`taken_keys` and :func:`purge_keys` (§6.9).
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from pydantic import BaseModel, Field

from organize_music import naming_vocab
from organize_music.db.track_rows import TrackRow
from organize_music.models import MISSING, Source
from organize_music.models import Field as MField
from organize_music.ops.plan_edit import RETAG
from organize_music.ops.plan_types import PlannedUnit
from organize_music.paths import path_key

# The scratch ``drafts`` kind of an edit preview.
KIND = "edit"

# The integer fields the planner takes as ints; an empty form value for one
# of them means "clear the field" (None).
_INT_FIELDS = frozenset({"track_number", "disc_number", "year"})


class EditForm(BaseModel):
    """The validated ``POST /batches/edit/preview`` form (slice 1):
    ``snapshot_id`` (uuid4 hex), ``field`` (one of ``ops.plan_edit.EDITABLE``),
    ``value`` the new value as sent (a string; :func:`coerce_value` adapts it);
    empty required fields are a 422.
    """

    snapshot_id: str = Field(min_length=1)
    field: str = Field(min_length=1)
    value: str = ""


def coerce_value(field: str, raw: str) -> str | int | None:
    """The form's value string as the planner's value (raises ``ValueError``);
    empty for an integer field clears it (``None``), non-empty must parse as
    an integer; text fields pass through (the planner re-checks).
    """
    if field not in _INT_FIELDS:
        return raw
    if not raw.strip():
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{field} must be an integer, got {raw!r}") from exc


def _list_folder(keys: set[str], root: Path, folder: str) -> None:
    """Add the exFAT keys of every file in ``folder`` on disk to ``keys``."""
    directory = root / folder if folder else root
    if not directory.is_dir():
        return
    for path in directory.rglob("*"):
        if path.is_file():
            keys.add(path_key(str(path.relative_to(root))))


def taken_keys(
    conn: sqlite3.Connection,
    root: Path,
    rows: Sequence[TrackRow],
    field: str,
    value: str | int | None,
    template: str | None,
    multi: frozenset[tuple[str, str]],
) -> set[str]:
    """The taken exFAT collision keys (C5): every ``files`` key plus, when a
    re-path is planned, a disk listing of the destination's folder (adding
    files the library does not know about; the plain pre-C5 destinations).
    A row re-paths only when already organised (the template renders to its
    current path) and the pattern renders differently with the edited value
    (mirrors ``ops/plan_edit``); a render failure leaves it out.
    """
    keys = {key for (key,) in conn.execute("SELECT path_key FROM files WHERE path_key IS NOT NULL")}
    for row in rows:
        if template is None or row.path is None:
            continue
        try:
            if naming_vocab.render_path(template, row.track, row.path, multi) != row.path:
                continue
            edited = MISSING if value is None else MField(value=value, source=Source.TAG)
            dest = naming_vocab.render_path(
                template, replace(row.track, **{field: edited}), row.path, multi
            )
        except naming_vocab.InvalidTemplate:
            continue
        if dest != row.path:
            _list_folder(keys, root, dest.rpartition("/")[0])
    return keys


def purge_keys(purge_dir: Path) -> set[str]:
    """The purge folder's exFAT keys (§6.9, C5): the parked originals mirror
    the library paths under it. The folder is read, never created."""
    keys: set[str] = set()
    if not purge_dir.is_dir():
        return keys
    for path in purge_dir.rglob("*"):
        if path.is_file():
            keys.add(path_key(str(path.relative_to(purge_dir))))
    return keys


def unit_display(row: TrackRow, unit: PlannedUnit, field: str) -> dict[str, object]:
    """One unit's preview-page display values (the tag and path columns):
    ``old`` the row's current value of ``field`` as a display string (empty
    when absent), ``new`` the planned value (None for an ``unsupported``
    row) or ``old`` echoed for ``unchanged`` rows.
    """
    retag = next((step for step in unit.steps if step.kind == RETAG), None)
    old_value = getattr(row.track, field).value
    if retag is not None:
        new_value = retag.params["after"].get(field)
    elif unit.status == "unchanged":
        new_value = old_value
    else:
        new_value = None
    return {
        "file_id": unit.file_id,
        "status": unit.status,
        "current": unit.current,
        "proposed": unit.proposed,
        "message": unit.message,
        "old": "" if old_value is None else str(old_value),
        "new": None if new_value is None else str(new_value),
    }


def edit_description(field: str, value: str | int | None, count: int) -> str:
    """The batch's description: what the draft does to how many files."""
    noun = "file" if count == 1 else "files"
    if value is None:
        return f"clear {field} on {count} {noun}"
    return f"set {field} to {value} on {count} {noun}"


def unit_values(unit: PlannedUnit, row: TrackRow) -> dict[str, object]:
    """One unit's stored values: the plan plus the captured preconditions
    (``expect_path``/``size``/``mtime``/``row_version`` at preview time,
    re-checked by the confirm job at run time); the same shape the pattern
    draft stores, so the confirm's op-row mapping reuses it (slice 3).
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
    preconds: Mapping[int, TrackRow],
    now: str,
) -> str:
    """Save the preview's units as one ``drafts`` row; return the draft id.
    One INSERT with a fresh ``uuid4`` hex ``draft_id``, kind ``'edit'``,
    ``request_json`` (the validated request plus the description) and
    ``units_json``; a failure rolls the transaction back.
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
