"""Per-session CSRF token (PLAN §9.4, P2-10, organize_music-6tj.14).

A LAN service that moves files must reject forged cross-site requests:
every non-GET/HEAD request must present the session's token
(``secrets.token_urlsafe(32)``, stored under :data:`TOKEN_KEY`), in the
``X-CSRF-Token`` header (htmx, from ``base.html``'s ``<meta>`` tag) or the
:data:`FIELD` form field, compared constant-time (``hmac.compare_digest``).
A missing or wrong token answers 403 ``INVALID_INPUT`` (:data:`MESSAGE`),
PLAN §8 presentation. ``GET``/``HEAD`` never mutate and are never checked;
``/login`` and ``/logout`` are exempt: the token is issued when the first
page renders (see :func:`context`), so a first-time login cannot present
one, and the ``SameSite=Strict`` cookie plus the Host/Origin allowlist
(:mod:`organize_music.web.hosts`) cover those session routes. The
middleware runs inside the session middleware (see :func:`install`).
"""

from __future__ import annotations

import hmac
import secrets
import urllib.parse
from collections.abc import MutableMapping
from typing import Any

from fastapi import FastAPI, Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from organize_music.errors import AppError, ErrorCode
from organize_music.web.presentation import answer, log_error, new_error_id

__all__ = [
    "CsrfMiddleware",
    "FIELD",
    "MESSAGE",
    "STATUS",
    "TOKEN_KEY",
    "context",
    "ensure_token",
    "install",
]

# The ``csrf_token`` form field a plain HTML form submits with the token.
FIELD = "csrf_token"
# The session key the token is stored under.
TOKEN_KEY = "csrf_token"
# The 403 message (PLAN §8: the envelope and the error page show it verbatim).
MESSAGE = "CSRF token missing or wrong"
# A forged request is refused, not merely rejected as invalid input.
STATUS = 403

_HEADER_NAME = b"x-csrf-token"
# The session routes: a first-time login has no token yet, and logout is
# covered by SameSite=Strict plus the Host/Origin allowlist (web/hosts.py).
_EXEMPT = frozenset({"/login", "/logout"})


def ensure_token(session: MutableMapping[str, Any]) -> str:
    """The session's token: ``secrets.token_urlsafe(32)``, stored under
    :data:`TOKEN_KEY` when absent. Setting the key marks the session
    modified, so the session middleware re-issues the cookie with it."""
    token = session.get(TOKEN_KEY)
    if not isinstance(token, str) or not token:
        token = secrets.token_urlsafe(32)
        session[TOKEN_KEY] = token
    return token


def context(request: Request) -> dict[str, Any]:
    """Template context: ``csrf_token`` for ``base.html``'s ``<meta>`` tag.

    Registered on the ``Jinja2Templates`` in ``create_app``; it runs for
    every page rendered through ``TemplateResponse`` and issues the token
    into the session on the first render (see :func:`ensure_token`).
    """
    return {"csrf_token": ensure_token(request.session)}


def _matches(expected: str | None, provided: str | None) -> bool:
    """Constant-time comparison of the provided token with the session's."""
    if not expected or provided is None:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def _header(scope: Scope, name: bytes) -> str | None:
    """A header value by (lower-cased) name, or ``None`` when absent."""
    for key, value in scope.get("headers", ()):
        if key == name:
            return value.decode("latin-1")
    return None


def _session_token(session: dict[str, Any] | None) -> str | None:
    """The session's CSRF token (``None`` when the session has none)."""
    if session is None:
        return None
    token = session.get(TOKEN_KEY)
    return token if isinstance(token, str) else None


async def _drain(receive: Receive) -> list[Message]:
    """Read the request body to completion; return the raw messages."""
    messages: list[Message] = []
    while True:
        message = await receive()
        messages.append(message)
        if message.get("type") == "http.disconnect" or not message.get("more_body", False):
            break
    return messages


def _replay(messages: list[Message]) -> Receive:
    """A ``receive`` re-sending the captured messages, so the inner app's
    ``Request.body()``/``form()`` reads them again; when exhausted, a
    disconnect (the ASGI end-of-stream signal)."""
    queue = list(messages)

    async def receive() -> Message:
        if queue:
            return queue.pop(0)
        return {"type": "http.disconnect"}

    return receive


def _form_token(body: bytes, content_type: str | None) -> str | None:
    """The ``csrf_token`` field of a urlencoded body, or ``None``.

    Only ``application/x-www-form-urlencoded`` bodies are parsed (the forms
    ``base.html`` enhances submit that way): any other content type must
    present the token in the header, so an unparseable body fails closed. A
    missing header is treated as urlencoded (a form without one).
    """
    if content_type is not None and not content_type.lower().startswith(
        "application/x-www-form-urlencoded"
    ):
        return None
    params = urllib.parse.parse_qsl(body.decode("utf-8", errors="replace"))
    values = [value for key, value in params if key == FIELD]
    return values[0] if values else None


async def _refuse(scope: Scope, receive: Receive, send: Send) -> None:
    """Answer 403 ``INVALID_INPUT`` (PLAN §8) and log it with an error id."""
    error_id = new_error_id()
    log_error(ErrorCode.INVALID_INPUT.value, scope.get("path", ""), error_id)
    response = answer(scope, STATUS, AppError(ErrorCode.INVALID_INPUT, MESSAGE), MESSAGE)
    await response(scope, receive, send)


class CsrfMiddleware:
    """Refuse forged non-GET/HEAD requests (403 ``INVALID_INPUT``).

    Runs inside the session middleware (wired before ``auth.install`` in
    ``create_app``; ``add_middleware`` layers are outermost-last), so
    ``scope["session"]`` is loaded when the token is checked. A request
    presents the token in the ``X-CSRF-Token`` header (fast path: the body
    is never read) or, when the header is missing or wrong, in the
    ``csrf_token`` field of its urlencoded body (drained, checked, then
    replayed for the inner app). Anything else is refused with 403 and
    logged (PLAN §8).
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["method"] in ("GET", "HEAD") or scope.get("path", "") in _EXEMPT:
            await self.app(scope, receive, send)
            return
        expected = _session_token(scope.get("session"))
        if _matches(expected, _header(scope, _HEADER_NAME)):
            await self.app(scope, receive, send)
            return
        if expected is None:
            # A session without a token cannot present one (the first page
            # render issues it): refuse without reading the body.
            await _refuse(scope, receive, send)
            return
        messages = await _drain(receive)
        body = b"".join(m.get("body", b"") for m in messages if m.get("type") == "http.request")
        if _matches(expected, _form_token(body, _header(scope, b"content-type"))):
            scope["receive"] = _replay(messages)
            await self.app(scope, scope["receive"], send)
            return
        await _refuse(scope, receive, send)


def install(app: FastAPI) -> None:
    """Wire the CSRF check into ``app``. ``create_app`` calls this before
    ``auth.install``: ``add_middleware`` layers are outermost-last, so the
    check runs inside the session middleware (it reads
    ``scope["session"]``) and outside the router."""
    app.add_middleware(CsrfMiddleware)
