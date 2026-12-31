"""Tests for the retag operation (PLAN §6.3, issue organize_music-mau.4).

``run_retag`` is the library's second mutation kind: a tag write is never in
place.  It copies the file to a temp, writes the new tags into the copy,
verifies the copy (fields re-read, audio hash equals the expectation), parks
the original in the purge folder mirroring its library path (PLAN §6.9), then
swaps the copy in (copy, tag, park, swap).  A verification failure discards
the temp and fails the op with ``INTERNAL``; the original is untouched.  The
crash matrix asserts the plan's disk invariant at rest: the original's
content sits at exactly one of ``{path, parked}`` and never appears partial
at the library path.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import mutagen
import pytest
from support.faulty_fs import FaultyFs, SimulatedCrash, count_calls

import organize_music.ops.retag as retag_mod
from organize_music.audiohash import audio_hash
from organize_music.db import migrate
from organize_music.errors import USER_MESSAGE, AppError, ErrorCode
from organize_music.fsops.protocol import RealFs
from organize_music.ops.context import OpContext
from organize_music.ops.copy_suffix import with_copy
from organize_music.ops.oplog_repo import Operation, OplogRepo
from organize_music.ops.retag import plan_retag_params, run_retag
from organize_music.paths import path_key
from organize_music.tags.writer import read_fields

NOW = "2026-03-01T00:00:00Z"
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
SRC = "Carbon Leaf/Echo Echo/01 Learn To Fly.mp3"
WMA = "Carbon Leaf/Echo Echo/01 Learn To Fly.wma"

# Every column the 0001 schema requires for a present audio row.
_INSERT = (
    "INSERT INTO files "
    "(path, path_key, last_path, status, kind, size, mtime_ns, ext, "
    "artist, artist_src, album_artist, album_artist_src, album, album_src, "
    "title, title_src, track_number, track_number_src, disc_number, "
    "disc_number_src, year, year_src, genre, genre_src, row_version, "
    "first_seen_at, updated_at) "
    "VALUES (?, ?, ?, 'present', 'audio', ?, ?, ?, "
    "'Carbon Leaf', 'tag', NULL, 'missing', 'Echo Echo', 'tag', "
    "'Learn To Fly', 'tag', '1', 'tag', NULL, 'missing', NULL, 'missing', "
    "'Rock', 'tag', 1, ?, ?)"
)


@pytest.fixture(autouse=True)
def _stub_space_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub the free-space precondition (P5-2) for the retag tests.

    The test tree may live on a small filesystem that does not hold the
    256 MiB reserve, and the reserve arithmetic itself is covered by
    tests/fsops. The retag tests exercise the wiring instead;
    test_out_of_space overrides this stub to force the failure.
    """
    monkeypatch.setattr(retag_mod, "require_free", lambda path, needed, reserve=None: None)


def _open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _migrated(db_dir: Path) -> sqlite3.Connection:
    path = db_dir / "library.db"
    conn = _open_conn(path)
    migrate(conn, path, db_dir / "backups", NOW)
    return conn


class Env:
    """One on-disk library, a migrated DB, a hashed file row, a planned retag."""

    def __init__(
        self,
        base: Path,
        after: dict[str, object],
        rel: str = SRC,
        fixture: str = "silence.mp3",
        tagged: bool = True,
    ) -> None:
        self.root = base / "root"
        self.work_dir = base / "work"
        self.purge_dir = base / "purge"
        self.rel = rel
        self.ops: list[int] = []
        self.purge_dir.mkdir(parents=True, exist_ok=True)
        (self.work_dir / "tmp").mkdir(parents=True)
        db_dir = self.work_dir / "db"
        db_dir.mkdir(parents=True)
        self.conn = _migrated(db_dir)

        src = self.root / rel
        src.parent.mkdir(parents=True)
        shutil.copyfile(FIXTURES / fixture, src)
        if tagged:
            audio = mutagen.File(src, easy=True)
            if audio.tags is None:
                audio.add_tags()
            audio["artist"] = "Carbon Leaf"
            audio["album"] = "Echo Echo"
            audio["title"] = "Learn To Fly"
            audio["tracknumber"] = "1"
            audio["genre"] = "Rock"
            audio.save()
        self.original_bytes = src.read_bytes()
        st = src.stat()
        self.size = st.st_size
        self.mtime_ns = st.st_mtime_ns
        self.audio_hash, hash_kind = audio_hash(src, rel.rpartition(".")[2])
        fid = self.conn.execute(
            _INSERT,
            (rel, path_key(rel), rel, self.size, self.mtime_ns, rel.rpartition(".")[2], NOW, NOW),
        ).lastrowid
        self.file_id = int(fid)
        self.conn.execute(
            "UPDATE files SET audio_hash = ?, hash_kind = ?, hash_size = ?, "
            "hash_mtime_ns = ? WHERE file_id = ?",
            (self.audio_hash, hash_kind, self.size, self.mtime_ns, self.file_id),
        )
        self.conn.commit()
        self.after = after
        self.op_id = self._make_op(after, parked=rel, version=1)

    def _make_op(self, after: dict[str, object], parked: str, version: int) -> int:
        repo = OplogRepo(self.conn, mirror=lambda r: None, clock=lambda: NOW)
        batch = repo.create_batch("edit", "retag", "{}")
        return repo.add_op(
            batch,
            self.file_id,
            unit_seq=0,
            step_seq=0,
            kind="retag",
            expect=(self.rel, self.size, self.mtime_ns, version),
            params=plan_retag_params(
                op_id=len(self.ops) + 1,
                path=self.rel,
                before={},
                after=after,
                expect_audio_hash=self.audio_hash,
                parked=parked,
            ),
        )

    def add_second_op(self, after: dict[str, object]) -> int:
        """A second edit of the same file: fresh expect, ``-copy-1`` parked."""
        st = (self.root / self.rel).stat()
        self.size = st.st_size
        self.mtime_ns = st.st_mtime_ns
        self.after_first_bytes = (self.root / self.rel).read_bytes()
        return self._make_op(after, parked=with_copy(self.rel, 1), version=2)

    def ctx(self, fs: RealFs) -> OpContext:
        oplog = OplogRepo(self.conn, mirror=lambda r: None, clock=lambda: NOW)
        return OpContext(
            root=self.root,
            work_dir=self.work_dir,
            purge_dir=self.purge_dir,
            fs=fs,
            oplog=oplog,
            conn=self.conn,
            clock=lambda: NOW,
        )

    def get_op(self, op_id: int | None = None) -> Operation:
        repo = OplogRepo(self.conn, mirror=lambda r: None, clock=lambda: NOW)
        return repo.get(self.op_id if op_id is None else op_id)

    def row(self) -> sqlite3.Row:
        return self.conn.execute(
            "SELECT * FROM files WHERE file_id = ?", (self.file_id,)
        ).fetchone()

    def tmp_path(self, op_id: int | None = None) -> Path:
        target = self.op_id if op_id is None else op_id
        params = json.loads(
            self.conn.execute(
                "SELECT params_json FROM operations WHERE op_id = ?", (target,)
            ).fetchone()[0]
        )
        return self.work_dir / str(params["tmp"])


def build_env(base: Path, after: dict[str, object], **kwargs: object) -> Env:
    """A fresh library, DB and planned retag op under ``base``."""
    return Env(base, after, **kwargs)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# plan_retag_params
# --------------------------------------------------------------------------- #


def test_plan_retag_params_shapes_the_params_dict() -> None:
    params = plan_retag_params(
        7,
        "a/one.mp3",
        before={"artist": "X"},
        after={"artist": "Y"},
        expect_audio_hash="h",
        parked="a/one.mp3",
    )
    assert params == {
        "path": "a/one.mp3",
        "tmp": "tmp/op-7.mp3",
        "parked": "a/one.mp3",
        "parked_dirs": [],
        "before": {"artist": "X"},
        "after": {"artist": "Y"},
        "expect_audio_hash": "h",
        "tmp_size": None,
        "tmp_mtime_ns": None,
    }


def test_plan_retag_params_ext_comes_from_the_path_name() -> None:
    params = plan_retag_params(
        8,
        "top/one.M4A",
        before={},
        after={"title": "T"},
        expect_audio_hash="h",
        parked="top/one-copy-1.M4A",
    )
    assert params["tmp"] == "tmp/op-8.M4A"


# --------------------------------------------------------------------------- #
# happy path: change the artist
# --------------------------------------------------------------------------- #


def test_retag_happy_path_parks_original_and_updates_row(tmp_path: Path) -> None:
    env = build_env(tmp_path, {"artist": "New Artist"})
    out = run_retag(env.get_op(), env.ctx(RealFs()))

    assert out.state == "committed"
    # The original is parked in the purge folder mirroring its library path,
    # byte-identical to what the file was before the edit.
    parked = env.purge_dir / SRC
    assert parked.is_file()
    assert parked.read_bytes() == env.original_bytes
    # The library file is the re-tagged copy: new artist, same audio.
    lib = env.root / SRC
    assert read_fields(lib)["artist"] == "New Artist"
    digest, kind = audio_hash(lib, "mp3")
    assert digest == env.audio_hash and kind == "audio"
    # The row: new field with source 'tag', same hash, bumped version,
    # fresh size/mtime and hash stamp, same path.
    row = env.row()
    assert row["artist"] == "New Artist"
    assert row["artist_src"] == "tag"
    assert row["album"] == "Echo Echo"  # untouched fields keep their values
    assert row["album_src"] == "tag"
    assert row["audio_hash"] == env.audio_hash
    assert int(row["hash_size"]) == int(row["size"])
    assert int(row["hash_mtime_ns"]) == int(row["mtime_ns"])
    assert int(row["row_version"]) == 2
    assert row["path"] == SRC
    assert row["status"] == "present"
    # No temp is left behind.
    assert not env.tmp_path().exists()
    assert list((env.work_dir / "tmp").iterdir()) == []


def test_second_edit_parks_as_copy_1(tmp_path: Path) -> None:
    env = build_env(tmp_path, {"artist": "First Edit"})
    out = run_retag(env.get_op(), env.ctx(RealFs()))
    assert out.state == "committed"
    parked1 = env.purge_dir / SRC
    assert parked1.read_bytes() == env.original_bytes

    op2 = env.add_second_op({"artist": "Second Edit"})
    out = run_retag(env.get_op(op2), env.ctx(RealFs()))
    assert out.state == "committed"

    parked2 = env.purge_dir / with_copy(SRC, 1)
    assert parked2.name == "01 Learn To Fly-copy-1.mp3"
    # Nothing in the purge folder is overwritten: edit 1's original is intact,
    # edit 2's original is the state after edit 1, under the -copy-1 name.
    assert parked1.read_bytes() == env.original_bytes
    assert parked2.read_bytes() == env.after_first_bytes
    assert read_fields(env.root / SRC)["artist"] == "Second Edit"
    row = env.row()
    assert int(row["row_version"]) == 3
    assert row["audio_hash"] == env.audio_hash


# --------------------------------------------------------------------------- #
# verification failures: discard the temp, fail with INTERNAL, original kept
# --------------------------------------------------------------------------- #


def test_writer_corrupting_audio_fails_and_discards_tmp(tmp_path: Path, monkeypatch) -> None:
    real_write = retag_mod.write_fields

    def corrupting(path: Path, ext: str, changes: object) -> None:
        real_write(path, ext, changes)  # type: ignore[arg-type]
        with open(path, "ab") as f:  # mutate the audio payload
            f.write(b"CORRUPTION-BYTES")

    monkeypatch.setattr(retag_mod, "write_fields", corrupting)
    env = build_env(tmp_path, {"artist": "New Artist"})
    before = (env.root / SRC).read_bytes()

    out = run_retag(env.get_op(), env.ctx(RealFs()))

    assert out.state == "failed"
    assert out.error_code == "INTERNAL"
    detail = env.conn.execute(
        "SELECT error_detail FROM operations WHERE op_id = ?", (env.op_id,)
    ).fetchone()[0]
    assert "hash" in detail
    # The temp was discarded; the original is untouched; nothing was parked.
    assert not env.tmp_path().exists()
    assert (env.root / SRC).read_bytes() == before
    assert not (env.purge_dir / SRC).exists()
    row = env.row()
    assert int(row["row_version"]) == 1 and row["status"] == "present"


def test_writer_diverging_from_after_fails_with_field_detail(tmp_path: Path, monkeypatch) -> None:
    real_write = retag_mod.write_fields

    def divergent(path: Path, ext: str, changes: dict[str, object]) -> None:
        real_write(path, ext, {**changes, "artist": "Someone Else"})

    monkeypatch.setattr(retag_mod, "write_fields", divergent)
    env = build_env(tmp_path, {"artist": "New Artist", "title": "New Title"})
    before = (env.root / SRC).read_bytes()

    out = run_retag(env.get_op(), env.ctx(RealFs()))

    assert out.state == "failed"
    assert out.error_code == "INTERNAL"
    detail = env.conn.execute(
        "SELECT error_detail FROM operations WHERE op_id = ?", (env.op_id,)
    ).fetchone()[0]
    assert "artist" in detail
    assert not env.tmp_path().exists()
    assert (env.root / SRC).read_bytes() == before
    row = env.row()
    assert int(row["row_version"]) == 1 and row["status"] == "present"


# --------------------------------------------------------------------------- #
# planned-step failures: nothing is touched
# --------------------------------------------------------------------------- #


def test_precondition_mismatch_fails_before_any_copy(tmp_path: Path) -> None:
    env = build_env(tmp_path, {"artist": "New Artist"})
    src = env.root / SRC
    modified = src.read_bytes() + b"MODIFIED"
    src.write_bytes(modified)  # the disk file changed after the op was planned

    out = run_retag(env.get_op(), env.ctx(RealFs()))

    assert out.state == "failed"
    assert out.error_code == "PRECONDITION_FAILED"
    # Nothing was copied or parked; the row is flipped to 'changed'.
    assert list((env.work_dir / "tmp").iterdir()) == []
    assert not (env.purge_dir / SRC).exists()
    assert (env.root / SRC).read_bytes() == modified
    row = env.row()
    assert int(row["row_version"]) == 1 and row["status"] == "changed"


def test_stale_row_version_fails_precondition(tmp_path: Path) -> None:
    env = build_env(tmp_path, {"artist": "New Artist"})
    env.conn.execute(
        "UPDATE files SET row_version = row_version + 1 WHERE file_id = ?",
        (env.file_id,),
    )
    env.conn.commit()  # a concurrent write bumped the row

    out = run_retag(env.get_op(), env.ctx(RealFs()))

    assert out.state == "failed"
    assert out.error_code == "PRECONDITION_FAILED"
    assert list((env.work_dir / "tmp").iterdir()) == []
    assert env.row()["status"] == "changed"


def test_out_of_space_fails_planned_step(tmp_path: Path, monkeypatch) -> None:
    def refuse(path: Path, needed: int, reserve: int | None = None) -> None:
        raise AppError(
            code=ErrorCode.OUT_OF_SPACE,
            message=USER_MESSAGE[ErrorCode.OUT_OF_SPACE],
            detail="simulated",
        )

    monkeypatch.setattr(retag_mod, "require_free", refuse)
    env = build_env(tmp_path, {"artist": "New Artist"})

    out = run_retag(env.get_op(), env.ctx(RealFs()))

    assert out.state == "failed"
    assert out.error_code == "OUT_OF_SPACE"
    assert list((env.work_dir / "tmp").iterdir()) == []
    assert not (env.purge_dir / SRC).exists()
    row = env.row()
    assert int(row["row_version"]) == 1 and row["status"] == "present"


def test_unsupported_ext_fails_with_unsupported_format(tmp_path: Path) -> None:
    env = build_env(tmp_path, {"artist": "New Artist"}, rel=WMA, tagged=False)
    assert env.row()["ext"] == "wma"

    out = run_retag(env.get_op(), env.ctx(RealFs()))

    assert out.state == "failed"
    assert out.error_code == "UNSUPPORTED_FORMAT"
    assert list((env.work_dir / "tmp").iterdir()) == []
    assert (env.root / WMA).read_bytes() == env.original_bytes
    assert not (env.purge_dir / WMA).exists()
    row = env.row()
    assert int(row["row_version"]) == 1 and row["status"] == "present"


def test_parked_already_taken_fails_precondition(tmp_path: Path) -> None:
    env = build_env(tmp_path, {"artist": "New Artist"})
    parked = env.purge_dir / SRC
    parked.parent.mkdir(parents=True)
    parked.write_bytes(b"someone-elses-original")

    out = run_retag(env.get_op(), env.ctx(RealFs()))

    assert out.state == "failed"
    assert out.error_code == "PRECONDITION_FAILED"
    # The file is fine; it is the plan that is stale, so the row is not
    # flipped to 'changed'.
    assert (env.root / SRC).read_bytes() == env.original_bytes
    assert list((env.work_dir / "tmp").iterdir()) == []
    assert parked.read_bytes() == b"someone-elses-original"
    row = env.row()
    assert int(row["row_version"]) == 1 and row["status"] == "present"


# --------------------------------------------------------------------------- #
# crash matrix: the original's content is at exactly one of {path, parked}
# and never partial at the library path
# --------------------------------------------------------------------------- #


def _crash_points_for(env: Env) -> list[tuple[int, str]]:
    n = count_calls(lambda fs: run_retag(env.get_op(), env.ctx(fs)), RealFs())
    return [(crash_at, when) for crash_at in range(1, n + 1) for when in ("before", "after")]


def test_retag_survives_a_crash_at_every_point(tmp_path: Path) -> None:
    # First pass (no crash) to learn how many fs calls the op makes and what
    # the finished file looks like.
    measure = build_env(tmp_path / "measure", {"artist": "New Artist"})
    points = _crash_points_for(measure)
    assert points, "the retag must make at least one fs call"
    original_content = measure.original_bytes
    new_content = (measure.root / SRC).read_bytes()

    for crash_at, when in points:
        env = build_env(tmp_path / f"crash-{crash_at}-{when}", {"artist": "New Artist"})
        assert env.original_bytes == original_content  # the fixture is deterministic
        fault = FaultyFs(RealFs(), crash_at=crash_at, when=when)
        try:
            run_retag(env.get_op(), env.ctx(fault))
        except SimulatedCrash:
            pass
        except Exception:  # noqa: BLE001 - a non-crash error means a real bug
            raise
        lib, parked = env.root / SRC, env.purge_dir / SRC
        # Invariant 1: the original's content exists at exactly one of
        # {path, parked} -- never lost, never duplicated.
        original_holders = [
            p for p in (lib, parked) if p.is_file() and p.read_bytes() == original_content
        ]
        assert len(original_holders) == 1, (
            f"crash {crash_at}/{when}: the original's content is at "
            f"{[str(p) for p in original_holders]}, expected exactly one"
        )
        # Invariant 2: the library path never holds a partial file: any file
        # there is either the complete original or the complete re-tagged
        # copy (the two durable end states of the content at that name).
        if lib.is_file():
            data = lib.read_bytes()
            assert data in (original_content, new_content), (
                f"crash {crash_at}/{when}: partial or unknown content at the library path {lib}"
            )
