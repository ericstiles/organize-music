"""Crash matrix for the startup recovery dispatcher (issue organize_music-h1e).

``test_recover.py`` proves that ``recover_all`` converges a mixed library,
but none of the committed tests ever crashes the pass: there is no
``FaultyFs`` in that file, so the dispatcher-level guarantee -- a power
cut at any step of the startup pass still leaves the library consistent
at rest -- is not locked in by any committed test.  The b8p.27 review
(catalogue P1-15-R) probed the dispatcher pass under ``FaultyFs`` at
every fs call (20 points) plus at the transition-commit crash points and
all probes settled safely; this file commits those probes.

Three tests:

* ``test_recover_all_pass_crash_matrix``: a full ``recover_all`` pass
  over the three-picture ``build_mixed`` library, crashed at every fs
  call, ``before`` and ``after``; a clean second pass must drive every
  op to a terminal state, the library must stay consistent
  (``assert_consistent``), and a third pass must be a no-op.
* ``test_needs_attention_transition_commit_crash``: a crash in the
  commit of the ``needs_attention`` transition (the dispatcher's own
  durable write): the op row must be left untouched and the JSONL
  mirror unwritten; a clean pass on a fresh connection (a simulated
  restart) then converges.
* ``test_committed_transition_commit_crash``: a crash in the commit of
  the ``committed`` transition, whose transaction carries the op row
  and the ``files`` row update at once: both rows must roll back while
  the on-disk rename stays durable; a clean pass converges.

The torn-recovery matrix for ``recover_move`` in isolation is
``test_recover_torn.py`` (issue organize_music-6yg); the two files
complement each other and share the ``FaultyFs`` harness.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections import Counter
from pathlib import Path

import pytest
from support.faulty_fs import FaultyFs, SimulatedCrash, count_calls
from support.invariants import assert_consistent

from ops.test_recover import Lib, build_mixed
from organize_music.fsops.protocol import RealFs
from organize_music.ops.recover import RecoveryReport, recover_all
from organize_music.ops.states import TERMINAL

_ZERO_REPORT = RecoveryReport(committed=0, failed=0, needs_attention=())


# --------------------------------------------------------------------------- #
# commit-crash harness
# --------------------------------------------------------------------------- #


class FlakyConn(sqlite3.Connection):
    """A sqlite3 connection that crashes inside ``commit()``.

    The first commit carrying pending changes -- detected by
    ``total_changes`` advancing past the baseline taken at connect --
    raises :class:`SimulatedCrash` *before* the real commit, tearing the
    in-flight transaction: its statements ran, nothing committed, and the
    caller's ``except BaseException`` rollback (oplog_repo.py:160-162)
    undoes every row change.  A commit with no pending changes (a bare
    ``SELECT`` since the last commit) passes through, so the crash lands
    exactly on a transition's commit.  ``sqlite3.connect`` invokes this
    class as its ``factory``.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        self.crashed = False
        self._baseline = int(self.total_changes)

    def commit(self) -> None:
        if not self.crashed and int(self.total_changes) != self._baseline:
            self.crashed = True
            raise SimulatedCrash("crash in the transition commit")
        self._baseline = int(self.total_changes)
        super().commit()


def _open(path: Path, factory: type[sqlite3.Connection] = sqlite3.Connection) -> sqlite3.Connection:
    """A fresh connection to ``path`` (``FlakyConn`` when given)."""
    conn = sqlite3.connect(str(path), factory=factory)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


# --------------------------------------------------------------------------- #
# fs-call crash matrix over the whole dispatcher pass
# --------------------------------------------------------------------------- #


def test_recover_all_pass_crash_matrix(tmp_path: Path) -> None:
    """Crash the dispatcher pass at every fs call, before and after.

    The pass is measured once on its own tree (consumed, as the torn
    matrix does), then for every crash point a fresh ``build_mixed``
    library is swept: the pass runs under a ``FaultyFs`` that raises
    ``SimulatedCrash`` at that call (``before``: the disk action is
    skipped; ``after``: it is done but the durable write is not), a
    clean second pass must settle every op, and a third pass must be a
    no-op.
    """
    original = Counter(
        {hashlib.sha256(b).hexdigest(): 1 for b in (b"case-bytes", b"two-bytes", b"three-bytes")}
    )
    measure = build_mixed(tmp_path / "measure")
    n = count_calls(lambda fs: recover_all(measure.ctx(fs)), RealFs())
    assert n > 0, "the dispatcher pass must make at least one fs call"
    points = [(crash_at, when) for crash_at in range(1, n + 1) for when in ("before", "after")]

    for crash_at, when in points:
        lib = build_mixed(tmp_path / f"crash-{crash_at}-{when}")
        fault = FaultyFs(RealFs(), crash_at=crash_at, when=when)
        try:
            recover_all(lib.ctx(fault))
        except SimulatedCrash:
            pass
        except Exception:  # noqa: BLE001 - a non-crash error means a real bug
            raise
        # A second, clean pass on a fresh engine must settle every op.
        recover_all(lib.ctx(RealFs()))
        for op_id in lib.op_ids:
            state = lib.state_of(op_id)
            assert state in TERMINAL, (crash_at, when, state)
        assert_consistent(lib.root, lib.conn, extra_dirs=(lib.work_dir,), original=original)
        # A third pass over the fully recovered library is a no-op.
        n_records = len(lib.records)
        snap = lib.snapshot()
        again = recover_all(lib.ctx(RealFs()))
        assert again == _ZERO_REPORT, (crash_at, when)
        assert len(lib.records) == n_records, (crash_at, when)
        assert lib.snapshot() == snap, (crash_at, when)


# --------------------------------------------------------------------------- #
# commit-crash tests: a torn transition commit
# --------------------------------------------------------------------------- #


def test_needs_attention_transition_commit_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Crash the commit of the ``needs_attention`` transition (the op row).

    The dispatcher's own durable write: an active op whose kind has no
    registered recovery goes to terminal ``needs_attention`` in one
    transaction (``_no_recovery`` in recover.py).  Both kinds the
    ``operations`` schema admits are registered now (P5-4), so the
    fallback is reached by emptying the ``_RECOVERIES`` registry on a
    ``retag`` op.  A crash in that commit must leave the op row
    untouched and the JSONL mirror unwritten (the mirror is appended
    only after a successful commit, oplog_repo.py:163); a clean pass on
    a fresh connection (a simulated restart) converges.
    """
    import organize_music.ops.recover as recover_mod

    monkeypatch.setattr(recover_mod, "_RECOVERIES", {})
    lib = Lib(tmp_path)
    lib.add_file("a/one.mp3", b"retag-bytes")
    op_move = lib.add_op("a/one.mp3", "a/new/one.mp3")  # planned: not active
    op_retag = lib.add_op("a/one.mp3", "a/one.mp3", kind="retag", unit_seq=1)
    lib.set_op(op_retag, "staged")
    assert lib.op_row(op_retag) == ("staged", None, None)
    n = len(lib.records)

    lib.conn = _open(lib.db_path, FlakyConn)
    try:
        recover_all(lib.ctx(RealFs()))
    except SimulatedCrash:
        pass
    assert lib.conn.crashed, "the crash must have fired in the transition commit"
    # The rolled-back transaction left the op row exactly as it was, and the
    # mirror was not written (no successful commit yet).
    assert lib.op_row(op_retag) == ("staged", None, None)
    assert len(lib.records) == n
    lib.conn.close()

    # A fresh connection: a simulated restart re-plays the same transition.
    lib.conn = _open(lib.db_path)
    report = recover_all(lib.ctx(RealFs()))
    assert report == RecoveryReport(committed=0, failed=0, needs_attention=(op_retag,))
    row = lib.op_row(op_retag)
    assert row[0] == "needs_attention"
    assert row[1] == "NEEDS_ATTENTION"
    assert "retag" in (row[2] or "")
    assert lib.state_of(op_move) == "planned"  # the planned move is untouched
    assert len(lib.records) == n + 1
    assert lib.records[0]["state"] == "needs_attention"
    assert lib.records[0]["from_state"] == "staged"
    original = Counter({hashlib.sha256(b"retag-bytes").hexdigest(): 1})
    assert_consistent(lib.root, lib.conn, extra_dirs=(lib.work_dir,), original=original)
    # A second pass over the settled library is a no-op.
    n_records = len(lib.records)
    snap = lib.snapshot()
    again = recover_all(lib.ctx(RealFs()))
    assert again == _ZERO_REPORT
    assert len(lib.records) == n_records
    assert lib.snapshot() == snap


def test_committed_transition_commit_crash(tmp_path: Path) -> None:
    """Crash the commit of the ``committed`` transition (op row + files row).

    The ``committed`` transition of the D-only picture is one atomic
    transaction: the ``files`` row update (``files_write.update_path``)
    and the op row update commit together (oplog_repo.py:151-159).  A
    crash in that commit must roll back both rows while the on-disk
    rename stays durable; a clean pass on a fresh connection (a
    simulated restart) then re-plays the transition and converges.
    """
    lib = Lib(tmp_path)
    lib.add_file("a/one.mp3", b"moved-bytes")
    op_a = lib.add_op("a/one.mp3", "a/new/one.mp3")
    (lib.root / "a/one.mp3").unlink()
    lib.write_file("a/new/one.mp3", b"moved-bytes", mtime_ns=lib.files["a/one.mp3"][2])
    lib.set_op(op_a, "applied")
    file_id = lib.files["a/one.mp3"][0]
    assert lib.state_of(op_a) == "applied"
    assert lib.row_of(file_id) == ("a/one.mp3", 1, "present")
    n = len(lib.records)

    lib.conn = _open(lib.db_path, FlakyConn)
    try:
        recover_all(lib.ctx(RealFs()))
    except SimulatedCrash:
        pass
    assert lib.conn.crashed, "the crash must have fired in the committed transition"
    # Both rows of the torn transaction rolled back: the op is still
    # 'applied' and the files row still points at the source at version 1.
    assert lib.op_row(op_a) == ("applied", None, None)
    assert lib.row_of(file_id) == ("a/one.mp3", 1, "present")
    assert len(lib.records) == n
    # The on-disk rename is durable: the crash tore the database, not the move.
    assert (lib.root / "a/new/one.mp3").read_bytes() == b"moved-bytes"
    assert not (lib.root / "a/one.mp3").exists()
    lib.conn.close()

    # A fresh connection: a simulated restart re-plays the transition.
    lib.conn = _open(lib.db_path)
    report = recover_all(lib.ctx(RealFs()))
    assert report == RecoveryReport(committed=1, failed=0, needs_attention=())
    assert lib.state_of(op_a) == "committed"
    assert lib.row_of(file_id) == ("a/new/one.mp3", 2, "present")
    assert len(lib.records) == n + 1
    assert lib.records[0]["state"] == "committed"
    assert lib.records[0]["from_state"] == "applied"
    original = Counter({hashlib.sha256(b"moved-bytes").hexdigest(): 1})
    assert_consistent(lib.root, lib.conn, extra_dirs=(lib.work_dir,), original=original)
    # A second pass over the fully recovered library is a no-op.
    n_records = len(lib.records)
    snap = lib.snapshot()
    again = recover_all(lib.ctx(RealFs()))
    assert again == _ZERO_REPORT
    assert len(lib.records) == n_records
    assert lib.snapshot() == snap
