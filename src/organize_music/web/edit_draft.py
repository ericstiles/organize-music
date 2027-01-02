"""The edit draft: the request, the planner inputs and the scratch row.

Slice 2 of 3 of the edit screen (organize_music-mau.19, PLAN §9.3 screen 4):
the preview route (:mod:`~organize_music.web.edit_preview`) validates the
form (:class:`EditForm`), plans the snapshot's rows with the pure planner
(:func:`~organize_music.ops.plan_edit.plan_edit`) and saves the units as
one row of the scratch ``drafts`` table in ``state_dir/drafts.db`` — kind
``'edit'``, never ``library.db`` (PLAN §6.4) — with :func:`save_draft`.
This module also computes the planner's collision inputs: :func:`taken_keys`
(the taken exFAT keys: the database keys plus a disk listing of the re-path
destinations, C5) and :func:`purge_keys` (the purge folder's keys, §6.9).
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
from organize_music.models import MISSING, Field as MField, Source
from organize_music.ops.plan_edit import RETAG
from organize_music.ops.plan_types import PlannedUnit
from organize_music.paths import path_key

# The scratch ``drafts``-table kind of an edit preview (the library and
# scratch ``batches`` kind CHECKs already include 'edit').
KIND = "edit"

# The integer fields the planner takes as ints (its ``_INT_FIELDS``); an
# empty form value for one of them means "clear the field" (None).
_INT_FIELDS = frozenset({"track_number", "disc_number", "year"})


class EditForm(BaseModel):
    """The validated ``POST /batches/edit/preview`` form (slice 1's edit.html).

    ``snapshot_id`` is the selection snapshot (a uuid4 hex string); ``field``
    the editable field (one of ``ops.plan_edit.EDITABLE``); ``value`` the new
    value as the form sent it (a string; :func:`coerce_value` turns it into
    the planner's value). A structural failure (empty fields) is a 422.
    """

    snapshot_id: str = Field(min_length=1)
    field: str = Field(min_length=1)
    value: str = ""


def coerce_value(field: str, raw: str) -> str | int | None:
    """The form's value string as the planner's value (raises ``ValueError``).

    Integer fields: an empty value clears the field (``None``, always valid
    to the planner); a non-empty value must parse as an integer (the planner
    re-checks the range). Text fields pass through as strings (the planner
    re-checks the 255-char limit and control characters).
    """
    if field not in _INT_FIELDS:
        return raw
    if not raw.strip():
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{field} must be an integer, got {raw!r}") from exc


def _repath_dest(
    row: TrackRow, field: str, value: str | int | None, template: str | None,
    multi: frozenset[tuple[str, str]],
) -> str | None:
    """The row's re-path destination (None when the row does not move).

    Mirrors the planner's decision (``ops/plan_edit``): a row re-paths only
    when it is already organised (the template renders to its current path)
    and the pattern renders with the edited value; a render failure (an
    ``invalid`` unit) leaves the row where it is, and an edit the pattern
    does not change the rendered path for makes no move either.
    """
    if template is None or row.path is None:
        return None
    try:
        if naming_vocab.render_path(template, row.track, row.path, multi) != row.path:
            return None
        edited = MISSING if value is None else MField(value=value, source=Source.TAG)
        dest = naming_vocab.render_path(
            template, replace(row.track, **{field: edited}), row.path, multi
        )
    except naming_vocab.InvalidTemplate:
        return None
    return None if dest == row.path else dest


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
    """The taken exFAT collision keys (C5): every ``files`` key plus a disk
    listing of the re-path destinations' folders. The database keys cover
    every recorded file; the listing adds files the library does not know
    about. Only the plain pre-C5 destinations are listed.
    """
    keys = {key for (key,) in conn.execute("SELECT path_key FROM files WHERE path_key IS NOT NULL")}
    for row in rows:
        dest = _repath_dest(row, field, value, template, multi)
        if dest:
            _list_folder(keys, root, dest.rpartition("/")[0])
    return keys


def purge_keys(purge_dir: Path) -> set[str]:
    """The purge folder's exFAT keys (§6.9, C5): the parked originals mirror
    the library paths under it, and the planner resolves the ``-copy-N``
    parked names against this set. The folder is read, never created."""
    keys: set[str] = set()
    if not purge_dir.is_dir():
        return keys
    for path in purge_dir.rglob("*"):
        if path.is_file():
            keys.add(path_key(str(path.relative_to(purge_dir))))
    return keys


def unit_display(row: TrackRow, unit: PlannedUnit, field: str) -> dict[str, object]:
    """One unit's preview-page display values (the tag and path columns).

    ``old`` is the row's current value of ``field`` as a display string
    (empty when absent); ``new`` is the planned value, or None (no planned
    value — an ``unsupported`` row), ``old`` echoed for ``unchanged`` rows.
    """
    retag = next((step for step in unit.steps if step.kind == RETAG), None)
    old_value = getattr(row.track, field).value
    if retag is not None:
        after = retag.params["after"]
        new_value = after[field] if field in after else None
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

    ``dconn`` is the scratch database: one INSERT with a fresh ``uuid4`` hex
    ``draft_id``, kind ``'edit'``, ``request_json`` (the validated request
    plus the description; the table has no column for it) and ``units_json``.
    A failure rolls the transaction back.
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
