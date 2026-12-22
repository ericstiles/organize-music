"""State files for web auth: the scrypt password record and the session secret.

``state_dir/auth.json`` (mode 0600) holds the password as a scrypt record,
written by ``organize-music set-password``; ``state_dir/secret.key`` (mode
0600) holds the 32 random bytes, base64, that sign the session cookie
(PLAN §9.4). Both files live beside ``library.db`` in the state directory.
See :mod:`organize_music.web.auth` for the middleware, routes and guard.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
from typing import Any

__all__ = [
    "ensure_secret_key",
    "hash_password",
    "load_password_record",
    "save_password",
    "verify_password",
]

# The record's scrypt parameters (the issue spec; PLAN §9.4).
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SALT_BYTES = 16
_DIGEST_BYTES = 64  # hashlib.scrypt's default dklen

_AUTH_FILE = "auth.json"
_SECRET_FILE = "secret.key"
_SECRET_BYTES = 32


def _write_private(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` with mode 0600 (the ``os.chmod`` after the
    ``os.open`` mode, which umask would otherwise mask)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, 0o600)


def hash_password(password: str) -> dict[str, Any]:
    """The scrypt record for ``password``: base64 salt and digest, plus the
    parameters, as the keys stored in ``auth.json``."""
    salt = secrets.token_bytes(_SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_DIGEST_BYTES,
    )
    return {
        "scheme": "scrypt",
        "salt": base64.b64encode(salt).decode("ascii"),
        "n": _SCRYPT_N,
        "r": _SCRYPT_R,
        "p": _SCRYPT_P,
        "hash": base64.b64encode(digest).decode("ascii"),
    }


def verify_password(password: str, record: dict[str, Any]) -> bool:
    """True when ``password`` hashes to the record's digest, in constant time
    (:func:`hmac.compare_digest`). A malformed record (missing key, bad
    base64, impossible parameters) verifies False rather than raising: a
    corrupt ``auth.json`` must not take the server down or let anyone in.
    """
    if not isinstance(record, dict) or record.get("scheme") != "scrypt":
        return False
    try:
        salt = base64.b64decode(record["salt"], validate=True)
        expected = base64.b64decode(record["hash"], validate=True)
        n, r, p = int(record["n"]), int(record["r"]), int(record["p"])
        # The parameters are attacker-influenced data: an impossible value
        # (negative n/r/p, a non-power-of-two n) makes ``hashlib.scrypt``
        # raise ``ValueError``/``TypeError``. Catch it so a corrupt record
        # verifies False instead of taking the server down.
        candidate = hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected)
        )
    except (KeyError, TypeError, ValueError, binascii.Error):
        return False
    return hmac.compare_digest(candidate, expected)


def save_password(state_dir: Path, password: str) -> Path:
    """Write ``state_dir/auth.json`` (mode 0600) holding the scrypt record."""
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / _AUTH_FILE
    _write_private(path, json.dumps(hash_password(password), indent=2) + "\n")
    return path


def load_password_record(state_dir: Path) -> dict[str, Any] | None:
    """The stored record, or None when ``auth.json`` is absent or unreadable.

    Absent (``set-password`` never ran) and unreadable both verify False for
    every password; only a well-formed record can match.
    """
    try:
        loaded: Any = json.loads((state_dir / _AUTH_FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


def ensure_secret_key(state_dir: Path) -> str:
    """The session signing secret: 32 random bytes, base64, in ``secret.key``.

    The file is created mode 0600 when absent; a valid existing key is
    returned as-is and never rotated (rotating would invalidate every live
    session). A crash between the ``open`` and the write finishing can leave
    the file zero-byte or truncated, so an existing key is validated (base64,
    exactly 32 bytes) and regenerated when it decodes to anything else: an
    empty key is a valid, forgeable HMAC key, and Starlette's
    ``SessionMiddleware`` would happily sign session cookies with it.
    """
    path = state_dir / _SECRET_FILE
    if path.is_file():
        key = path.read_text(encoding="utf-8").strip()
        try:
            decoded = base64.b64decode(key, validate=True)
        except binascii.Error:
            decoded = b""
        if len(decoded) == _SECRET_BYTES:
            return key
    state_dir.mkdir(parents=True, exist_ok=True)
    secret = base64.b64encode(secrets.token_bytes(_SECRET_BYTES)).decode("ascii")
    _write_private(path, secret + "\n")
    return secret
