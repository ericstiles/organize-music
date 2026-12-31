"""Shared setup helpers for the ``GET /dupes`` page test modules.

``test_dupes_page.py`` (the exact-hash duplicate groups) and
``test_likely_dupes_page.py`` (the fingerprint advisory section, hpg.9) both
build a tiny migrated library and drive the read-only ``GET /dupes`` page
through a logged-in ``TestClient``. They share these setup helpers; the module
lives in its own file so each test file stays under the repo's 200-line
guideline (organize_music-hpg.9: "split into new modules rather than
over-growing existing files").
"""

from __future__ import annotations

import base64
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from organize_music.config import load_config
from organize_music.db import migrate
from organize_music.db.files_repo import FilesRepo
from organize_music.models import FileRecord
from organize_music.web.app import create_app
from organize_music.web.auth_store import save_password

NOW = "2026-01-01T00:00:00Z"
TEST_PASSWORD = "dupes-password"
BASE_URL = "http://127.0.0.1:8765"
HTML = {"Accept": "text/html"}

# URL-safe, unpadded base64 Chromaprint fingerprints (8 bytes each). _FP_B
# differs from _FP_A by one bit (similarity 1 - 1/64 = 0.984); _FP_C differs
# from both by many bits, so it never clusters with them.
_FP_A = base64.urlsafe_b64encode(bytes.fromhex("0000000000000000")).decode().rstrip("=")
_FP_B = base64.urlsafe_b64encode(bytes.fromhex("0000000000000001")).decode().rstrip("=")
_FP_C = base64.urlsafe_b64encode(bytes.fromhex("ffffffffffffffff")).decode().rstrip("=")


def open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def record(name: str, size: int) -> FileRecord:
    return FileRecord(path=name, size=size, mtime_ns=1_700, ext="mp3")


def insert_file(
    conn: sqlite3.Connection, repo: FilesRepo, name: str, size: int = 1024, **tags: object
) -> int:
    """Insert a freshly scanned file of ``size`` bytes, then set ``tags`` columns."""
    kind = str(tags.pop("kind", "audio"))
    fid = repo.insert_scanned(record(name, size), kind, NOW)
    if tags:
        cols = ", ".join(f"{c} = ?" for c in tags)
        conn.execute(f"UPDATE files SET {cols} WHERE file_id = ?", (*tags.values(), fid))
    return fid


def logged_in(tmp_path: Path) -> TestClient:
    """A TestClient that has logged in (every route requires a session)."""
    save_password(tmp_path, TEST_PASSWORD)
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    c = TestClient(create_app(load_config(None, overrides=overrides)), base_url=BASE_URL)
    c.post("/login", data={"password": TEST_PASSWORD})
    return c


def anon_client(tmp_path: Path) -> TestClient:
    """A TestClient with NO session (used for the requires-login check)."""
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    return TestClient(create_app(load_config(None, overrides=overrides)), base_url=BASE_URL)


# A duplicate group: the paths all share (hash_kind, audio_hash); a member is
# (name, size_bytes, extra tags).
Spec = tuple[str, int, dict[str, object]]


def client_with(tmp_path: Path, specs: list[Spec]) -> TestClient:
    """A logged-in client whose library holds the given ``(name, size, tags)`` rows."""
    db = tmp_path / "library.db"
    conn = open_conn(db)
    migrate(conn, db, tmp_path / "backups", NOW)
    repo = FilesRepo(conn)
    for name, size, tags in specs:
        insert_file(conn, repo, name, size, **tags)
    repo.commit()
    conn.close()
    return logged_in(tmp_path)


def group_specs(hash: str, members: list[tuple[str, int]], **tags: object) -> list[Spec]:
    """The specs of one duplicate group: every member carries the same hash."""
    out: list[Spec] = []
    for name, size in members:
        member_tags: dict[str, object] = {"audio_hash": hash, "hash_kind": "audio", **tags}
        out.append((name, size, member_tags))
    return out
