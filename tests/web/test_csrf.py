"""Tests for the per-session CSRF token (PLAN §9.4, P2-10).

A LAN service that moves files must reject forged cross-site POSTs: every
non-GET/HEAD request carries a per-session token (``secrets.token_urlsafe(32)``)
in the ``X-CSRF-Token`` header (htmx ``hx-headers``, set from ``base.html``) or
a ``csrf_token`` form field, compared with ``hmac.compare_digest``. A missing
or wrong token answers 403 ``INVALID_INPUT``. GET handlers never mutate, so they
never need the token. ``/login`` and ``/logout`` (the auth session routes) are
exempt: the token is issued into the session once the first page renders, and a
logged-in session can be logged out by design.

The mutation target is the rename-by-pattern preview
(``POST /batches/rename/preview``): the tracer's single-file rename form,
which earlier revisions of these tests drove, went with the tracer
(organize_music-dnl.14.4).
"""

from __future__ import annotations

import asyncio
import re
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from organize_music.config import load_config
from organize_music.db import drafts_db, migrate, selections
from organize_music.db.files_repo import FilesRepo
from organize_music.models import FileRecord
from organize_music.web.app import create_app
from organize_music.web.auth_store import save_password
from organize_music.web.csrf import (
    FIELD,
    MAX_BODY,
    MESSAGE,
    STATUS,
    TOKEN_KEY,
    CsrfMiddleware,
    ensure_token,
)

NOW = "2026-01-01T00:00:00Z"
PASSWORD = "csrf-password"
# A valid template for the one untagged file: a literal prefix plus the
# file's extension plans a move, so the preview page renders a confirm form.
TEMPLATE = "Renamed/${ext}"
# The preview route (the CSRF tests' mutation target).
PREVIEW = "/batches/rename/preview"
# base_url makes TestClient send ``Host: localhost`` (allowed by the Host
# allowlist, organize_music-6tj.14 web/hosts.py) instead of httpx's testserver.
BASE_URL = "http://localhost"


def _client(tmp_path: Path) -> tuple[TestClient, int, str]:
    """A logged-in client over a one-file library with a snapshot of it.

    Returns (client, file_id, snapshot_id): the preview route needs a
    selection snapshot, created in the scratch database beside library.db.
    """
    root = tmp_path / "library"
    state = tmp_path / "state"
    work = tmp_path / "work"
    purge = tmp_path / "purge"
    for d in (state, work, purge):
        d.mkdir()
    src = root / "a" / "one.mp3"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"track-bytes")
    db = state / "library.db"
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn, db, state / "backups", NOW)
    st = src.stat()
    file_id = FilesRepo(conn).insert_scanned(
        FileRecord(path=Path("a/one.mp3"), size=st.st_size, mtime_ns=st.st_mtime_ns, ext="mp3"),
        "audio",
        NOW,
    )
    conn.commit()
    conn.close()
    dconn = drafts_db.open_drafts(state / drafts_db.NAME)
    snapshot = selections.create(dconn, NOW, ids=[file_id])
    dconn.close()
    save_password(state, PASSWORD)
    overrides = {
        "library": root,
        "library_mount": root,
        "state_dir": state,
        "work_dir": work,
        "purge_dir": purge,
    }
    client = TestClient(create_app(load_config(None, overrides=overrides)), base_url=BASE_URL)
    client.post("/login", data={"password": PASSWORD})
    return client, file_id, snapshot


def _token(client: TestClient) -> str:
    """Read the token base.html renders (created by the page's context processor)."""
    html = client.get("/batches/rename").text
    return re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)


def test_post_without_token_is_403(tmp_path: Path) -> None:
    client, _file_id, snapshot = _client(tmp_path)
    resp = client.post(PREVIEW, data={"snapshot_id": snapshot, "template": TEMPLATE})
    assert resp.status_code == STATUS
    assert resp.json()["error"]["code"] == "INVALID_INPUT"
    assert resp.json()["error"]["message"] == MESSAGE


def test_post_with_wrong_token_is_403(tmp_path: Path) -> None:
    client, _file_id, snapshot = _client(tmp_path)
    resp = client.post(
        PREVIEW,
        data={"snapshot_id": snapshot, "template": TEMPLATE},
        headers={"X-CSRF-Token": "forged-token-value"},
    )
    assert resp.status_code == STATUS
    assert resp.json()["error"]["message"] == MESSAGE


def test_post_with_right_header_token_passes(tmp_path: Path) -> None:
    client, _file_id, snapshot = _client(tmp_path)
    token = _token(client)
    resp = client.post(
        PREVIEW,
        data={"snapshot_id": snapshot, "template": TEMPLATE},
        headers={"X-CSRF-Token": token},
    )
    assert resp.status_code == 200
    assert "/confirm" in resp.text


def test_post_with_right_form_field_token_passes(tmp_path: Path) -> None:
    client, _file_id, snapshot = _client(tmp_path)
    token = _token(client)
    resp = client.post(
        PREVIEW,
        data={"snapshot_id": snapshot, "template": TEMPLATE, FIELD: token},
    )
    assert resp.status_code == 200


def test_get_never_needs_the_token(tmp_path: Path) -> None:
    client, _file_id, _snapshot = _client(tmp_path)
    resp = client.get("/batches/rename")
    assert resp.status_code == 200
    # And the token is in the page for the next POST.
    assert re.search(r'name="csrf-token" content="[^"]+"', resp.text) is not None


def test_token_is_in_the_session_and_stable_across_pages(tmp_path: Path) -> None:
    client, _file_id, _snapshot = _client(tmp_path)
    first = _token(client)
    second = _token(client)
    assert first == second
    assert len(first) >= 16  # secrets.token_urlsafe(32)


def test_csrf_403_html_accept_renders_page(tmp_path: Path) -> None:
    client, _file_id, snapshot = _client(tmp_path)
    resp = client.post(
        PREVIEW,
        data={"snapshot_id": snapshot, "template": TEMPLATE},
        headers={"Accept": "text/html"},
    )
    assert resp.status_code == STATUS
    assert resp.headers["content-type"].startswith("text/html")
    assert MESSAGE in resp.text


def test_ensure_token_creates_stores_and_stays_stable() -> None:
    """``ensure_token`` stores a >=16-char token under ``TOKEN_KEY`` and never
    re-rolls it for the same session; a different session gets a different one."""
    session: dict[str, str] = {}
    first = ensure_token(session)
    assert session[TOKEN_KEY] == first
    assert len(first) >= 16  # secrets.token_urlsafe(32)
    assert ensure_token(session) == first  # no re-roll for the same session
    other: dict[str, str] = {}
    assert ensure_token(other) != first  # per-session, not shared


def test_body_over_the_cap_is_403_and_not_fully_buffered(tmp_path: Path) -> None:
    """A body over ``MAX_BODY`` with no token answers 403 ``INVALID_INPUT``, and
    an ASGI-level probe shows the middleware consumed no more than the cap
    plus one message of body before refusing (organize_music-ex1)."""
    client, _file_id, _snapshot = _client(tmp_path)
    body = b"pad=" + b"a" * (MAX_BODY * 2)
    resp = client.post(
        PREVIEW,
        content=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert resp.status_code == STATUS
    assert resp.json()["error"]["code"] == "INVALID_INPUT"
    assert resp.json()["error"]["message"] == MESSAGE

    # ASGI-level probe: the drain stops at the cap plus one message and the
    # refusal is answered without calling the inner app.
    chunk = b"x" * (MAX_BODY // 1024)  # 1 KiB body messages
    calls = 0

    async def receive() -> dict:
        nonlocal calls
        calls += 1
        if calls > 4 * 1024:
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": chunk, "more_body": True}

    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    inner_called = False

    async def inner(scope: dict, receive: dict, send: dict) -> None:
        nonlocal inner_called
        inner_called = True

    scope: dict = {
        "type": "http",
        "method": "POST",
        "path": PREVIEW,
        "headers": [(b"content-type", b"application/x-www-form-urlencoded")],
        "session": {TOKEN_KEY: "t" * 43},
    }
    asyncio.run(CsrfMiddleware(inner)(scope, receive, send))
    assert not inner_called
    assert calls <= MAX_BODY // len(chunk) + 1  # the cap plus one message
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == STATUS


def test_body_at_the_cap_with_a_valid_token_passes(tmp_path: Path) -> None:
    """A body of exactly ``MAX_BODY`` with the token in the form field still
    takes the replay path: the route reads the body back and answers 200."""
    client, _file_id, snapshot = _client(tmp_path)
    token = _token(client)
    prefix = f"csrf_token={token}&snapshot_id={snapshot}&template=Renamed%2F${{ext}}&pad=".encode()
    body = prefix + b"a" * (MAX_BODY - len(prefix))
    assert len(body) == MAX_BODY
    resp = client.post(
        PREVIEW,
        content=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert resp.status_code == 200
    assert "/confirm" in resp.text


def test_body_one_byte_over_the_cap_is_403(tmp_path: Path) -> None:
    """The boundary: a body one byte over ``MAX_BODY`` is refused."""
    client, _file_id, _snapshot = _client(tmp_path)
    body = b"pad=" + b"a" * (MAX_BODY - len(b"pad=") + 1)
    assert len(body) == MAX_BODY + 1
    resp = client.post(
        PREVIEW,
        content=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert resp.status_code == STATUS
    assert resp.json()["error"]["code"] == "INVALID_INPUT"
