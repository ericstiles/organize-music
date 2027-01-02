"""Tests for the edit-field preview page (issue organize_music-mau.19).

Slice 2 of 3 of the edit screen (PLAN §9.3 screen 4): the owner posts the
edit form (slice 1, organize_music-mau.18, ``GET /edit``) — a field, a new
value, and the "also re-apply pattern" checkbox — to
``POST /batches/edit/preview``. The route loads the snapshot's rows,
computes the planner inputs (the taken collision keys from the database
plus a disk listing, C5; the purge folder's keys, §6.9) and plans with the
pure planner (``ops.plan_edit``), saves the units as a draft in
``state_dir/drafts.db`` (kind ``'edit'``, never ``library.db``, PLAN §6.4)
and renders the preview: per unit the current value to the new value, the
current path to the new path, and a status badge (``ok``, ``unchanged``,
``unsupported``, ``renamed_copy``). The preview changes nothing on disk or
in ``library.db``: the only write is the one scratch draft row.

Required cases (from the issue):
* ``test_preview_lists_tag_and_path_changes_and_changes_nothing``
* ``test_preview_wma_rows_show_unsupported``
* ``test_preview_stores_edit_draft``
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
PASSWORD = "edit-preview-password"
CONTENT = b"\x00track-one-audio-bytes\x00"
BASE_URL = "http://127.0.0.1:8765"

# The fixture tree: A is already organised per DEFAULT_TEMPLATE
# (${{artist}}/${{album}}/${{track}}-${{title}}.${{ext}}) and re-paths on an
# edit; B and D sit in a junk folder (retag only, no move); C is a .wma
# (the tag writer cannot write it: unsupported).
A_REL = "Carbon_Leaf/Echo_Echo/01-Learn_To_Fly.mp3"
B_REL = "junk/somewhere/02-Behind_Your_Eyes.mp3"
C_REL = "junk/1-Foo.wma"
D_REL = "junk/d/03-Bar.mp3"
A_DEST = "Cl/Echo_Echo/01-Learn_To_Fly.mp3"
A_TITLE_DEST = "Carbon_Leaf/Echo_Echo/01-Bar.mp3"


def _open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


class Env:
    """A library with four audio files, a migrated ``library.db`` with the
    tag columns filled, a selection snapshot of all four, and a logged-in
    web client with the per-session CSRF token (P2-10).
    """

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "library"
        self.state = tmp_path / "state"
        self.work = tmp_path / "work"
        self.purge = tmp_path / "purge"
        self.state.mkdir()
        self.db = self.state / "library.db"
        self.snapshot_id: str | None = None
        self._scan()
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
        # form page's render issues it into the <meta> tag.
        page = self.client.get(f"/edit?snapshot_id={self.snapshot_id}")
        match = re.search(r'name="csrf-token" content="([^"]+)"', page.text)
        assert match is not None
        self.token = match.group(1)

    # --- the fixture -------------------------------------------------------

    def _scan(self) -> None:
        tags = {
            A_REL: ("Carbon Leaf", "Echo Echo", "1", "Learn To Fly"),
            B_REL: ("Carbon Leaf", "Echo Echo", "2", "Behind Your Eyes"),
            C_REL: ("Carbon Leaf", "Echo Echo", "3", "Foo"),
            D_REL: ("Other", None, "3", "Bar"),
        }
        exts = {A_REL: "mp3", B_REL: "mp3", C_REL: "wma", D_REL: "mp3"}
        conn = _open_conn(self.db)
        migrate(conn, self.db, self.state / "backups", NOW)
        repo = FilesRepo(conn)
        ids = {}
        for rel, (artist, album, track, title) in tags.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(CONTENT)
            st = path.stat()
            file_id = repo.insert_scanned(
                FileRecord(path=Path(rel), size=st.st_size, mtime_ns=st.st_mtime_ns, ext=exts[rel]),
                "audio",
                NOW,
            )
            ids[rel] = file_id
            conn.execute(
                "UPDATE files SET artist = ?, album = ?, track_number = ?, title = ? "
                "WHERE file_id = ?",
                (artist, album, track, title, file_id),
            )
        conn.commit()
        conn.close()
        dconn = drafts_db.open_drafts(self.state / drafts_db.NAME)
        try:
            self.snapshot_id = selections.create(
                dconn, NOW, ids=[ids[A_REL], ids[B_REL], ids[C_REL], ids[D_REL]]
            )
        finally:
            dconn.close()
        self.a, self.b, self.c, self.d = ids[A_REL], ids[B_REL], ids[C_REL], ids[D_REL]

    # --- the flow steps ------------------------------------------------------

    def post(
        self,
        field: str,
        value: str,
        *,
        reapply: bool = True,
        with_token: bool = True,
        snapshot_id: str | None = None,
    ) -> TestClient.Response:
        data = {
            "snapshot_id": snapshot_id if snapshot_id is not None else self.snapshot_id,
            "field": field,
            "value": value,
        }
        if reapply:
            data["reapply_pattern"] = "1"
        if with_token:
            data["csrf_token"] = self.token
        return self.client.post("/batches/edit/preview", data=data, follow_redirects=False)

    def unlogged(self) -> TestClient:
        """A fresh client on the same app, without a session."""
        return TestClient(self.app, base_url=BASE_URL)

    # --- the state probes (the preview must change nothing) -------------------

    def files_dump(self) -> list[tuple[object, ...]]:
        conn = _open_conn(self.db)
        try:
            return [tuple(row) for row in conn.execute("SELECT * FROM files ORDER BY file_id")]
        finally:
            conn.close()

    def batches_count(self) -> int:
        conn = _open_conn(self.db)
        try:
            return int(conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0])
        finally:
            conn.close()

    def disk_files(self) -> list[str]:
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*") if p.is_file())

    def draft_count(self) -> int:
        if not (self.state / drafts_db.NAME).exists():
            return 0  # the scratch file was never created
        dconn = _open_conn(self.state / drafts_db.NAME)
        try:
            return int(dconn.execute("SELECT COUNT(*) FROM drafts").fetchone()[0])
        finally:
            dconn.close()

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

    def units_of(self, draft_id: str) -> list[dict[str, object]]:
        row = self.draft_row(draft_id)
        assert row is not None
        return json.loads(row["units_json"] or "[]")


# --- the required cases (from the issue) -------------------------------------


def test_preview_lists_tag_and_path_changes_and_changes_nothing(tmp_path: Path) -> None:
    """POST artist -> Cl: the page lists the value change (Carbon Leaf -> Cl)
    and, for the organised row A, the path change (re-path); the junk-folder
    rows stay where they are and the .wma is unsupported. Nothing changes:
    the files table, the disk tree and the batches table are untouched, the
    purge folder is not created, and the only write is the one draft row."""
    env = Env(tmp_path)
    pre_files, pre_disk = env.files_dump(), env.disk_files()
    assert env.batches_count() == 0
    resp = env.post("artist", "Cl")
    assert resp.status_code == 200
    text = resp.text
    # The value column: the current value and the new value.
    assert "Carbon Leaf" in text
    assert "Cl" in text
    # A is organised: the tag change re-paths it (current path -> new path).
    assert A_REL in text
    assert A_DEST in text
    # B and D are in the junk folder: the paths do not move.
    assert B_REL in text
    assert D_REL in text
    # The badges: the editable rows are ok, the .wma is unsupported.
    assert "badge-ok" in text
    assert "badge-unsupported" in text
    # The confirm form posts the stored draft to the shared confirm route.
    draft_id = env.draft_id()
    assert draft_id is not None
    assert f"/batches/drafts/{draft_id}/confirm" in text
    # Changes nothing on disk or in the library database.
    assert env.files_dump() == pre_files
    assert env.disk_files() == pre_disk
    assert env.batches_count() == 0
    assert not (env.purge / A_REL).exists()
    # The only write is the one scratch draft row.
    assert env.draft_count() == 1


def test_preview_wma_rows_show_unsupported(tmp_path: Path) -> None:
    """A .wma in the selection is an ``unsupported`` unit: the page shows the
    badge and no new value, and the draft carries no retag step for it, while
    the editable rows plan normally (the already-organised one re-paths)."""
    env = Env(tmp_path)
    resp = env.post("title", "Bar")
    assert resp.status_code == 200
    text = resp.text
    assert "badge-unsupported" in text
    assert C_REL in text
    assert A_REL in text
    assert A_TITLE_DEST in text  # A re-paths with the new title
    assert "badge-unchanged" in text  # D already carries the title "Bar"
    units = {u["file_id"]: u for u in env.units_of(env.draft_id())}
    assert units[env.c]["status"] == "unsupported"
    assert units[env.c]["steps"] == []
    assert units[env.a]["status"] == "ok"
    assert units[env.a]["proposed"] == A_TITLE_DEST


def test_preview_stores_edit_draft(tmp_path: Path) -> None:
    """The preview stores one drafts row: kind 'edit', the validated request
    (field, value, snapshot) plus the preview-time description, and the
    planned units with their captured preconditions (A: retag + move, B:
    retag only, C: step-less unsupported, D: unchanged)."""
    env = Env(tmp_path)
    resp = env.post("artist", "Cl")
    assert resp.status_code == 200
    draft_id = env.draft_id()
    assert draft_id is not None
    row = env.draft_row(draft_id)
    assert row is not None
    assert row["kind"] == "edit"
    request = json.loads(row["request_json"] or "{}")
    assert request["field"] == "artist"
    assert request["value"] == "Cl"
    assert request["snapshot_id"] == env.snapshot_id
    assert DEFAULT_TEMPLATE in row["request_json"]
    units = {u["file_id"]: u for u in env.units_of(draft_id)}
    assert [u["file_id"] for u in env.units_of(draft_id)] == [
        env.a,
        env.b,
        env.c,
        env.d,
    ]  # snapshot order
    a = units[env.a]
    assert a["status"] == "ok"
    assert a["current"] == A_REL
    assert a["proposed"] == A_DEST
    assert [s["kind"] for s in a["steps"]] == ["retag", "move"]
    retag = a["steps"][0]["params"]
    assert retag["before"] == {"artist": "Carbon Leaf"}
    assert retag["after"] == {"artist": "Cl"}
    assert retag["parked"] == A_REL  # empty purge folder: the plain name
    move = a["steps"][1]["params"]
    assert move["src"] == A_REL
    assert move["dst"] == A_DEST
    b = units[env.b]
    assert b["status"] == "ok"
    assert b["proposed"] == B_REL  # junk folder: retag in place, no move
    assert [s["kind"] for s in b["steps"]] == ["retag"]
    assert units[env.c]["status"] == "unsupported"
    assert units[env.d]["status"] == "ok"  # "Other" -> "Cl": retag in place
    assert [s["kind"] for s in units[env.d]["steps"]] == ["retag"]
    # The captured preconditions are the row's values at preview time.
    for fid in (env.a, env.b, env.c, env.d):
        unit = units[fid]
        assert unit["expect_path"] is not None
        assert int(unit["size"]) > 0
        assert int(unit["row_version"]) >= 1


# --- the form and the guards ---------------------------------------------------


def test_preview_reapply_off_keeps_paths(tmp_path: Path) -> None:
    """Without the re-apply checkbox the edit retags in place: no row gets a
    move step and every proposed path equals its current path."""
    env = Env(tmp_path)
    resp = env.post("artist", "Cl", reapply=False)
    assert resp.status_code == 200
    units = {u["file_id"]: u for u in env.units_of(env.draft_id())}
    assert [s["kind"] for s in units[env.a]["steps"]] == ["retag"]
    for fid in (env.a, env.b, env.d):
        assert units[fid]["proposed"] is not None
        assert units[fid]["current"] == units[fid]["proposed"]
    request = json.loads(env.draft_row(env.draft_id())["request_json"] or "{}")
    assert request.get("template") is None


def test_preview_invalid_field_is_422(tmp_path: Path) -> None:
    """A field the planner cannot edit is a 422 INVALID_INPUT, no draft."""
    env = Env(tmp_path)
    resp = env.post("bitrate_kbps", "128")
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text
    assert env.draft_count() == 0


def test_preview_bad_int_value_is_422(tmp_path: Path) -> None:
    """An integer field with a non-integer value is a 422, no draft."""
    env = Env(tmp_path)
    resp = env.post("track_number", "abc")
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text
    assert env.draft_count() == 0


def test_preview_out_of_range_value_is_422(tmp_path: Path) -> None:
    """A year outside the writer's range is a 422, no draft."""
    env = Env(tmp_path)
    resp = env.post("year", "99999")
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text
    assert env.draft_count() == 0


def test_preview_unknown_snapshot_is_422(tmp_path: Path) -> None:
    """A snapshot the scratch database holds no rows for is a 422, no draft."""
    env = Env(tmp_path)
    resp = env.post("artist", "Cl", snapshot_id="0" * 32)
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text
    assert env.draft_count() == 0


def test_preview_missing_snapshot_is_422(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.post("artist", "Cl", snapshot_id="")
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text
    assert env.draft_count() == 0


def test_preview_without_csrf_is_403(tmp_path: Path) -> None:
    """The middleware behaviour: no token -> 403, nothing written."""
    env = Env(tmp_path)
    resp = env.post("artist", "Cl", with_token=False)
    assert resp.status_code == 403
    assert "CSRF" in resp.text
    assert env.draft_count() == 0


def test_preview_requires_login(tmp_path: Path) -> None:
    env = Env(tmp_path)
    client = env.unlogged()
    # For POST the CSRF gate runs before the route's login guard (the session
    # has no token), so an unauthenticated POST is refused with 403, never
    # processed — the same behaviour as the other POST routes (test_csrf,
    # test_rename_form).
    resp = client.post(
        "/batches/edit/preview",
        data={"snapshot_id": env.snapshot_id, "field": "artist", "value": "Cl"},
        headers={"Accept": "text/html"},
        follow_redirects=False,
    )
    assert resp.status_code == 403
    assert "CSRF token missing or wrong" in resp.text
    assert env.draft_count() == 0


def test_preview_with_a_missing_database_is_503(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.db.unlink()
    for suffix in ("-wal", "-shm"):
        side = Path(str(env.db) + suffix)
        if side.is_file():
            side.unlink()
    assert env.post("artist", "Cl").status_code == 503
    assert not env.db.exists(), "the POST must not create library.db"
