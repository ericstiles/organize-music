"""Tests for the web response envelope and the AppError handler (PLAN §8, P2-2).

Every API route presents errors the same way (docs/WEB_UI_PLAN.md §8): an
:class:`~organize_music.errors.AppError` raised by a handler is answered with
its PLAN §8 status (``HTTP_STATUS``) and the response envelope
``{"ok", "data", "error": {"code", "message"}}``.

This bead (organize_music-6tj.20) is the thin first slice: the envelope and the
one ``AppError`` handler registered by :func:`install_handlers`, which
``create_app`` calls.  The HTML error page, the 422 validation answer and the
500 catch-all arrive in organize_music-6tj.22.
"""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from organize_music.config import load_config
from organize_music.errors import AppError, ErrorCode
from organize_music.web.app import create_app
from organize_music.web.errors import envelope, install_handlers

_MESSAGE = "Target exists: /lib/a.mp3"


def _bare_app() -> FastAPI:
    """A minimal FastAPI app: the handlers installed and two error routes."""
    app = FastAPI()
    install_handlers(app)

    @app.get("/boom")
    def boom() -> None:
        raise AppError(ErrorCode.COLLISION, _MESSAGE)

    @app.get("/gone")
    def gone() -> None:
        raise AppError(ErrorCode.LIBRARY_NOT_MOUNTED, "the drive is not mounted")

    return app


@pytest.fixture()
def client() -> TestClient:
    return TestClient(_bare_app())


def test_envelope_ok_shape() -> None:
    assert envelope(True) == {"ok": True, "data": None, "error": None}
    assert envelope(True, data={"x": 1}) == {"ok": True, "data": {"x": 1}, "error": None}


def test_envelope_error_shape() -> None:
    err = AppError(ErrorCode.COLLISION, _MESSAGE)
    assert envelope(False, error=err) == {
        "ok": False,
        "data": None,
        "error": {"code": "COLLISION", "message": _MESSAGE},
    }


def test_app_error_returns_status_and_envelope(client: TestClient) -> None:
    resp = client.get("/boom")
    assert resp.status_code == 409
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {
        "ok": False,
        "data": None,
        "error": {"code": "COLLISION", "message": _MESSAGE},
    }


@pytest.mark.parametrize(
    ("path", "code", "status"),
    [
        ("/boom", "COLLISION", 409),
        ("/gone", "LIBRARY_NOT_MOUNTED", 503),
    ],
)
def test_status_comes_from_http_status(
    client: TestClient, path: str, code: str, status: int
) -> None:
    resp = client.get(path)
    assert resp.status_code == status
    assert resp.json()["error"]["code"] == code


def test_create_app_registers_the_app_error_handler(tmp_path: Path) -> None:
    """``create_app`` calls ``install_handlers``: a raised AppError answers with the envelope."""
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    app = create_app(load_config(None, overrides=overrides))

    @app.get("/boom")
    def boom() -> None:
        raise AppError(ErrorCode.COLLISION, _MESSAGE)

    resp = TestClient(app).get("/boom")
    assert resp.status_code == 409
    assert resp.json() == {
        "ok": False,
        "data": None,
        "error": {"code": "COLLISION", "message": _MESSAGE},
    }
