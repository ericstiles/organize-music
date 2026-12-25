"""Table-driven tests for the m4a top-level ``mdat`` ranges (plan C3, P3-2).

``mdat_ranges`` is a pure walker: it takes a ``read_at(start, count)`` reader
plus the total file size, and returns the ``(start, end)`` range of every
top-level ``mdat`` atom's data, in file order.  Every case here is built from
synthetic byte strings (plus one real fixture), so no library file is touched.

The builders assemble whole boxes: a 4-byte big-endian size, a 4-byte type,
then the payload.  A box whose size field is ``1`` carries a further 8-byte
64-bit ``largesize`` (16-byte header); a box whose size field is ``0`` runs to
the end of the file.  The payload of an ``mdat`` starts just after its header.
"""

from pathlib import Path

import pytest

from organize_music.audiohash import HashRangeError, mdat_ranges

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"

# Filler bytes that never form a box type of interest.
_MDAT_FILL = b"\xab"
_ALT_FILL = b"\xcd"


def _atom(box_type: bytes, payload: bytes, size_field: int | None = None) -> bytes:
    """A box with an explicit 32-bit size field (default ``len(payload) + 8``)."""
    n = len(payload) + 8 if size_field is None else size_field
    return n.to_bytes(4, "big") + box_type + payload


def _large_atom(box_type: bytes, payload: bytes) -> bytes:
    """A box with size field ``1`` and a 64-bit ``largesize`` (16-byte header)."""
    total = len(payload) + 16
    return b"\x00\x00\x00\x01" + box_type + total.to_bytes(8, "big") + payload


def call(data: bytes) -> list[tuple[int, int]]:
    """Feed ``data`` to ``mdat_ranges`` as a ``read_at``/``size`` pair."""
    return mdat_ranges(lambda start, count: data[start : start + count], len(data))


# --- happy paths -------------------------------------------------------------


def test_ftyp_then_moov_then_mdat() -> None:
    # ftyp [0,32)  moov [32,140)  mdat [140,348); mdat payload = [148,348).
    data = (
        _atom(b"ftyp", b"\x00" * 24)
        + _atom(b"moov", b"\x00" * 100)
        + _atom(b"mdat", _MDAT_FILL * 200)
    )
    assert call(data) == [(148, 348)]


def test_mdat_before_moov() -> None:
    # mdat [0,208); moov [208,316); mdat payload = [8,208).
    data = _atom(b"mdat", _MDAT_FILL * 200) + _atom(b"moov", b"\x00" * 100)
    assert call(data) == [(8, 208)]


def test_two_mdat_atoms_in_file_order() -> None:
    # mdat1 [0,108) -> [8,108); moov [108,166); mdat2 [166,234) -> [174,234).
    data = (
        _atom(b"mdat", _MDAT_FILL * 100)
        + _atom(b"moov", b"\x00" * 50)
        + _atom(b"mdat", _ALT_FILL * 60)
    )
    assert call(data) == [(8, 108), (174, 234)]


def test_64_bit_largesize_mdat() -> None:
    # Large mdat [0,316) with a 16-byte header -> payload [16,316); moov follows.
    data = _large_atom(b"mdat", _MDAT_FILL * 300) + _atom(b"moov", b"\x00" * 10)
    assert call(data) == [(16, 316)]


def test_size_zero_last_atom_runs_to_eof() -> None:
    # ftyp [0,32); mdat with size field 0 runs [32,140); payload = [40,140).
    data = _atom(b"ftyp", b"\x00" * 24) + _atom(b"mdat", _MDAT_FILL * 100, size_field=0)
    assert call(data) == [(40, 140)]


def test_real_silence_m4a_yields_a_range() -> None:
    data = (_FIXTURES / "silence.m4a").read_bytes()
    ranges = call(data)
    assert len(ranges) >= 1
    for start, end in ranges:
        assert 0 <= start < end <= len(data)
    # The fixture's single top-level mdat sits at offset 36, size 115.
    assert ranges == [(44, 151)]


# --- error / edge cases ------------------------------------------------------


def test_no_mdat_raises() -> None:
    data = _atom(b"ftyp", b"\x00" * 24) + _atom(b"moov", b"\x00" * 100)
    with pytest.raises(HashRangeError):
        call(data)


def test_empty_file_raises() -> None:
    with pytest.raises(HashRangeError):
        call(b"")


def test_corrupt_size_below_header_raises() -> None:
    # A box declaring 3 bytes cannot hold even its 8-byte header.
    data = _atom(b"ftyp", b"\x00" * 24) + _atom(b"mdat", b"\x00" * 100, size_field=3)
    with pytest.raises(HashRangeError):
        call(data)


def test_atom_overrunning_file_end_raises() -> None:
    # mdat claims 200 bytes but only 10 of payload follow.
    data = _atom(b"ftyp", b"\x00" * 24) + _atom(b"mdat", _MDAT_FILL * 10, size_field=200)
    with pytest.raises(HashRangeError):
        call(data)


def test_truncated_header_raises() -> None:
    # Fewer than 8 bytes remain after a valid box: no box header fits.
    data = _atom(b"ftyp", b"\x00" * 24) + b"\x00\x00\x00\x05fr"
    with pytest.raises(HashRangeError):
        call(data)


def test_truncated_largesize_raises() -> None:
    # size field 1 but fewer than 8 bytes for the 64-bit largesize.
    data = _atom(b"ftyp", b"\x00" * 24) + b"\x00\x00\x00\x01" + b"mdat" + b"\x00\x00"
    with pytest.raises(HashRangeError):
        call(data)
