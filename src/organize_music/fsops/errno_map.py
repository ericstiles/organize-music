"""Map OS errors to the application error taxonomy (PLAN §8).

:func:`from_oserror` is the single place that turns an :class:`OSError` into
an :class:`~organize_music.errors.AppError`: ``ENOSPC``/``EDQUOT`` become
``OUT_OF_SPACE``, ``EACCES``/``EPERM`` become ``PERMISSION``, ``EEXIST``
becomes ``COLLISION``, ``ENOENT`` becomes ``PRECONDITION_FAILED``,
``EINVAL``/``ENOSYS`` become ``UNSUPPORTED_PLATFORM``, and anything else
(including a missing errno) is ``IO_ERROR``.  The errno and filename are
preserved in the error's ``detail`` so callers can log them without touching
the filesystem again.
"""

from __future__ import annotations

import errno

from organize_music.errors import USER_MESSAGE, AppError, ErrorCode

__all__ = ["from_oserror"]

# PLAN §8: the errnos that name a specific code; everything else is IO_ERROR.
_ERRNO_TO_CODE: dict[int, ErrorCode] = {
    errno.ENOSPC: ErrorCode.OUT_OF_SPACE,
    errno.EDQUOT: ErrorCode.OUT_OF_SPACE,
    errno.EACCES: ErrorCode.PERMISSION,
    errno.EPERM: ErrorCode.PERMISSION,
    errno.EEXIST: ErrorCode.COLLISION,
    errno.ENOENT: ErrorCode.PRECONDITION_FAILED,
    errno.EINVAL: ErrorCode.UNSUPPORTED_PLATFORM,
    errno.ENOSYS: ErrorCode.UNSUPPORTED_PLATFORM,
}


def from_oserror(exc: OSError) -> AppError:
    """Map an :class:`OSError` to an :class:`~organize_music.errors.AppError`.

    The returned error's ``message`` is the taxonomy's default user message
    for the mapped code; its ``detail`` keeps the errno, strerror and
    filename of the original exception.
    """
    code = _ERRNO_TO_CODE.get(exc.errno, ErrorCode.IO_ERROR)
    detail = f"errno={exc.errno} strerror={exc.strerror!r} filename={exc.filename!r}"
    return AppError(code=code, message=USER_MESSAGE[code], detail=detail)
