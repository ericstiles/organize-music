"""The Chromaprint fingerprint: one function that shells out to ``fpcalc``.

:func:`fingerprint` is the single entry point for computing a
Chromaprint fingerprint for one audio file (hpg).  It runs
``fpcalc --json <file>`` via :mod:`subprocess` and returns the
base64 ``fingerprint`` and the duration in seconds parsed from the
JSON output (``meta.file.length`` in real fpcalc output).

Degrades gracefully: a missing fpcalc binary, a non-zero exit, a
timeout, unparseable output, or a fingerprint that is not valid
base64 all yield ``(None, None)`` so the caller (the fingerprint
job) can skip the file rather than fail the run.  ``OSError``
propagates: an unreadable file is a real error, mirroring
:func:`organize_music.audiohash.hasher.audio_hash`.
"""

from __future__ import annotations

import binascii
import json
import math
import shutil
import subprocess
from pathlib import Path

from organize_music.fingerprint.grouping import _decode_fingerprint
from organize_music.metadata import AUDIO_EXTS

__all__ = ["fingerprint"]

# fpcalc streams the file and is fast on ordinary tracks; the timeout
# only guards against a stuck binary on a very large file.
_TIMEOUT_S = 300.0


def _duration(meta: object) -> float | None:
    """Duration in seconds from fpcalc's ``meta`` object, or None.

    Real fpcalc reports it as ``meta.file.length``; ``length`` and
    ``duration`` spellings at either level are accepted.  Non-finite
    and negative values are treated as absent.
    """
    values: list[object] = []
    if isinstance(meta, dict):
        file = meta.get("file")
        if isinstance(file, dict):
            values += [file.get("length"), file.get("duration")]
        values += [meta.get("length"), meta.get("duration")]
    for value in values:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            number = float(value)
            if math.isfinite(number) and number >= 0:
                return number
    return None


def fingerprint(
    path: Path, ext: str, fpcalc_path: str = "fpcalc"
) -> tuple[str | None, float | None]:
    """Compute the Chromaprint fingerprint of ``path`` via ``fpcalc``.

    ``ext`` is lowercased; an extension outside
    :data:`organize_music.metadata.AUDIO_EXTS` returns ``(None, None)``
    without invoking fpcalc (no fingerprint for art or unknown files).
    ``fpcalc_path`` defaults to ``"fpcalc"`` on ``PATH``; when it does
    not resolve to an executable binary, ``(None, None)`` is returned
    (never raises for a missing tool).

    The binary runs as ``fpcalc --json <path>``; a non-zero exit, a
    timeout, unparseable JSON, a missing/empty ``fingerprint`` field,
    or one that is not base64 as fpcalc emits it (URL-safe alphabet,
    no padding) yields ``(None, None)``.

    Returns:
        The ``(fingerprint, duration)`` pair: the base64 Chromaprint
        fingerprint and the duration in seconds, or ``(None, None)``
        when fpcalc is absent or fails.

    Raises:
        OSError: propagates when the file cannot be opened or read —
            a missing or unreadable file is a real error, not a quiet
            ``(None, None)`` (mirrors ``audio_hash``).
    """
    if ext.lower() not in AUDIO_EXTS:
        return None, None
    # Readability pre-check: opening the file verifies it is present
    # and readable before fpcalc runs, so the resulting OSError
    # propagates instead of surfacing as a (None, None) fpcalc failure.
    with path.open("rb"):
        pass
    resolved = shutil.which(fpcalc_path)
    if resolved is None:
        return None, None
    try:
        proc = subprocess.run(
            [resolved, "--json", str(path)],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return None, None
    except FileNotFoundError:
        # The binary vanished between the which() check and the exec:
        # absence, not a file error, so degrade like every other
        # failure path above.
        return None, None
    if proc.returncode != 0:
        return None, None
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None, None
    if not isinstance(data, dict):
        return None, None
    raw = data.get("fingerprint")
    if not isinstance(raw, str) or not raw:
        return None, None
    # The stored value must be base64 as fpcalc emits it (strict
    # decode), so one corrupt value cannot later abort the whole
    # grouping over a valid row (hpg.7).
    try:
        _decode_fingerprint(raw)
    except binascii.Error:
        return None, None
    return raw, _duration(data.get("meta"))
