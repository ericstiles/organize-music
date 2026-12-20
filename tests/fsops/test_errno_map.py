"""Tests for the errno mapping in :mod:`organize_music.fsops.errno_map`.

A table test over every errno the mapping names, plus ``EIO`` and a missing
errno (both fall through to ``IO_ERROR``); the errno and filename must
survive in the returned error's ``detail``.
"""

import errno
import os

import pytest

from organize_music.errors import USER_MESSAGE, AppError, ErrorCode
from organize_music.fsops.errno_map import from_oserror

_FILENAME = "/music-lib/artist/track.mp3"


def _oserror(num: int) -> OSError:
    return OSError(num, os.strerror(num), _FILENAME)


@pytest.mark.parametrize(
    ("num", "expected"),
    [
        (errno.ENOSPC, ErrorCode.OUT_OF_SPACE),
        (errno.EDQUOT, ErrorCode.OUT_OF_SPACE),
        (errno.EACCES, ErrorCode.PERMISSION),
        (errno.EPERM, ErrorCode.PERMISSION),
        (errno.EEXIST, ErrorCode.COLLISION),
        (errno.ENOENT, ErrorCode.PRECONDITION_FAILED),
        (errno.EINVAL, ErrorCode.UNSUPPORTED_PLATFORM),
        (errno.ENOSYS, ErrorCode.UNSUPPORTED_PLATFORM),
        (errno.EIO, ErrorCode.IO_ERROR),
    ],
)
def test_from_oserror_maps_each_named_errno(num: int, expected: ErrorCode) -> None:
    err = from_oserror(_oserror(num))
    assert isinstance(err, AppError)
    assert err.code is expected
    assert err.message == USER_MESSAGE[expected]


def test_from_oserror_without_errno_maps_to_io_error() -> None:
    err = from_oserror(OSError("odd failure", _FILENAME))
    assert isinstance(err, AppError)
    assert err.code is ErrorCode.IO_ERROR
    assert err.message == USER_MESSAGE[ErrorCode.IO_ERROR]


def test_from_oserror_keeps_errno_and_filename_in_detail() -> None:
    err = from_oserror(_oserror(errno.EACCES))
    assert str(errno.EACCES) in err.detail
    assert _FILENAME in err.detail


def test_from_oserror_keeps_strerror_when_errno_missing() -> None:
    err = from_oserror(OSError("odd failure", _FILENAME))
    assert "odd failure" in err.detail
    assert _FILENAME in err.detail
