"""Tests for renaming one file from the UI (issue b8p.30, PLAN §6.4/§9.4).

The web layer's end-to-end mutation, written test-first:

* ``GET /files/{file_id}/rename`` shows a form with the current filename.
* ``POST /files/{file_id}/rename`` validates the hand-typed ``new_name`` with
  ``paths.validate_relative`` (joined under the row's folder, filename only)
  and stores a draft batch with one planned move op in ``state_dir/drafts.db``
  -- a scratch database the web process owns; nothing on disk changes.
* ``POST /batches/{batch_id}/confirm`` re-checks the row's ``row_version``
  against the draft's precondition (409 PREVIEW_STALE on mismatch), copies the
  batch and its op into ``library.db`` in one transaction, runs ``run_move``
  synchronously and renders the result.
* While ``config.mutations_enabled`` is false the confirm refuses with 403
  MUTATIONS_DISABLED; the preview still works (PLAN §9.4).
* When the app was created with the WriterLock that ``serve`` holds (PLAN
  §6.4 "One writer"), the confirm skips the re-acquisition (a second
  in-process flock is always denied) and commits; a lock held by another
  holder still refuses with 503 WRITER_BUSY.
* When the config declares ``library_mount`` a mount point
  (``library_mount_is_mount_point: true``) but the directory is currently
  unmounted (a plain tmp directory), the confirm refuses with 503
  LIBRARY_NOT_MOUNTED before the writer lock (PLAN §6.4 "Startup"); a dev
  layout (flag off, a plain directory) is never gated.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from organize_music.config import load_config
from organize_music.db import WriterLock, migrate, open_writer
from organize_music.db.files_repo import FilesRepo
from organize_music.models import FileRecord
from organize_music.ops import move
from organize_music.web import rename_confirm
from organize_music.web.app import create_app
from organize_music.web.auth_store import save_password

NOW = "2026-01-01T00:00:00Z"
CONTENT = b"\x00track-one-audio-bytes\x00"
REL = "artist/album/001-Song_1.mp3"
TEST_PASSWORD = "test-password"


def _token(client: TestClient, file_id: int) -> str:
    """The session's CSRF token (P2-10): read the ``<meta>`` tag a page render
    issues into the session (``base.html`` carries it on every page)."""
    html = client.get(f"/files/{file_id}/rename").text
    match = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def _open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


class Env:
    """A real library root with one file, a migrated library.db, a web client.

    With ``server_owned_lock=True`` the app is created with a WriterLock that
    this test holds for the test's lifetime: the shape of a served app, where
    ``serve`` holds the writer lock for the server's lifetime (PLAN §6.4
    "One writer").
    """

    def __init__(
        self,
        tmp_path: Path,
        *,
        mutations_enabled: bool = True,
        rel: str = REL,
        content: bytes = CONTENT,
        server_owned_lock: bool = False,
        mount_declared: bool = False,
    ) -> None:
        self.root = tmp_path / "library"
        self.state = tmp_path / "state"
        self.work = tmp_path / "work"
        self.purge = tmp_path / "purge"
        self.state.mkdir()
        self.db = self.state / "library.db"
        src = self.root / rel
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(content)
        st = src.stat()
        conn = _open_conn(self.db)
        migrate(conn, self.db, self.state / "backups", NOW)
        self.file_id = FilesRepo(conn).insert_scanned(
            FileRecord(path=Path(rel), size=st.st_size, mtime_ns=st.st_mtime_ns, ext="mp3"),
            "audio",
            NOW,
        )
        conn.commit()
        conn.close()
        overrides = {
            "library": self.root,
            "library_mount": self.root,
            "state_dir": self.state,
            "work_dir": self.work,
            "purge_dir": self.purge,
            "mutations_enabled": mutations_enabled,
            "library_mount_is_mount_point": mount_declared,
        }
        self.lock: WriterLock | None = None
        self.wconn: sqlite3.Connection | None = None
        if server_owned_lock:
            # The shape of serve (run_serve): take the lock, open the startup
            # write connection (which puts library.db in WAL mode, as serve's
            # startup does) and keep it open for the app's lifetime (serve
            # closes it only at shutdown), then hand the held lock to the app.
            # The one read forces the WAL side files (-shm/-wal) to exist
            # while the connection is open: a mode=ro reader (open_reader)
            # cannot create them, and SQLite 3.51 on macOS refuses to open a
            # WAL database that has no -shm file
            # ("unable to open database file").
            self.lock = WriterLock(self.state / "writer.lock")
            self.lock.__enter__()
            self.wconn = open_writer(self.db)
            self.wconn.execute("SELECT 1 FROM files LIMIT 1").fetchone()
        save_password(self.state, TEST_PASSWORD)
        self.app = create_app(load_config(None, overrides=overrides), writer_lock=self.lock)
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8765")
        # Every route requires a session (organize_music-6tj.12).
        self.client.post("/login", data={"password": TEST_PASSWORD})
        # Every mutation requires the per-session CSRF token (P2-10): the
        # first page render issues it (a real browser has always got a page).
        self.token = _token(self.client, self.file_id)

    def close(self) -> None:
        """Release the held lock, if any (the fd is unique to this test's state dir).

        The startup write connection is closed before the lock is released:
        while it is open, the lock is held (the server's startup invariant).
        """
        if self.wconn is not None:
            self.wconn.close()
            self.wconn = None
        if self.lock is not None:
            self.lock.__exit__(None, None, None)
            self.lock = None

    # -- request helpers ----------------------------------------------------

    def preview(self, new_name: str) -> TestClient.Response:
        data = {"new_name": new_name, "csrf_token": self.token}
        return self.client.post(f"/files/{self.file_id}/rename", data=data)

    def confirm(self) -> TestClient.Response:
        return self.client.post(
            f"/batches/{self.draft_batch_id()}/confirm", data={"csrf_token": self.token}
        )

    # -- database helpers ----------------------------------------------------

    def draft_batch_id(self) -> int:
        conn = _open_conn(self.state / "drafts.db")
        row = conn.execute("SELECT batch_id FROM batches ORDER BY batch_id DESC LIMIT 1").fetchone()
        conn.close()
        return int(row["batch_id"])

    def library_row(self) -> sqlite3.Row:
        conn = _open_conn(self.db)
        row = conn.execute(
            "SELECT path, path_key, row_version, status FROM files WHERE file_id = ?",
            (self.file_id,),
        ).fetchone()
        conn.close()
        return row

    def library_batches(self) -> list[sqlite3.Row]:
        conn = _open_conn(self.db)
        rows = conn.execute("SELECT * FROM batches ORDER BY batch_id").fetchall()
        conn.close()
        return rows


def test_rename_form_shows_current_filename(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.client.get(f"/files/{env.file_id}/rename")
    assert resp.status_code == 200
    # The form is pre-filled with the file's current name.
    assert "001-Song_1.mp3" in resp.text
    assert 'name="new_name"' in resp.text


def test_rename_form_404_for_missing_file(tmp_path: Path) -> None:
    env = Env(tmp_path)
    assert env.client.get("/files/999/rename").status_code == 404


def test_preview_creates_a_draft_and_changes_nothing(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.preview("001-Renamed.mp3")
    assert resp.status_code == 200
    # The preview offers a confirm, and nothing on disk has changed.
    assert "/confirm" in resp.text
    assert (env.root / REL).read_bytes() == CONTENT
    assert not (env.root / "artist/album/001-Renamed.mp3").exists()
    # The draft lives in the scratch drafts.db, not in library.db.
    dconn = _open_conn(env.state / "drafts.db")
    batch = dconn.execute("SELECT * FROM batches WHERE kind = 'rename'").fetchone()
    op = dconn.execute("SELECT * FROM operations ORDER BY op_id").fetchone()
    dconn.close()
    assert batch is not None
    assert batch["state"] == "draft"
    assert op["state"] == "planned"
    assert op["file_id"] == env.file_id
    assert op["expect_path"] == REL
    assert int(op["expect_size"]) == len(CONTENT)
    assert int(op["expect_row_version"]) == 1
    params = json.loads(op["params_json"])
    assert params["dst"] == "artist/album/001-Renamed.mp3"
    # library.db is untouched: no batches, no operations, row_version still 1.
    conn = _open_conn(env.db)
    assert conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == 0
    assert int(conn.execute("SELECT row_version FROM files").fetchone()[0]) == 1
    conn.close()


def test_confirm_renames_the_file_and_updates_the_row(tmp_path: Path) -> None:
    env = Env(tmp_path)
    assert env.preview("001-Renamed.mp3").status_code == 200
    resp = env.confirm()
    assert resp.status_code == 200
    # Disk: the file was renamed.
    assert (env.root / "artist/album/001-Renamed.mp3").read_bytes() == CONTENT
    assert not (env.root / REL).exists()
    # Row: path updated, row_version bumped by one.
    row = env.library_row()
    assert row["path"] == "artist/album/001-Renamed.mp3"
    assert int(row["row_version"]) == 2
    # The batch in library.db completed with one success.
    (batch,) = env.library_batches()
    assert batch["state"] == "completed"
    assert batch["succeeded"] == 1 and batch["failed"] == 0
    assert "001-Renamed.mp3" in resp.text


def test_confirm_after_the_row_changed_is_409_preview_stale(tmp_path: Path) -> None:
    env = Env(tmp_path)
    assert env.preview("001-Renamed.mp3").status_code == 200
    # Simulate an external change (a scan) between preview and confirm.
    conn = _open_conn(env.db)
    conn.execute(
        "UPDATE files SET size = size + 5, row_version = row_version + 1 WHERE file_id = ?",
        (env.file_id,),
    )
    conn.commit()
    conn.close()
    resp = env.confirm()
    assert resp.status_code == 409
    assert "PREVIEW_STALE" in resp.text
    # Nothing moved; the row carries only the simulated change.
    assert (env.root / REL).read_bytes() == CONTENT
    assert int(env.library_row()["row_version"]) == 2


def test_new_name_with_path_traversal_is_422(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.preview("../x.mp3")
    assert resp.status_code == 422
    # The 422 carries the documented plan §8 code (the §8 table documents
    # INVALID_INPUT, not a name-specific code).
    assert "INVALID_INPUT" in resp.text
    # No draft was stored and nothing moved.
    db = env.state / "drafts.db"
    if db.is_file():
        conn = _open_conn(db)
        assert conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 0
        conn.close()
    assert (env.root / REL).read_bytes() == CONTENT


def test_new_name_with_a_folder_is_422(tmp_path: Path) -> None:
    # Filename only, same folder: a '/' in the typed name would be a move to
    # another folder, which is out of scope for this tracer.
    env = Env(tmp_path)
    resp = env.preview("other/x.mp3")
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text


def test_overlong_name_is_422_invalid_input(tmp_path: Path) -> None:
    # A name without '/' that still fails validate_relative (a segment over
    # 120 characters) takes the InvalidPath branch; the 422 carries the
    # documented plan §8 code INVALID_INPUT.
    env = Env(tmp_path)
    resp = env.preview("a" * 130 + ".mp3")
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text


def test_corrupt_database_is_logged_and_503(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A corrupt library.db answers 503 not-initialised, and the open failure
    is logged at warning naming the database file (plan §8: every error is
    logged; /healthz already logs the same corruption at warning)."""
    env = Env(tmp_path)
    env.db.write_bytes(b"not-a-sqlite-database" * 16)
    with caplog.at_level(logging.WARNING, logger="organize_music.web.routes_rename_one"):
        resp = env.client.get(f"/files/{env.file_id}/rename")
    assert resp.status_code == 503
    assert any(
        rec.levelno == logging.WARNING and str(env.db) in rec.getMessage() for rec in caplog.records
    )


def test_confirm_with_mutations_disabled_is_403(tmp_path: Path) -> None:
    env = Env(tmp_path, mutations_enabled=False)
    # PLAN §9.4: with mutations off the preview still works...
    assert env.preview("001-Renamed.mp3").status_code == 200
    # ...but the confirm refuses with 403 MUTATIONS_DISABLED.
    resp = env.confirm()
    assert resp.status_code == 403
    assert "MUTATIONS_DISABLED" in resp.text
    # Nothing moved and nothing was written to library.db.
    assert (env.root / REL).read_bytes() == CONTENT
    assert int(env.library_row()["row_version"]) == 1
    assert env.library_batches() == []


def test_confirm_collision_shows_the_error_and_moves_nothing(tmp_path: Path) -> None:
    env = Env(tmp_path)
    (env.root / "artist/album/001-Renamed.mp3").write_bytes(b"someone-elses-bytes")
    assert env.preview("001-Renamed.mp3").status_code == 200
    resp = env.confirm()
    assert resp.status_code == 200
    assert "COLLISION" in resp.text
    # Both files are exactly as they were; the row is untouched.
    assert (env.root / REL).read_bytes() == CONTENT
    assert (env.root / "artist/album/001-Renamed.mp3").read_bytes() == b"someone-elses-bytes"
    assert int(env.library_row()["row_version"]) == 1
    (batch,) = env.library_batches()
    assert batch["state"] == "completed_with_errors"
    assert batch["failed"] == 1


def test_case_only_rename_commits(tmp_path: Path) -> None:
    env = Env(tmp_path, rel="a/one.mp3", content=b"case-only-bytes")
    assert env.preview("One.mp3").status_code == 200
    resp = env.confirm()
    assert resp.status_code == 200
    # Assert on the exact directory listing (the real, case-preserving names),
    # so the test also holds on case-insensitive filesystems.
    assert os.listdir(env.root / "a") == ["One.mp3"]
    row = env.library_row()
    assert row["path"] == "a/One.mp3"
    assert int(row["row_version"]) == 2


def test_confirm_missing_batch_is_404(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.client.post("/batches/999/confirm", data={"csrf_token": env.token})
    assert resp.status_code == 404


def test_case_only_rename_with_a_dot(tmp_path: Path) -> None:
    """'ONE' vs 'one' differ, so the embedded dot is not a suffix (PLAN §6.2):
    the op takes the via-temp route and commits a real case rename."""
    env = Env(tmp_path, rel="a/ONE.mp3")
    assert env.preview("one.mp3").status_code == 200
    resp = env.confirm()
    assert resp.status_code == 200
    # Exactly one file remains, at the requested name (works on case-
    # insensitive filesystems too: a different-case rename is a real rename).
    assert os.listdir(env.root / "a") == ["one.mp3"]
    row = env.library_row()
    assert row["path"] == "a/one.mp3"
    assert int(row["row_version"]) == 2


def test_confirmation_is_one_shot(tmp_path: Path) -> None:
    """Confirming a draft consumes it: a second confirm gets 404 (not a re-copy).

    The draft is deleted before the op is copied into library.db, so a crash
    in between loses the draft but changes nothing -- the user re-previews.
    """
    env = Env(tmp_path)
    assert env.preview("001-Renamed.mp3").status_code == 200
    batch_id = env.draft_batch_id()
    first = env.client.post(f"/batches/{batch_id}/confirm", data={"csrf_token": env.token})
    assert first.status_code == 200
    second = env.client.post(f"/batches/{batch_id}/confirm", data={"csrf_token": env.token})
    assert second.status_code == 404
    # Exactly one op was ever copied into library.db.
    conn = _open_conn(env.db)
    assert conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == 1
    conn.close()


def test_confirm_when_run_move_raises_mid_move(tmp_path: Path) -> None:
    """A raised step (e.g. disk full) leaves the op where it stopped: the page
    says it will be recovered at the next startup, and the op stays active
    (``applied`` here: the file moved, the row was not committed) so
    ``startup_recovery`` can finish it."""
    env = Env(tmp_path)
    assert env.preview("001-Renamed.mp3").status_code == 200
    draft_batch_id = env.draft_batch_id()
    real_run_move = rename_confirm.run_move

    def boom(op, ctx):
        # The two real steps of a non-case-only move: planned -> intent ->
        # applied (the rename happens in ``_intent``). Then an error before
        # the journal/commit step.
        op = ctx.oplog.get(op.op_id)
        op = move._step(op, ctx)
        move._step(op, ctx)
        raise OSError("disk full while writing the journal")

    rename_confirm.run_move = boom
    try:
        resp = env.client.post(f"/batches/{draft_batch_id}/confirm", data={"csrf_token": env.token})
    finally:
        rename_confirm.run_move = real_run_move
    assert resp.status_code == 200
    assert "recovered" in resp.text
    # Disk: the file moved to the new name. Row: not yet committed.
    assert (env.root / "artist/album/001-Renamed.mp3").exists()
    row = env.library_row()
    assert row["path"] == REL
    assert int(row["row_version"]) == 1
    # Op left active; the draft is gone (consumed before the copy).
    conn = _open_conn(env.db)
    (op,) = conn.execute("SELECT state FROM operations").fetchall()
    conn.close()
    assert op["state"] == "applied"
    dconn = _open_conn(env.state / "drafts.db")
    assert dconn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 0
    dconn.close()
    # The library batch is settled to stopped: the op is left active for
    # startup recovery, and stopped is terminal for this tracer.
    (batch,) = env.library_batches()
    assert batch["state"] == "stopped"


def test_confirm_when_run_move_raises_before_any_step(tmp_path: Path) -> None:
    """A failure before any step ran: the op is left ``planned`` and the page
    says it will be recovered at the next startup (recovery re-runs run_move,
    which then does the prechecks fresh)."""
    env = Env(tmp_path)
    assert env.preview("001-Renamed.mp3").status_code == 200
    draft_batch_id = env.draft_batch_id()
    real_run_move = rename_confirm.run_move

    def boom(op, ctx):
        raise OSError("library root vanished")

    rename_confirm.run_move = boom
    try:
        resp = env.client.post(f"/batches/{draft_batch_id}/confirm", data={"csrf_token": env.token})
    finally:
        rename_confirm.run_move = real_run_move
    assert resp.status_code == 200
    assert "recovered" in resp.text
    # Nothing moved on disk, and the op is still planned.
    assert (env.root / REL).read_bytes() == CONTENT
    assert not (env.root / "artist/album/001-Renamed.mp3").exists()
    conn = _open_conn(env.db)
    (op,) = conn.execute("SELECT state FROM operations").fetchall()
    conn.close()
    assert op["state"] == "planned"
    # The library batch is settled to stopped: the op is left planned for
    # startup recovery, and stopped is terminal for this tracer.
    (batch,) = env.library_batches()
    assert batch["state"] == "stopped"


def test_confirm_when_run_move_raises_counts_the_op_into_the_batch(tmp_path: Path) -> None:
    """A raised confirm counts the op into the batch and stops it: total 1,
    failed 1, succeeded 0, state stopped (the op is left active for startup
    recovery; re-tallying belongs to the later batch runner)."""
    env = Env(tmp_path)
    assert env.preview("001-Renamed.mp3").status_code == 200
    draft_batch_id = env.draft_batch_id()
    real_run_move = rename_confirm.run_move

    def boom(op, ctx):
        raise OSError("library root vanished")

    rename_confirm.run_move = boom
    try:
        resp = env.client.post(f"/batches/{draft_batch_id}/confirm", data={"csrf_token": env.token})
    finally:
        rename_confirm.run_move = real_run_move
    assert resp.status_code == 200
    (batch,) = env.library_batches()
    assert batch["state"] == "stopped"
    assert int(batch["total"]) == 1
    assert int(batch["succeeded"]) == 0
    assert int(batch["failed"]) == 1


def test_confirm_with_server_owned_lock_succeeds(tmp_path: Path) -> None:
    """The server process owns the writer lock for its lifetime (PLAN §6.4
    "One writer"): a confirm through an app created with that held lock must
    skip the re-acquisition (a second in-process flock is always denied) and
    commit the rename."""
    env = Env(tmp_path, server_owned_lock=True)
    try:
        assert env.preview("001-Renamed.mp3").status_code == 200
        resp = env.confirm()
        assert resp.status_code == 200
        # Disk: the file was renamed while the server's lock was held.
        assert (env.root / "artist/album/001-Renamed.mp3").read_bytes() == CONTENT
        assert not (env.root / REL).exists()
        # Row: path updated, row_version bumped by one.
        row = env.library_row()
        assert row["path"] == "artist/album/001-Renamed.mp3"
        assert int(row["row_version"]) == 2
        # The batch in library.db completed with one success.
        (batch,) = env.library_batches()
        assert batch["state"] == "completed"
        assert batch["succeeded"] == 1 and batch["failed"] == 0
    finally:
        env.close()


def test_confirm_while_other_holder_has_lock_is_503(tmp_path: Path) -> None:
    """The app was NOT created with the lock ownership: a lock held by another
    holder (here a second in-process flock; cross-process denial works the
    same) refuses the confirm with 503 WRITER_BUSY before any write."""
    env = Env(tmp_path)
    assert env.preview("001-Renamed.mp3").status_code == 200
    other = WriterLock(env.state / "writer.lock")
    other.__enter__()
    try:
        resp = env.confirm()
        assert resp.status_code == 503
        assert "WRITER_BUSY" in resp.text
        # Refused before any write: nothing moved, and the draft survives (it
        # is consumed only after the lock is acquired).
        assert (env.root / REL).read_bytes() == CONTENT
        dconn = _open_conn(env.state / "drafts.db")
        assert dconn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 1
        dconn.close()
    finally:
        other.__exit__(None, None, None)
    # With the lock released, the same draft confirms.
    assert env.confirm().status_code == 200
    assert (env.root / "artist/album/001-Renamed.mp3").read_bytes() == CONTENT


def test_two_inprocess_confirms_concurrent_both_commit(tmp_path: Path) -> None:
    """Edge case (PLAN §6.4): two confirms in flight in one server-owned app.
    Neither re-acquires the lock; SQLite serializes the write transactions and
    each op re-checks its own row (the row_version compare-and-set), so both
    commits land: two files renamed, both batches completed with one success."""
    env = Env(tmp_path, server_owned_lock=True)
    try:
        rel2 = "artist/album/002-Song_2.mp3"
        src2 = env.root / rel2
        src2.write_bytes(b"track-two-bytes")
        st2 = src2.stat()
        conn = _open_conn(env.db)
        file_id2 = FilesRepo(conn).insert_scanned(
            FileRecord(path=Path(rel2), size=st2.st_size, mtime_ns=st2.st_mtime_ns, ext="mp3"),
            "audio",
            NOW,
        )
        conn.commit()
        conn.close()
        assert env.preview("001-Renamed.mp3").status_code == 200
        resp2 = env.client.post(
            f"/files/{file_id2}/rename",
            data={"new_name": "002-Renamed.mp3", "csrf_token": env.token},
        )
        assert resp2.status_code == 200
        dconn = _open_conn(env.state / "drafts.db")
        rows = dconn.execute("SELECT batch_id FROM batches ORDER BY batch_id").fetchall()
        dconn.close()
        first, second = [int(r["batch_id"]) for r in rows]
        # Two clients on two threads: the confirms are in flight at once.
        # Each session gets its own token from its first page render (P2-10).
        client2 = TestClient(env.app, base_url="http://127.0.0.1:8765")
        client2.post("/login", data={"password": TEST_PASSWORD})
        token2 = _token(client2, file_id2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(
                env.client.post, f"/batches/{first}/confirm", data={"csrf_token": env.token}
            )
            f2 = pool.submit(
                client2.post, f"/batches/{second}/confirm", data={"csrf_token": token2}
            )
            r1 = f1.result(timeout=30)
            r2 = f2.result(timeout=30)
        assert r1.status_code == 200
        assert r2.status_code == 200
        # Both files were renamed on disk...
        assert (env.root / "artist/album/001-Renamed.mp3").read_bytes() == CONTENT
        assert (env.root / "artist/album/002-Renamed.mp3").read_bytes() == b"track-two-bytes"
        # ...both rows were bumped exactly once...
        conn = _open_conn(env.db)
        versions = {int(r["row_version"]) for r in conn.execute("SELECT row_version FROM files")}
        conn.close()
        assert versions == {2}
        # ...and both batches completed with one success each.
        batches = env.library_batches()
        assert len(batches) == 2
        assert all(b["state"] == "completed" for b in batches)
        assert all(b["succeeded"] == 1 and b["failed"] == 0 for b in batches)
    finally:
        env.close()


def test_confirm_with_unmounted_mount_point_is_503_library_not_mounted(tmp_path: Path) -> None:
    """PLAN §6.4 "Startup": the config declares ``library_mount`` a mount
    point, but it is currently unmounted (a plain tmp directory, the shape of
    the drive's mount point after unmount) — the confirm is gated before the
    writer lock with 503 LIBRARY_NOT_MOUNTED. The dev layout (flag off, the
    other tests in this file) never takes this gate."""
    env = Env(tmp_path, mount_declared=True)
    assert env.preview("001-Renamed.mp3").status_code == 200
    resp = env.confirm()
    assert resp.status_code == 503
    assert "LIBRARY_NOT_MOUNTED" in resp.text
    # Refused before any write: nothing moved, the draft survives, and no
    # batch was copied into library.db.
    assert (env.root / REL).read_bytes() == CONTENT
    assert not (env.root / "artist/album/001-Renamed.mp3").exists()
    dconn = _open_conn(env.state / "drafts.db")
    assert dconn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 1
    dconn.close()
    assert env.library_batches() == []


def test_confirm_with_a_mounted_declared_mount_point_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other side of the distinguishing signal: the same declared mount
    point that is currently a mount point (simulated with the os.path.ismount
    patch the serve tests use) is not gated — the rename commits."""
    env = Env(tmp_path, mount_declared=True)
    monkeypatch.setattr("os.path.ismount", lambda path: str(path) == str(env.root))
    assert env.preview("001-Renamed.mp3").status_code == 200
    resp = env.confirm()
    assert resp.status_code == 200
    assert (env.root / "artist/album/001-Renamed.mp3").read_bytes() == CONTENT
    assert not (env.root / REL).exists()


def test_preview_stores_the_nfc_name(tmp_path: Path) -> None:
    """A decomposed (NFD) hand-typed name is stored and written NFC (PLAN §6.6).

    A browser may send the typed name in decomposed form. The preview must store
    the NFC-normalised destination -- the value ``validate_relative`` returns --
    in the draft's ``params_json`` so a renamed file is written NFC and the
    committed ``files.path`` is NFC too. The on-disk name is asserted through an
    NFC-normalised comparison: a filesystem may keep its own normalisation form
    (APFS stores decomposed), but the name the tool writes is the NFC one.
    """
    env = Env(tmp_path, rel="a/original.mp3", content=b"nfc-track-bytes")
    nfd_name = unicodedata.normalize("NFD", "songé.mp3")
    resp = env.preview(nfd_name)
    assert resp.status_code == 200
    # The draft op stores the NFC-normalised dst, not the raw (NFD) form.
    dconn = _open_conn(env.state / "drafts.db")
    sql = "SELECT params_json FROM operations ORDER BY op_id DESC LIMIT 1"
    op = dconn.execute(sql).fetchone()
    dconn.close()
    assert op is not None
    nfc = unicodedata.normalize("NFC", "a/songé.mp3")
    assert json.loads(op["params_json"])["dst"] == nfc
    # Confirming renames to the NFC name on disk and in files.path.
    assert env.confirm().status_code == 200
    names = os.listdir(env.root / "a")
    assert len(names) == 1
    assert unicodedata.normalize("NFC", names[0]) == unicodedata.normalize("NFC", "songé.mp3")
    row = env.library_row()
    assert row["path"] == nfc
    assert int(row["row_version"]) == 2
