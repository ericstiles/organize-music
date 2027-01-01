"""End-to-end test of the quarantine flow from /dupes (issue organize_music-cpc.3).

Part 3 of the quarantine slice (QUARANTINE_PLAN.md, plan C4): the owner picks
a keeper per duplicate group on ``GET /dupes`` (default the planner's D3
suggestion) and posts it to ``POST /dupes/quarantine``. The route plans the
group with the pure planner (:mod:`organize_music.ops.plan_quarantine`,
cpc.2), saves the units as a draft in ``state_dir/drafts.db`` (kind
``'quarantine'``, never ``library.db``) and redirects to the preview page
(``GET /dupes/quarantine/{draft_id}``), which lists each move
(source -> ``quarantine/<path>``), the kept file, the reclaimable space and a
confirm button. The confirm reuses the draft confirm
(``POST /batches/drafts/{draft_id}/confirm``), which now distinguishes the
batch kind from the stored draft kind; it enqueues the ``batch`` job, and the
single job worker runs it: the copies land in the quarantine directory at
their mirrored paths, the keeper stays in place, the rows are parked and the
batch row settles ``'completed'``.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from organize_music.config import load_config
from organize_music.db import drafts_db, migrate
from organize_music.db.files_repo import FilesRepo
from organize_music.models import FileRecord
from organize_music.web.app import create_app
from organize_music.web.auth_store import save_password

NOW = "2026-01-01T00:00:00Z"
PASSWORD = "quarantine-password"
HASH = "hD"
# base_url makes TestClient send an allowed Host header (PLAN §9.4).
BASE_URL = "http://127.0.0.1:8765"
HTML = {"Accept": "text/html"}


def _open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


class Env:
    """A throwaway music tree with one three-member duplicate group, a
    migrated ``library.db``, a configured quarantine directory beside the
    library, and a logged-in web client.

    The group (shared ``audio_hash``): two mp3s (128 kbps, 10 kB and 5 kB)
    and one flac (30 kB, no stored bitrate) — the D3 keeper rule prefers the
    lossless container, so the suggested keeper is the flac. The worker is
    the app's (``app.state.job_worker``): the test drives ``run_once`` from
    the test thread (the TestClient never enters its lifespan, so the
    worker's daemon thread never starts).
    """

    def __init__(self, tmp_path: Path, mutations_enabled: bool = True) -> None:
        self.root = tmp_path / "library"
        self.state = tmp_path / "state"
        self.work = tmp_path / "work"
        self.purge = tmp_path / "purge"
        self.quarantine = tmp_path / "quarantine"
        self.root.mkdir()
        self.state.mkdir()
        self.db = self.state / "library.db"
        conn = _open_conn(self.db)
        migrate(conn, self.db, self.state / "backups", NOW)
        repo = FilesRepo(conn)
        self.a1_rel, self.a2_rel, self.flac_rel = "x/a1.mp3", "x/a2.mp3", "y/b1.flac"
        sizes = {self.a1_rel: 10_000, self.a2_rel: 5_000, self.flac_rel: 30_000}
        exts = {self.a1_rel: "mp3", self.a2_rel: "mp3", self.flac_rel: "flac"}
        ids = {}
        for rel in (self.a1_rel, self.a2_rel, self.flac_rel):
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"\x00" * sizes[rel])
            st = path.stat()
            ids[rel] = repo.insert_scanned(
                FileRecord(path=Path(rel), size=st.st_size, mtime_ns=st.st_mtime_ns, ext=exts[rel]),
                "audio",
                NOW,
            )
        self.a1, self.a2, self.flac = (
            ids[self.a1_rel],
            ids[self.a2_rel],
            ids[self.flac_rel],
        )
        for fid, bitrate in ((self.a1, 128), (self.a2, 128), (self.flac, None)):
            conn.execute(
                "UPDATE files SET audio_hash=?, hash_kind=?, bitrate_kbps=? WHERE file_id=?",
                (HASH, "audio", bitrate, fid),
            )
        conn.commit()
        conn.close()
        overrides = {
            "library": self.root,
            "library_mount": self.root,
            "state_dir": self.state,
            "work_dir": self.work,
            "purge_dir": self.purge,
            "quarantine": self.quarantine,
            "mutations_enabled": mutations_enabled,
            "library_mount_is_mount_point": False,
        }
        save_password(self.state, PASSWORD)
        self.app = create_app(load_config(None, overrides=overrides))
        self.client = TestClient(self.app, base_url=BASE_URL)
        # Every route requires a session (organize_music-6tj.12).
        self.client.post("/login", data={"password": PASSWORD})
        # Every mutation requires the per-session CSRF token (P2-10): the
        # first page render issues it.
        match = re.search(r'name="csrf-token" content="([^"]+)"', self.client.get("/dupes").text)
        assert match is not None
        self.token = match.group(1)

    # --- the flow steps ------------------------------------------------------

    def post_quarantine(
        self,
        keeper: int | str,
        *,
        with_token: bool = True,
        hash_kind: str = "audio",
        audio_hash: str = HASH,
    ) -> TestClient.Response:
        data = {"page": 1, "hash_kind": hash_kind, "audio_hash": audio_hash, "keeper": str(keeper)}
        if with_token:
            data["csrf_token"] = self.token
        return self.client.post("/dupes/quarantine", data=data, follow_redirects=False)

    def post_confirm(self, draft_id: str, *, with_token: bool = True) -> TestClient.Response:
        data = {"csrf_token": self.token} if with_token else {}
        return self.client.post(
            f"/batches/drafts/{draft_id}/confirm", data=data, follow_redirects=False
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

    def draft_count(self) -> int:
        if not (self.state / drafts_db.NAME).exists():
            return 0  # the scratch file was never created
        dconn = _open_conn(self.state / drafts_db.NAME)
        try:
            return int(dconn.execute("SELECT COUNT(*) FROM drafts").fetchone()[0])
        finally:
            dconn.close()

    def draft_row(self, draft_id: str) -> sqlite3.Row | None:
        dconn = _open_conn(self.state / drafts_db.NAME)
        try:
            return dconn.execute("SELECT * FROM drafts WHERE draft_id = ?", (draft_id,)).fetchone()
        finally:
            dconn.close()

    def units_of(self, draft_id: str) -> list[dict[str, object]]:
        row = self.draft_row(draft_id)
        assert row is not None
        return json.loads(row["units_json"] or "[]")

    def get_preview(self, draft_id: str) -> TestClient.Response:
        return self.client.get(f"/dupes/quarantine/{draft_id}", headers=HTML)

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

    def files_row(self, file_id: int) -> sqlite3.Row:
        conn = _open_conn(self.db)
        try:
            return conn.execute("SELECT * FROM files WHERE file_id = ?", (file_id,)).fetchone()
        finally:
            conn.close()

    def library_disk(self) -> set[str]:
        """Every file under the library root as its relative path."""
        return {str(p.relative_to(self.root)) for p in self.root.rglob("*") if p.is_file()}

    def quarantine_disk(self) -> set[str]:
        """Every file under the quarantine directory as its relative path."""
        if not self.quarantine.exists():
            return set()
        return {str(p.relative_to(self.quarantine)) for p in self.quarantine.rglob("*") if p.is_file()}


def _default_keeper_post(env: Env) -> tuple[str, TestClient.Response]:
    """Post the group with the D3 default keeper (the flac); return (draft_id, resp)."""
    resp = env.post_quarantine(env.flac)
    assert resp.status_code == 303
    draft_id = env.draft_id()
    assert draft_id is not None
    return draft_id, resp


# --- the required cases (from the issue) -------------------------------------


def test_dupes_page_shows_keeper_radios_and_action(tmp_path: Path) -> None:
    """GET /dupes renders a keeper radio per member (default the D3 suggested
    keeper, here the lossless flac) and the quarantine action; the rest of
    the page (summary, members, pager) is unchanged."""
    env = Env(tmp_path)
    resp = env.client.get("/dupes")
    assert resp.status_code == 200
    text = resp.text
    # One radio per member, named per group (the radio's name/fields post to
    # the action); the suggested keeper (the flac) is the checked default.
    assert text.count('name="keeper"') == 3
    assert f'value="{env.flac}" checked' in text
    assert f'value="{env.a1}" checked' not in text
    assert f'value="{env.a2}" checked' not in text
    # The action and the note naming the quarantine folder.
    assert "Quarantine copies" in text
    assert "/dupes/quarantine" in text
    assert str(env.quarantine) in text
    # The rest of the page is unchanged: the summary, the members and their
    # links, the pager.
    assert "1 groups" in text
    assert "2 extra copies" in text
    for name in (env.a1_rel, env.a2_rel, env.flac_rel):
        assert name in text
    assert 'href="/files/1"' in text
    assert "Page 1 of 1" in text


def test_post_default_keepers_builds_quarantine_draft(tmp_path: Path) -> None:
    """POST with the default keeper -> 303 to the preview; a draft in
    drafts.db with kind 'quarantine' and one move op per non-keeper (the
    step params carry dst_root='quarantine'); the keeper gets no op."""
    env = Env(tmp_path)
    draft_id, resp = _default_keeper_post(env)
    assert resp.headers["location"] == f"/dupes/quarantine/{draft_id}"
    row = env.draft_row(draft_id)
    assert row is not None
    assert row["kind"] == "quarantine"
    units = env.units_of(draft_id)
    assert [u["file_id"] for u in units] == [env.a1, env.a2]  # member order
    assert env.flac not in [u["file_id"] for u in units]  # the keeper gets no op
    for unit in units:
        assert unit["status"] == "ok"
        steps = unit["steps"]
        assert len(steps) == 1
        params = steps[0]["params"]
        assert params["dst_root"] == "quarantine"  # load-bearing (plan_types)
        assert params["src"] == unit["current"]
        assert params["dst"] == unit["proposed"]
        assert params["via"] is None
        assert params["created_dirs"] == []


def test_preview_page_lists_moves_and_keeper(tmp_path: Path) -> None:
    """The preview page shows each source -> quarantine/<path> destination,
    the kept file, the reclaimable space and a confirm button."""
    env = Env(tmp_path)
    draft_id, _ = _default_keeper_post(env)
    page = env.get_preview(draft_id)
    assert page.status_code == 200
    text = page.text
    for rel in (env.a1_rel, env.a2_rel):
        assert rel in text  # the source
        assert f"quarantine/{rel}" in text  # the mirrored destination
    # The kept file (the flac) and the reclaimable bytes of the group.
    assert env.flac_rel in text
    assert "35000" in text  # 10_000 + 5_000 (the two copies that move)
    # A confirm button carrying the draft id.
    assert f'/batches/drafts/{draft_id}/confirm' in text
    # The configured quarantine folder is named.
    assert str(env.quarantine) in text


def test_confirm_enqueues_batch_job(tmp_path: Path) -> None:
    """Confirm -> a jobs row of kind 'batch' carrying the draft's integer
    reservation id; the HTTP handler itself moved nothing."""
    env = Env(tmp_path)
    draft_id, _ = _default_keeper_post(env)
    before = env.library_disk() | env.quarantine_disk()
    resp = env.post_confirm(draft_id)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/jobs"
    jobs = env.jobs()
    assert len(jobs) == 1
    assert (jobs[0]["kind"], jobs[0]["state"]) == ("batch", "queued")
    batch_id = jobs[0]["batch_id"]
    assert isinstance(batch_id, int)
    # The reservation row in library.db the job's foreign key points at.
    reservation = env.lib_batch(batch_id)
    assert (reservation["kind"], reservation["state"]) == ("quarantine", "discarded")
    # The scratch rows the handler will read.
    scratch = env.scratch_batch(batch_id)
    assert (scratch["kind"], scratch["state"]) == ("quarantine", "draft")
    # The handler moved nothing: no file on either tree changed.
    assert env.library_disk() | env.quarantine_disk() == before
    # The uuid drafts row was consumed.
    assert env.draft_row(draft_id) is None


def test_confirm_refused_when_mutations_disabled(tmp_path: Path) -> None:
    """mutations_enabled=False -> the existing gate's 403; no job, the draft
    is untouched."""
    env = Env(tmp_path, mutations_enabled=False)
    draft_id, _ = _default_keeper_post(env)
    resp = env.post_confirm(draft_id)
    assert resp.status_code == 403
    assert "mutations are disabled" in resp.text
    assert env.jobs() == []
    assert env.draft_row(draft_id) is not None


def test_post_invalid_keeper_is_422(tmp_path: Path) -> None:
    """A keeper that is not a member of the group -> 422 with a message
    naming the group; no draft row written."""
    env = Env(tmp_path)
    resp = env.post_quarantine(999, audio_hash=HASH)
    assert resp.status_code == 422
    assert "999" in resp.text  # the bad id is named
    assert HASH in resp.text  # the group is named
    assert env.draft_count() == 0  # nothing was written
    # The planner's own rule agrees: a non-member override quarantines the
    # group's members as invalid units, so the 422 keeps them out of drafts.
    resp = env.post_quarantine(env.a1, audio_hash="hOTHER")
    assert resp.status_code == 422  # a group that does not exist
    assert env.draft_count() == 0


def test_post_without_csrf_is_403(tmp_path: Path) -> None:
    """The existing middleware behaviour: no token -> 403, nothing written."""
    env = Env(tmp_path)
    resp = env.post_quarantine(env.flac, with_token=False)
    assert resp.status_code == 403
    assert "CSRF" in resp.text
    assert env.draft_count() == 0


def test_missing_db_is_503(tmp_path: Path) -> None:
    """No database -> the 503 'run the scan first' page, never a 500, for
    the POST and the preview GET; the request never creates the file."""
    env = Env(tmp_path)
    env.db.unlink()  # a fresh state_dir has no library.db
    resp = env.post_quarantine(env.flac)
    assert resp.status_code == 503
    assert not env.db.exists(), "POST /dupes/quarantine must not create library.db"
    resp = env.get_preview("0" * 32)
    assert resp.status_code == 503


# --- end to end: the worker runs the confirmed job ----------------------------


def test_confirm_then_worker_quarantines_copies(tmp_path: Path) -> None:
    """The full chain: post, confirm, and the run_once worker — the copies
    land in the quarantine directory at their mirrored paths, the keeper
    stays in place, the rows are parked, the batch row is 'completed' and
    the group has left the Duplicates page."""
    env = Env(tmp_path)
    draft_id, _ = _default_keeper_post(env)
    resp = env.post_confirm(draft_id)
    assert resp.status_code == 303
    job_row = env.jobs()[0]
    batch_id = job_row["batch_id"]
    assert env.run_worker() is True
    job = env.jobs()[0]
    assert job["state"] == "succeeded"
    result = json.loads(job["result_json"])
    assert result["state"] == "completed"
    assert (result["succeeded"], result["failed"], result["skipped"]) == (2, 0, 0)
    # The copies are in the quarantine directory, mirrored, byte-identical.
    assert env.quarantine_disk() == {env.a1_rel, env.a2_rel}
    assert (env.quarantine / env.a1_rel).read_bytes() == b"\x00" * 10_000
    assert (env.quarantine / env.a2_rel).read_bytes() == b"\x00" * 5_000
    # The keeper is in place; the library holds only the flac now.
    assert env.library_disk() == {env.flac_rel}
    # The moved rows are parked exactly like purged originals (plan D2).
    for file_id, rel in ((env.a1, env.a1_rel), (env.a2, env.a2_rel)):
        row = env.files_row(file_id)
        assert row["status"] == "gone"
        assert row["path"] is None
        assert row["path_key"] is None  # the key is yielded
        assert row["last_path"] == rel  # the quarantine-relative path
        assert row["purged_at"] is not None
    keeper_row = env.files_row(env.flac)
    assert (keeper_row["status"], keeper_row["path"]) == ("present", env.flac_rel)
    # The draft was consumed, the scratch batch with it; the reservation row
    # stays 'discarded', and the handler ran its own batch row: completed.
    assert env.draft_row(draft_id) is None
    assert env.scratch_batch(batch_id) is None
    assert env.lib_batch(batch_id)["state"] == "discarded"
    handler = [b for b in env.all_lib_batches() if b["batch_id"] != batch_id][0]
    assert (handler["kind"], handler["state"]) == ("quarantine", "completed")
    # The group has left the Duplicates page (the de-dup is visible).
    page = env.client.get("/dupes")
    assert page.status_code == 200
    assert 'class="dupe-group"' not in page.text
