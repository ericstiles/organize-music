"""Torn-recovery crash matrix for ``recover_retag`` (issue organize_music-9ix).

The shipped extended crash matrix (``test_recover_retag.py``) injects every
crash into ``run_retag`` and then recovers on a clean ``RealFs``; a crash
*inside* ``recover_retag`` itself -- a torn recovery, mid-``discard_temp``,
or between the swap/roll-back rename and the durable transition -- was
probed safe in the mau.7 review (``docs/reviews/organize_music-mau.7.md``,
F-1: all 58 points settle safely) but never committed as a test.  These
tests commit that sweep, mirroring ``test_recover_torn.py`` (the move twin
from organize_music-6yg): for every fs call of the recovery pass, ``before``
and ``after``, a second clean ``recover_retag`` must drive the op to a
terminal state, the library must stay consistent (``assert_consistent``),
and a further recovery call must be a no-op.

Pictures swept (the fs calls of ``_recover_active``: the three
``entry_exists`` probes plus the row's own disk actions):

* row 1, ``_row1_discard_and_fail``: the probes plus ``discard_temp`` (4
  calls with the temp; the ``drop_tmp`` variant is the 3-call read-only
  picture);
* row 3, ``_row3_finish_swap``: the probes plus ``rename_noreplace`` and
  ``fsync_dir`` (5 calls, from ``staged`` and from ``parked``);
* row 4, ``_row4_roll_back``: the probes plus ``rename_noreplace`` and
  ``fsync_dir`` (5 calls);
* row 5, ``_row5_commit``: the probes only (3 calls, from ``parked`` and
  from ``applied``) -- read-only.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import pytest
from support.faulty_fs import FaultyFs, SimulatedCrash, count_calls
from support.invariants import assert_consistent

from ops.test_recover_retag import (
    Env,
    _build_row1_intent,
    _build_row1_staged,
    _build_row3,
    _build_row4,
    _build_row5,
    _db_snapshot,
    _disk_map,
    _disk_snapshot,
)
from organize_music.fsops.protocol import RealFs
from organize_music.ops.recover_retag import recover_retag
from organize_music.tags.writer import read_fields

# One row picture per call to a fresh base tree (the measure env and each
# crashed env are built on separate trees, as the shipped matrix does).
_Builder = Callable[[Path], Env]


# --------------------------------------------------------------------------- #
# sweep harness (the move twin's pattern, pointed at ``recover_retag``)
# --------------------------------------------------------------------------- #


def _original(env: Env) -> Counter[str]:
    """The one sha256 of the original bytes: assert_consistent's ``original``."""
    return Counter({hashlib.sha256(env.original_bytes).hexdigest(): 1})


def _consistent(env: Env) -> None:
    """The library is consistent over root + purge + the scratch ``tmp/``."""
    assert_consistent(
        env.root,
        env.conn,
        extra_dirs=[env.purge_dir, env.work_dir / "tmp"],
        original=_original(env),
    )


def _torn_points_for(builder: _Builder, base: Path) -> list[tuple[int, str]]:
    """Every fs call of one clean recovery pass, as before/after crash points.

    The pass is measured on its own tree: ``count_calls`` drives it to its
    terminal end, consuming that env, exactly as the shipped matrix does.
    """
    measure = builder(base / "measure")
    n = count_calls(lambda fs: recover_retag(measure.get_op(), measure.ctx(fs)), RealFs())
    assert n > 0, "the recovery pass must make at least one fs call"
    return [(crash_at, when) for crash_at in range(1, n + 1) for when in ("before", "after")]


def _sweep(
    tmp_path: Path,
    builder: _Builder,
    points: list[tuple[int, str]],
    check_settled: Callable[[Env, int, str, dict[str, bytes | None]], None],
) -> None:
    """Crash the recovery pass at every point, then settle and verify.

    For each crash point a fresh env is built, ``recover_retag`` runs under a
    ``FaultyFs`` that raises ``SimulatedCrash`` at that call (``before``: the
    disk action is skipped; ``after``: the disk action is done but the
    durable write is not), and a second clean ``recover_retag`` on a fresh
    context must settle the picture.  ``check_settled`` then asserts the
    terminal state, consistency and the idempotent third call, given the
    picture the crash itself left on disk (``_disk_map``: the bytes or
    ``None`` at the op's path, tmp and parked names) -- the settling second
    pass changes the disk, so only this pre-settle picture distinguishes,
    e.g., the row-4 points where the rollback rename persisted.
    """
    for crash_at, when in points:
        env = builder(tmp_path / f"crash-{crash_at}-{when}")
        fault = FaultyFs(RealFs(), crash_at=crash_at, when=when)
        try:
            recover_retag(env.get_op(), env.ctx(fault))
        except SimulatedCrash:
            pass
        except Exception:  # noqa: BLE001 - a non-crash error means a real bug
            raise
        picture = _disk_map(env)
        # A second, clean recovery on a fresh context against the real fs.
        recover_retag(env.get_op(), env.ctx(RealFs()))
        check_settled(env, crash_at, when, picture)


def _assert_idempotent_third_call(env: Env, crash_at: int, when: str) -> str:
    """A third recovery call must be a no-op; returns the settled state."""
    state = env.get_op().state
    n_ops = env.conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0]
    db_snap = _db_snapshot(env)
    disk_snap = _disk_snapshot(env)
    recover_retag(env.get_op(), env.ctx(RealFs()))
    assert env.get_op().state == state, (crash_at, when, env.get_op().state, state)
    assert env.conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == n_ops, (
        crash_at,
        when,
    )  # no second transition
    assert _db_snapshot(env) == db_snap, (crash_at, when)
    assert _disk_snapshot(env) == disk_snap, (crash_at, when)  # and the disk was untouched
    return state


# --------------------------------------------------------------------------- #
# torn recovery, one test per disk picture
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("state", "drop_tmp"),
    [("intent", False), ("staged", False), ("staged", True)],
)
def test_row1_torn_settles_failed(tmp_path: Path, state: str, drop_tmp: bool) -> None:
    """Row 1 (P matches the precondition, K absent): crash the recovery at every
    fs call, before and after; a second clean pass discards the temp and fails
    the op, the original untouched.  ``drop_tmp=True`` is the 3-call read-only
    variant (staged, no temp left).
    """

    def builder(base: Path) -> Env:
        if state == "intent":
            return _build_row1_intent(base)
        return _build_row1_staged(base, drop_tmp=drop_tmp)

    points = _torn_points_for(builder, tmp_path)

    def check_settled(env: Env, crash_at: int, when: str, picture: dict[str, bytes | None]) -> None:
        op = env.get_op()
        assert op.state == "failed", (crash_at, when, op.state)
        assert op.error_code == "INTERRUPTED", (crash_at, when)
        # The original is untouched; nothing was parked; no temp is left.
        assert (env.root / env.rel).read_bytes() == env.original_bytes, (crash_at, when)
        assert not (env.purge_dir / env.rel).exists(), (crash_at, when)
        assert not env.tmp_path().exists(), (crash_at, when)
        _consistent(env)
        assert _assert_idempotent_third_call(env, crash_at, when) == "failed"
        _consistent(env)

    _sweep(tmp_path, builder, points, check_settled)


@pytest.mark.parametrize("state", ["staged", "parked"])
def test_row3_torn_settles_committed(tmp_path: Path, state: str) -> None:
    """Row 3 (P absent, K present, T matching): crash the finish-the-swap pass
    at every fs call, before and after; a second clean pass commits the op.
    """

    def builder(base: Path) -> Env:
        return _build_row3(base, state)

    points = _torn_points_for(builder, tmp_path)

    def check_settled(env: Env, crash_at: int, when: str, picture: dict[str, bytes | None]) -> None:
        assert env.get_op().state == "committed", (crash_at, when, env.get_op().state)
        # The library path holds the re-tagged copy; the original is parked.
        assert read_fields(env.root / env.rel)["artist"] == "New Artist", (crash_at, when)
        assert (env.purge_dir / env.rel).read_bytes() == env.original_bytes, (crash_at, when)
        assert not env.tmp_path().exists(), (crash_at, when)
        _consistent(env)
        assert _assert_idempotent_third_call(env, crash_at, when) == "committed"
        _consistent(env)

    _sweep(tmp_path, builder, points, check_settled)


def test_row4_torn_settles(tmp_path: Path) -> None:
    """Row 4 (P absent, K present, T absent): crash the roll-back pass at every
    fs call, before and after; a second clean pass restores the original and
    fails the op -- unless the rollback rename persisted without the ``failed``
    transition committing (the mau.7 probe points 4/after, 5/before, 5/after),
    where the op settles to ``needs_attention`` and the disk is left for a
    human, exactly as the probe reports.
    """
    points = _torn_points_for(_build_row4, tmp_path)

    def check_settled(env: Env, crash_at: int, when: str, picture: dict[str, bytes | None]) -> None:
        # The ``failed`` transition is a DB write, so it never survives the
        # crash: the rollback rename persisted exactly when the post-crash
        # picture has the original back at its path with nothing parked (the
        # mau.7 probe points 4/after, 5/before, 5/after) -- and only those
        # settle to ``needs_attention``.
        restored = picture["path"] == env.original_bytes and picture["parked"] is None
        expected = "needs_attention" if restored else "failed"
        op = env.get_op()
        assert op.state == expected, (crash_at, when, op.state, expected)
        assert op.error_code == ("NEEDS_ATTENTION" if restored else "INTERRUPTED"), (
            crash_at,
            when,
        )
        # After settling the original sits at exactly one of {path, parked};
        # no temp is left.
        path, parked = env.root / env.rel, env.purge_dir / env.rel
        assert bool(path.is_file()) + bool(parked.is_file()) == 1, (crash_at, when)
        assert not env.tmp_path().exists(), (crash_at, when)
        _consistent(env)
        assert _assert_idempotent_third_call(env, crash_at, when) == expected
        _consistent(env)

    _sweep(tmp_path, _build_row4, points, check_settled)


@pytest.mark.parametrize("state", ["parked", "applied"])
def test_row5_torn_settles_committed(tmp_path: Path, state: str) -> None:
    """Row 5 (P present and matching, K present): the pass is probes-only (3
    fs calls); crash each, and a second clean pass commits the op.
    """

    def builder(base: Path) -> Env:
        return _build_row5(base, state)

    points = _torn_points_for(builder, tmp_path)

    def check_settled(env: Env, crash_at: int, when: str, picture: dict[str, bytes | None]) -> None:
        assert env.get_op().state == "committed", (crash_at, when, env.get_op().state)
        # The library path holds the re-tagged copy; the original is parked.
        assert read_fields(env.root / env.rel)["artist"] == "New Artist", (crash_at, when)
        assert (env.purge_dir / env.rel).read_bytes() == env.original_bytes, (crash_at, when)
        assert not env.tmp_path().exists(), (crash_at, when)
        _consistent(env)
        assert _assert_idempotent_third_call(env, crash_at, when) == "committed"
        _consistent(env)

    _sweep(tmp_path, builder, points, check_settled)
