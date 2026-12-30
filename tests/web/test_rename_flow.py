"""End-to-end test of the rename-by-pattern flow (issue organize_music-dnl.14.4).

Part 4 of 4 of the rename-by-pattern pages (PLAN §9.3 screen 3, §6.4,
catalogue P4-6). The chain, in-process, against a throwaway music tree:
preview (``POST /batches/rename/preview``) then confirm
(``POST /batches/drafts/{draft_id}/confirm``) then the single job worker
running the enqueued ``batch`` job (``JobWorker.run_once``). Two tagged
audio files and the folder's ``cover.jpg`` move to the template
destination, the cover follows (PLAN §6.8), the rows follow the files and
the emptied source folder is cleaned up. A ``files`` row that changes
after the preview (its ``row_version`` bumps, as a scan would) makes the
worker fail the job with ``PREVIEW_STALE``: nothing is written, the
scratch draft rows are kept, and the jobs page shows the re-preview hint
(organize_music-dnl.14.3).

The single-file rename tracer (P1-18: ``/files/{id}/rename`` and
``POST /batches/{id}/confirm``) is removed with this part: its URLs are
gone, the pattern flow is the only rename path, and its tests go with it
(its result page, ``batch_result.html``, and the tracer e2e script are
removed too).
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from organize_music.config import load_config
from organize_music.db import drafts_db, migrate, selections
from organize_music.db.files_repo import FilesRepo
from organize_music.models import FileRecord
from organize_music.naming_vocab import DEFAULT_TEMPLATE
from organize_music.web.app import create_app
from organize_music.web.auth_store import save_password

NOW = "2026-01-01T00:00:00Z"
PASSWORD = "flow-password"
CONTENT = b"\x00track-one-audio-bytes\x00"
ART_CONTENT = b"\xff\xd8\xffart-bytes\xff\xd9"
TEST_PASSWORD = "test-password"
# base_url makes TestClient send an allowed Host header (PLAN §9.4).
BASE_URL = "http://127.0.0.1:8765"

STALE_MESSAGE = "Files changed since preview."
RENAME_FORM_LINK = 'href="/batches/rename"'


def _open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


class Env:
    """A throwaway music tree, a migrated library.db, a selection snapshot,
    and a logged-in web client.

    Two tagged audio files (``Old/a.mp3``, ``Old/b.mp3``) sharing artist
    and album (the default template plans them into
    ``Carbon_Leaf/Echo_Echo/``) and the folder's ``cover.jpg`` (``kind='art'``,
    not in the snapshot: ``plan_art`` picks it up from the batch's folders).
    The worker is the app's (``app.state.job_worker``): the test drives
    ``run_once`` from the test thread (the TestClient never enters its
    lifespan, so the worker's daemon thread never starts).
    """

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "library"
        self.state = tmp_path / "state"
        self.work = tmp_path / "work"
        self.purge = tmp_path / "purge"
        self.root.mkdir()
        self.state.mkdir()
        self.db = self.state / "library.db"
        conn = _open_conn(self.db)
        migrate(conn, self.db, self.state / "backups", NOW)
        repo = FilesRepo(conn)
        self.a_rel, self.b_rel, self.cover_rel = "Old/a.mp3", "Old/b.mp3", "Old/cover.jpg"
        ids = {}
        for rel in (self.a_rel, self.b_rel):
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(CONTENT)
            st = path.stat()
            ids[rel] = repo.insert_scanned(
                FileRecord(path=Path(rel), size=st.st_size, mtime_ns=st.st_mtime_ns, ext="mp3"),
                "audio",
                NOW,
            )
        cover = self.root / self.cover_rel
        cover.write_bytes(ART_CONTENT)
        st = cover.stat()
        ids[self.cover_rel] = repo.insert_scanned(
            FileRecord(
                path=Path(self.cover_rel), size=st.st_size, mtime_ns=st.st_mtime_ns, ext="jpg"
            ),
            "art",
            NOW,
        )
        self.a, self.b, self.cover = ids[self.a_rel], ids[self.b_rel], ids[self.cover_rel]
        self._tag(conn, self.a, "Learn To Fly", 1, 128)
        self._tag(conn, self.b, "Another Song", 2, 320)
        conn.commit()
        conn.close()
        overrides = {
            "library": self.root,
            "library_mount": self.root,
            "state_dir": self.state,
            "work_dir": self.work,
            "purge_dir": self.purge,
            "mutations_enabled": True,
            "library_mount_is_mount_point": False,
        }
        save_password(self.state, PASSWORD)
        self.app = create_app(load_config(None, overrides=overrides))
        self.client = TestClient(self.app, base_url=BASE_URL)
        # Every route requires a session (organize_music-6tj.12).
        self.client.post("/login", data={"password": PASSWORD})
        # Every mutation requires the per-session CSRF token (P2-10): the
        # first page render issues it.
        html = self.client.get("/batches/rename").text
        match = re.search(r'name="csrf-token" content="([^"]+)"', html)
        assert match is not None
        self.token = match.group(1)
        # The selection snapshot: the two audio files (the art is planned
        # from the folders, not the snapshot).
        dconn = drafts_db.open_drafts(self.state / drafts_db.NAME)
        self.snapshot = selections.create(dconn, NOW, ids=[self.a, self.b])
        dconn.close()

    def _tag(
        self, conn: sqlite3.Connection, file_id: int, title: str, track: int, bitrate: int
    ) -> None:
        conn.execute(
            "UPDATE files SET artist='Carbon Leaf', artist_src='tag', "
            "album='Echo Echo', album_src='tag', title=?, title_src='tag', "
            "track_number=?, track_number_src='tag', bitrate_kbps=? WHERE file_id=?",
            (title, track, bitrate, file_id),
        )

    # --- the flow steps ------------------------------------------------------

    def post_preview(self) -> TestClient.Response:
        return self.client.post(
            "/batches/rename/preview",
            data={
                "csrf_token": self.token,
                "snapshot_id": self.snapshot,
                "template": DEFAULT_TEMPLATE,
            },
        )

    def draft_id(self) -> str | None:
        dconn = _open_conn(self.state / drafts_db.NAME)
        try:
            row = dconn.execute(
                "SELECT draft_id FROM drafts ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
            return str(row["draft_id"]) if row is not None else None
        finally:
            dconn.close()

    def draft_row(self, draft_id: str) -> sqlite3.Row | None:
        dconn = _open_conn(self.state / drafts_db.NAME)
        try:
            return dconn.execute("SELECT * FROM drafts WHERE draft_id = ?", (draft_id,)).fetchone()
        finally:
            dconn.close()

    def post_confirm(self, draft_id: str) -> TestClient.Response:
        return self.client.post(
            f"/batches/drafts/{draft_id}/confirm",
            data={"csrf_token": self.token},
            follow_redirects=False,
        )

    def run_worker(self) -> bool:
        """Run the app's single job worker over the queued batch job."""
        return self.app.state.job_worker.run_once()

    # --- observation ---------------------------------------------------------

    def jobs(self) -> list[sqlite3.Row]:
        conn = _open_conn(self.db)
        try:
            return list(conn.execute("SELECT * FROM jobs ORDER BY job_id"))
        finally:
            conn.close()

    def lib_batch(self, batch_id: int) -> sqlite3.Row | None:
        conn = _open_conn(self.db)
        try:
            return conn.execute("SELECT * FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
        finally:
            conn.close()

    def all_lib_batches(self) -> list[sqlite3.Row]:
        conn = _open_conn(self.db)
        try:
            return list(conn.execute("SELECT * FROM batches ORDER BY batch_id"))
        finally:
            conn.close()

    def scratch_batch(self, batch_id: int) -> sqlite3.Row | None:
        dconn = _open_conn(self.state / drafts_db.NAME)
        try:
            return dconn.execute("SELECT * FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
        finally:
            dconn.close()

    def scratch_ops(self, batch_id: int) -> list[sqlite3.Row]:
        dconn = _open_conn(self.state / drafts_db.NAME)
        try:
            return list(
                dconn.execute(
                    "SELECT * FROM operations WHERE batch_id = ? ORDER BY unit_seq, step_seq",
                    (batch_id,),
                )
            )
        finally:
            dconn.close()

    def files_row(self, file_id: int) -> sqlite3.Row:
        conn = _open_conn(self.db)
        try:
            return conn.execute("SELECT * FROM files WHERE file_id = ?", (file_id,)).fetchone()
        finally:
            conn.close()

    def bump_row(self, file_id: int) -> None:
        """Simulate an external change (a scan) after the preview: the row's
        size changes and its ``row_version`` bumps (the handler's
        ``PREVIEW_STALE`` check is keyed on ``row_version``)."""
        conn = _open_conn(self.db)
        try:
            conn.execute(
                "UPDATE files SET size = size + 5, row_version = row_version + 1 WHERE file_id = ?",
                (file_id,),
            )
            conn.commit()
        finally:
            conn.close()

    def disk(self) -> set[str]:
        """Every file under the library root as its relative path."""
        return {str(path.relative_to(self.root)) for path in self.root.rglob("*") if path.is_file()}


# --- the required cases (from the issue) ------------------------------------


def test_preview_confirm_worker_moves_the_files_and_the_cover(tmp_path: Path) -> None:
    """The full chain: preview, confirm, and the ``run_once`` worker moving
    the files on the throwaway tree — the audio to the template destination
    and the folder's cover.jpg following it (PLAN §6.8)."""
    env = Env(tmp_path)
    resp = env.post_preview()
    assert resp.status_code == 200
    draft_id = env.draft_id()
    assert draft_id is not None  # the preview saved its draft
    resp = env.post_confirm(draft_id)
    # 303 to the jobs page; exactly one batch job, queued.
    assert resp.status_code == 303
    assert resp.headers["location"] == "/jobs"
    jobs = env.jobs()
    assert len(jobs) == 1
    kind, state, batch_id = jobs[0]["kind"], jobs[0]["state"], jobs[0]["batch_id"]
    assert (kind, state) == ("batch", "queued")
    assert isinstance(batch_id, int)
    # The library holds the reservation row (the job's foreign key target).
    reservation = env.lib_batch(batch_id)
    assert (reservation["kind"], reservation["state"]) == ("rename", "discarded")
    # The worker runs the job.
    assert env.run_worker() is True
    # The job succeeded with all three units (two audio plus the cover).
    job = env.jobs()[0]
    assert job["state"] == "succeeded"
    result = json.loads(job["result_json"])
    assert result["state"] == "completed"
    assert (result["succeeded"], result["failed"], result["skipped"]) == (3, 0, 0)
    # The files moved; the cover followed; the emptied source folder is gone.
    assert env.disk() == {
        "Carbon_Leaf/Echo_Echo/01-Learn_To_Fly.mp3",
        "Carbon_Leaf/Echo_Echo/02-Another_Song.mp3",
        "Carbon_Leaf/Echo_Echo/cover.jpg",
    }
    assert (env.root / "Carbon_Leaf/Echo_Echo/01-Learn_To_Fly.mp3").read_bytes() == CONTENT
    assert (env.root / "Carbon_Leaf/Echo_Echo/02-Another_Song.mp3").read_bytes() == CONTENT
    assert (env.root / "Carbon_Leaf/Echo_Echo/cover.jpg").read_bytes() == ART_CONTENT
    assert not (env.root / "Old").exists()
    # The rows follow the files (still present, version bumped by the commit).
    for file_id, dest in (
        (env.a, "Carbon_Leaf/Echo_Echo/01-Learn_To_Fly.mp3"),
        (env.b, "Carbon_Leaf/Echo_Echo/02-Another_Song.mp3"),
        (env.cover, "Carbon_Leaf/Echo_Echo/cover.jpg"),
    ):
        row = env.files_row(file_id)
        assert row["path"] == dest
        assert row["status"] == "present"
        assert row["row_version"] == 2
    # The draft was consumed (by the confirm), the scratch batch by the
    # handler; the reservation row stays 'discarded'.
    assert env.draft_row(draft_id) is None
    assert env.scratch_batch(batch_id) is None
    assert env.lib_batch(batch_id)["state"] == "discarded"
    # The handler ran its own batch row: completed with three successes.
    handler_batches = [b for b in env.all_lib_batches() if b["batch_id"] != batch_id]
    assert len(handler_batches) == 1
    handler = handler_batches[0]
    assert (handler["state"], handler["succeeded"], handler["failed"], handler["skipped"]) == (
        "completed",
        3,
        0,
        0,
    )
    # The jobs page shows the finished job with its result counts.
    page = env.client.get("/jobs")
    assert page.status_code == 200
    assert "3 succeeded" in page.text
    assert "0 failed" in page.text
    assert "0 skipped" in page.text


def test_stale_row_after_preview_fails_the_job_with_preview_stale(tmp_path: Path) -> None:
    """A row that changes after the preview (row_version bumped): the confirm
    still enqueues the job (the check is the handler's, at run time), the
    worker fails it with PREVIEW_STALE, and nothing was written."""
    env = Env(tmp_path)
    resp = env.post_preview()
    assert resp.status_code == 200
    draft_id = env.draft_id()
    assert draft_id is not None
    # The row changes after the preview, before the confirm (as a scan would).
    env.bump_row(env.a)
    resp = env.post_confirm(draft_id)
    # The confirm does not check rows: it enqueues and redirects.
    assert resp.status_code == 303
    assert resp.headers["location"] == "/jobs"
    jobs = env.jobs()
    assert len(jobs) == 1
    batch_id = jobs[0]["batch_id"]
    before = env.disk()
    assert env.run_worker() is True
    job = env.jobs()[0]
    assert job["state"] == "failed"
    assert job["error_code"] == "PREVIEW_STALE"
    assert job["result_json"] is None  # a failed job carries no result
    # Nothing was written: the disk is unchanged and the rows are.
    assert env.disk() == before
    assert env.files_row(env.a)["path"] == env.a_rel
    assert env.files_row(env.b)["path"] == env.b_rel
    assert env.files_row(env.cover)["path"] == env.cover_rel
    # The library holds the reservation row only (no copied batch/ops); the
    # scratch draft rows are kept for a re-preview.
    assert [b["state"] for b in env.all_lib_batches()] == ["discarded"]
    assert env.scratch_batch(batch_id) is not None
    assert len(env.scratch_ops(batch_id)) == 3  # the two audio and the cover
    # The uuid drafts row was consumed by the confirm (as usual).
    assert env.draft_row(draft_id) is None
    # The jobs page shows the re-preview hint (organize_music-dnl.14.3).
    page = env.client.get("/jobs")
    assert page.status_code == 200
    assert STALE_MESSAGE in page.text
    assert RENAME_FORM_LINK in page.text
    assert "Nothing was written." in page.text


def test_tracer_rename_one_urls_are_gone(tmp_path: Path) -> None:
    """The single-file rename tracer (P1-18) is removed with this part: its
    form, its preview and its confirm URL are gone, and the pattern flow is
    the only rename path (its tests went with it)."""
    env = Env(tmp_path)
    # The tracer's form page and its preview are gone.
    assert env.client.get(f"/files/{env.a}/rename").status_code == 404
    resp = env.client.post(
        f"/files/{env.a}/rename", data={"new_name": "renamed.mp3", "csrf_token": env.token}
    )
    assert resp.status_code == 404
    # The tracer's confirm URL (integer id) is gone: the pattern flow's
    # confirm lives under /batches/drafts/ and is unaffected.
    resp = env.client.post(
        "/batches/1/confirm", data={"csrf_token": env.token}, follow_redirects=False
    )
    assert resp.status_code == 404
    assert env.client.get("/batches/rename").status_code == 200  # the new flow is here
