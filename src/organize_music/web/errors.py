"""Web error presentation: the PLAN §8 response envelope and the AppError answer.

Every API route presents errors the same way (docs/WEB_UI_PLAN.md §8): an
:class:`~organize_music.errors.AppError` raised by a handler is answered with
its PLAN §8 status (``HTTP_STATUS``) and the response envelope
``{"ok", "data", "error": {"code", "message"}}``.

This module is the thin first slice of the plan's error handling
(organize_music-6tj.20).  The answer is presented by a small middleware
rather than through ``add_exception_handler``: ``AppError`` is a frozen
dataclass, and this starlette clears ``exc.__traceback__`` after its
exception handlers run; on a frozen instance that assignment raises
``FrozenInstanceError`` after the handler's response has been sent (it
re-raises under a real server and fails a default ``TestClient`` request).
The HTML error page, the 422 validation answer and the 500 catch-all arrive
in organize_music-6tj.22.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from organize_music.errors import HTTP_STATUS, AppError

__all__ = ["envelope", "install_handlers"]


def envelope(ok: bool, data: object = None, error: AppError | None = None) -> dict:
    """The PLAN §8 response envelope: ``{"ok", "data", "error"}``.

    ``error`` renders as ``{"code", "message"}`` (or ``None``); ``data`` is
    the payload on success (``None`` otherwise).
    """
    err = None if error is None else {"code": error.code.value, "message": error.message}
    return {"ok": ok, "data": data, "error": err}


class _AppErrorMiddleware:
    """Answer an :class:`AppError` raised by a route with its PLAN §8 status.

    Runs inside the server-error middleware and outside starlette's
    exception middleware: an ``AppError`` with no registered handler leaks
    through the exception middleware and is answered here with the JSON
    envelope ``{"ok": false, "data": null, "error": {...}}``.  When a
    response has already started the exception is re-raised: a second
    response cannot be sent.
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

        try:
            await self.app(scope, receive, _send)
        except AppError as exc:
            if response_started:
                raise
            response = JSONResponse(envelope(False, error=exc), status_code=HTTP_STATUS[exc.code])
            await response(scope, receive, _send)


def install_handlers(app: FastAPI) -> None:
    """Register the error presentation on ``app``.

    One registration for now (organize_music-6tj.20): an
    :class:`~organize_music.errors.AppError` raised by a route is answered
    with its PLAN §8 status (``HTTP_STATUS``) and the JSON envelope.  The
    HTML page, the 422 validation answer and the 500 catch-all are
    registered by the follow-up bead (organize_music-6tj.22).
    """
    app.add_middleware(_AppErrorMiddleware)
