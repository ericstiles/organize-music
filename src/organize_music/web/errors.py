"""Web error presentation: the response envelope and the PLAN §8 error handling.

Every API and HTML route presents errors the same way and never leaks a
traceback:

* a request-validation failure answers 422 ``INVALID_INPUT`` with the field
  messages;
* an :class:`~organize_music.errors.AppError` answers with its PLAN §8 status
  (:data:`~organize_music.errors.HTTP_STATUS`);
* any other exception answers 500 ``INTERNAL`` with a generated error id
  (first 8 hex chars of ``uuid4``): the traceback is logged, never sent.

JSON-prefering requests (see :func:`_prefers_json`) get the envelope
``{"ok", "data", "error": {"code", "message"}}``; the others get the
``error.html`` page rendering the same user message.

Each error is logged as one structured JSON line via
``logging.getLogger("organize_music")`` carrying the code, the request path
and the error id; uncaught exceptions also log their traceback (PLAN §8:
every error is logged; a response never carries a traceback).
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from organize_music.errors import HTTP_STATUS, USER_MESSAGE, AppError, ErrorCode

_LOG = logging.getLogger("organize_music")

__all__ = ["ErrorHandlingMiddleware", "envelope", "install_handlers"]

# The Accept media types that prefer the JSON envelope over the HTML page.
_JSON_MEDIA_TYPES = ("application/json", "text/json")

# First loc parts that name the request context, not the offending field.
_CONTEXT_WORDS = ("body", "path", "query", "header", "cookie")


def envelope(ok: bool, data: object = None, error: AppError | None = None) -> dict:
    """The PLAN §8 response envelope: ``{"ok", "data", "error"}``.

    ``error`` renders as ``{"code", "message"}`` (or ``None``); ``data`` is the
    payload on success (``None`` otherwise).
    """
    err = None if error is None else {"code": error.code.value, "message": error.message}
    return {"ok": ok, "data": data, "error": err}


def _prefers_json(request: Request) -> bool:
    """True when the request's ``Accept`` header names a JSON media type.

    A missing header or a ``*/*``-only header states no JSON preference, so the
    HTML page answers: browsers and htmx partial swaps send ``*/*`` (and must
    get the HTML page), while JSON API clients name ``application/json``.
    """
    accept = request.headers.get("accept", "").lower()
    for part in accept.split(","):
        media = part.split(";")[0].strip()
        if media in _JSON_MEDIA_TYPES or media.endswith("+json"):
            return True
    return False


def _log_error(request: Request, code: ErrorCode, error_id: str, message: str) -> None:
    """One structured JSON line per error: the code, the path, the error id."""
    _LOG.error(
        json.dumps(
            {
                "event": "error",
                "code": code.value,
                "path": request.url.path,
                "error_id": error_id,
                "message": message,
            }
        )
    )


def _answer(request: Request, error: AppError) -> Response:
    """Answer with the JSON envelope, or the ``error.html`` page, for ``error``."""
    status = HTTP_STATUS[error.code]
    if _prefers_json(request):
        return JSONResponse(envelope(False, error=error), status_code=status)
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request, "error.html", {"message": error.message}, status_code=status
    )


def _internal_message(error_id: str) -> str:
    """``Internal error #<id>`` (PLAN §8) with the generated id substituted."""
    template = USER_MESSAGE[ErrorCode.INTERNAL]
    prefix, _, suffix = template.partition("<id>")
    return prefix + error_id + suffix


def _field_label(item: Mapping[str, Any]) -> str:
    """The offending field, dropping pydantic's request-context loc parts."""
    parts = [str(part) for part in item.get("loc", ()) if part not in _CONTEXT_WORDS]
    return ".".join(parts) if parts else str(item.get("type", "value"))


def _validation(request: Request, exc: RequestValidationError) -> Response:
    """A validation failure answers 422 ``INVALID_INPUT`` with the field messages."""
    messages = [f"{_field_label(item)}: {item['msg']}" for item in exc.errors()]
    error = AppError(ErrorCode.INVALID_INPUT, "; ".join(messages))
    _log_error(request, error.code, uuid.uuid4().hex[:8], error.message)
    return _answer(request, error)


class ErrorHandlingMiddleware:
    """Present the PLAN §8 errors the exception handlers do not cover.

    Runs inside the server-error middleware and outside starlette's exception
    middleware: an :class:`AppError` and any uncaught exception leak through
    the exception middleware (no handler is registered for them) and are
    presented here, while a validation error is answered by the registered
    handler and never reaches this point. The two are deliberately not
    registered through ``add_exception_handler``: starlette's post-handler
    cleanup (``exc.__traceback__ = None``) raises on the frozen
    :class:`AppError` dataclass, and handlers registered for ``Exception`` run
    in a worker thread with no active exception to log a traceback from.

    When a response has already started the exception is re-raised: a second
    response cannot be sent.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        started = False

        async def _send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, _send)
        except AppError as exc:
            if started:
                raise
            _log_error(request, exc.code, uuid.uuid4().hex[:8], exc.message)
            await _answer(request, exc)(scope, receive, _send)
        except Exception as exc:
            if started:
                raise
            error_id = uuid.uuid4().hex[:8]
            message = _internal_message(error_id)
            error = AppError(ErrorCode.INTERNAL, message)
            _log_error(request, error.code, error_id, message)
            _LOG.exception("unhandled error #%s on %s", error_id, request.url.path, exc_info=exc)
            await _answer(request, error)(scope, receive, _send)


def install_handlers(app: FastAPI) -> None:
    """Register the PLAN §8 error presentation on ``app``.

    The validation handler is registered through ``add_exception_handler``
    (it replaces FastAPI's default 422 body); ``AppError`` and uncaught
    exceptions are presented by :class:`ErrorHandlingMiddleware` (see its
    docstring for why handlers are not used for them).

    ``app.state.templates`` (the Jinja2Templates over ``web/templates``; set
    in :func:`~organize_music.web.app.create_app`) must already be set: it
    renders ``error.html`` for requests whose ``Accept`` does not prefer JSON.
    """
    app.add_exception_handler(RequestValidationError, _validation)
    app.add_middleware(ErrorHandlingMiddleware)
