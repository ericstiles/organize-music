"""Display-only slice of the /dupes keeper UI (issue organize_music-cpc.6).

Slice 1 of 3 of the quarantine flow (QUARANTINE_PLAN.md plan 6.4, parent
cpc.3): ``GET /dupes`` renders a keeper radio per member (default the cpc.2
D3 suggested keeper — here the lossless flac) plus a "Quarantine copies"
form posting to ``/dupes/quarantine`` and a note naming the quarantine
folder. Display only: no POST handler in this bead (slices 2 and 3 add it).

The ``Env`` helper (a throwaway three-member duplicate group, a migrated
``library.db``, a configured quarantine directory beside the library, and a
logged-in web client) and the test are copied from the WIP branch
``origin/bd/organize_music-cpc.3`` (commit 6f3eabe), which has no
implementation; only the ``__init__`` setup this display test needs is kept.
"""

from __future__ import annotations

import re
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
PASSWORD = "quarantine-password"
HASH = "hD"
# base_url makes TestClient send an allowed Host header (PLAN §9.4).
BASE_URL = "http://127.0.0.1:8765"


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


def test_quarantine_form_includes_csrf_field(tmp_path: Path) -> None:
    """The "Quarantine copies" form carries the repo-standard hidden
    ``csrf_token`` field (PLAN §9.4, P2-10), so its POST to
    ``/dupes/quarantine`` will pass the CSRF check once the handler is
    implemented (review of PR #219)."""
    env = Env(tmp_path)
    resp = env.client.get("/dupes")
    assert resp.status_code == 200
    match = re.search(r'<form[^>]*class="quarantine-form">.*?</form>', resp.text, re.S)
    assert match is not None
    assert 'name="csrf_token"' in match.group(0)
