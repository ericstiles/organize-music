"""Byte ranges of an m4a's top-level ``mdat`` atoms (plan C3, P3-2).

The song hash must ignore tag bytes so that a tag edit never changes it.
For m4a (ISO base media file format) the tags live in the ``moov`` atom while
the audio lives in the top-level ``mdat`` atoms, so a tag edit rewrites
``moov`` but leaves ``mdat`` untouched.  This module returns the
``(start, end)`` range of each ``mdat`` atom's data, in file order.

This module is pure: :func:`mdat_ranges` takes a ``read_at(start, count)``
reader plus the total file size and does no file I/O of its own.  Only
top-level boxes are walked; no nested atom parsing.
"""

from __future__ import annotations

from collections.abc import Callable

from organize_music.audiohash.mp3_range import HashRangeError

__all__ = ["mdat_ranges"]

# A box header is a 4-byte big-endian size followed by a 4-byte type.
_BOX_HEADER = 8
# A 32-bit size field of 1 means an 8-byte 64-bit largesize follows the header.
_LARGE_HEADER = 16
# The box type whose data is the audio payload.
_MDAT = b"mdat"


def mdat_ranges(read_at: Callable[[int, int], bytes], size: int) -> list[tuple[int, int]]:
    """Return the ``(start, end)`` range of each top-level ``mdat`` atom's data.

    ``read_at(start, count)`` returns up to ``count`` bytes from ``start``;
    ``size`` is the file's total size in bytes.  Top-level boxes are walked
    from offset 0: each has a 4-byte big-endian size and a 4-byte type, where
    a size of ``1`` is followed by an 8-byte 64-bit ``largesize`` and a size
    of ``0`` means the box runs to the end of the file.  Each ``mdat`` box
    contributes its data range (from just after its header to its end) in
    file order.

    Raises:
        HashRangeError: on a box whose size is below its own header, a box
            that overruns the file end, a truncated header or largesize, or
            no ``mdat`` atom at all.
    """
    ranges: list[tuple[int, int]] = []
    off = 0
    while off < size:
        if off + _BOX_HEADER > size:
            raise HashRangeError(f"truncated box header at offset {off} (size {size})")
        header = read_at(off, _BOX_HEADER)
        size_field = int.from_bytes(header[:4], "big")
        box_type = header[4:8]
        if size_field == 1:
            if off + _LARGE_HEADER > size:
                raise HashRangeError(f"truncated largesize at offset {off} (size {size})")
            atom_size = int.from_bytes(read_at(off + _BOX_HEADER, 8), "big")
            header_len = _LARGE_HEADER
        elif size_field == 0:
            atom_size = size - off
            header_len = _BOX_HEADER
        else:
            atom_size = size_field
            header_len = _BOX_HEADER
        if atom_size < header_len:
            raise HashRangeError(
                f"box {box_type!r} at offset {off} sizes {atom_size}, below its header"
            )
        atom_end = off + atom_size
        if atom_end > size:
            raise HashRangeError(f"box {box_type!r} at offset {off} overruns the file end")
        if box_type == _MDAT:
            ranges.append((off + header_len, atom_end))
        off = atom_end
    if not ranges:
        raise HashRangeError(f"no mdat atom in {size}-byte file")
    return ranges
