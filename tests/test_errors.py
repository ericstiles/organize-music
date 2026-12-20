"""Tests for the error taxonomy in :mod:`organize_music.errors`.

The plan §8 table (``docs/WEB_UI_PLAN.md``) is the source of truth: every
:class:`ErrorCode` has an HTTP status and a user message, and
:data:`STOPS_BATCH` is exactly the table's "stops batch" column.
"""

import dataclasses

import pytest

from organize_music.errors import HTTP_STATUS, STOPS_BATCH, USER_MESSAGE, AppError, ErrorCode


def test_error_code_values_equal_their_names() -> None:
    for member in ErrorCode:
        assert isinstance(member, str)
        assert member.value == member.name
        assert member == member.name


def test_every_code_has_an_http_status() -> None:
    assert set(HTTP_STATUS) == set(ErrorCode)
    for code in ErrorCode:
        status = HTTP_STATUS[code]
        assert isinstance(status, int)
        assert 100 <= status < 600


def test_every_code_has_a_user_message() -> None:
    assert set(USER_MESSAGE) == set(ErrorCode)
    for code in ErrorCode:
        message = USER_MESSAGE[code]
        assert isinstance(message, str)
        assert message.strip()


def test_http_statuses_match_plan_section_8() -> None:
    expected = {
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
    assert dict(HTTP_STATUS) == expected


def test_user_messages_match_plan_section_8() -> None:
    expected = {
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
    assert dict(USER_MESSAGE) == expected


def test_stops_batch_is_exactly_the_plan_yes_column() -> None:
    assert isinstance(STOPS_BATCH, frozenset)
    assert STOPS_BATCH == frozenset(
        {
            ErrorCode.IO_ERROR,
            ErrorCode.LIBRARY_NOT_MOUNTED,
            ErrorCode.OUT_OF_SPACE,
            ErrorCode.UNSUPPORTED_PLATFORM,
            ErrorCode.INTERNAL,
        }
    )
    # The "no" / "n/a" / "after 3 in a row" rows do not stop a batch.
    assert ErrorCode.PERMISSION not in STOPS_BATCH
    assert ErrorCode.COLLISION not in STOPS_BATCH
    assert ErrorCode.PREVIEW_STALE not in STOPS_BATCH
    assert ErrorCode.MUTATIONS_DISABLED not in STOPS_BATCH


def test_app_error_carries_code_message_and_detail() -> None:
    err = AppError(ErrorCode.COLLISION, "Target exists: /lib/a.mp3", "errno=17")
    assert isinstance(err, Exception)
    assert isinstance(err.code, ErrorCode)
    assert err.code is ErrorCode.COLLISION
    assert err.message == "Target exists: /lib/a.mp3"
    assert err.detail == "errno=17"


def test_app_error_detail_defaults_to_empty_string() -> None:
    err = AppError(ErrorCode.OUT_OF_SPACE, "Not enough free space")
    assert err.detail == ""


def test_app_error_is_frozen() -> None:
    err = AppError(ErrorCode.IO_ERROR, "Disk error; batch stopped")
    with pytest.raises(dataclasses.FrozenInstanceError):
        err.code = ErrorCode.INTERNAL
    with pytest.raises(dataclasses.FrozenInstanceError):
        err.message = "changed"
    with pytest.raises(dataclasses.FrozenInstanceError):
        err.detail = "changed"


def test_app_error_is_equal_and_hashable_by_fields() -> None:
    a = AppError(ErrorCode.PERMISSION, "Permission denied", "errno=13")
    b = AppError(ErrorCode.PERMISSION, "Permission denied", "errno=13")
    c = AppError(ErrorCode.PERMISSION, "Permission denied", "errno=1")
    assert a == b
    assert hash(a) == hash(b)
    assert a != c


def test_app_error_can_be_raised_and_caught() -> None:
    err = AppError(ErrorCode.INTERNAL, "Internal error #42")
    with pytest.raises(AppError) as excinfo:
        raise err
    assert excinfo.value is err
