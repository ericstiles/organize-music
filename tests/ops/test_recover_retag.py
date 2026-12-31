"""Crash recovery tests for the retag operation (PLAN §6.3, issue organize_music-mau.6).

``recover_retag`` applies the plan's §6.3 recovery table to a non-terminal
retag: P, T and K mean that an entry exists at the op's ``path``, ``tmp``
and ``parked`` names, and every combination maps to exactly one action.
The tests build each table row's disk picture directly (on the real
``build_env`` library from ``test_retag.py``) and assert the row's outcome;
any other combination stops for a human with the disk untouched.  The P5-3
crash matrix (every crash point of ``run_retag``) is extended with
``recover_all`` on a fresh context: the library must stay consistent
(``assert_consistent``) and a second recovery pass must be a no-op.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections import Counter
from pathlib import Path

import pytest
from support.faulty_fs import FaultyFs, SimulatedCrash, count_calls
from support.invariants import assert_consistent

from ops.test_retag import Env, build_env
from organize_music.fsops.protocol import RealFs
from organize_music.ops.move import plan_move_params
from organize_music.ops.oplog_repo import OplogRepo
from organize_music.ops.recover import RecoveryReport, recover_all
from organize_music.ops.recover_retag import recover_retag
from organize_music.ops.retag import run_retag
from organize_music.tags.writer import read_fields, write_fields

AFTER = {"artist": "New Artist"}

_ZERO_REPORT = RecoveryReport(committed=0, failed=0, needs_attention=())


# --------------------------------------------------------------------------- #
# picture helpers: build one §6.3 recovery-table disk picture on a fresh env
# --------------------------------------------------------------------------- #


def _set_op(env: Env, state: str, params: dict[str, object] | None = None) -> None:
    """Set the op's state (and optionally its whole ``params_json``)."""
    sql = "UPDATE operations SET state = ?"
    values: list[object] = [state]
    if params is not None:
        sql += ", params_json = ?"
        values.append(json.dumps(params))
    sql += " WHERE op_id = ?"
    env.conn.execute(sql, (*values, env.op_id))
    env.conn.commit()


def _tmp_params(env: Env, drift: int = 0) -> dict[str, object]:
    """The op's params with the recorded temp size/mtime (plus ``drift``)."""
    op = env.get_op()
    st = (env.work_dir / str(op.params["tmp"])).stat()
    return {**dict(op.params), "tmp_size": st.st_size + drift, "tmp_mtime_ns": st.st_mtime_ns}


def _stage_tmp(env: Env) -> Path:
    """The verified temp: a copy of the original with the new tags written."""
    tmp = env.tmp_path()
    shutil.copyfile(env.root / env.rel, tmp)
    write_fields(tmp, "mp3", AFTER)
    return tmp


def _park_original(env: Env) -> Path:
    """Move the original to its parked place (the purge folder mirrors the path)."""
    parked = env.purge_dir / env.rel
    parked.parent.mkdir(parents=True, exist_ok=True)
    (env.root / env.rel).rename(parked)
    return parked


def _place_path_from_tmp(env: Env) -> None:
    """The swap on disk: the library path holds the temp's bytes and mtime."""
    tmp = env.tmp_path()
    path = env.root / env.rel
    mtime_ns = tmp.stat().st_mtime_ns
    path.write_bytes(tmp.read_bytes())
    os.utime(path, ns=(mtime_ns, mtime_ns))


def _disk_map(env: Env) -> dict[str, bytes | None]:
    """The bytes (or ``None``) at each of the op's three locations."""

    def read(p: Path) -> bytes | None:
        return p.read_bytes() if p.is_file() else None

    return {
        "path": read(env.root / env.rel),
        "tmp": read(env.tmp_path()),
        "parked": read(env.purge_dir / env.rel),
    }


def _build_row1_intent(base: Path) -> Env:
    env = build_env(base, AFTER)
    env.tmp_path().write_bytes(b"partial-temp-bytes")  # the crash landed mid-copy
    _set_op(env, "intent")
    return env


def _build_row1_staged(base: Path, drop_tmp: bool = False) -> Env:
    env = build_env(base, AFTER)
    _stage_tmp(env)
    params = _tmp_params(env)
    if drop_tmp:
        env.tmp_path().unlink()
    _set_op(env, "staged", params)
    return env


def _build_row2(base: Path, state: str) -> Env:
    env = build_env(base, AFTER)
    path = env.root / env.rel
    path.write_bytes(path.read_bytes() + b"MODIFIED")  # size and mtime no longer match
    _set_op(env, state)
    return env


def _build_row3(base: Path, state: str) -> Env:
    """P absent, K present, T present and matching: the park happened, the swap waits."""
    env = build_env(base, AFTER)
    _stage_tmp(env)
    _park_original(env)
    _set_op(env, state, _tmp_params(env))
    return env


def _build_row4(base: Path) -> Env:
    """P absent, K present, T absent: the swap never happened."""
    env = build_env(base, AFTER)
    _stage_tmp(env)
    params = _tmp_params(env)
    env.tmp_path().unlink()
    _park_original(env)
    _set_op(env, "parked", params)
    return env


def _build_row5(base: Path, state: str) -> Env:
    """P present (matching the recorded temp), K present: the swap is on disk."""
    env = build_env(base, AFTER)
    _stage_tmp(env)
    params = _tmp_params(env)
    _park_original(env)
    _place_path_from_tmp(env)
    env.tmp_path().unlink()
    _set_op(env, state, params)
    return env


def _build_other(base: Path, state: str, picture: str) -> Env:
    """An ambiguous combination (the plan's 'any other combination' row)."""
    env = build_env(base, AFTER)
    if picture == "nothing":
        (env.root / env.rel).unlink()
        params = None
    elif picture == "path_and_parked":
        parked = env.purge_dir / env.rel
        parked.parent.mkdir(parents=True, exist_ok=True)
        parked.write_bytes(env.original_bytes)
        _stage_tmp(env)
        params = _tmp_params(env)
    elif picture == "tmp_mismatch":
        _stage_tmp(env)
        _park_original(env)
        params = _tmp_params(env, drift=1)
    elif picture == "path_only":
        params = None  # the file stays at path; nothing is parked or temped
    elif picture == "parked_only":
        _park_original(env)
        params = None
    elif picture == "foreign_at_path":
        _stage_tmp(env)
        _park_original(env)
        path = env.root / env.rel
        path.write_bytes(b"foreign-content-at-the-path")
        os.utime(path, ns=(1, 1))
        params = _tmp_params(env)
    else:
        raise ValueError(f"unknown picture {picture!r}")
    _set_op(env, state, params)
    return env


# --------------------------------------------------------------------------- #
# row 1: intent or staged; P matches the precondition, K absent
# --------------------------------------------------------------------------- #


def _check_row1(env: Env, tmp_was_present: bool) -> None:
    out = recover_retag(env.get_op(), env.ctx(RealFs()))
    assert out.state == "failed"
    assert out.error_code == "INTERRUPTED"
    if tmp_was_present:
        assert not env.tmp_path().exists()
    # The original is untouched; nothing was parked; the row is unchanged.
    assert (env.root / env.rel).read_bytes() == env.original_bytes
    assert not (env.purge_dir / env.rel).exists()
    row = env.row()
    assert int(row["row_version"]) == 1 and row["status"] == "present"


def test_row1_intent(tmp_path: Path) -> None:
    _check_row1(_build_row1_intent(tmp_path), True)


def test_row1_staged(tmp_path: Path) -> None:
    _check_row1(_build_row1_staged(tmp_path), True)


def test_row1_staged_without_temp(tmp_path: Path) -> None:
    _check_row1(_build_row1_staged(tmp_path, drop_tmp=True), False)


# --------------------------------------------------------------------------- #
# row 2: intent or staged; P mismatch
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("state", ["intent", "staged"])
def test_row2_precondition_mismatch_needs_attention(tmp_path: Path, state: str) -> None:
    env = _build_row2(tmp_path, state)
    before = _disk_map(env)
    out = recover_retag(env.get_op(), env.ctx(RealFs()))
    assert out.state == "needs_attention"
    assert out.error_code == "NEEDS_ATTENTION"
    # The disk is untouched: recovery never mutates an ambiguous picture.
    assert (env.root / env.rel).read_bytes() == env.original_bytes + b"MODIFIED"
    assert _disk_map(env) == before
    row = env.row()
    assert int(row["row_version"]) == 1 and row["status"] == "present"


# --------------------------------------------------------------------------- #
# row 3: staged or parked; P absent, K present, T present (tmp size/mtime match)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("state", ["staged", "parked"])
def test_row3_finishes_the_swap_and_commits(tmp_path: Path, state: str) -> None:
    env = _build_row3(tmp_path, state)
    retagged = env.tmp_path().read_bytes()
    out = recover_retag(env.get_op(), env.ctx(RealFs()))
    assert out.state == "committed"
    # The library path holds the re-tagged copy; the original is parked.
    path = env.root / env.rel
    assert path.read_bytes() == retagged
    assert read_fields(path)["artist"] == "New Artist"
    assert (env.purge_dir / env.rel).read_bytes() == env.original_bytes
    st = path.stat()
    row = env.row()
    assert int(row["row_version"]) == 2 and row["status"] == "present"
    assert int(row["size"]) == st.st_size and int(row["mtime_ns"]) == st.st_mtime_ns
    assert row["artist"] == "New Artist" and row["artist_src"] == "tag"
    assert not env.tmp_path().exists()


# --------------------------------------------------------------------------- #
# row 4: parked; P absent, K present, T absent -- roll the original back
# --------------------------------------------------------------------------- #


def test_row4_rolls_back_parked_original(tmp_path: Path) -> None:
    env = _build_row4(tmp_path)
    out = recover_retag(env.get_op(), env.ctx(RealFs()))
    assert out.state == "failed"
    assert out.error_code == "INTERRUPTED"
    # The original is back at its library path; nothing is parked or temped.
    assert (env.root / env.rel).read_bytes() == env.original_bytes
    assert not (env.purge_dir / env.rel).exists()
    assert not env.tmp_path().exists()
    row = env.row()
    assert int(row["row_version"]) == 1 and row["status"] == "present"


# --------------------------------------------------------------------------- #
# row 5: parked or applied; P present (matches tmp), K present -- commit
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("state", ["parked", "applied"])
def test_row5_swap_on_disk_commits(tmp_path: Path, state: str) -> None:
    env = _build_row5(tmp_path, state)
    retagged = (env.root / env.rel).read_bytes()
    out = recover_retag(env.get_op(), env.ctx(RealFs()))
    assert out.state == "committed"
    path = env.root / env.rel
    assert path.read_bytes() == retagged
    assert read_fields(path)["artist"] == "New Artist"
    assert (env.purge_dir / env.rel).read_bytes() == env.original_bytes
    st = path.stat()
    row = env.row()
    assert int(row["row_version"]) == 2 and row["status"] == "present"
    assert int(row["size"]) == st.st_size and int(row["mtime_ns"]) == st.st_mtime_ns
    assert row["artist"] == "New Artist" and row["artist_src"] == "tag"
    assert not env.tmp_path().exists()


# --------------------------------------------------------------------------- #
# row 6: any other combination -- needs_attention, the disk untouched
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("state", "picture"),
    [
        # intent: the finish (row 3) only applies from 'staged' onward.
        ("intent", "parked_only"),
        ("intent", "nothing"),
        # staged: two entries at once, a mismatched temp, or nothing at all.
        ("staged", "path_and_parked"),
        ("staged", "tmp_mismatch"),
        ("staged", "nothing"),
        # parked: no parked entry, nothing at all, or a mismatched temp.
        ("parked", "path_only"),
        ("parked", "nothing"),
        ("parked", "tmp_mismatch"),
        # applied: the file is gone, something else is at path, or nothing.
        ("applied", "parked_only"),
        ("applied", "foreign_at_path"),
        ("applied", "nothing"),
    ],
)
def test_row6_any_other_combination_needs_attention(
    tmp_path: Path, state: str, picture: str
) -> None:
    env = _build_other(tmp_path, state, picture)
    before = _disk_map(env)
    out = recover_retag(env.get_op(), env.ctx(RealFs()))
    assert out.state == "needs_attention", (state, picture, out.state)
    assert out.error_code == "NEEDS_ATTENTION"
    # Recovery never mutates an ambiguous picture.
    assert _disk_map(env) == before, (state, picture)
    row = env.row()
    assert int(row["row_version"]) == 1 and row["status"] == "present"


# --------------------------------------------------------------------------- #
# planned and terminal ops
# --------------------------------------------------------------------------- #


def test_recover_a_planned_op_reruns_the_retag(tmp_path: Path) -> None:
    """A planned retag never touched the disk; recovery re-runs it (retryable)."""
    env = build_env(tmp_path, AFTER)
    out = recover_retag(env.get_op(), env.ctx(RealFs()))
    assert out.state == "committed"
    assert read_fields(env.root / env.rel)["artist"] == "New Artist"
    assert int(env.row()["row_version"]) == 2


def test_recover_a_planned_op_whose_source_changed_fails_precondition(tmp_path: Path) -> None:
    env = build_env(tmp_path, AFTER)
    path = env.root / env.rel
    path.write_bytes(path.read_bytes() + b"MODIFIED")
    out = recover_retag(env.get_op(), env.ctx(RealFs()))
    assert out.state == "failed"
    assert out.error_code == "PRECONDITION_FAILED"
    # The row is flagged 'changed'; the file is not touched, nothing parked.
    assert env.row()["status"] == "changed"
    assert (env.root / env.rel).read_bytes() == env.original_bytes + b"MODIFIED"
    assert not (env.purge_dir / env.rel).exists()
    assert not env.tmp_path().exists()


@pytest.mark.parametrize("state", ["committed", "failed", "skipped", "needs_attention"])
def test_recover_a_terminal_op_is_a_noop(tmp_path: Path, state: str) -> None:
    env = build_env(tmp_path, AFTER)
    _set_op(env, state)
    before = _disk_map(env)
    out = recover_retag(env.get_op(), env.ctx(RealFs()))
    assert out.state == state
    assert env.get_op().state == state
    assert _disk_map(env) == before  # the disk was not touched


def test_recover_retag_rejects_a_non_retag_op(tmp_path: Path) -> None:
    """A move op passed to recover_retag is refused (mirrors recover_move)."""
    env = build_env(tmp_path, AFTER)
    repo = OplogRepo(env.conn, mirror=lambda r: None, clock=lambda: "2026-03-01T00:00:00Z")
    move_id = repo.add_op(
        repo.create_batch("rename", "move", "{}"),
        env.file_id,
        unit_seq=1,
        step_seq=0,
        kind="move",
        expect=(env.rel, env.size, env.mtime_ns, 1),
        params=plan_move_params(env.rel, "a/moved.mp3", "1"),
    )
    env.conn.execute("UPDATE operations SET state = 'intent' WHERE op_id = ?", (move_id,))
    env.conn.commit()
    with pytest.raises(ValueError, match="move"):
        recover_retag(repo.get(move_id), env.ctx(RealFs()))


# --------------------------------------------------------------------------- #
# dispatcher registration: recover_all drives a retag through recover_retag
# --------------------------------------------------------------------------- #


def test_recover_all_dispatches_retag_rollback(tmp_path: Path) -> None:
    """The row-4 picture goes through the dispatcher and is rolled back, not left in
    ``needs_attention`` (the pre-phase-5 ``no recovery registered`` outcome)."""
    env = _build_row4(tmp_path)
    report = recover_all(env.ctx(RealFs()))
    assert report == RecoveryReport(committed=0, failed=1, needs_attention=())
    row = env.conn.execute(
        "SELECT state, error_code FROM operations WHERE op_id = ?", (env.op_id,)
    ).fetchone()
    assert (row["state"], row["error_code"]) == ("failed", "INTERRUPTED")
    assert (env.root / env.rel).read_bytes() == env.original_bytes


def test_recover_all_dispatches_retag_commit(tmp_path: Path) -> None:
    """The row-3 picture goes through the dispatcher and commits."""
    env = _build_row3(tmp_path, "parked")
    report = recover_all(env.ctx(RealFs()))
    assert report == RecoveryReport(committed=1, failed=0, needs_attention=())


# --------------------------------------------------------------------------- #
# idempotency: a second recovery call is a no-op for every row outcome
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "builder",
    [
        _build_row1_intent,
        _build_row1_staged,
        lambda base: _build_row2(base, "staged"),
        lambda base: _build_row3(base, "staged"),
        lambda base: _build_row3(base, "parked"),
        _build_row4,
        lambda base: _build_row5(base, "parked"),
        lambda base: _build_row5(base, "applied"),
        lambda base: _build_other(base, "staged", "path_and_parked"),
    ],
)
def test_a_second_recover_call_is_a_noop(tmp_path: Path, builder: object) -> None:
    env = builder(tmp_path)  # type: ignore[operator]
    first = recover_retag(env.get_op(), env.ctx(RealFs()))  # type: ignore[attr-defined]
    n_ops = env.conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0]  # type: ignore[attr-defined]
    snap = _disk_map(env)  # type: ignore[arg-type]
    second = recover_retag(env.get_op(), env.ctx(RealFs()))  # type: ignore[attr-defined]
    assert second.state == first.state
    assert env.conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == n_ops  # type: ignore[attr-defined]
    assert _disk_map(env) == snap  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# the P5-3 crash matrix extended: crash run_retag at every point, then
# recover_all on a fresh context; the library must stay consistent and a
# second recovery pass must be a no-op
# --------------------------------------------------------------------------- #


def _retag_crash_points(env: Env) -> list[tuple[int, str]]:
    n = count_calls(lambda fs: run_retag(env.get_op(), env.ctx(fs)), RealFs())
    assert n > 0, "the retag must make at least one fs call"
    return [(crash_at, when) for crash_at in range(1, n + 1) for when in ("before", "after")]


def _db_snapshot(env: Env) -> tuple[tuple[object, ...], tuple[object, ...]]:
    """The op row and the files row, as stable tuples (no timestamps)."""
    op = env.conn.execute(
        "SELECT state, params_json, error_code, error_detail FROM operations WHERE op_id = ?",
        (env.op_id,),
    ).fetchone()
    file = env.conn.execute(
        "SELECT path, size, mtime_ns, row_version, status FROM files WHERE file_id = ?",
        (env.file_id,),
    ).fetchone()
    return (
        (op["state"], op["params_json"], op["error_code"], op["error_detail"] or ""),
        (file["path"], file["size"], file["mtime_ns"], file["row_version"], file["status"]),
    )


def _disk_snapshot(env: Env) -> list[tuple[str, int, int]]:
    """(relative path, size, mtime_ns) of every file under root, purge and work."""
    out: list[tuple[str, int, int]] = []
    for base in (env.root, env.purge_dir, env.work_dir):
        for directory, _dirs, files in os.walk(base):
            for name in files:
                p = Path(directory) / name
                st = p.stat()
                out.append((str(p.relative_to(base)), st.st_size, st.st_mtime_ns))
    out.sort()
    return out


def test_retag_crash_matrix_settles_under_recover_all(tmp_path: Path) -> None:
    """Crash ``run_retag`` at every fs call, before and after; a simulated restart
    (``recover_all`` on a fresh context) must settle every op, keep the library
    consistent, and a second recovery pass must be a no-op."""
    measure = build_env(tmp_path / "measure", AFTER)
    points = _retag_crash_points(measure)
    original = Counter({hashlib.sha256(measure.original_bytes).hexdigest(): 1})

    for crash_at, when in points:
        env = build_env(tmp_path / f"crash-{crash_at}-{when}", AFTER)
        assert env.original_bytes == measure.original_bytes  # the fixture is deterministic
        fault = FaultyFs(RealFs(), crash_at=crash_at, when=when)
        try:
            run_retag(env.get_op(), env.ctx(fault))
        except SimulatedCrash:
            pass
        except Exception:  # noqa: BLE001 - a non-crash error means a real bug
            raise
        # A simulated restart: a fresh context against the real filesystem.
        report = recover_all(env.ctx(RealFs()))
        state = env.get_op().state
        # A crash before the intent transition leaves the op 'planned', which
        # recover_all intentionally leaves alone (pinned in test_recover.py);
        # nothing may be left in flight.
        assert state in {"planned", "committed", "failed", "needs_attention"}, (
            crash_at,
            when,
            state,
        )
        assert report == RecoveryReport(
            committed=1 if state == "committed" else 0,
            failed=1 if state == "failed" else 0,
            needs_attention=(env.op_id,) if state == "needs_attention" else (),
        )
        assert_consistent(
            env.root,
            env.conn,
            extra_dirs=[env.purge_dir, env.work_dir / "tmp"],
            original=original,
        )
        # Recovery twice is a no-op: the same rows and the same disk.
        db_snap = _db_snapshot(env)
        disk_snap = _disk_snapshot(env)
        again = recover_all(env.ctx(RealFs()))
        assert again == _ZERO_REPORT, (crash_at, when)
        assert _db_snapshot(env) == db_snap, (crash_at, when)
        assert _disk_snapshot(env) == disk_snap, (crash_at, when)
