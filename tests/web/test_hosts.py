"""Tests for the Host-header allowlist and Origin check (PLAN §9.4,
organize_music-6tj.23).

A LAN service that moves files must refuse DNS-rebinding and cross-site
requests. The ``Host`` header of every request (the name, without its port)
must be in the allowlist -- ``config.bind_host``, ``localhost``, ``127.0.0.1``,
plus ``config.extra_hosts`` -- or the request answers 400. On a non-GET/HEAD
request, an ``Origin`` header, when present, must name an allowed host on the
bound port (``http://<allowed-host>:<bind_port>``) or the request answers 403.
``GET`` and ``HEAD`` never mutate, so only the Host rule applies to them. The
answer is the PLAN §8 presentation: the JSON envelope or the error page, per
the client's ``Accept`` (organize_music-6tj.22).
"""

import asyncio
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.templating import Jinja2Templates

from organize_music.config import Config, load_config
from organize_music.web import hosts
from organize_music.web.app import create_app
from organize_music.web.auth_store import save_password

_TEMPLATES = Path(hosts.__file__).parent / "templates"
_LOOPBACK = "127.0.0.1"


def _app(tmp_path: Path, **overrides: object) -> FastAPI:
    """A minimal FastAPI app: the Host/Origin middleware, the templates, routes."""
    config = load_config(None, overrides={"state_dir": tmp_path, **overrides})
    app = FastAPI()
    hosts.install_hosts(app, config)
    app.state.templates = Jinja2Templates(directory=_TEMPLATES)

    @app.get("/ok")
    def ok() -> dict:
        return {"ok": True}

    @app.post("/mutate")
    def mutate() -> dict:
        return {"ok": True}

    return app


def _full_app(tmp_path: Path) -> TestClient:
    """A TestClient over ``create_app`` (the real middleware order)."""
    overrides = {"state_dir": tmp_path, "library_mount": tmp_path}
    return TestClient(create_app(load_config(None, overrides=overrides)))


def _status(app: FastAPI, method: str, headers: list[tuple[bytes, bytes]]) -> int:
    """Drive one raw HTTP request through ``app``; return the response status.

    ``headers`` is the full header list: an empty list models a request with
    no ``Host`` header at all (which TestClient cannot produce).
    """
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": "/ok",
        "raw_path": b"/ok",
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
        "app": app,
        "state": {},
    }
    status = 0

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]

    asyncio.run(app(scope, receive, send))
    return status


def test_unknown_host_rejected_400(tmp_path: Path) -> None:
    """POST/GET with an unknown Host answer 400 with the JSON envelope."""
    client = TestClient(_app(tmp_path))
    for method in ("get", "post"):
        path = "/ok" if method == "get" else "/mutate"
        resp = getattr(client, method)(path, headers={"Host": "evil.example"})
        assert resp.status_code == 400, path
        assert resp.headers["content-type"].startswith("application/json")
        assert resp.json() == {
            "ok": False,
            "data": None,
            "error": {"code": "INVALID_INPUT", "message": "unknown host"},
        }


@pytest.mark.parametrize(
    ("host", "extra_hosts"),
    [
        ("127.0.0.1", ()),  # the default bind_host
        ("localhost", ()),  # always allowed
        ("127.0.0.1:8765", ()),  # the Host port is ignored
        ("LOCALHOST", ()),  # case-insensitive
        ("LOCALHOST:8765", ()),
        ("music.example.lan", ("music.example.lan",)),  # configured extra host
    ],
)
def test_allowed_hosts_pass(tmp_path: Path, host: str, extra_hosts: tuple[str, ...]) -> None:
    """GET from every allowed host (loopback, with port, upper case, extra) passes."""
    overrides: dict[str, object] = {}
    if extra_hosts:
        overrides["extra_hosts"] = list(extra_hosts)
    client = TestClient(_app(tmp_path, **overrides))
    resp = client.get("/ok", headers={"Host": host})
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


@pytest.mark.parametrize(
    "origin",
    [
        "http://evil.example",  # unknown host
        "http://evil.example:8765",
        "https://127.0.0.1:8765",  # wrong scheme (plain HTTP on the LAN)
        "http://127.0.0.1:9999",  # wrong port
        "http://127.0.0.1:8765/path",  # a path still names the host:port
        "http://[::1]:8765",  # an IPv6 literal not in the allowlist
        "null",  # a sandboxed origin
    ],
)
def test_post_with_foreign_origin_403(tmp_path: Path, origin: str) -> None:
    """A POST whose Origin is not http://<allowed-host>:<bind_port> answers 403."""
    client = TestClient(_app(tmp_path))
    resp = client.post("/mutate", headers={"Host": _LOOPBACK, "Origin": origin})
    assert resp.status_code == 403
    assert resp.json() == {
        "ok": False,
        "data": None,
        "error": {"code": "INVALID_INPUT", "message": "cross-site request"},
    }


@pytest.mark.parametrize(
    ("origin", "extra_hosts"),
    [
        ("http://127.0.0.1:8765", ()),
        ("http://localhost:8765", ()),
        ("http://music.example.lan:8765", ("music.example.lan",)),
    ],
)
def test_post_with_matching_origin_passes(
    tmp_path: Path, origin: str, extra_hosts: tuple[str, ...]
) -> None:
    """A POST whose Origin names an allowed host on the bound port passes."""
    overrides: dict[str, object] = {}
    if extra_hosts:
        overrides["extra_hosts"] = list(extra_hosts)
    client = TestClient(_app(tmp_path, **overrides))
    resp = client.post("/mutate", headers={"Host": _LOOPBACK, "Origin": origin})
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


def test_get_without_origin_passes(tmp_path: Path) -> None:
    """A GET without an Origin header passes (GET and HEAD never mutate)."""
    client = TestClient(_app(tmp_path))
    resp = client.get("/ok", headers={"Host": _LOOPBACK})
    assert resp.status_code == 200
    # GET carries no Origin rule even from a foreign Origin: only the Host
    # rule applies to GET and HEAD (a browser never sends one on a GET).
    resp = client.get("/ok", headers={"Host": _LOOPBACK, "Origin": "http://evil.example"})
    assert resp.status_code == 200


def test_post_without_origin_passes(tmp_path: Path) -> None:
    """A POST with no Origin header at all passes (the rule only fires on
    a present Origin)."""
    client = TestClient(_app(tmp_path))
    resp = client.post("/mutate", headers={"Host": _LOOPBACK})
    assert resp.status_code == 200


def test_head_is_treated_like_get(tmp_path: Path) -> None:
    """HEAD never mutates: the Origin rule does not apply to it (middleware level)."""
    config = load_config(None, overrides={"state_dir": tmp_path})
    seen: list[str] = []

    async def inner_app(scope: dict, receive: dict, send: dict) -> None:
        seen.append(scope["method"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    middleware = hosts.HostsMiddleware(inner_app, config)
    headers = [
        (b"host", _LOOPBACK.encode()),
        (b"origin", b"http://evil.example"),
    ]
    scope = {
        "type": "http",
        "method": "HEAD",
        "path": "/ok",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    status = 0

    async def send(message: dict) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]

    asyncio.run(middleware(scope, receive, send))
    # The middleware let the HEAD through (inner app answered 200, no 403).
    assert status == 200
    assert seen == ["HEAD"]


def test_missing_host_rejected_400(tmp_path: Path) -> None:
    """A request whose scope carries no Host header answers 400."""
    app = _app(tmp_path)
    assert _status(app, "GET", []) == 400
    assert _status(app, "POST", []) == 400


def test_non_http_scope_passes_through(tmp_path: Path) -> None:
    """Websocket and lifespan scopes are forwarded to the inner app untouched."""
    config = load_config(None, overrides={"state_dir": tmp_path})
    seen: list[str] = []

    async def inner_app(scope: dict, receive: dict, send: dict) -> None:
        seen.append(scope["type"])
        if scope["type"] == "websocket":
            await send({"type": "websocket.close"})

    middleware = hosts.HostsMiddleware(inner_app, config)

    async def receive() -> dict:
        return {"type": "websocket.disconnect"}

    async def send(message: dict) -> None:
        pass

    asyncio.run(middleware({"type": "websocket", "path": "/ws"}, receive, send))
    asyncio.run(middleware({"type": "lifespan"}, receive, send))
    assert seen == ["websocket", "lifespan"]


@pytest.mark.parametrize(
    ("bind_port", "origin", "expected"),
    [
        (8765, "http://127.0.0.1", 403),  # no port in Origin, non-default bind
        (80, "http://127.0.0.1", 200),  # no port in Origin, default port 80
        (80, "http://127.0.0.1:8765", 403),  # explicit wrong port
        (8765, "http://127.0.0.1:8765", 200),
    ],
)
def test_origin_port_rule(tmp_path: Path, bind_port: int, origin: str, expected: int) -> None:
    """A port-less Origin is only acceptable when the server is on port 80."""
    client = TestClient(_app(tmp_path, bind_port=bind_port))
    resp = client.post("/mutate", headers={"Host": _LOOPBACK, "Origin": origin})
    assert resp.status_code == expected


def test_post_with_malformed_origin_port_403(tmp_path: Path) -> None:
    """A POST whose Origin has a non-numeric port answers 403, not a 500.

    ``urlsplit`` does not validate the port: reading ``.port`` on
    ``http://127.0.0.1:notaport`` raises ``ValueError``. The parse failure is
    refused with the documented 403 ``INVALID_INPUT`` "cross-site request",
    never a 500 ``INTERNAL`` (organize_music-9g4).
    """
    client = TestClient(_app(tmp_path))
    resp = client.post(
        "/mutate", headers={"Host": _LOOPBACK, "Origin": "http://127.0.0.1:notaport"}
    )
    assert resp.status_code == 403
    assert resp.json() == {
        "ok": False,
        "data": None,
        "error": {"code": "INVALID_INPUT", "message": "cross-site request"},
    }


def test_post_with_out_of_range_origin_port_403(tmp_path: Path) -> None:
    """A POST whose Origin has a numeric port out of range (``> 65535``)
    answers 403, not a 500.

    Pins the behaviour if the fix narrows the ``except``: a port that cannot
    be an actual TCP port is refused like any other malformed Origin
    (organize_music-9g4).
    """
    client = TestClient(_app(tmp_path))
    resp = client.post(
        "/mutate", headers={"Host": _LOOPBACK, "Origin": "http://127.0.0.1:99999999999"}
    )
    assert resp.status_code == 403
    assert resp.json() == {
        "ok": False,
        "data": None,
        "error": {"code": "INVALID_INPUT", "message": "cross-site request"},
    }


def test_unknown_host_html_accept_renders_page(tmp_path: Path) -> None:
    """``Accept: text/html`` gets the 400 error page, not the envelope."""
    client = TestClient(_app(tmp_path))
    resp = client.get("/ok", headers={"Host": "evil.example", "Accept": "text/html"})
    assert resp.status_code == 400
    assert resp.headers["content-type"].startswith("text/html")
    assert "unknown host" in resp.text
    assert "Traceback" not in resp.text


def test_config_defaults_and_override(tmp_path: Path) -> None:
    """``extra_hosts`` defaults to empty and is read from the config/overrides."""
    config = load_config(None, overrides={"state_dir": tmp_path})
    assert config.extra_hosts == ()
    config = load_config(
        None,
        overrides={"state_dir": tmp_path, "extra_hosts": ["music.example.lan"]},
    )
    assert config.extra_hosts == ("music.example.lan",)
    assert hosts.allowed_hosts(config) == frozenset({"127.0.0.1", "localhost", "music.example.lan"})


def test_configured_host_mixed_case_is_normalized(tmp_path: Path) -> None:
    """A configured host written in non-canonical case still matches its
    requests (host names are case-insensitive, RFC 4343): the allowlist
    normalizes the configured names the way it normalizes the request Host,
    so a mixed-case entry is not a dead entry (organize_music-6tj.27)."""
    client = TestClient(_app(tmp_path, extra_hosts=["Music.Example.LAN"]))
    for host in ("music.example.lan", "Music.Example.Lan"):
        resp = client.get("/ok", headers={"Host": host})
        assert resp.status_code == 200, host
        assert resp.json() == {"ok": True}
    # Normalization must not widen the allowlist: a different host is still
    # refused.
    resp = client.get("/ok", headers={"Host": "evil.example"})
    assert resp.status_code == 400
    # The bind_host side of the allowlist is normalized the same way (the
    # probe in the issue: ``bind_host="Pi-Five.LAN"`` matched no request).
    client = TestClient(_app(tmp_path, bind_host="Pi-Five.LAN"))
    resp = client.get("/ok", headers={"Host": "pi-five.lan"})
    assert resp.status_code == 200


def test_configured_host_bracketed_ipv6_is_normalized(tmp_path: Path) -> None:
    """A configured extra host written as a bracketed IPv6 literal (the
    conventional spelling) still matches its requests, bracketed or bare
    (organize_music-6tj.27)."""
    client = TestClient(_app(tmp_path, extra_hosts=["[::1]"]))
    for host in ("[::1]", "::1"):
        resp = client.get("/ok", headers={"Host": host})
        assert resp.status_code == 200, host
        assert resp.json() == {"ok": True}


def test_create_app_installs_hosts(tmp_path: Path) -> None:
    """The real app: healthz and login work from allowed hosts; a foreign Host
    is refused before auth, and a foreign Origin on a POST is refused too."""
    client = _full_app(tmp_path)
    # /healthz from an allowed host keeps working.
    resp = client.get("/healthz", headers={"Host": _LOOPBACK})
    assert resp.status_code == 200
    # ...and from a foreign Host it is refused with 400.
    resp = client.get("/healthz", headers={"Host": "evil.example"})
    assert resp.status_code == 400

    save_password(tmp_path, "test-password")
    # The login route works from an allowed host.
    resp = client.post(
        "/login",
        data={"password": "test-password"},
        headers={"Host": _LOOPBACK, "Accept": "application/json"},
    )
    assert resp.status_code == 200
    # ...and a POST /login from a foreign Host answers 400 (before auth).
    resp = client.post(
        "/login",
        data={"password": "test-password"},
        headers={"Host": "evil.example", "Accept": "application/json"},
    )
    assert resp.status_code == 400
    # ...and a POST /login with a foreign Origin answers 403.
    resp = client.post(
        "/login",
        data={"password": "test-password"},
        headers={
            "Host": _LOOPBACK,
            "Origin": "http://evil.example",
            "Accept": "application/json",
        },
    )
    assert resp.status_code == 403


def test_create_app_extra_hosts(tmp_path: Path) -> None:
    """A configured extra host is accepted by the real app."""
    overrides = {
        "state_dir": tmp_path,
        "library_mount": tmp_path,
        "extra_hosts": ["music.example.lan"],
    }
    client = TestClient(create_app(load_config(None, overrides=overrides)))
    resp = client.get("/healthz", headers={"Host": "music.example.lan"})
    assert resp.status_code == 200


def test_create_app_malformed_origin_is_403(tmp_path: Path) -> None:
    """The full app (real middleware order and error middleware): a POST whose
    Origin has a non-numeric port answers the documented 403 ``INVALID_INPUT``
    "cross-site request", not a 500 ``INTERNAL`` (organize_music-9g4)."""
    client = _full_app(tmp_path)
    resp = client.post(
        "/login",
        data={"password": "wrong"},
        headers={
            "Host": _LOOPBACK,
            "Origin": "http://127.0.0.1:notaport",
            "Accept": "application/json",
        },
    )
    assert resp.status_code == 403
    assert resp.json() == {
        "ok": False,
        "data": None,
        "error": {"code": "INVALID_INPUT", "message": "cross-site request"},
    }


def test_config_type() -> None:
    """``Config.extra_hosts`` is a tuple of strings (mirrors ``skip_folders``)."""
    config = Config(
        library=None,
        index=Path("/state/i.db"),
        reports=Path("/out"),
        quarantine=None,
        folder_format="${artist}/${title}.${ext}",
        skip_folders=(),
        library_mount=Path("/mount"),
        library_mount_is_mount_point=False,
        work_dir=Path("/mount/work"),
        purge_dir=Path("/mount/purge"),
        state_dir=Path("/state"),
        bind_host="127.0.0.1",
        bind_port=8765,
        mutations_enabled=False,
        extra_hosts=("music.example.lan",),
    )
    assert config.extra_hosts == ("music.example.lan",)
    assert isinstance(config.extra_hosts, tuple)
