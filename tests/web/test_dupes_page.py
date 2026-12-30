"""Tests for the duplicates page (issue organize_music-8su.9, P3-6, PLAN §9.2/§9.3).

``GET /dupes`` renders one page (20 groups) of the duplicate groups of the
``songs`` view (issue organize_music-8su.8), biggest reclaimable first, with
a summary header (groups, extra copies, reclaimable GB) and each group's
members (path, size, bitrate, artist, title); every path links to
``/files/{id}``. No keeper choice or quarantine (cpc, Phase 9). Read-only:
a missing database is a 503, never a created file, never a 500.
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


# --- the page ---------------------------------------------------------------


def test_dupes_requires_login(tmp_path: Path) -> None:
    # No session: the JSON client gets 401, a browser is redirected to /login.
    c = anon_client(tmp_path)
    assert c.get("/dupes").status_code == 401
    resp = c.get("/dupes", headers=HTML, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"


def test_dupes_missing_db_does_not_create_it(tmp_path: Path) -> None:
    # A fresh state_dir has no library.db; a read-only request must not create
    # one, and must answer 503 rather than 500 with a traceback.
    c = logged_in(tmp_path)
    db = tmp_path / "library.db"
    resp = c.get("/dupes")
    assert resp.status_code == 503
    assert not db.exists(), "GET /dupes must not create library.db"


def test_dupes_empty_state(tmp_path: Path) -> None:
    # Hashed files with distinct hashes form no group: the empty message shows
    # and no group section is rendered.
    c = client_with(
        tmp_path,
        [
            ("a/one.mp3", 2048, {"audio_hash": "h1", "hash_kind": "audio"}),
            ("b/two.mp3", 4096, {"audio_hash": "h2", "hash_kind": "audio"}),
        ],
    )
    resp = c.get("/dupes")
    assert resp.status_code == 200
    text = resp.text
    assert "no duplicate" in text.lower()
    assert "dupe-group" not in text
    assert text.count("data-file-id=") == 0


def test_dupes_page_lists_groups_with_members(tmp_path: Path) -> None:
    # Two groups; the bigger reclaimable (group "B", 500 MiB extra) comes first.
    specs: list[Spec] = group_specs(
        "hA", [("x/a1.mp3", 10_000_000), ("x/a2.mp3", 10_000_000)]
    ) + group_specs(
        "hB",
        [("y/b1.mp3", 100_000_000), ("y/b2.mp3", 150_000_000)],
        bitrate_kbps=192,
    )
    c = client_with(tmp_path, specs)
    resp = c.get("/dupes")
    assert resp.status_code == 200
    text = resp.text
    # Both groups render, biggest reclaimable first (the b paths before the a).
    assert text.count('class="dupe-group"') == 2
    assert text.index("y/b1.mp3") < text.index("x/a1.mp3")
    # Every member is listed with its path and a link to /files/{id}.
    for name in ("x/a1.mp3", "x/a2.mp3", "y/b1.mp3", "y/b2.mp3"):
        assert name in text
    assert 'href="/files/1"' in text
    assert 'href="/files/2"' in text
    assert 'href="/files/3"' in text
    assert 'href="/files/4"' in text
    # Sizes render per member (raw bytes, as the files table does).
    assert "150000000" in text
    # The set bitrate renders; member rows carry a stable data-file-id.
    assert "192" in text
    assert text.count("data-file-id=") == 4


def test_dupes_member_without_bitrate_renders_em_dash(tmp_path: Path) -> None:
    # bitrate_kbps is NULL until the hash read; the cell shows an em dash,
    # never the double-escaped &amp;mdash; form.
    c = client_with(
        tmp_path,
        group_specs("hA", [("x/a1.mp3", 10_000_000), ("x/a2.mp3", 10_000_000)]),
    )
    resp = c.get("/dupes")
    assert resp.status_code == 200
    text = resp.text
    assert "—" in text or "&mdash;" in text
    assert "&amp;mdash;" not in text


def test_dupes_summary_header(tmp_path: Path) -> None:
    # 2 groups, 2 extra copies; reclaimable = (20 MB - 10 MB) + (250 MB - 150 MB)
    # = 110 MB = 0.11 GB in decimal GB, rendered with two decimals.
    c = client_with(
        tmp_path,
        group_specs("hA", [("x/a1.mp3", 10_000_000), ("x/a2.mp3", 10_000_000)])
        + group_specs("hB", [("y/b1.mp3", 100_000_000), ("y/b2.mp3", 150_000_000)]),
    )
    resp = c.get("/dupes")
    assert resp.status_code == 200
    text = resp.text
    assert "2 groups" in text
    assert "2 extra copies" in text
    assert "0.11 GB" in text


def test_dupes_page_zero_and_non_int_are_422(tmp_path: Path) -> None:
    c = client_with(tmp_path, group_specs("hA", [("x/a1.mp3", 10_000_000), ("x/a2.mp3", 1)]))
    assert c.get("/dupes?page=0").status_code == 422
    assert c.get("/dupes?page=abc").status_code == 422


def test_dupes_paging_20_groups_per_page(tmp_path: Path) -> None:
    # 25 groups of 2 files: page 1 holds 20 groups, page 2 the last 5.
    specs: list[Spec] = []
    for i in range(25):
        specs += group_specs(f"h{i:02d}", [(f"g{i:02d}/m1.mp3", 1000), (f"g{i:02d}/m2.mp3", 1000)])
    c = client_with(tmp_path, specs)
    page1 = c.get("/dupes")
    assert page1.status_code == 200
    assert page1.text.count('class="dupe-group"') == 20
    assert "Page 1 of 2" in page1.text
    page2 = c.get("/dupes?page=2")
    assert page2.status_code == 200
    assert page2.text.count('class="dupe-group"') == 5
    assert "Page 2 of 2" in page2.text


def test_dupes_out_of_range_page_redirects_to_last_page(tmp_path: Path) -> None:
    # 3 groups -> 1 page; page=99 must bounce to the real last page (303).
    specs: list[Spec] = []
    for i in range(3):
        specs += group_specs(f"h{i}", [(f"g{i}/m1.mp3", 1000), (f"g{i}/m2.mp3", 1000)])
    c = client_with(tmp_path, specs)
    resp = c.get("/dupes?page=99", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/dupes?page=1"


def test_dupes_escapes_html_in_tag_values(tmp_path: Path) -> None:
    payload = "<script>alert(1)</script>"
    c = client_with(
        tmp_path,
        group_specs("hA", [("x/a1.mp3", 10_000_000), ("x/a2.mp3", 10_000_000)], title=payload),
    )
    resp = c.get("/dupes")
    assert resp.status_code == 200
    # Autoescape on: the raw markup never reaches the response...
    assert payload not in resp.text
    # ...but its escaped form does, so the value is still shown.
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in resp.text


# --- the likely-duplicates section (hpg.9) ---------------------------------


def test_likely_dupes_page_lists_groups_advisory(tmp_path: Path) -> None:
    # A lossless + a lossy encoding of one recording (similar fingerprints,
    # equal durations) form one likely-duplicate group; a dissimilar file is
    # on its own. None carry an audio_hash, so the exact-hash section is empty.
    c = client_with(
        tmp_path,
        [
            (
                "a/one.flac",
                9_000_000,
                {"ext": "flac", "fingerprint": _FP_A, "duration_seconds": 200.0},
            ),
            (
                "b/one.mp3",
                4_000_000,
                {"fingerprint": _FP_B, "duration_seconds": 200.0, "bitrate_kbps": 192},
            ),
            (
                "c/unique.mp3",
                5_000_000,
                {"fingerprint": _FP_C, "duration_seconds": 300.0, "bitrate_kbps": 192},
            ),
        ],
    )
    resp = c.get("/dupes")
    assert resp.status_code == 200
    text = resp.text
    # The advisory "Likely duplicates" section is present and marked needs-review.
    assert "Likely duplicates" in text
    assert "needs review" in text
    # The group's members are listed, each linking to /files/{id}...
    assert "a/one.flac" in text
    assert "b/one.mp3" in text
    assert 'href="/files/1"' in text
    assert 'href="/files/2"' in text
    # ...and the keeper is suggested (the lossless copy is marked to keep)...
    assert "keep" in text
    # ...while the dissimilar unique file is not part of the likely section.
    assert "c/unique.mp3" not in text
    # No keeper application or quarantine control is exposed: no POST forms.
    assert 'method="post"' not in text


def test_likely_dupes_missing_db_is_503(tmp_path: Path) -> None:
    # A fresh state_dir has no library.db; the read-only /dupes request (which
    # also reads the fingerprint rows) must answer 503, never 500, and must not
    # create the file.
    c = logged_in(tmp_path)
    db = tmp_path / "library.db"
    resp = c.get("/dupes")
    assert resp.status_code == 503
    assert not db.exists()
