"""Web auth: the session middleware, the login routes, and the route guard.

PLAN §9.4 (owner decision Q-3): before the server binds to the LAN it needs a
login -- one password (the scrypt record in ``state_dir/auth.json``, set by
``organize-music set-password``) and a signed session cookie (secret
``state_dir/secret.key``; both files are created mode 0600, see
:mod:`organize_music.web.auth_store`). The cookie is ``HttpOnly``,
``SameSite=Strict``, 12 h max age; plain HTTP on the LAN (TLS is a non-goal).
Five failed logins from one client IP within a minute answer 429 for a minute
(in-memory). ``require_login`` guards every route except ``/login``,
``/healthz`` and ``/static``: a client that prefers ``application/json``
(PLAN §8 ``wants_json``) gets 401, any other client is redirected (303) to
``/login``. CSRF (P2-10) and user accounts are out of scope here.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.middleware.sessions import SessionMiddleware

from organize_music.config import Config
from organize_music.web.auth_store import (
    ensure_secret_key,
    load_password_record,
    verify_password,
)
from organize_music.web.presentation import envelope, wants_json

SESSION_MAX_AGE = 12 * 3600  # PLAN §9.4: 12 h
MAX_LOGIN_FAILURES = 5  # PLAN §9.4: five failed logins a minute
RATE_WINDOW = 60.0  # ...lock the client out for a minute
_LOGIN_ERROR = "wrong password"
_RATE_LIMITED = "too many failed attempts; try again in a minute"


class LoginRateLimiter:
    """In-memory per-client-IP failed-login accounting (PLAN §9.4).

    Five failures within a 60 s window lock the client out for a minute
    (the 6th attempt within the window answers 429); a successful login
    clears the client's history. ``clock`` is injectable for tests.
    """

    def __init__(
        self,
        window: float = RATE_WINDOW,
        max_failures: int = MAX_LOGIN_FAILURES,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._window = window
        self._max_failures = max_failures
        self._clock = clock if clock is not None else time.monotonic
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}

    def is_limited(self, ip: str) -> bool:
        """True while the client is locked out or has hit the failure count."""
        now = self._clock()
        until = self._locked_until.get(ip)
        if until is not None and now < until:
            return True
        return len(self._recent(ip)) >= self._max_failures

    def record_failure(self, ip: str) -> None:
        """Count one failed login; lock the client out for the window."""
        now = self._clock()
        failures = self._recent(ip)
        failures.append(now)
        self._failures[ip] = failures
        if len(failures) >= self._max_failures:
            self._locked_until[ip] = max(self._locked_until.get(ip, 0.0), now + self._window)

    def record_success(self, ip: str) -> None:
        """A successful login clears the client's failure history."""
        self._failures.pop(ip, None)
        self._locked_until.pop(ip, None)

    def _recent(self, ip: str) -> list[float]:
        cutoff = self._clock() - self._window
        return [t for t in self._failures.get(ip, ()) if t > cutoff]


class _LoginRequired(Exception):
    """An unauthenticated request: raised by ``require_login`` (a dependency
    must *raise* to stop the route -- a returned Response is only a value here
    -- then answered by :func:`_login_required`); the PLAN §8 ``_ErrorMiddleware``
    passes it through untouched, so it is never a 500.
    """

    def __init__(self, wants_json: bool) -> None:
        super().__init__("log in first")
        self.wants_json = wants_json


def require_login(request: Request) -> None:
    """Pass an authenticated session, else raise ``_LoginRequired``.

    ``authed`` passes; otherwise the exception carries the client's format
    preference so :func:`_login_required` answers 401 (JSON) or 303 (browser).
    """
    if request.session.get("authed"):
        return
    raise _LoginRequired(wants_json(request.headers.get("accept")))


def _login_required(request: Request, exc: _LoginRequired) -> Response:
    """Answer :class:`_LoginRequired`: a 401 envelope, or a redirect to /login."""
    if exc.wants_json:
        error = {"code": "UNAUTHENTICATED", "message": "log in first"}
        return JSONResponse({"ok": False, "data": None, "error": error}, status_code=401)
    return RedirectResponse(url="/login", status_code=303)


router = APIRouter()


@router.get("/login")
def login_page(request: Request) -> Response:
    """The login form; an authenticated session goes straight to ``/files``."""
    if request.session.get("authed"):
        return RedirectResponse(url="/files", status_code=303)
    template = request.app.state.templates
    return template.TemplateResponse(request, "login.html")


@router.post("/login")
def login(request: Request, password: str = Form("")) -> Response:
    """Check the password; on success set the session and go to ``/files``.

    A locked-out client (five failures within a minute, keyed by client IP)
    gets 429 without the password being checked. A JSON client gets the
    envelope (200 on success, 401/429 on failure); a browser gets the page
    or a redirect.
    """
    limiter: LoginRateLimiter = request.app.state.login_limiter
    ip = request.client.host if request.client is not None else "unknown"
    wants_html = not wants_json(request.headers.get("accept"))
    if limiter.is_limited(ip):
        return _rate_limited(request, wants_html)
    record = load_password_record(Path(request.app.state.state_dir))
    if record is not None and verify_password(password, record):
        limiter.record_success(ip)
        request.session["authed"] = True
        if wants_html:
            return RedirectResponse(url="/files", status_code=303)
        return JSONResponse(envelope(True), status_code=200)
    limiter.record_failure(ip)
    if wants_html:
        template = request.app.state.templates
        context = {"error": _LOGIN_ERROR}
        return template.TemplateResponse(request, "login.html", context, status_code=401)
    error = {"code": "UNAUTHENTICATED", "message": _LOGIN_ERROR}
    return JSONResponse({"ok": False, "data": None, "error": error}, status_code=401)


def _rate_limited(request: Request, wants_html: bool) -> Response:
    """The 429 answer to a login attempt while the client IP is locked out."""
    if wants_html:
        template = request.app.state.templates
        context = {"error": _RATE_LIMITED}
        return template.TemplateResponse(request, "login.html", context, status_code=429)
    error = {"code": "RATE_LIMITED", "message": _RATE_LIMITED}
    return JSONResponse({"ok": False, "data": None, "error": error}, status_code=429)


@router.post("/logout", dependencies=[Depends(require_login)])
def logout(request: Request) -> Response:
    """Clear the session; a browser lands on ``/login``, a JSON client 200."""
    request.session.clear()
    if wants_json(request.headers.get("accept")):
        return JSONResponse(envelope(True), status_code=200)
    return RedirectResponse(url="/login", status_code=303)


def install(app: FastAPI, config: Config) -> None:
    """Wire auth into ``app``: the session middleware and the login routes.

    ``create_app`` calls this before ``install_handlers`` so the PLAN §8
    error middleware stays outermost. The cookie is signed with
    ``secret.key`` (created 0600 if absent), ``SameSite=Strict``, no
    ``Secure`` (plain HTTP on the LAN), 12 h max age (PLAN §9.4).
    """
    app.add_middleware(
        SessionMiddleware,
        secret_key=ensure_secret_key(config.state_dir),
        max_age=SESSION_MAX_AGE,
        same_site="strict",
        https_only=False,
    )
    # require_login raises (a returned Response is only a value, so it would not
    # stop the route); answer it here: 401 for JSON, a 303 redirect for a browser.
    app.add_exception_handler(_LoginRequired, _login_required)
    app.state.login_limiter = LoginRateLimiter()
    app.include_router(router)
