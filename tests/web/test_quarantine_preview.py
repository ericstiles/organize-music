"""The quarantine preview flow from /dupes (issue organize_music-cpc.7).

Slice 2 of 3 of the duplicates quarantine flow (organize_music-cpc.3,
QUARANTINE_PLAN.md, plan C4): the owner posts a duplicate group and its
chosen keeper to ``POST /dupes/quarantine``. The route validates the
keeper (a non-member or a non-duplicate group is a 422 naming the group),
plans the group with the pure planner
(:mod:`organize_music.ops.plan_quarantine`, cpc.2), saves the units as a
draft in ``state_dir/drafts.db`` (kind ``'quarantine'``, never
``library.db``) and redirects (303) to the preview page
(``GET /dupes/quarantine/{draft_id}``), which lists each move (source ->
``quarantine/<path>``), the kept file, the reclaimable space and a confirm
button carrying the draft id. The confirm itself is slice 3
(organize_music-cpc.8); the keeper radios on ``GET /dupes`` are slice 1
(organize_music-cpc.6).

The tests are copied from the WIP file on
``origin/bd/organize_music-cpc.3`` (commit 6f3eabe), narrowed to this
slice's required cases. One value in the copied WIP test is corrected:
``test_preview_page_lists_moves_and_keeper`` asserted the literal
``"35000"`` with the comment "10_000 + 5_000 (the two copies that move)"
— that sum is 15_000 (the group's reclaimable, keeper flac 30_000), so
the assertion now reads ``"15000"``.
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
    lossless container, so the suggested keeper is the flac.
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


def _default_keeper_post(env: Env) -> tuple[str, TestClient.Response]:
    """Post the group with the D3 default keeper (the flac); return (draft_id, resp)."""
    resp = env.post_quarantine(env.flac)
    assert resp.status_code == 303
    draft_id = env.draft_id()
    assert draft_id is not None
    return draft_id, resp


# --- the required cases (from the issue) -------------------------------------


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
    assert "15000" in text  # 10_000 + 5_000 (the two copies that move)
    # A confirm button carrying the draft id.
    assert f"/batches/drafts/{draft_id}/confirm" in text
    # The configured quarantine folder is named.
    assert str(env.quarantine) in text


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
