"""Error taxonomy for the web app (PLAN §8).

Every failure in the tool maps to exactly one :class:`ErrorCode` with a
defined HTTP status (:data:`HTTP_STATUS`), a default user message
(:data:`USER_MESSAGE`), and batch behaviour (:data:`STOPS_BATCH`).  The three
tables are the plan §8 table verbatim; ``MUTATIONS_DISABLED`` is the §9.4
403.  The "PERMISSION stops after 3 in a row" rule belongs to the batch
runner (P4-4) and is deliberately not encoded in :data:`STOPS_BATCH`.
Existing modules are not converted to :class:`AppError` here; later phases
adopt it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "AppError",
    "ErrorCode",
    "HTTP_STATUS",
    "STOPS_BATCH",
    "USER_MESSAGE",
]


class ErrorCode(StrEnum):
    """The batch error vocabulary; values equal the member names."""

    INVALID_INPUT = "INVALID_INPUT"
    PREVIEW_STALE = "PREVIEW_STALE"
    PRECONDITION_FAILED = "PRECONDITION_FAILED"
    COLLISION = "COLLISION"
    UNSUPPORTED_FORMAT = "UNSUPPORTED_FORMAT"
    IO_ERROR = "IO_ERROR"
    LIBRARY_NOT_MOUNTED = "LIBRARY_NOT_MOUNTED"
    OUT_OF_SPACE = "OUT_OF_SPACE"
    PERMISSION = "PERMISSION"
    NEEDS_ATTENTION = "NEEDS_ATTENTION"
    UNSUPPORTED_PLATFORM = "UNSUPPORTED_PLATFORM"
    MUTATIONS_DISABLED = "MUTATIONS_DISABLED"
    INTERNAL = "INTERNAL"


# PLAN §8, "HTTP" column (MUTATIONS_DISABLED = the §9.4 403).
HTTP_STATUS: Mapping[ErrorCode, int] = {
    ErrorCode.INVALID_INPUT: 422,
    ErrorCode.PREVIEW_STALE: 409,
    ErrorCode.PRECONDITION_FAILED: 409,
    ErrorCode.COLLISION: 409,
    ErrorCode.UNSUPPORTED_FORMAT: 415,
    ErrorCode.IO_ERROR: 500,
    ErrorCode.LIBRARY_NOT_MOUNTED: 503,
    ErrorCode.OUT_OF_SPACE: 507,
    ErrorCode.PERMISSION: 500,
    ErrorCode.NEEDS_ATTENTION: 409,
    ErrorCode.UNSUPPORTED_PLATFORM: 500,
    ErrorCode.INTERNAL: 500,
    ErrorCode.MUTATIONS_DISABLED: 403,
}

# PLAN §8, "Stops batch" column: exactly the rows marked "yes".
STOPS_BATCH: frozenset[ErrorCode] = frozenset(
    {
        ErrorCode.IO_ERROR,
        ErrorCode.LIBRARY_NOT_MOUNTED,
        ErrorCode.OUT_OF_SPACE,
        ErrorCode.UNSUPPORTED_PLATFORM,
        ErrorCode.INTERNAL,
    }
)

# PLAN §8, "UI message" column, verbatim.
USER_MESSAGE: Mapping[ErrorCode, str] = {
    ErrorCode.INVALID_INPUT: "field-level message",
    ErrorCode.PREVIEW_STALE: "Files changed since preview. Re-preview?",
    ErrorCode.PRECONDITION_FAILED: "Changed on disk; rescan",
    ErrorCode.COLLISION: "Target exists: …",
    ErrorCode.UNSUPPORTED_FORMAT: "Can't edit tags in .wma",
    ErrorCode.IO_ERROR: "Disk error; batch stopped",
    ErrorCode.LIBRARY_NOT_MOUNTED: "banner",
    ErrorCode.OUT_OF_SPACE: "Not enough free space",
    ErrorCode.PERMISSION: "Permission denied",
    ErrorCode.NEEDS_ATTENTION: "Recovery page",
    ErrorCode.UNSUPPORTED_PLATFORM: "startup refuses mutations",
    ErrorCode.INTERNAL: "Internal error #<id>",
    ErrorCode.MUTATIONS_DISABLED: "Mutations are disabled",
}


@dataclass(frozen=True)
class AppError(Exception):
    """One application error: a taxonomy code plus message and detail.

    ``message`` is what the UI shows (default :data:`USER_MESSAGE` for the
    code); ``detail`` carries machine-orientated context such as errno and
    filename for logging.
    """

    code: ErrorCode
    message: str
    detail: str = ""
