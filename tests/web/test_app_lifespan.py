"""Regression tests that the web app runs its lifespan (organize_music-s80).

Every other ``tests/web`` test builds ``TestClient(app)`` without entering the
``with`` block, so the app lifespan -- the single job worker (PLAN §6.4) --
never ran under pytest and a startup crash went unnoticed. Since
organize_music-6tj.4 the factory passed ``lifespan=app_lifespan(worker)``:
that is the already-invoked ``@asynccontextmanager``, not the callable
Starlette expects, so entering the client context crashed with
``TypeError: 'function' object does not support the asynchronous context
manager protocol`` and ``serve`` could not start at all.

These tests enter the client context so the lifespan really starts and stops.
"""

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from organize_music.config import load_config
from organize_music.db import migrate
from organize_music.jobs.worker import JobWorker
from organize_music.web.app import create_app

NOW = "2026-01-01T00:00:00Z"


def _migrated_state_dir(tmp_path: Path) -> Path:
    """A state_dir whose library.db is migrated, so the worker can start.

    The worker thread opens the only write connection on startup and gives up
    (exits) when the database is missing or has no jobs table; a migrated
    database keeps it alive in its poll loop until ``stop``.
    """
    db = tmp_path / "library.db"
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn, db, tmp_path / "backups", NOW)
    conn.close()
    return tmp_path


def _worker_running(worker: JobWorker) -> bool:
    """Whether the worker's thread is up (its only observable state)."""
    thread = worker._thread
    return thread is not None and thread.is_alive()


def test_app_starts_and_stops_worker(tmp_path: Path) -> None:
    state_dir = _migrated_state_dir(tmp_path)
    overrides = {"state_dir": state_dir, "library_mount": tmp_path}
    app = create_app(load_config(None, overrides=overrides))
    worker = app.state.job_worker

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        # Entering the context ran the startup side of the lifespan.
        assert _worker_running(worker)
        resp = client.get("/healthz")
        assert resp.status_code == 200

    # Exiting the context ran the shutdown side: the worker is stopped.
    assert not _worker_running(worker)


def test_app_boot_without_database_still_serves(tmp_path: Path) -> None:
    # An unmigrated state_dir: the worker cannot open its database and exits,
    # but the app itself must still boot and answer (serve starts read-only).
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    app = create_app(load_config(None, overrides=overrides))

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["db"] is False


def test_app_registers_scan_hash_and_batch_handlers(tmp_path: Path) -> None:
    # The batch job handler is registered on the worker (P4-4): a queued
    # 'batch' job claims the confirmed-draft path, not 'unknown job kind'.
    state_dir = _migrated_state_dir(tmp_path)
    overrides = {"state_dir": state_dir, "library_mount": tmp_path}
    app = create_app(load_config(None, overrides=overrides))
    worker = app.state.job_worker
    assert set(worker._handlers) == {"scan", "hash", "batch"}
