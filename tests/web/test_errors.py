"""Tests for the web error presentation (PLAN §8, organize_music-6tj.22).

Every route presents errors the same way (docs/WEB_UI_PLAN.md §8): an
:class:`~organize_music.errors.AppError` raised by a handler is answered with
its PLAN §8 status (``HTTP_STATUS``) and the response envelope
``{"ok", "data", "error": {"code", "message"}}``; a client that prefers
``text/html`` gets the message rendered in ``templates/error.html``.  A
request that fails FastAPI validation is answered with a 422
``INVALID_INPUT``; any other uncaught exception is answered with a 500
``INTERNAL`` carrying an error id (``uuid4`` hex, 8 chars).  Every error is
logged as one JSON line with the code, the request path and the error id,
and no traceback ever reaches a response.

This bead (organize_music-6tj.22) extends the envelope and the AppError
answer from organize_music-6tj.20 with the HTML error page, the 422
validation answer and the 500 catch-all with its error id and log line.
"""

import json
import logging
import re
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, field_validator
from starlette.templating import Jinja2Templates

from organize_music.config import load_config
from organize_music.errors import USER_MESSAGE, AppError, ErrorCode
from organize_music.web import errors as web_errors
from organize_music.web.app import create_app
from organize_music.web.auth_store import save_password
from organize_music.web.errors import envelope, install_handlers

_MESSAGE = "Target exists: /lib/a.mp3"
_TEMPLATES = Path(web_errors.__file__).parent / "templates"
_ERROR_ID = r"Internal error #[0-9a-f]{8}"


class _Item(BaseModel):
    name: str


class _Checked(BaseModel):
    """A model whose ``field_validator`` runs only at model construction.

    FastAPI validates each field of a model dependency individually
    (constraints, enums) but the model's own validators run when the model
    is built, so their failure escapes as a raw ``pydantic.ValidationError``.
    """

    name: str | None = None

    @field_validator("name")
    @classmethod
    def _checked(cls, value: str | None) -> str | None:
        if value is not None and value != "ok":
            raise ValueError(f"invalid name: {value!r}")
        return value


def _bare_app() -> FastAPI:
    """A minimal FastAPI app: the handlers installed, the templates, error routes."""
    app = FastAPI()
    install_handlers(app)
    app.state.templates = Jinja2Templates(directory=_TEMPLATES)

    @app.get("/boom")
    def boom() -> None:
        raise AppError(ErrorCode.COLLISION, _MESSAGE)

    @app.get("/gone")
    def gone() -> None:
        raise AppError(ErrorCode.LIBRARY_NOT_MOUNTED, "the drive is not mounted")

    @app.get("/crash")
    def crash() -> None:
        raise ValueError("boom-secret")

    @app.post("/validate")
    def validate(item: _Item) -> dict:
        return {"name": item.name}

    @app.get("/check")
    def check(item: _Checked = Depends()) -> dict:
        return {"name": item.name}

    return app


@pytest.fixture()
def client() -> TestClient:
    return TestClient(_bare_app())


def _json_lines(caplog: pytest.LogCaptureFixture) -> list[dict]:
    """The caplog records whose message is a JSON object with the error keys."""
    lines: list[dict] = []
    for record in caplog.records:
        try:
            data = json.loads(record.message)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and {"code", "path", "error_id"} <= data.keys():
            lines.append(data)
    return lines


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

    c = TestClient(app, base_url="http://127.0.0.1:8765")
    # /boom is a protected route: log in first (organize_music-6tj.12).
    save_password(tmp_path, "test-password")
    c.post("/login", data={"password": "test-password"})
    resp = c.get("/boom")
    assert resp.status_code == 409
    assert resp.json() == {
        "ok": False,
        "data": None,
        "error": {"code": "COLLISION", "message": _MESSAGE},
    }


def test_app_error_html_accept_renders_page(client: TestClient) -> None:
    """``Accept: text/html`` gets the 409 error page with the PLAN §8 UI message."""
    resp = client.get("/boom", headers={"Accept": "text/html"})
    assert resp.status_code == 409
    assert resp.headers["content-type"].startswith("text/html")
    assert USER_MESSAGE[ErrorCode.COLLISION] in resp.text
    assert "Traceback" not in resp.text


@pytest.mark.parametrize(
    "accept",
    [None, "*/*", "application/json, text/html"],
)
def test_default_accept_answers_json(client: TestClient, accept: str | None) -> None:
    """Missing ``Accept``, bare ``*/*``, or a JSON/HTML tie all answer the envelope."""
    headers = None if accept is None else {"Accept": accept}
    resp = client.get("/boom", headers=headers)
    assert resp.status_code == 409
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json()["ok"] is False


def test_validation_error_returns_422_invalid_input(client: TestClient) -> None:
    resp = client.post("/validate", json={})
    assert resp.status_code == 422
    assert resp.headers["content-type"].startswith("application/json")
    body = resp.json()
    assert body["ok"] is False
    assert body["data"] is None
    assert body["error"]["code"] == "INVALID_INPUT"
    assert "name" in body["error"]["message"]
    assert "Field required" in body["error"]["message"]


def test_model_dependency_field_validator_is_422_not_500(
    client: TestClient,
) -> None:
    """A ``field_validator`` failure in a model dependency is a 422, not a 500.

    FastAPI validates each query field of a model dependency on its own, but
    the model's validators run only when the model is built; their failure
    escapes as a raw ``pydantic.ValidationError`` and must still answer
    422 ``INVALID_INPUT`` (PLAN §8), not the 500 catch-all.
    """
    resp = client.get("/check?name=bogus")
    assert resp.status_code == 422
    assert resp.headers["content-type"].startswith("application/json")
    body = resp.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "INVALID_INPUT"
    assert "name" in body["error"]["message"]
    assert "bogus" in body["error"]["message"]
    # A valid value passes through to the handler.
    assert client.get("/check?name=ok").json() == {"name": "ok"}


@pytest.mark.parametrize(
    ("accept", "content_type"),
    [(None, "application/json"), ("text/html", "text/html")],
)
def test_model_dependency_field_validator_follows_accept(
    accept: str | None, content_type: str
) -> None:
    """The escaped 422 gets the JSON envelope or the HTML error page, like every other 422."""
    headers = None if accept is None else {"Accept": accept}
    client = TestClient(_bare_app(), raise_server_exceptions=False)
    resp = client.get("/check?name=bogus", headers=headers)
    assert resp.status_code == 422
    assert resp.headers["content-type"].startswith(content_type)
    assert "bogus" in resp.text
    assert "Traceback" not in resp.text


@pytest.mark.parametrize(
    ("accept", "content_type"),
    [(None, "application/json"), ("text/html", "text/html")],
)
def test_uncaught_exception_returns_500_with_error_id_and_no_traceback(
    accept: str | None, content_type: str
) -> None:
    client = TestClient(_bare_app(), raise_server_exceptions=False)
    headers = None if accept is None else {"Accept": accept}
    resp = client.get("/crash", headers=headers)
    assert resp.status_code == 500
    assert resp.headers["content-type"].startswith(content_type)
    assert re.search(_ERROR_ID, resp.text) is not None
    assert "Traceback" not in resp.text
    assert "boom-secret" not in resp.text
    if accept is None:
        assert resp.json()["error"]["code"] == "INTERNAL"


def test_error_logs_one_json_line_with_code_path_and_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The 500's error id is repeated by the single JSON log line (code, path, id)."""
    client = TestClient(_bare_app(), raise_server_exceptions=False)
    with caplog.at_level(logging.ERROR, logger="organize_music"):
        resp = client.get("/crash")
    error_id = resp.json()["error"]["message"].removeprefix("Internal error #")

    lines = _json_lines(caplog)
    assert len(lines) == 1
    assert lines[0]["code"] == "INTERNAL"
    assert lines[0]["path"] == "/crash"
    assert lines[0]["error_id"] == error_id
    assert "Traceback" in caplog.text  # the traceback is logged, never answered


@pytest.mark.parametrize(
    ("method", "path", "code"),
    [
        ("get", "/boom", "COLLISION"),
        ("post", "/validate", "INVALID_INPUT"),
    ],
)
def test_every_error_logs_one_json_line(
    caplog: pytest.LogCaptureFixture, method: str, path: str, code: str
) -> None:
    """AppError and validation errors log one JSON line each: code, path, error id."""
    client = TestClient(_bare_app(), raise_server_exceptions=False)
    with caplog.at_level(logging.ERROR, logger="organize_music"):
        if method == "get":
            resp = client.get(path)
        else:
            resp = client.post(path, json={})
    assert resp.status_code in (409, 422)

    lines = _json_lines(caplog)
    assert len(lines) == 1
    assert lines[0]["code"] == code
    assert lines[0]["path"] == path
    assert re.fullmatch(r"[0-9a-f]{8}", lines[0]["error_id"]) is not None
