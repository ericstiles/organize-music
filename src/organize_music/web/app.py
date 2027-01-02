"""App factory for the library web UI (PLAN §9.1, issue b8p.29).

``create_app`` builds a FastAPI application over ``library.db``: a JSON
``/healthz`` probe, a redirect from ``/`` to ``/files``, the paged ``/files``
list, and the rename-by-pattern preview/confirm routes (PLAN §6.4/§9.3).
It also wires web auth (PLAN §9.4, organize_music-6tj.12): a signed session
cookie and the ``/login``/``/logout`` routes; every route except ``/login``,
``/healthz`` and ``/static`` requires an authenticated session.
Templates render with Jinja2 autoescape on; the vendored htmx script is served
from ``/static``. Read-only routes hold no write connection: each request
opens its own read-only connection to the database.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import AbstractAsyncContextManager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from organize_music.config import Config
from organize_music.db.connection import WriterLock, open_reader
from organize_music.jobs import JobWorker, app_lifespan, utcnow
from organize_music.mount import is_mount_point
from organize_music.ops.batch_handler import batch_handler
from organize_music.scan.hash_job import hash_handler
from organize_music.scan.scan_job import scan_handler
from organize_music.web import (
    auth,
    csrf,
    edit_preview,
    hosts,
    quarantine_preview,
    routes_dupes,
    routes_edit,
    routes_file_detail,
    routes_files,
    routes_jobs,
    routes_rename,
)
from organize_music.web.errors import install_handlers

# library.db lives beside the rest of the state (backups, the writer lock, ...).
_DB_NAME = "library.db"

_LOG = logging.getLogger(__name__)


def create_app(config: Config, writer_lock: WriterLock | None = None) -> FastAPI:
    """Build the library web app from a :class:`Config`.

    ``writer_lock`` is the WriterLock the ``serve`` process holds (None for a
    standalone app). When not None, mutation handlers write without
    re-acquiring the lock: a second in-process acquisition of an
    ``fcntl.flock`` is always denied (it is per open file description), so
    the per-request write connection simply writes directly. The single job
    worker (WEB_UI_PLAN.md §6.4 "One writer") also starts with the app: one
    daemon thread owns the only write connection and claims queued jobs,
    and stops on shutdown; the ``scan``, ``hash`` and ``batch`` handlers are
    registered on it (P2-12, P3-4, P4-4). Every application
    error is answered
    with its PLAN §8 status and the JSON envelope, or the error page when
    the client prefers HTML (organize_music-6tj.20, organize_music-6tj.22).
    """
    worker = JobWorker(
        db_path=config.state_dir / _DB_NAME,
        handlers={
            "scan": lambda ctx: scan_handler(ctx, config),
            "hash": lambda ctx: hash_handler(ctx, config),
            "batch": lambda ctx: batch_handler(ctx, config),
        },
        clock=utcnow,
    )

    def lifespan(app: FastAPI) -> AbstractAsyncContextManager[None]:
        """Start this worker with the app; stop it on shutdown (PLAN §6.4).

        Starlette calls ``lifespan(app)`` and expects an async context manager
        back. ``app_lifespan`` is the ``@asynccontextmanager`` itself, so it is
        invoked with the worker here, not when the FastAPI instance is built:
        passing the already-invoked context manager made Starlette call it as a
        decorator and crashed on startup (organize_music-s80).
        """
        return app_lifespan(worker)

    app = FastAPI(title="organize-music", lifespan=lifespan)
    static_dir = Path(__file__).parent / "static"
    templates_dir = Path(__file__).parent / "templates"
    app.state.db_path = config.state_dir / _DB_NAME
    app.state.library_mount = config.library_mount
    app.state.library_mount_is_mount_point = config.library_mount_is_mount_point
    app.state.library_root = config.library
    app.state.mutations_enabled = config.mutations_enabled
    app.state.work_dir = config.work_dir
    app.state.purge_dir = config.purge_dir
    app.state.quarantine_dir = config.quarantine
    app.state.state_dir = config.state_dir
    app.state.writer_lock = writer_lock
    # The context processor issues the per-session CSRF token into the
    # session on the first page render and hands it to base.html's <meta>
    # tag (PLAN §9.4, P2-10, organize_music-6tj.14).
    app.state.templates = Jinja2Templates(
        directory=templates_dir,
        context_processors=[csrf.context],
    )
    # CSRF (PLAN §9.4, P2-10): wired before the session middleware
    # (add_middleware layers are outermost-last) so the token check runs
    # on the loaded session.
    csrf.install(app)
    # Auth (PLAN §9.4): the session middleware and the login routes, wired
    # before the error handlers so the PLAN §8 middleware stays outermost.
    auth.install(app, config)
    # Host allowlist and Origin check (PLAN §9.4, organize_music-6tj.23): wired
    # after auth (so it runs before the session and the CSRF check to come)
    # and before install_handlers (so the PLAN §8 middleware stays outermost).
    hosts.install_hosts(app, config)
    # Every route except /login, /healthz and /static requires a session.
    protected = [Depends(auth.require_login)]
    app.include_router(routes_files.router, dependencies=protected)
    app.include_router(routes_file_detail.router, dependencies=protected)
    app.include_router(routes_dupes.router, dependencies=protected)
    app.include_router(quarantine_preview.router, dependencies=protected)
    app.include_router(routes_edit.router, dependencies=protected)
    app.include_router(edit_preview.router, dependencies=protected)
    app.include_router(routes_jobs.router, dependencies=protected)
    app.include_router(routes_rename.router, dependencies=protected)
    app.mount("/static", StaticFiles(directory=static_dir), name="static")
    app.add_api_route("/healthz", _healthz, methods=["GET"])
    app.state.job_worker = worker  # running worker (the routes read jobs themselves)
    install_handlers(app)
    return app


def _healthz(request: Request) -> JSONResponse:
    """``GET /healthz``: DB healthy, library mounted (no auth).

    ``ok`` is true only when every component is healthy: the database
    carries the migrated ``files`` table (``db``) and the library mount
    is a real mount point (``library_mounted``).
    """
    db_path: Path = request.app.state.db_path
    mount: Path = request.app.state.library_mount
    db = _db_ok(db_path)
    mounted = is_mount_point(mount)
    return JSONResponse(
        {
            "ok": db and mounted,
            "db": db,
            "library_mounted": mounted,
        }
    )


def _db_ok(db_path: Path) -> bool:
    """True when ``library.db`` exists, opens, and has a queryable ``files`` table.

    A missing file reports False. A present-but-corrupt file (not a valid
    database) reports False: the probe's query raises ``DatabaseError`` on
    a corrupt file. A zero-byte file or an unmigrated database opens fine
    but has no ``files`` table, and reports False: a schema-less database
    cannot serve any page (``/files`` fails with ``no such table: files``).
    A migrated database with an empty ``files`` table reports True. The
    check is read-only: the reader connection is ``query_only`` and the
    probe is a single ``SELECT``. If opening the file raises, the error is
    logged at warning level and the probe reports False.
    """
    if not db_path.is_file():
        return False
    conn: sqlite3.Connection | None = None
    try:
        conn = open_reader(db_path)
        conn.execute("SELECT 1 FROM files LIMIT 1").fetchone()
        return True
    except sqlite3.Error as exc:
        # Opening can fail too (unreadable file, I/O error, bad PRAGMA): log it
        # with the path and report db: false instead of a 500
        # (organize_music-8ct). The JSON carries no error details.
        _LOG.warning("healthz probe failed for %s: %s", db_path, exc)
        return False
    finally:
        if conn is not None:
            conn.close()
