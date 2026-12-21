"""Tests for the web error handlers and the response envelope (PLAN §8, P2-2).

Every API and HTML route presents errors the same way and never leaks a
traceback: an :class:`AppError` answers with its PLAN §8 status (the JSON
envelope when the request's ``Accept`` prefers JSON, the ``error.html`` page
otherwise), a request-validation failure answers 422 ``INVALID_INPUT`` with
the field messages, and any other exception answers 500 ``INTERNAL`` with a
generated error id.  Each error is logged as one structured JSON line under
the ``organize_music`` logger carrying the code, the request path and the
error id.
"""

import asyncio
import json
import logging
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.templating import Jinja2Templates

import organize_music.web.errors as web_errors
from organize_music.config import load_config
from organize_music.errors import AppError, ErrorCode
from organize_music.web.app import create_app
from organize_music.web.errors import ErrorHandlingMiddleware, envelope, install_handlers

TEMPLATES_DIR = Path(web_errors.__file__).parent / "templates"

_ERROR_ID = re.compile(r"Internal error #[0-9a-f]{8}")


def _bare_app() -> FastAPI:
    """A minimal FastAPI app: the handlers installed and three error routes."""
    app = FastAPI()
    app.state.templates = Jinja2Templates(directory=TEMPLATES_DIR)
    install_handlers(app)

    @app.get("/boom")
    def boom() -> None:
        raise AppError(ErrorCode.COLLISION, "Target exists: /lib/a.mp3")

    @app.get("/value-error")
    def value_error() -> None:
        raise ValueError("kaboom")

    @app.get("/validated")
    def validated(count: int) -> dict:
        return {"count": count}

    return app


@pytest.fixture()
def client() -> TestClient:
    # raise_server_exceptions=False: starlette's ServerErrorMiddleware re-raises
    # after a 500 answer, and the tests assert on the response, not the raise.
    return TestClient(_bare_app(), raise_server_exceptions=False)


def test_envelope_success_shape() -> None:
    assert envelope(True, data={"x": 1}) == {"ok": True, "data": {"x": 1}, "error": None}


def test_envelope_defaults() -> None:
    assert envelope(True) == {"ok": True, "data": None, "error": None}


def test_envelope_error_shape() -> None:
    err = AppError(ErrorCode.COLLISION, "Target exists: /lib/a.mp3")
    assert envelope(False, error=err) == {
        "ok": False,
        "data": None,
        "error": {"code": "COLLISION", "message": "Target exists: /lib/a.mp3"},
    }


def test_app_error_json_accept_returns_the_envelope(client: TestClient) -> None:
    resp = client.get("/boom", headers={"Accept": "application/json"})
    assert resp.status_code == 409
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {
        "ok": False,
        "data": None,
        "error": {"code": "COLLISION", "message": "Target exists: /lib/a.mp3"},
    }


def test_app_error_html_accept_renders_the_error_page(client: TestClient) -> None:
    resp = client.get("/boom", headers={"Accept": "text/html"})
    assert resp.status_code == 409
    assert resp.headers["content-type"].startswith("text/html")
    assert "Target exists: /lib/a.mp3" in resp.text
    assert "Traceback" not in resp.text


def test_star_only_and_browser_accept_prefers_html(client: TestClient) -> None:
    # A bare */* (curl, htmx) and a browser Accept both state no JSON
    # preference, so the HTML page answers.
    accepts = ("*/*", "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8")
    for accept in accepts:
        resp = client.get("/boom", headers={"Accept": accept})
        assert resp.headers["content-type"].startswith("text/html"), accept


def test_json_accept_with_quality_prefers_json(client: TestClient) -> None:
    resp = client.get("/boom", headers={"Accept": "text/html;q=0.5, application/json;q=0.9"})
    assert resp.headers["content-type"].startswith("application/json")


def test_uncaught_value_error_json_returns_500_internal_with_error_id(client: TestClient) -> None:
    resp = client.get("/value-error", headers={"Accept": "application/json"})
    assert resp.status_code == 500
    body = resp.json()
    assert body["ok"] is False
    assert body["data"] is None
    assert body["error"]["code"] == "INTERNAL"
    assert _ERROR_ID.fullmatch(body["error"]["message"])
    # never the traceback (or the original exception text) in the response
    assert "Traceback" not in resp.text
    assert "ValueError" not in resp.text
    assert "kaboom" not in resp.text


def test_uncaught_value_error_html_shows_error_id_and_no_traceback(client: TestClient) -> None:
    resp = client.get("/value-error", headers={"Accept": "text/html"})
    assert resp.status_code == 500
    assert resp.headers["content-type"].startswith("text/html")
    assert _ERROR_ID.search(resp.text)
    assert "Traceback" not in resp.text
    assert "ValueError" not in resp.text
    assert "kaboom" not in resp.text


def test_validation_error_json_returns_422_invalid_input(client: TestClient) -> None:
    resp = client.get("/validated", params={"count": "abc"}, headers={"Accept": "application/json"})
    assert resp.status_code == 422
    body = resp.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "INVALID_INPUT"
    assert "count" in body["error"]["message"]


def test_validation_error_html_renders_the_field_message(client: TestClient) -> None:
    resp = client.get("/validated", params={"count": "abc"}, headers={"Accept": "text/html"})
    assert resp.status_code == 422
    assert resp.headers["content-type"].startswith("text/html")
    assert "count" in resp.text
    assert "Traceback" not in resp.text


def test_validated_request_still_reaches_the_route(client: TestClient) -> None:
    resp = client.get("/validated", params={"count": "3"})
    assert resp.status_code == 200
    assert resp.json() == {"count": 3}


def test_app_error_logs_one_structured_json_line(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger="organize_music"):
        client.get("/boom", headers={"Accept": "application/json"})
    records = [r for r in caplog.records if r.name == "organize_music"]
    assert len(records) == 1
    payload = json.loads(records[0].getMessage())
    assert payload["code"] == "COLLISION"
    assert payload["path"] == "/boom"
    assert re.fullmatch(r"[0-9a-f]{8}", payload["error_id"])


def test_uncaught_error_logs_the_traceback_linked_by_error_id(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger="organize_music"):
        client.get("/value-error", headers={"Accept": "application/json"})
    records = [r for r in caplog.records if r.name == "organize_music"]
    json_lines = [r for r in records if r.getMessage().startswith("{")]
    assert len(json_lines) == 1
    payload = json.loads(json_lines[0].getMessage())
    assert payload["code"] == "INTERNAL"
    tracebacks = [r for r in records if r.exc_info is not None]
    assert len(tracebacks) == 1
    assert isinstance(tracebacks[0].exc_info[1], ValueError)
    # the same error id links the structured line and the traceback line
    assert payload["error_id"] in tracebacks[0].getMessage()


def test_middleware_passes_non_http_scopes_through() -> None:
    # A non-http scope (lifespan, websocket) bypasses the error handling: the
    # inner app sees it untouched.
    seen: dict[str, object] = {}

    async def inner(scope: dict, receive: object, send: object) -> None:
        seen["scope"] = scope

    middleware = ErrorHandlingMiddleware(inner)
    scope = {"type": "lifespan"}

    async def noop() -> None:
        return None

    asyncio.run(middleware(scope, noop, noop))
    assert seen["scope"] is scope


def test_create_app_answers_validation_errors_with_the_envelope(tmp_path: Path) -> None:
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    app = create_app(load_config(None, overrides=overrides))
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/files?page=abc", headers={"Accept": "application/json"})
    assert resp.status_code == 422
    body = resp.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "INVALID_INPUT"
    assert "page" in body["error"]["message"]


def test_create_app_answers_validation_errors_with_the_error_page(tmp_path: Path) -> None:
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    app = create_app(load_config(None, overrides=overrides))
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/files?page=abc", headers={"Accept": "text/html"})
    assert resp.status_code == 422
    assert resp.headers["content-type"].startswith("text/html")
    assert "page" in resp.text
