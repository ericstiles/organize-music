"""Tests for web/rename_draft_rows.py (issue organize_music-dnl.14.2).

The confirm (P4-6 part 2) turns a saved pattern draft (the scratch
``drafts`` row: a uuid ``draft_id`` plus ``units_json``) into the scratch
``batches`` and ``operations`` rows the batch handler
(:mod:`~organize_music.ops.batch_handler`) reads by integer ``batch_id``.
This module holds the writer: the pure units-to-rows mapping
(:func:`rows_for`, one row per step of every ``'ok'``/``'renamed_copy'``
unit, in list order) and the one transaction that writes them with an
explicit ``batch_id`` and deletes the consumed ``drafts`` row
(:func:`write_rows`).
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path

import pytest

from organize_music.db import drafts_db
from organize_music.web import drafts as web_drafts
from organize_music.web import rename_draft_rows as rdr

NOW = "2026-02-01T00:00:00Z"


def _db(tmp_path: Path) -> sqlite3.Connection:
    """The scratch database with all four tables (drafts plus the
    batches/operations mirror)."""
    conn = web_drafts.open_drafts(tmp_path)  # takes the state dir
    drafts_db.open_drafts(tmp_path / drafts_db.NAME)  # idempotent: adds selections and drafts
    return conn


def _unit(
    file_id: int,
    status: str,
    current: str,
    proposed: str | None,
    steps: list[dict[str, object]] | None = None,
    *,
    size: int = 3,
    mtime: int = 123,
    row_version: int = 1,
    message: str = "",
) -> dict[str, object]:
    """One ``units_json`` entry, the shape
    ``rename_preview_store.save_batch_draft`` stores."""
    return {
        "file_id": file_id,
        "status": status,
        "current": current,
        "proposed": proposed,
        "message": message,
        "steps": steps or [],
        "expect_path": current,
        "size": size,
        "mtime": mtime,
        "row_version": row_version,
    }


def _move_step(src: str, dst: str, kind: str = "move") -> dict[str, object]:
    return {"kind": kind, "params": {"src": src, "dst": dst, "via": None}}


def _save_drafts_row(dconn: sqlite3.Connection, draft_id: str | None = None) -> str:
    draft_id = draft_id or uuid.uuid4().hex
    dconn.execute(
        "INSERT INTO drafts (draft_id, kind, request_json, units_json, created_at) "
        "VALUES (?, 'pattern', ?, '[]', ?)",
        (draft_id, "{}", NOW),
    )
    dconn.commit()
    return draft_id


# --- the pure units-to-rows mapping -----------------------------------------


def test_rows_for_returns_one_row_per_step_of_op_units() -> None:
    units = [
        _unit(1, "ok", "a/one.mp3", "b/one.mp3", [_move_step("a/one.mp3", "b/one.mp3")]),
        _unit(
            2,
            "renamed_copy",
            "a/two.mp3",
            "b/two-copy-1.mp3",
            [_move_step("a/two.mp3", "b/two-copy-1.mp3")],
        ),
    ]
    rows = rdr.rows_for(units)
    assert [row[0] for row in rows] == [1, 2]  # file_id per unit
    assert [(row[1], row[2]) for row in rows] == [(0, 0), (1, 0)]  # (unit_seq, step_seq)
    assert [row[3] for row in rows] == ["move", "move"]


def test_op_row_carries_expect_tuple_and_params_json() -> None:
    unit = _unit(
        7,
        "ok",
        "a/x.mp3",
        "b/y.mp3",
        [_move_step("a/x.mp3", "b/y.mp3")],
        size=55,
        mtime=999,
        row_version=4,
    )
    (row,) = rdr.rows_for([unit])
    (
        file_id,
        unit_seq,
        step_seq,
        kind,
        expect_path,
        expect_size,
        expect_mtime_ns,
        expect_row_version,
        params_json,
    ) = row
    assert (file_id, unit_seq, step_seq, kind) == (7, 0, 0, "move")
    assert (expect_path, expect_size, expect_mtime_ns, expect_row_version) == (
        "a/x.mp3",
        55,
        999,
        4,
    )
    assert json.loads(params_json) == {"src": "a/x.mp3", "dst": "b/y.mp3", "via": None}


def test_rows_for_numbers_units_by_list_position() -> None:
    """Skipped units still take their position: the second ``'ok'`` unit is
    ``unit_seq 2`` (the ``'unchanged'`` unit at position 1 gets no rows)."""
    units = [
        _unit(1, "ok", "a/1.mp3", "b/1.mp3", [_move_step("a/1.mp3", "b/1.mp3")]),
        _unit(2, "unchanged", "a/2.mp3", "a/2.mp3"),
        _unit(3, "ok", "a/3.mp3", "b/3.mp3", [_move_step("a/3.mp3", "b/3.mp3")]),
    ]
    rows = rdr.rows_for(units)
    assert [(row[0], row[1]) for row in rows] == [(1, 0), (3, 2)]


@pytest.mark.parametrize("status", ["unchanged", "invalid", "unsupported"])
def test_skipped_statuses_produce_no_rows(status: str) -> None:
    """The preview's non-moving statuses contribute no operations rows (a
    step, when present in corrupted data, must not leak through)."""
    unit = _unit(9, status, "a/9.mp3", "a/9.mp3", [_move_step("a/9.mp3", "b/9.mp3")])
    assert rdr.rows_for([unit]) == []


def test_rows_for_multi_step_unit_numbers_the_steps() -> None:
    unit = _unit(
        5,
        "ok",
        "a/5.mp3",
        "b/5.mp3",
        [_move_step("a/5.mp3", "b/5.mp3", kind="retag"), _move_step("a/5.mp3", "b/5.mp3")],
    )
    rows = rdr.rows_for([unit])
    assert [(row[2], row[3]) for row in rows] == [(0, "retag"), (1, "move")]  # (step_seq, kind)


def test_rows_for_empty_units_is_empty() -> None:
    assert rdr.rows_for([]) == []


# --- the description ---------------------------------------------------------


@pytest.mark.parametrize(
    ("request_json", "expected"),
    [
        ('{"template": "{artist}/{album}", "overrides": {}}', "rename by pattern {artist}/{album}"),
        ('{"template": "   "}', "rename by pattern"),
        ("{}", "rename by pattern"),
        (None, "rename by pattern"),
        ("not-json", "rename by pattern"),
        ("[1, 2]", "rename by pattern"),
    ],
)
def test_description_for(request_json: str | None, expected: str) -> None:
    assert rdr.description_for(request_json) == expected


# --- the writer (one transaction) --------------------------------------------


def test_write_rows_writes_batch_ops_and_deletes_the_drafts_row(tmp_path: Path) -> None:
    dconn = _db(tmp_path)
    draft_id = _save_drafts_row(dconn)
    units = [
        _unit(1, "ok", "a/one.mp3", "b/one.mp3", [_move_step("a/one.mp3", "b/one.mp3")]),
        _unit(2, "unchanged", "a/two.mp3", "a/two.mp3"),
    ]
    rdr.write_rows(
        dconn,
        batch_id=42,
        draft_id=draft_id,
        description="rename by pattern {artist}/{album}",
        request_json='{"template": "{artist}/{album}"}',
        units=units,
        now=NOW,
    )
    batch = dconn.execute("SELECT * FROM batches WHERE batch_id = ?", (42,)).fetchone()
    assert batch is not None
    assert (batch["kind"], batch["state"]) == ("rename", "draft")
    assert batch["description"] == "rename by pattern {artist}/{album}"
    assert batch["request_json"] == '{"template": "{artist}/{album}"}'
    assert batch["created_at"] == NOW
    ops = dconn.execute(
        "SELECT file_id, unit_seq, step_seq, kind, state FROM operations "
        "WHERE batch_id = ? ORDER BY unit_seq, step_seq",
        (42,),
    ).fetchall()
    assert [
        (op["file_id"], op["unit_seq"], op["step_seq"], op["kind"], op["state"]) for op in ops
    ] == [(1, 0, 0, "move", "planned")]  # the 'unchanged' unit produced no rows
    assert dconn.execute("SELECT 1 FROM drafts WHERE draft_id = ?", (draft_id,)).fetchone() is None
    # The explicit id advanced the sequence: the next auto id is past it.
    cur = dconn.execute(
        "INSERT INTO batches (kind, state, description, request_json, created_at) "
        "VALUES ('rename', 'draft', 'x', '{}', ?)",
        (NOW,),
    )
    assert int(cur.lastrowid) == 43


def test_write_rows_rolls_back_on_a_check_violation(tmp_path: Path) -> None:
    dconn = _db(tmp_path)
    draft_id = _save_drafts_row(dconn)
    unit = _unit(
        1, "ok", "a/one.mp3", "b/one.mp3", [_move_step("a/one.mp3", "b/one.mp3", kind="bogus")]
    )
    with pytest.raises(sqlite3.IntegrityError):
        rdr.write_rows(
            dconn,
            batch_id=7,
            draft_id=draft_id,
            description="d",
            request_json="{}",
            units=[unit],
            now=NOW,
        )
    # Nothing half-written: the batch row is absent...
    assert dconn.execute("SELECT 1 FROM batches WHERE batch_id = ?", (7,)).fetchone() is None
    assert dconn.execute("SELECT 1 FROM operations WHERE batch_id = ?", (7,)).fetchone() is None
    # ...and the consumed drafts row was restored by the rollback, so the
    # draft can be confirmed again.
    assert (
        dconn.execute("SELECT 1 FROM drafts WHERE draft_id = ?", (draft_id,)).fetchone() is not None
    )


def test_delete_rows_removes_the_batch_and_its_ops(tmp_path: Path) -> None:
    dconn = _db(tmp_path)
    _save_drafts_row(dconn)
    units = [
        _unit(1, "ok", "a/one.mp3", "b/one.mp3", [_move_step("a/one.mp3", "b/one.mp3")]),
        _unit(2, "ok", "a/two.mp3", "b/two.mp3", [_move_step("a/two.mp3", "b/two.mp3")]),
    ]
    rdr.write_rows(
        dconn, batch_id=8, draft_id="x", description="d", request_json="{}", units=units, now=NOW
    )
    rdr.delete_rows(dconn, 8)
    assert dconn.execute("SELECT 1 FROM batches WHERE batch_id = ?", (8,)).fetchone() is None
    assert dconn.execute("SELECT 1 FROM operations WHERE batch_id = ?", (8,)).fetchone() is None
    # Deleting an absent id is a no-op.
    rdr.delete_rows(dconn, 8)


def test_write_rows_with_no_op_units_writes_the_batch_row_alone(tmp_path: Path) -> None:
    dconn = _db(tmp_path)
    draft_id = _save_drafts_row(dconn)
    units = [
        _unit(1, "unchanged", "a/one.mp3", "a/one.mp3"),
        _unit(2, "invalid", "a/two.mp3", None),
    ]
    rdr.write_rows(
        dconn,
        batch_id=9,
        draft_id=draft_id,
        description="d",
        request_json="{}",
        units=units,
        now=NOW,
    )
    assert dconn.execute("SELECT 1 FROM batches WHERE batch_id = ?", (9,)).fetchone() is not None
    assert (
        dconn.execute("SELECT COUNT(*) FROM operations WHERE batch_id = ?", (9,)).fetchone()[0] == 0
    )
    assert dconn.execute("SELECT 1 FROM drafts WHERE draft_id = ?", (draft_id,)).fetchone() is None
