"""Byte range of the mp3 audio payload, skipping tag bytes (plan C3, P3-1).

The song hash must ignore tag bytes so that a tag edit never changes it.
For mp3 the payload is everything after a leading ID3v2 tag (its header,
data and, for v2.4, its footer), and before a trailing APEv2 tag and an
ID3v1 ``TAG`` block.

This module is pure: :func:`payload_range` takes the file's head and tail
bytes plus the total size and returns the ``(start, end)`` range of the
audio payload.  No file I/O happens here.

Lyrics3 tags are deliberately not handled: a file carrying one hashes those
bytes as part of the payload.
"""

from __future__ import annotations

__all__ = ["HashRangeError", "payload_range"]

# ID3v2 header/footer: 10 bytes each; flag bit 4 marks a v2.4 footer.
_ID3_MAGIC = b"ID3"
_ID3_BLOCK = 10
_ID3_FOOTER_FLAG = 0x10

# Trailing ID3v1 block: 128 bytes starting with "TAG".
_ID3V1_MAGIC = b"TAG"
_ID3V1_SIZE = 128

# APEv2 32-byte block field offsets (published layout; SDL_mixer, mutagen and
# taglib all agree).  ``tag_size`` covers the item body plus the 32-byte
# footer, never the header; flags bit 31 marks a preceding 32-byte header.
_APE_MAGIC = b"APETAGEX"
_APE_BLOCK = 32
_APE_TAG_SIZE = 12
_APE_FLAGS = 20
_APE_HAS_HEADER = 0x80000000


class HashRangeError(ValueError):
    """The tag bytes leave no unambiguous audio payload range to hash."""


def _syncsafe_size(value: bytes) -> int:
    """Decode a 4-byte ID3v2 syncsafe integer (7 bits per byte)."""
    return (
        ((value[0] & 0x7F) << 21)
        | ((value[1] & 0x7F) << 14)
        | ((value[2] & 0x7F) << 7)
        | (value[3] & 0x7F)
    )


def _ape_total(block: bytes) -> int:
    """Total length of the APEv2 tag described by a 32-byte ``block``.

    ``tag_size`` already includes the 32-byte footer; a preceding header
    (flags bit 31) adds a further 32 bytes.
    """
    tag_size = int.from_bytes(block[_APE_TAG_SIZE : _APE_TAG_SIZE + 4], "little")
    flags = int.from_bytes(block[_APE_FLAGS : _APE_FLAGS + 4], "little")
    return tag_size + (_APE_BLOCK if flags & _APE_HAS_HEADER else 0)


def _skip_trailing_tags(size: int, tail: bytes) -> int:
    """Return the payload end after subtracting a trailing ID3v1 and APEv2 tag.

    ``size`` is the file's total size; ``tail`` its last up-to-256 bytes.
    """
    end = size
    if size >= _ID3V1_SIZE and tail[-_ID3V1_SIZE : -_ID3V1_SIZE + 3] == _ID3V1_MAGIC:
        end -= _ID3V1_SIZE
    # An APEv2 tag sits immediately before ``end``: its 32-byte footer is the
    # last 32 bytes of the region running from ``end`` to the file end.
    tail_len = len(tail)
    k = size - end  # bytes between ``end`` and the file end (0 or 128)
    if tail_len < k + _APE_BLOCK:
        return end
    block = tail[tail_len - k - _APE_BLOCK : tail_len - k]
    if block[: len(_APE_MAGIC)] != _APE_MAGIC:
        return end
    return end - _ape_total(block)


def payload_range(head: bytes, tail: bytes, size: int) -> tuple[int, int]:
    """Return the ``(start, end)`` range of the mp3 audio payload.

    ``head`` is the file's start (at least 10 bytes, or the whole file when
    shorter), ``tail`` its end (up to 256 bytes, or the whole file when
    shorter), ``size`` the total size in bytes.  The range skips a leading
    ID3v2 tag, a trailing ID3v1 block and an APEv2 tag.

    Raises:
        HashRangeError: when the tags leave no payload (``start >= end``).
    """
    start = 0
    if len(head) >= _ID3_BLOCK and head[: len(_ID3_MAGIC)] == _ID3_MAGIC:
        start = _ID3_BLOCK + _syncsafe_size(head[6 : 6 + 4])
        if head[5] & _ID3_FOOTER_FLAG:
            start += _ID3_BLOCK
    end = _skip_trailing_tags(size, tail)
    if start >= end:
        raise HashRangeError(f"no audio payload: start={start} end={end} size={size}")
    return start, end
