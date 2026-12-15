"""Torn-recovery crash matrix for ``recover_move`` (issue organize_music-6yg).

The shipped extended crash matrix (``test_recover_move.py``) injects every
crash into ``run_move`` and then recovers on a clean ``RealFs``.  A crash
*inside* ``recover_move`` itself -- a torn recovery, between the via-to-dst
rename and the ``applied`` transition, or mid-rmdir-walk -- was probed safe
in the b8p.25 review (``docs/reviews/organize_music-b8p.25.md``, F-1) but
never committed as a test.  These tests commit that sweep: for every fs call
of the recovery pass, ``before`` and ``after``, a second clean
``recover_move`` must drive the op to a terminal state, the library must
stay consistent (``assert_consistent``), and a further recovery call must
be a no-op.

Pictures swept (the disk-change paths of ``_recover_active``):

* row 2, ``_via_only``: three ``entry_exists`` probes plus
  ``rename_noreplace`` and ``fsync_dir`` (5 fs calls);
* row 1, ``_clean_created_dirs``: two probes plus an ``rmdir_if_empty``
  walk with two nested created folders (4 fs calls, more than one walk
  step);
* row 3, ``_dst_only``: two ``entry_exists`` probes -- the verify and
  commit make no fs calls, so the picture is read-only (4 crash points).
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from support.faulty_fs import FaultyFs, SimulatedCrash, count_calls
from support.invariants import assert_consistent

from ops.test_recover_move import Env, build_row1, build_row2, build_row3, params_for
from organize_music.fsops.protocol import RealFs
from organize_music.ops.recover_move import recover_move

# One row picture per call to a fresh base tree (the measure env and each
# crashed env are built on separate trees, as the shipped matrix does).
_Builder = Callable[[Path], Env]

# The content each row builder writes (the assert_consistent ``original``
# counter must see exactly this hash once after every crash point).
_ROW1_CONTENT = b"audio-bytes"  # build_row1
_ROW2_CONTENT = b"case-bytes"  # build_row2
_ROW3_CONTENT = b"moved-bytes"  # build_row3


def _original(content: bytes) -> Counter[str]:
    return Counter({hashlib.sha256(content).hexdigest(): 1})


# --------------------------------------------------------------------------- #
# sweep harness
# --------------------------------------------------------------------------- #


def _torn_points_for(builder: _Builder, base: Path) -> list[tuple[int, str]]:
    """Every fs call of one clean recovery pass, as before/after crash points.

    The pass is measured on its own tree: ``count_calls`` drives it to its
    terminal end, consuming that env, exactly as the shipped matrix does.
    """
    measure = builder(base / "measure")
    n = count_calls(lambda fs: recover_move(measure.get_op(), measure.ctx(fs)), RealFs())
    assert n > 0, "the recovery pass must make at least one fs call"
    return [(crash_at, when) for crash_at in range(1, n + 1) for when in ("before", "after")]


def _sweep(
    tmp_path: Path,
    builder: _Builder,
    points: list[tuple[int, str]],
    check_settled: Callable[[Env, int, str], None],
) -> None:
    """Crash the recovery pass at every point, then settle and verify.

    For each crash point a fresh env is built, ``recover_move`` runs under a
    ``FaultyFs`` that raises ``SimulatedCrash`` at that call (``before``: the
    disk action is skipped; ``after``: the disk action is done but the
    durable write is not), and a second clean ``recover_move`` on a fresh
    engine must settle the picture.  ``check_settled`` then asserts the
    terminal state, consistency and the idempotent second call.
    """
    for crash_at, when in points:
        env = builder(tmp_path / f"crash-{crash_at}-{when}")
        fault = FaultyFs(RealFs(), crash_at=crash_at, when=when)
        try:
            recover_move(env.get_op(), env.ctx(fault))
        except SimulatedCrash:
            pass
        except Exception:  # noqa: BLE001 - a non-crash error means a real bug
            raise
        # A second, clean recovery on a fresh engine against the real fs.
        recover_move(env.get_op(), env.ctx(RealFs()))
        check_settled(env, crash_at, when)


def _assert_idempotent_second_call(env: Env, crash_at: int, when: str) -> str:
    """A third recovery call must be a no-op; returns the settled state."""
    state = env.state()
    n = len(env.records)
    snap = env.snapshot()
    recover_move(env.get_op(), env.ctx(RealFs()))
    assert env.state() == state, (crash_at, when, env.state(), state)
    assert len(env.records) == n, (crash_at, when)  # no second transition
    assert env.snapshot() == snap, (crash_at, when)  # and the disk was untouched
    return state


def build_row1_deep(base: Path) -> Env:
    """The row-1 picture with two nested created folders.

    ``build_row1`` leaves one created folder (``a/new``); nesting a second
    one (``a/new/deep``) in ``created_dirs`` makes the ``rmdir_if_empty``
    walk have more than one step, so a torn crash can land between two
    removals.
    """
    env = build_row1(base)
    deep = "a/new/deep"
    (env.root / deep).mkdir(parents=True, exist_ok=True)
    env.set_op("intent", params_for(env, created_dirs=["a/new", deep]))
    return env


# --------------------------------------------------------------------------- #
# torn recovery, one test per disk picture
# --------------------------------------------------------------------------- #


def test_torn_via_only_settles_under_second_recovery(tmp_path: Path) -> None:
    """Row 2 (V only): crash ``_via_only`` at every fs call, before and after."""
    original = _original(_ROW2_CONTENT)

    def builder(base: Path) -> Env:
        return build_row2(base, state="staged")

    points = _torn_points_for(builder, tmp_path)

    def check_settled(env: Env, crash_at: int, when: str) -> None:
        state = env.state()
        assert state in {"committed", "failed"}, (crash_at, when, state)
        assert_consistent(env.root, env.conn, extra_dirs=(env.work_dir,), original=original)
        assert _assert_idempotent_second_call(env, crash_at, when) == state
        assert_consistent(env.root, env.conn, extra_dirs=(env.work_dir,), original=original)

    _sweep(tmp_path, builder, points, check_settled)


def test_torn_created_dirs_walk_settles_under_second_recovery(tmp_path: Path) -> None:
    """Row 1 (S only): crash the ``created_dirs`` rmdir walk, including mid-walk."""
    original = _original(_ROW1_CONTENT)
    points = _torn_points_for(build_row1_deep, tmp_path)

    def check_settled(env: Env, crash_at: int, when: str) -> None:
        assert env.state() == "failed", (crash_at, when, env.state())
        assert env.get_op().error_code == "INTERRUPTED", (crash_at, when)
        # The file is untouched at the source.
        assert (env.root / "a/one.mp3").read_bytes() == _ROW1_CONTENT, (crash_at, when)
        assert_consistent(env.root, env.conn, extra_dirs=(env.work_dir,), original=original)
        assert _assert_idempotent_second_call(env, crash_at, when) == "failed"
        assert_consistent(env.root, env.conn, extra_dirs=(env.work_dir,), original=original)

    _sweep(tmp_path, build_row1_deep, points, check_settled)


def test_torn_dst_only_commit_settles(tmp_path: Path) -> None:
    """Row 3 (D only): crash the read-only probes; the commit makes no fs calls."""
    original = _original(_ROW3_CONTENT)
    points = _torn_points_for(build_row3, tmp_path)

    def check_settled(env: Env, crash_at: int, when: str) -> None:
        state = env.state()
        assert state in {"committed", "failed"}, (crash_at, when, state)
        assert_consistent(env.root, env.conn, extra_dirs=(env.work_dir,), original=original)
        assert _assert_idempotent_second_call(env, crash_at, when) == state
        assert_consistent(env.root, env.conn, extra_dirs=(env.work_dir,), original=original)

    _sweep(tmp_path, build_row3, points, check_settled)
