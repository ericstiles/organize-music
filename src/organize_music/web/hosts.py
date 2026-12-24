"""Host-header and Origin allowlist (PLAN §9.4, issue organize_music-6tj.23).

A LAN service that moves files must refuse DNS-rebinding and cross-site
requests. The ``Host`` header of every request (the name, without its port)
must be in the allowlist -- ``config.bind_host``, ``localhost``, ``127.0.0.1``,
plus ``config.extra_hosts`` -- or the request answers 400. On a non-GET/HEAD
request, an ``Origin`` header, when present, must name an allowed host on the
bound port (``http://<allowed-host>:<bind_port>``) or the request answers 403.
``GET`` and ``HEAD`` never mutate, so only the Host rule applies to them; the
Origin rule applies to every other method. Plain HTTP on the LAN (TLS is a
non-goal, PLAN §9.4). The answer is the PLAN §8 presentation: the JSON
envelope or the error page, per the client's ``Accept``.
"""

from __future__ import annotations

import urllib.parse

from fastapi import FastAPI
from starlette.types import ASGIApp, Receive, Scope, Send

from organize_music.config import Config
from organize_music.errors import AppError, ErrorCode
from organize_music.web.presentation import answer

__all__ = ["HostsMiddleware", "allowed_hosts", "install_hosts"]

# Always accepted (the loopback names): the owner's bind_host is added on top.
_LOOPBACK = ("localhost", "127.0.0.1")
_HOST_STATUS = 400  # an unknown Host is a malformed request (PLAN §9.4)
_ORIGIN_STATUS = 403  # a cross-site Origin is refused
_HOST_MESSAGE = "unknown host"
_ORIGIN_MESSAGE = "cross-site request"


def allowed_hosts(config: Config) -> frozenset[str]:
    """The Host names the allowlist accepts: bind_host, loopback, extra_hosts.

    The configured names pass through the same normalization as the request
    Host (strip, lower-case, strip port and IPv6 brackets), so a non-canonical
    entry (mixed case, bracketed IPv6) is not a dead entry
    (organize_music-6tj.27).
    """
    configured = (config.bind_host, *config.extra_hosts)
    return frozenset({*(h for h in map(_strip_port, configured) if h), *_LOOPBACK})


def _header(scope: Scope, name: bytes) -> str | None:
    """A header value by (lower-cased) name, or ``None`` when absent."""
    for key, value in scope.get("headers", ()):
        if key == name:
            return value.decode("latin-1")
    return None


def _strip_port(host: str | None) -> str | None:
    """The Host name without its port, lower-cased (``None`` stays ``None``).

    A bracketed IPv6 literal (``[::1]:8765``) loses its brackets and port. A
    bare unbracketed IPv6 literal cannot carry a port (it would be ambiguous),
    so several colons mark the whole value as the name.
    """
    if host is None:
        return None
    host = host.strip().lower()
    if host.startswith("["):  # bracketed IPv6: "[::1]:8765" -> "::1"
        end = host.find("]")
        return host[1:end] if end != -1 else host
    if host.count(":") > 1:  # unbracketed IPv6 literal, no port
        return host
    return host.rsplit(":", 1)[0] or None


def _origin_allowed(origin: str, hosts: frozenset[str], port: int) -> bool:
    """True when ``origin`` is ``http://<allowed-host>:<bind_port>``.

    A missing port in the Origin is only acceptable when the server itself is
    on the default HTTP port 80; otherwise the bound port must be exact. An
    Origin whose port cannot be parsed (non-numeric or out of range) is
    refused like any other malformed value.
    """
    try:
        parts = urllib.parse.urlsplit(origin)
        # ``urlsplit`` does not validate the port: reading ``.port`` raises
        # ``ValueError`` for a non-numeric or out-of-range value, so the cast
        # happens inside this guard and any failure is refused like a
        # malformed Origin (organize_music-9g4).
        origin_port = parts.port
    except ValueError:
        return False
    if parts.scheme != "http" or parts.hostname is None:
        return False
    # An Origin is ``scheme://host:port`` and nothing else: a path, query or
    # fragment makes the value not equal the bound origin, so it is refused.
    if parts.path or parts.query or parts.fragment:
        return False
    if parts.hostname.lower() not in hosts:
        return False
    if origin_port is None:
        return port == 80
    return origin_port == port


class HostsMiddleware:
    """Answer disallowed Host (400) and cross-site Origin (403) requests."""

    def __init__(self, app: ASGIApp, config: Config) -> None:
        self.app = app
        self._hosts = allowed_hosts(config)
        self._port = config.bind_port

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        host = _strip_port(_header(scope, b"host"))
        if host is None or host not in self._hosts:
            error = AppError(ErrorCode.INVALID_INPUT, _HOST_MESSAGE)
            response = answer(scope, _HOST_STATUS, error, _HOST_MESSAGE)
            await response(scope, receive, send)
            return
        if scope["method"] not in ("GET", "HEAD"):
            origin = _header(scope, b"origin")
            if origin is not None and not _origin_allowed(origin, self._hosts, self._port):
                error = AppError(ErrorCode.INVALID_INPUT, _ORIGIN_MESSAGE)
                response = answer(scope, _ORIGIN_STATUS, error, _ORIGIN_MESSAGE)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def install_hosts(app: FastAPI, config: Config) -> None:
    """Wire the Host/Origin allowlist into ``app``.

    ``create_app`` calls this after ``auth.install`` and before
    ``install_handlers``: ``add_middleware`` layers are outermost-last, so the
    allowlist runs before the session and the CSRF check to come, while the
    PLAN §8 error middleware stays outermost.
    """
    app.add_middleware(HostsMiddleware, config=config)
