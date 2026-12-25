"""Web error registration: the PLAN §8 handlers on the FastAPI app.

Every route presents errors the same way (docs/WEB_UI_PLAN.md §8): an
:class:`~organize_music.errors.AppError` raised by a handler is answered
with its PLAN §8 status (``HTTP_STATUS``); a client that prefers
``application/json`` gets the response envelope (``envelope``), any other
client gets the message rendered in ``templates/error.html``. A request
that fails FastAPI validation is answered with a 422 ``INVALID_INPUT``
(a ``RequestValidationError``, or a raw ``pydantic.ValidationError``
escaping a model dependency's own validators); any other uncaught
exception is answered with a 500 ``INTERNAL`` carrying an error id. Every
error is logged as one JSON line with the code, the request path and the
error id; no traceback ever reaches a response.

The presentation itself (the envelope, the ``Accept`` decision, the
logging, the middleware) lives in
:mod:`~organize_music.web.presentation` (organize_music-6tj.22); this
module registers it. The ``AppError`` answer is a middleware rather than
an ``add_exception_handler`` registration: ``AppError`` is a frozen
dataclass, and starlette clears ``exc.__traceback__`` after its exception
handlers run; on a frozen instance that assignment raises
``FrozenInstanceError`` after the handler's response has been sent.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from pydantic import ValidationError as PydanticValidationError

from organize_music.errors import HTTP_STATUS, AppError, ErrorCode
from organize_music.web.presentation import (
    _ErrorMiddleware,
    answer,
    envelope,
    log_error,
    new_error_id,
    validation_messages,
)

__all__ = ["envelope", "install_handlers"]


def _validation_error(
    request: Request, exc: RequestValidationError | PydanticValidationError
) -> Response:
    """A failed request validation: 422 ``INVALID_INPUT`` with the field messages.

    Covers ``RequestValidationError`` (FastAPI's per-field validation) and a
    raw ``pydantic.ValidationError`` escaping a model dependency's
    ``field_validator``s, which run only when the model is built.
    """
    error_id = new_error_id()
    messages = validation_messages(exc)
    log_error(ErrorCode.INVALID_INPUT.value, request.url.path, error_id)
    error = AppError(ErrorCode.INVALID_INPUT, messages)
    return answer(request.scope, HTTP_STATUS[ErrorCode.INVALID_INPUT], error, messages)


def install_handlers(app: FastAPI) -> None:
    """Register the PLAN §8 error presentation on ``app`` (organize_music-6tj.22).

    A failed request validation is answered with a 422 ``INVALID_INPUT``
    envelope (or the error page when the client prefers ``text/html``); an
    :class:`~organize_music.errors.AppError` raised by a route and any
    other uncaught exception (a 500 ``INTERNAL`` with an error id) are
    answered by the middleware. Every error is logged as one JSON line.
    """
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(PydanticValidationError, _validation_error)
    app.add_middleware(_ErrorMiddleware)
