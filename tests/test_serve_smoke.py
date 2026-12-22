"""End-to-end smoke test: the real ``serve`` command starts and answers /healthz.

``tests/test_cli_serve.py`` replaces ``uvicorn.run`` with a fake, so it only
checks the arguments ``serve`` hands to uvicorn -- never that the server
actually boots. Since organize_music-6tj.4 the app's lifespan crashed on
startup (organize_music-s80), so the server process died before answering
anything. This test starts the real server as a subprocess and polls
``GET /healthz`` until it answers 200 (or the process exits first), then
terminates it and expects a clean exit within 10 s.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

NOW = "2026-01-01T00:00:00Z"
POLL_SECONDS = 0.2
POLL_DEADLINE_S = 20.0
STOP_TIMEOUT_S = 10.0


def _free_port() -> int:
    """A free port on 127.0.0.1 (bind port 0, read it back, release)."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _write_config(tmp_path: Path, port: int) -> tuple[Path, Path, Path]:
    """A minimal config: temp library, state dir, 127.0.0.1, ``port``.

    Everything (state, work, purge, index, reports) sits beside the library,
    never inside it (config layout rule). The library is a plain directory, so
    the server starts read-only (LIBRARY_NOT_MOUNTED) -- that is fine: the
    point of this test is that the server boots at all and answers /healthz.
    """
    library = tmp_path / "library"
    library.mkdir()
    state = tmp_path / "state"
    config = tmp_path / "config.yaml"
    config.write_text(
        f"library: {library}\n"
        f"library_mount: {library}\n"
        f"state_dir: {state}\n"
        f"work_dir: {tmp_path / 'work'}\n"
        f"purge_dir: {tmp_path / 'purge'}\n"
        f"index: {tmp_path / 'index.db'}\n"
        f"reports: {tmp_path / 'reports'}\n"
        "bind_host: 127.0.0.1\n"
        f"bind_port: {port}\n"
        "mutations_enabled: false\n",
        encoding="utf-8",
    )
    return config, state, library


def _get_healthz(url: str) -> tuple[int | None, dict[str, object] | None]:
    """GET ``url``; (status, json body) or (None, None) when it cannot connect."""
    try:
        with urllib.request.urlopen(url, timeout=1.0) as resp:
            return resp.status, json.loads(resp.read())
    except (urllib.error.URLError, ValueError, TimeoutError, OSError):
        return None, None


def _subprocess_env() -> dict[str, str]:
    """Environment for the server subprocess: this repo's ``src`` first on
    ``PYTHONPATH``.

    Without this, ``sys.executable -m organize_music`` resolves the package
    from whatever the interpreter's editable install points at -- in a
    separate worktree that is the main checkout, which still carries the
    pre-s80 lifespan bug, and the server dies before answering anything
    (organize_music-74w). Prepended to any inherited ``PYTHONPATH``.
    """
    src_dir = Path(__file__).resolve().parents[1] / "src"
    env = os.environ.copy()
    inherited = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{inherited}" if inherited else str(src_dir)
    return env


def test_serve_answers_healthz(tmp_path: Path) -> None:
    port = _free_port()
    config, state, library = _write_config(tmp_path, port)
    proc = subprocess.Popen(
        [sys.executable, "-m", "organize_music", "serve", "--config", str(config)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_subprocess_env(),
    )
    url = f"http://127.0.0.1:{port}/healthz"
    status: int | None
    body: dict[str, object] | None
    try:
        deadline = time.monotonic() + POLL_DEADLINE_S
        status, body = None, None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=STOP_TIMEOUT_S)
                raise AssertionError(
                    f"serve exited before answering /healthz (rc={proc.returncode}):\n"
                    f"--- stdout ---\n{out}\n--- stderr ---\n{err}"
                )
            status, body = _get_healthz(url)
            if status == 200:
                break
            time.sleep(POLL_SECONDS)
        assert status == 200, f"/healthz never answered 200 within {POLL_DEADLINE_S:.0f} s"
        assert set(body or {}) >= {"ok", "db", "library_mounted"}, body
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.communicate(timeout=STOP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate(timeout=STOP_TIMEOUT_S)
                raise AssertionError(
                    f"serve did not exit within {STOP_TIMEOUT_S:.0f} s of SIGTERM"
                ) from None
    # The server must have stopped cleanly once the client was done.
    assert proc.returncode is not None
    assert (state / "library.db").is_file()  # migrated under the writer lock
    assert library.is_dir()
