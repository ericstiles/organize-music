"""Tests for the rename-by-pattern preview POST (issue organize_music-dnl.14.7).

Part 3 of 3 of the rename-by-pattern preview page (organize_music-dnl.14.1,
PLAN §9.3 screen 3): ``POST /batches/rename/preview`` with a valid template
resolves the selection snapshot, plans the units
(:func:`organize_music.web.rename_preview.build_preview`), saves them as one
draft row in ``state_dir/drafts.db`` and renders ``preview.html``.

* The preview shows each unit's current and proposed paths, a badge per unit
  (``ok``, ``unchanged``, ``renamed_copy``, ``invalid``, ``unsupported``) and
  the status counts.
* A collision plans ``renamed_copy`` for the lower-bitrate claim.
* A per-row override changes that row's proposed name on resubmit.
* The Confirm form posts to ``/batches/drafts/<draft_id>/confirm``.
* The preview changes nothing on disk and nothing in ``library.db``: the only
  write is the one ``drafts`` row (each unit carries its captured
  ``expect_path``, ``size``, ``mtime`` and ``row_version``).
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
CONTENT = b"\x00track-one-audio-bytes\x00"
ART_CONTENT = b"\xff\xd8\xffart-bytes\xff\xd9"
TEST_PASSWORD = "test-password"
BASE_URL = "http://127.0.0.1:8765"


def _open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _library_dump(path: Path) -> list[tuple[str, tuple]]:
    """Every table of library.db as (table name, rows) — a full before/after."""
    conn = _open_conn(path)
    try:
        tables = [
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        ]
        return [(name, tuple(conn.execute(f"SELECT * FROM {name}"))) for name in tables]
    finally:
        conn.close()


def _disk_tree(root: Path) -> list[tuple[str, int, int]]:
    """Every file under the library root as (relative path, size, mtime_ns)."""
    out: list[tuple[str, int, int]] = []
    for path in sorted(root.rglob("*")):
        if path.is_file():
            st = path.stat()
            out.append((str(path.relative_to(root)), st.st_size, st.st_mtime_ns))
    return out


class Env:
    """A library with two tagged audio files, a migrated library.db, a
    selection snapshot over both files, and a logged-in web client.

    Both files are in ``Old/`` and share artist and album so the default
    template plans them into ``Carbon_Leaf/Echo_Echo/``.
    """

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "library"
        self.state = tmp_path / "state"
        self.work = tmp_path / "work"
        self.purge = tmp_path / "purge"
        self.state.mkdir()
        self.db = self.state / "library.db"
        self.root.mkdir()
        self.a_rel, self.b_rel = "Old/a.mp3", "Old/b.mp3"
        conn = _open_conn(self.db)
        migrate(conn, self.db, self.state / "backups", NOW)
        repo = FilesRepo(conn)
        ids = {}
        for rel in (self.a_rel, self.b_rel):
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(CONTENT)
            st = p.stat()
            ids[rel] = repo.insert_scanned(
                FileRecord(path=Path(rel), size=st.st_size, mtime_ns=st.st_mtime_ns, ext="mp3"),
                "audio",
                NOW,
            )
        self.a, self.b = ids[self.a_rel], ids[self.b_rel]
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
        save_password(self.state, TEST_PASSWORD)
        self.app = create_app(load_config(None, overrides=overrides))
        self.client = TestClient(self.app, base_url=BASE_URL)
        # Every route requires a session (organize_music-6tj.12).
        self.client.post("/login", data={"password": TEST_PASSWORD})
        # Every mutation requires the per-session CSRF token (P2-10).
        html = self.client.get("/batches/rename").text
        match = re.search(r'name="csrf-token" content="([^"]+)"', html)
        assert match is not None
        self.token = match.group(1)
        dconn = drafts_db.open_drafts(self.state / "drafts.db")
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

    def post_preview(self, data: dict[str, str]) -> TestClient.Response:
        return self.client.post("/batches/rename/preview", data={"csrf_token": self.token, **data})

    def drafts(self) -> list[sqlite3.Row]:
        conn = _open_conn(self.state / "drafts.db")
        try:
            return list(conn.execute("SELECT * FROM drafts ORDER BY rowid"))
        finally:
            conn.close()


def _base_data(env: Env) -> dict[str, str]:
    return {"snapshot_id": env.snapshot, "template": DEFAULT_TEMPLATE}


# --- the required cases (from the issue) ------------------------------------


def test_preview_shows_the_proposed_names_and_ok_badges(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.post_preview(_base_data(env))
    assert resp.status_code == 200
    # Each row shows its current path, its proposed path and an ok badge.
    for current, proposed in (
        (env.a_rel, "Carbon_Leaf/Echo_Echo/01-Learn_To_Fly.mp3"),
        (env.b_rel, "Carbon_Leaf/Echo_Echo/02-Another_Song.mp3"),
    ):
        assert current in resp.text
        assert proposed in resp.text
        assert "badge-ok" in resp.text
    # The counts header counts both units as ok.
    assert "ok" in resp.text
    assert "renamed_copy" not in resp.text


def test_preview_collision_shows_a_renamed_copy_badge(tmp_path: Path) -> None:
    """Two overrides to one target: the higher-bitrate file keeps the plain
    name (ok), the other is renamed_copy with a -copy-1 suffix."""
    env = Env(tmp_path)
    data = {
        **_base_data(env),
        f"override_{env.a}": "Shared/T.mp3",
        f"override_{env.b}": "Shared/T.mp3",
    }
    resp = env.post_preview(data)
    assert resp.status_code == 200
    assert "Shared/T.mp3" in resp.text
    assert "Shared/T-copy-1.mp3" in resp.text
    assert "badge-renamed_copy" in resp.text
    assert "badge-ok" in resp.text


def test_preview_changes_nothing_on_disk_or_in_library(tmp_path: Path) -> None:
    env = Env(tmp_path)
    before_db = _library_dump(env.db)
    before_disk = _disk_tree(env.root)
    resp = env.post_preview(_base_data(env))
    assert resp.status_code == 200
    assert _library_dump(env.db) == before_db
    assert _disk_tree(env.root) == before_disk
    # Exactly one drafts row; every unit carries its captured preconditions.
    drafts = env.drafts()
    assert len(drafts) == 1
    assert drafts[0]["kind"] == "pattern"
    request = json.loads(drafts[0]["request_json"])
    assert request["template"] == DEFAULT_TEMPLATE
    units = json.loads(drafts[0]["units_json"])
    assert [u["file_id"] for u in units] == [env.a, env.b]
    for unit in units:
        for key in (
            "file_id",
            "status",
            "current",
            "proposed",
            "expect_path",
            "size",
            "mtime",
            "row_version",
        ):
            assert key in unit
        assert unit["status"] == "ok"
        assert unit["expect_path"] == unit["current"]
        assert unit["size"] == len(CONTENT)


def test_override_changes_that_rows_proposed_name(tmp_path: Path) -> None:
    env = Env(tmp_path)
    data = {**_base_data(env), f"override_{env.a}": "Custom/Dest.mp3"}
    resp = env.post_preview(data)
    assert resp.status_code == 200
    # The overridden row proposes the hand-typed destination ...
    assert "Custom/Dest.mp3" in resp.text
    # ... and the other row keeps its template name.
    assert "Carbon_Leaf/Echo_Echo/02-Another_Song.mp3" in resp.text
    # The stored draft carries the override in the request.
    request = json.loads(env.drafts()[0]["request_json"])
    assert request["overrides"][str(env.a)] == "Custom/Dest.mp3"
    # Resubmitting with a changed override changes the proposed name again.
    resp2 = env.post_preview({**_base_data(env), f"override_{env.a}": "Other/Place.mp3"})
    assert resp2.status_code == 200
    assert "Other/Place.mp3" in resp2.text
    assert "Custom/Dest.mp3" not in resp2.text
    # A re-preview saves a new draft row (the old one is untouched here).
    assert len(env.drafts()) == 2


def test_confirm_form_points_at_the_draft_id(tmp_path: Path) -> None:
    env = Env(tmp_path)
    resp = env.post_preview(_base_data(env))
    assert resp.status_code == 200
    draft_id = env.drafts()[0]["draft_id"]
    # The drafts namespace: the plain /batches/{id}/confirm no longer exists
    # (the single-file tracer's route went with organize_music-dnl.14.4).
    assert f'action="/batches/drafts/{draft_id}/confirm"' in resp.text
    assert "Confirm" in resp.text


# --- further behaviour --------------------------------------------------------


def test_unknown_snapshot_is_422(tmp_path: Path) -> None:
    env = Env(tmp_path)
    data = {**_base_data(env), "snapshot_id": "f" * 32}
    resp = env.post_preview(data)
    assert resp.status_code == 422
    assert "INVALID_INPUT" in resp.text
    # No draft was saved for the unknown snapshot.
    assert env.drafts() == []


def test_unsafe_override_is_an_invalid_badge(tmp_path: Path) -> None:
    env = Env(tmp_path)
    data = {**_base_data(env), f"override_{env.b}": "../escape.mp3"}
    resp = env.post_preview(data)
    assert resp.status_code == 200
    assert "badge-invalid" in resp.text
    # The invalid unit echoes the raw rejected override, pre-filled in its input.
    assert "../escape.mp3" in resp.text
    match = re.search(rf'name="override_{env.b}"[^>]*value="\.\./escape\.mp3"', resp.text)
    assert match is not None
    # The other row is unaffected.
    assert "Carbon_Leaf/Echo_Echo/01-Learn_To_Fly.mp3" in resp.text


def test_art_in_the_batch_folder_follows_the_audio(tmp_path: Path) -> None:
    """Moving every audio out of a folder moves the folder's art with it
    (plan_art unit in the preview and in the saved draft)."""
    env = Env(tmp_path)
    art_rel = "Old/cover.jpg"
    p = env.root / art_rel
    p.write_bytes(ART_CONTENT)
    st = p.stat()
    conn = _open_conn(env.db)
    FilesRepo(conn).insert_scanned(
        FileRecord(path=Path(art_rel), size=st.st_size, mtime_ns=st.st_mtime_ns, ext="jpg"),
        "art",
        NOW,
    )
    conn.commit()
    conn.close()
    data = {
        **_base_data(env),
        f"override_{env.a}": "New/Album/01-A.mp3",
        f"override_{env.b}": "New/Album/02-B.mp3",
    }
    resp = env.post_preview(data)
    assert resp.status_code == 200
    assert "New/Album/01-A.mp3" in resp.text
    assert "New/Album/02-B.mp3" in resp.text
    assert "Old/cover.jpg" in resp.text
    assert "New/Album/cover.jpg" in resp.text
    units = json.loads(env.drafts()[0]["units_json"])
    assert len(units) == 3
    art_unit = units[2]
    assert art_unit["current"] == "Old/cover.jpg"
    assert art_unit["proposed"] == "New/Album/cover.jpg"
