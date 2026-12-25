"""The song hash: one function that hashes audio bytes, ignoring tags (P3-3).

:func:`audio_hash` is the single entry point for the song hash used for
duplicate detection and the tag-write corruption check.  For an mp3 or m4a it
hashes only the audio payload (the range(s) that skip tag bytes) and returns
the ``'audio'`` kind; for any other extension, or when the payload range is
ambiguous (:class:`HashRangeError`), it falls back to hashing the whole file
and returns the ``'file'`` kind.  Both paths stream a 128-bit BLAKE2b digest
in 1 MiB chunks so a multi-gigabyte file is never loaded fully into memory.

Filesystem errors (``OSError``) propagate: an unreadable file is not silently
turned into a whole-file hash of nothing.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Sequence
from pathlib import Path
from typing import BinaryIO, Literal

from organize_music.audiohash.mp3_range import HashRangeError, payload_range
from organize_music.audiohash.mp4_ranges import mdat_ranges

__all__ = ["AUDIO_KINDS", "audio_hash"]

# Extensions that carry a parseable audio payload (lowercase, no leading dot).
AUDIO_KINDS = {"mp3", "m4a"}

# Stream the digest in 1 MiB chunks so a large file never loads fully.
_CHUNK = 1 << 20

# Byte windows read to compute the mp3 payload range.
_HEAD = 256
_TAIL = 256

HashKind = Literal["audio", "file"]


def _digest_ranges(f: BinaryIO, ranges: Sequence[tuple[int, int]]) -> str:
    """BLAKE2b-128 hex digest of the bytes covered by ``ranges``.

    ``f`` is an open binary file; ``ranges`` is a sequence of ``(start, end)``
    byte ranges concatenated in order (an m4a may hold several ``mdat`` atoms).
    Each range is read in up-to-1 MiB chunks.  BLAKE2b is streaming, so chunked
    reads produce exactly the digest of the concatenated bytes.
    """
    h = hashlib.blake2b(digest_size=16)
    for start, end in ranges:
        pos = start
        while pos < end:
            f.seek(pos)
            data = f.read(min(_CHUNK, end - pos))
            if not data:
                break  # EOF before ``end``: hash what the file actually has
            h.update(data)
            pos += len(data)
    return h.hexdigest()


def _digest_whole(f: BinaryIO) -> str:
    """BLAKE2b-128 hex digest of the file from its current position to EOF."""
    h = hashlib.blake2b(digest_size=16)
    while chunk := f.read(_CHUNK):
        h.update(chunk)
    return h.hexdigest()


def _payload_ranges(f: BinaryIO, ext: str) -> list[tuple[int, int]]:
    """Compute the audio payload range(s) of an open file.

    For an mp3 the head/tail windows are read and handed to
    :func:`payload_range` (a single range); for an m4a a ``read_at`` reader is
    handed to :func:`mdat_ranges` (one range per top-level ``mdat`` atom).
    Raises :class:`HashRangeError` when the tag bytes leave no unambiguous
    payload.
    """
    size = f.seek(0, os.SEEK_END)
    if ext == "mp3":
        f.seek(0)
        head = f.read(_HEAD)
        f.seek(max(0, size - _TAIL))
        tail = f.read(_TAIL)
        start, end = payload_range(head, tail, size)
        return [(start, end)]

    def read_at(start: int, count: int) -> bytes:
        f.seek(start)
        return f.read(count)

    return mdat_ranges(read_at, size)


def _whole_file_hash(path: Path) -> tuple[str, HashKind]:
    """Hash the whole file (``'file'`` kind), streamed in 1 MiB chunks."""
    with path.open("rb") as f:
        return _digest_whole(f), "file"


def audio_hash(path: Path, ext: str) -> tuple[str, HashKind]:
    """Hash the audio of ``path`` and return ``(hex, kind)``.

    For an mp3 or m4a (``ext`` lowercased and in :data:`AUDIO_KINDS`) the audio
    payload range — which skips tag bytes — is hashed and ``kind`` is
    ``'audio'``.  For any other extension, or when the payload range is
    ambiguous (:class:`HashRangeError`), the whole file is hashed and ``kind``
    is ``'file'``.  Both digests are 128-bit BLAKE2b streamed in 1 MiB chunks.

    Raises:
        OSError: propagates if the file cannot be opened or read.
    """
    ext_l = ext.lower()
    if ext_l in AUDIO_KINDS:
        try:
            with path.open("rb") as f:
                return _digest_ranges(f, _payload_ranges(f, ext_l)), "audio"
        except HashRangeError:
            # An ambiguous payload is not an error: fall back to the whole file.
            return _whole_file_hash(path)
    return _whole_file_hash(path)
