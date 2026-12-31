"""Free-space precondition for operations that copy a file first (PLAN §6.3).

A tag write copies the whole file before touching the original, so the copy
must never run out of space mid-way. :func:`require_free` is that
precondition: the destination volume must hold the required bytes *plus* a
reserve, otherwise the operation (and the batch) stops with
``OUT_OF_SPACE``.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from organize_music.errors import USER_MESSAGE, AppError, ErrorCode

__all__ = ["RESERVE_BYTES", "free_bytes", "require_free"]

# PLAN §6.3 planned row: free space >= file size + 256 MiB reserve.
RESERVE_BYTES = 256 * 1024 * 1024


def free_bytes(path: Path) -> int:
    """Bytes free on the filesystem holding ``path``."""
    return shutil.disk_usage(path).free


def require_free(path: Path, needed: int, reserve: int = RESERVE_BYTES) -> None:
    """Require enough free space for ``needed`` bytes plus ``reserve``.

    Returns normally when the free space on ``path``'s filesystem is at
    least ``needed + reserve`` (PLAN §6.3).  Raises
    :class:`~organize_music.errors.AppError` with ``OUT_OF_SPACE`` otherwise;
    its detail carries the measured free space, the required bytes and the
    reserve so a caller can log them without re-querying the filesystem.
    """
    free = free_bytes(path)
    if free < needed + reserve:
        raise AppError(
            code=ErrorCode.OUT_OF_SPACE,
            message=USER_MESSAGE[ErrorCode.OUT_OF_SPACE],
            detail=f"free={free} needed={needed} reserve={reserve} path={path}",
        )
