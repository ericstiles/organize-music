"""Web error presentation: the PLAN §8 answer to every error, JSON or HTML.

organize_music-6tj.22 keeps the web error presentation in one module,
imported by :mod:`~organize_music.web.errors` (which registers the
handlers). Every error is answered with its PLAN §8 status and, when the
request prefers ``application/json``, the response envelope ``{"ok",
"data", "error": {"code", "message"}}``; any other client gets the message
rendered in ``templates/error.html``. Every error is also logged as one
JSON line with the code, the request path and the error id, and the
traceback is logged for ``INTERNAL`` only: no traceback ever reaches a
response.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Mapping
from typing import Any

from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import ValidationError as PydanticValidationError
from starlette.templating import Jinja2Templates
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from organize_music.errors import HTTP_STATUS, USER_MESSAGE, AppError, ErrorCode

__all__ = ["envelope"]

_LOG = logging.getLogger("organize_music")


def envelope(ok: bool, data: object = None, error: AppError | None = None) -> dict:
    """The PLAN §8 response envelope: ``{"ok", "data", "error"}``.

    ``error`` renders as ``{"code", "message"}`` (or ``None``); ``data`` is
    the payload on success (``None`` otherwise).
    """
    err = None if error is None else {"code": error.code.value, "message": error.message}
    return {"ok": ok, "data": data, "error": err}


def new_error_id() -> str:
    """A PLAN §8 error id: 8 hex chars of ``uuid4``."""
    return uuid.uuid4().hex[:8]


def _accept(scope: Scope) -> str | None:
    """The request's ``Accept`` header value, or ``None`` when absent."""
    for key, value in scope.get("headers", ()):
        if key == b"accept":
            return value.decode("latin-1")
    return None


def _q_value(params: str) -> float:
    """The ``q`` factor of one ``Accept`` entry (1.0 absent, 0.0 malformed)."""
    q = 1.0
    for param in params.split(";"):
        name, _, value = param.partition("=")
        if name.strip().lower() == "q":
            try:
                q = float(value.strip())
            except ValueError:
                q = 0.0
    return q


def wants_json(accept: str | None) -> bool:
    """True unless ``Accept`` prefers ``text/html`` over ``application/json``.

    A missing header and a bare ``*/*`` both answer JSON; ``text/html`` wins
    only with a strictly higher q-factor than ``application/json`` (the
    organize_music-6tj.22 edge cases).
    """
    if accept is None:
        return True
    json_q = html_q = 0.0
    for part in accept.split(","):
        media, _, params = part.partition(";")
        q = _q_value(params)
        media = media.strip().lower()
        if media in ("application/json", "*/*"):
            json_q = max(json_q, q)
        elif media in ("text/html", "text/*"):
            html_q = max(html_q, q)
    return not html_q > json_q


def log_error(code: str, path: str, error_id: str) -> None:
    """One structured JSON line per error: code, request path, error id."""
    _LOG.error(json.dumps({"code": code, "path": path, "error_id": error_id}, sort_keys=True))


def _templates(scope: Scope) -> Jinja2Templates | None:
    """The app's ``templates`` (``create_app`` sets it), or ``None``."""
    app = scope.get("app")
    templates = getattr(app.state, "templates", None) if app is not None else None
    return templates if isinstance(templates, Jinja2Templates) else None


def _html_page(scope: Scope, status: int, message: str) -> HTMLResponse:
    """Render ``templates/error.html`` with the message (Jinja2 autoescape on)."""
    templates = _templates(scope)
    template = templates.get_template("error.html")
    return HTMLResponse(template.render(message=message), status_code=status)


def answer(scope: Scope, status: int, error: AppError, html_message: str) -> Response:
    """The PLAN §8 answer to ``error``: the JSON envelope, or the error page.

    The envelope carries ``error.message``; the page shows ``html_message``
    (the PLAN §8 UI message for the code, or the validation messages). When
    the client prefers HTML but the app has no ``templates``, the envelope
    answers: the page needs ``create_app``'s ``app.state.templates``.
    """
    if wants_json(_accept(scope)) or _templates(scope) is None:
        return JSONResponse(envelope(False, error=error), status_code=status)
    return _html_page(scope, status, html_message)


def _field_message(err: Mapping[str, Any]) -> str:
    """One validation error as ``location: message`` (the message alone if bare)."""
    location = ".".join(str(part) for part in err.get("loc", ()))
    text = str(err.get("msg", ""))
    return f"{location}: {text}" if location else text


def validation_messages(
    exc: RequestValidationError | PydanticValidationError,
) -> str:
    """The request's validation errors as one ``"; "``-separated message."""
    return "; ".join(_field_message(err) for err in exc.errors())


class _ErrorMiddleware:
    """Answer every uncaught route error with its PLAN §8 status and format.

    Runs inside the server-error middleware and outside starlette's
    exception middleware: an :class:`~organize_music.errors.AppError` has no
    registered handler (it is a frozen dataclass, and starlette's
    post-handler traceback clearing would raise ``FrozenInstanceError``) so
    it leaks through the exception middleware and is answered here with its
    PLAN §8 status. Any other uncaught exception is answered with a 500
    ``INTERNAL`` and an error id. The JSON vs HTML presentation follows the
    request ``Accept`` header. When a response has already started the
    exception is re-raised: a second response cannot be sent.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        response_started = False

        async def _send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        path = scope.get("path", "")
        try:
            await self.app(scope, receive, _send)
        except AppError as exc:
            if response_started:
                raise
            error_id = new_error_id()
            log_error(exc.code.value, path, error_id)
            response = answer(scope, HTTP_STATUS[exc.code], exc, USER_MESSAGE[exc.code])
            await response(scope, receive, _send)
        except Exception as exc:
            if response_started:
                raise
            error_id = new_error_id()
            message = f"Internal error #{error_id}"
            log_error(ErrorCode.INTERNAL.value, path, error_id)
            _LOG.error("unhandled exception in %s", path, exc_info=exc)
            response = answer(
                scope,
                HTTP_STATUS[ErrorCode.INTERNAL],
                AppError(ErrorCode.INTERNAL, message),
                message,
            )
            await response(scope, receive, _send)
