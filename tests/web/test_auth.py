"""Tests for web auth: one password, a session cookie, login (PLAN §9.4, P2-9).

The server can move files, so it needs a login before it binds to the LAN
(owner decision Q-3): one password (an scrypt hash in ``state_dir/auth.json``,
mode 0600, set by ``organize-music set-password``) and a signed session
cookie (secret ``state_dir/secret.key``, 0600, ``HttpOnly``,
``SameSite=Strict``, 12 h max age). Five failed logins from one client IP
within a minute answer 429 for a minute (in-memory). ``/healthz`` and
``/static`` need no login; every other route requires an authenticated
session.
"""

from __future__ import annotations

import base64
import json
import secrets
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner

from organize_music.config import load_config
from organize_music.db import migrate
from organize_music.web.app import create_app
from organize_music.web.auth import LoginRateLimiter
from organize_music.web.auth_store import (
    ensure_secret_key,
    hash_password,
    load_password_record,
    save_password,
    verify_password,
)

PASSWORD = "correct-horse-battery-staple"
WRONG = "not-the-password"
NOW = "2026-01-01T00:00:00Z"
HTML = {"Accept": "text/html"}
JSON = {"Accept": "application/json"}


def migrated_db(tmp_path: Path) -> Path:
    """Create ``tmp_path/library.db`` and run the migrations (zero rows)."""
    db = tmp_path / "library.db"
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn, db, tmp_path / "backups", NOW)
    conn.close()
    return db


def client(tmp_path: Path, *, password: str | None = PASSWORD) -> TestClient:
    """A TestClient over a state_dir at ``tmp_path`` (no session yet).

    ``password`` is stored with ``save_password`` when not None (None leaves
    ``auth.json`` absent, i.e. ``set-password`` was never run).
    """
    if password is not None:
        save_password(tmp_path, password)
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    return TestClient(
        create_app(load_config(None, overrides=overrides)),
        base_url="http://127.0.0.1:8765",
    )


def login(c: TestClient, password: str, **kwargs: object) -> TestClient.Response:
    return c.post("/login", data={"password": password}, **kwargs)


# -- the scrypt record and the state files (auth_store) ----------------------


def test_hash_password_record_and_roundtrip() -> None:
    record = hash_password(PASSWORD)
    assert record["scheme"] == "scrypt"
    assert record["n"] == 2**14 and record["r"] == 8 and record["p"] == 1
    assert len(base64.b64decode(record["salt"])) == 16
    assert verify_password(PASSWORD, record)
    assert not verify_password(PASSWORD + "x", record)
    # A fresh salt per call: no fixed-salt reuse.
    assert hash_password(PASSWORD)["salt"] != record["salt"]


def test_verify_password_rejects_malformed_records() -> None:
    good = hash_password(PASSWORD)
    for key in ("scheme", "salt", "hash", "n", "r", "p"):
        bad = dict(good)
        bad[key] = "x" if key in ("scheme", "salt", "hash") else -1
        assert not verify_password(PASSWORD, bad), key
    assert not verify_password(PASSWORD, {})
    assert not verify_password(PASSWORD, {"scheme": "scrypt"})
    for bad_key in ("salt", "hash"):
        bad = dict(good)
        bad[bad_key] = "!!"
        assert not verify_password(PASSWORD, bad), bad_key


def test_save_password_creates_auth_json_0600(tmp_path: Path) -> None:
    path = save_password(tmp_path, PASSWORD)
    assert path == tmp_path / "auth.json"
    assert path.stat().st_mode & 0o777 == 0o600
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["scheme"] == "scrypt"
    assert record["n"] == 2**14 and record["r"] == 8 and record["p"] == 1
    assert verify_password(PASSWORD, record)
    assert not verify_password(WRONG, record)


def test_load_password_record_absent_and_corrupt(tmp_path: Path) -> None:
    assert load_password_record(tmp_path) is None
    (tmp_path / "auth.json").write_text("not json", encoding="utf-8")
    assert load_password_record(tmp_path) is None
    (tmp_path / "auth.json").write_text("[1, 2]", encoding="utf-8")
    assert load_password_record(tmp_path) is None


def test_ensure_secret_key_creates_0600_with_32_bytes_and_is_stable(tmp_path: Path) -> None:
    secret = ensure_secret_key(tmp_path)
    key = tmp_path / "secret.key"
    assert key.is_file()
    assert key.stat().st_mode & 0o777 == 0o600
    assert len(base64.b64decode(secret)) == 32
    # An existing key is never rotated (rotating would log sessions out).
    assert ensure_secret_key(tmp_path) == secret


def test_ensure_secret_key_regenerates_zero_byte_file(tmp_path: Path) -> None:
    # A crash between the open(O_CREAT) and the write finishing leaves a
    # zero-byte secret.key; it must be regenerated, not kept (an empty key
    # makes the session cookie forgeable, docs/reviews/organize_music-6tj.13.md).
    (tmp_path / "secret.key").write_text("", encoding="utf-8")
    secret = ensure_secret_key(tmp_path)
    key = tmp_path / "secret.key"
    assert key.stat().st_mode & 0o777 == 0o600
    assert len(secret) == 44
    assert len(base64.b64decode(secret, validate=True)) == 32
    # The regenerated key is then stable across later restarts.
    assert ensure_secret_key(tmp_path) == secret


def test_ensure_secret_key_regenerates_truncated_key(tmp_path: Path) -> None:
    full = ensure_secret_key(tmp_path)
    (tmp_path / "secret.key").write_text(full[:16] + "\n", encoding="utf-8")
    secret = ensure_secret_key(tmp_path)
    assert secret != full[:16]
    assert len(base64.b64decode(secret, validate=True)) == 32


def test_ensure_secret_key_regenerates_undecodable_key(tmp_path: Path) -> None:
    (tmp_path / "secret.key").write_text("!!", encoding="utf-8")
    secret = ensure_secret_key(tmp_path)
    assert secret != "!!"
    assert len(base64.b64decode(secret, validate=True)) == 32


def test_ensure_secret_key_regenerates_wrong_length_key(tmp_path: Path) -> None:
    # Valid base64 with the wrong byte count (31 or 33) is regenerated too.
    for length in (31, 33):
        (tmp_path / "secret.key").write_text(
            base64.b64encode(secrets.token_bytes(length)).decode("ascii") + "\n",
            encoding="utf-8",
        )
        secret = ensure_secret_key(tmp_path)
        assert len(base64.b64decode(secret, validate=True)) == 32


def test_create_app_creates_secret_key_0600(tmp_path: Path) -> None:
    assert client(tmp_path) is not None
    key = tmp_path / "secret.key"
    assert key.is_file()
    assert key.stat().st_mode & 0o777 == 0o600
    assert len(base64.b64decode(key.read_text(encoding="utf-8").strip())) == 32


def test_zero_byte_secret_key_rejects_forged_empty_key_cookie(tmp_path: Path) -> None:
    migrated_db(tmp_path)
    # Simulate a crash during the first write: a zero-byte secret.key.
    (tmp_path / "secret.key").write_text("", encoding="utf-8")
    c = client(tmp_path)
    # The app must boot with a fresh 32-byte key, not the empty string.
    stored = (tmp_path / "secret.key").read_text(encoding="utf-8").strip()
    assert len(base64.b64decode(stored, validate=True)) == 32
    # A session cookie forged with the empty key -- exactly what Starlette's
    # SessionMiddleware signs with (itsdangerous.TimestampSigner(str(key))) --
    # must be rejected: GET /files answers 401, not 200.
    forged = (
        TimestampSigner("")
        .sign(base64.b64encode(json.dumps({"authed": True}).encode("ascii")))
        .decode("ascii")
    )
    resp = c.get(
        "/files",
        headers={"Accept": "application/json", "Cookie": "session=" + forged},
        follow_redirects=False,
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "UNAUTHENTICATED"


# -- the route guard ----------------------------------------------------------


def test_unauthenticated_html_get_files_redirects_to_login(tmp_path: Path) -> None:
    migrated_db(tmp_path)
    c = client(tmp_path)
    resp = c.get("/files", headers=HTML, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"


def test_unauthenticated_json_get_files_is_401(tmp_path: Path) -> None:
    migrated_db(tmp_path)
    c = client(tmp_path)
    resp = c.get("/files", headers=JSON, follow_redirects=False)
    assert resp.status_code == 401
    body = resp.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "UNAUTHENTICATED"


def test_unauthenticated_root_redirects_to_login(tmp_path: Path) -> None:
    migrated_db(tmp_path)
    c = client(tmp_path)
    resp = c.get("/", headers=HTML, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"


# -- login ---------------------------------------------------------------------


def test_login_page_renders_the_form(tmp_path: Path) -> None:
    c = client(tmp_path)
    resp = c.get("/login", headers=HTML)
    assert resp.status_code == 200
    assert 'action="/login"' in resp.text
    assert 'name="password"' in resp.text


def test_correct_password_sets_session_and_files_is_200(tmp_path: Path) -> None:
    migrated_db(tmp_path)
    c = client(tmp_path)
    resp = login(c, PASSWORD)
    # The default Accept (*/*) prefers JSON: a 200 envelope and the cookie.
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert "session" in resp.cookies
    set_cookie = resp.headers.get("set-cookie", "")
    assert "session=" in set_cookie
    assert "httponly" in set_cookie.lower()
    assert "samesite=strict" in set_cookie.lower()
    assert "max-age=43200" in set_cookie.lower()
    assert c.get("/files").status_code == 200


def test_correct_password_html_redirects_to_files(tmp_path: Path) -> None:
    migrated_db(tmp_path)
    c = client(tmp_path)
    resp = login(c, PASSWORD, headers=HTML, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/files"
    assert c.get("/files", headers=HTML).status_code == 200


def test_wrong_password_is_401_and_no_session(tmp_path: Path) -> None:
    migrated_db(tmp_path)
    c = client(tmp_path)
    resp = login(c, WRONG)
    assert resp.status_code == 401
    assert "session" not in resp.cookies
    assert c.get("/files", headers=JSON).status_code == 401


def test_wrong_password_html_shows_the_error(tmp_path: Path) -> None:
    migrated_db(tmp_path)
    c = client(tmp_path)
    resp = login(c, WRONG, headers=HTML)
    assert resp.status_code == 401
    assert 'name="password"' in resp.text
    assert "wrong password" in resp.text.lower()


def test_login_without_auth_json_is_always_401(tmp_path: Path) -> None:
    # No ``set-password`` was ever run: every attempt fails, and an absent
    # record is not an empty password.
    c = client(tmp_path, password=None)
    assert login(c, PASSWORD).status_code == 401
    assert login(c, "").status_code == 401


# -- rate limit ------------------------------------------------------------------


def test_sixth_failed_login_in_a_minute_is_429(tmp_path: Path) -> None:
    c = client(tmp_path)
    for i in range(5):
        assert login(c, WRONG).status_code == 401, f"attempt {i + 1}"
    assert login(c, WRONG).status_code == 429
    # Even the correct password is refused while the client is locked out.
    assert login(c, PASSWORD).status_code == 429


def test_rate_limited_json_client_gets_429_envelope(tmp_path: Path) -> None:
    c = client(tmp_path)
    for _ in range(5):
        c.post("/login", data={"password": WRONG}, headers=JSON)
    resp = c.post("/login", data={"password": WRONG}, headers=JSON)
    assert resp.status_code == 429
    assert resp.json()["error"]["code"] == "RATE_LIMITED"


def test_rate_limited_html_client_gets_the_login_page(tmp_path: Path) -> None:
    c = client(tmp_path)
    for _ in range(5):
        login(c, WRONG, headers=HTML)
    resp = login(c, WRONG, headers=HTML)
    assert resp.status_code == 429
    assert "try again" in resp.text.lower()


# -- logout --------------------------------------------------------------------


def test_logout_clears_the_session(tmp_path: Path) -> None:
    migrated_db(tmp_path)
    c = client(tmp_path)
    login(c, PASSWORD)
    assert c.get("/files").status_code == 200
    resp = c.post("/logout", headers=JSON)
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert c.get("/files", headers=JSON).status_code == 401


def test_logout_html_redirects_to_login(tmp_path: Path) -> None:
    migrated_db(tmp_path)
    c = client(tmp_path)
    login(c, PASSWORD, headers=HTML, follow_redirects=False)
    resp = c.post("/logout", headers=HTML, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"
    resp = c.get("/files", headers=HTML, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"


def test_logout_when_not_logged_in_is_401(tmp_path: Path) -> None:
    c = client(tmp_path)
    resp = c.post("/logout", headers=JSON)
    assert resp.status_code == 401


# -- the excluded routes ---------------------------------------------------------


def test_healthz_needs_no_login(tmp_path: Path) -> None:
    c = client(tmp_path)
    assert c.get("/healthz").status_code == 200
    assert c.get("/healthz", headers=JSON).status_code == 200


def test_static_needs_no_login(tmp_path: Path) -> None:
    c = client(tmp_path)
    assert c.get("/static/style.css").status_code == 200


# -- the rate limiter (unit, with a fake clock) -----------------------------------


def _limiter() -> tuple[LoginRateLimiter, list[float]]:
    now = [0.0]
    return LoginRateLimiter(clock=lambda: now[0]), now


def test_rate_limiter_locks_for_a_minute_then_allows() -> None:
    limiter, now = _limiter()
    for i in range(1, 6):  # five failures at t=1..5
        now[0] = float(i)
        limiter.record_failure("10.0.0.1")
    assert limiter.is_limited("10.0.0.1")
    now[0] = 64.9
    assert limiter.is_limited("10.0.0.1")  # locked until t=5+60=65
    now[0] = 65.5
    assert not limiter.is_limited("10.0.0.1")  # lock expired, failures aged out


def test_rate_limiter_success_clears_history() -> None:
    limiter, now = _limiter()
    for _ in range(4):
        now[0] += 1.0
        limiter.record_failure("10.0.0.2")
    limiter.record_success("10.0.0.2")
    assert not limiter.is_limited("10.0.0.2")
    for _ in range(5):  # the counter restarted at zero
        now[0] += 1.0
        limiter.record_failure("10.0.0.2")
    assert limiter.is_limited("10.0.0.2")


def test_rate_limiter_keys_by_client_ip() -> None:
    limiter, now = _limiter()
    for _ in range(5):
        now[0] += 1.0
        limiter.record_failure("10.0.0.3")
    assert limiter.is_limited("10.0.0.3")
    assert not limiter.is_limited("10.0.0.4")
