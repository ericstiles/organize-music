"""The tag writer: the only module allowed to write tag fields (P5-1).

A user edit is a tag write into the file (owner decision Q-4).  This module is
the single sanctioned place to write tags, built on :mod:`mediafile`.  It is
never called on a library file directly: callers pass the temp copy (P5-3).  An
unsupported extension or an unknown field is refused *before* the file is
opened, so a rejected write can never touch it.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from mediafile import MediaFile
from mutagen.id3 import ID3, ID3NoHeaderError

__all__ = [
    "FIELD_MAP",
    "SUPPORTED_EXTS",
    "UnsupportedFormat",
    "read_fields",
    "write_fields",
]

# Extensions this module can write tags into (lowercase, no leading dot).
SUPPORTED_EXTS = frozenset({"mp3", "m4a"})

# Our internal field names -> mediafile attribute names.
FIELD_MAP: dict[str, str] = {
    "artist": "artist",
    "album_artist": "albumartist",
    "album": "album",
    "title": "title",
    "track_number": "track",
    "disc_number": "disc",
    "year": "year",
    "genre": "genre",
}


class UnsupportedFormat(Exception):
    """Raised when tags cannot be written into the given extension."""


def _id3v23(path: Path) -> bool:
    """Preserve an mp3's existing ID3 version: v2.3 stays v2.3, else v2.4.

    mediafile's ``id3v23=True`` writes ID3v2.3 and the default ``False`` writes
    v2.4, so this returns ``True`` for a v2.3 file or an untagged one (the
    spec's "no tag -> use v2.3") and ``False`` for a v2.4 file.
    """
    try:
        version = ID3(str(path)).version
    except ID3NoHeaderError:
        return True
    return version[:2] == (2, 3)


def _open(path: Path, ext: str) -> MediaFile:
    if ext == "mp3":
        return MediaFile(str(path), id3v23=_id3v23(path))
    return MediaFile(str(path))


def write_fields(path: Path, ext: str, changes: Mapping[str, str | int | None]) -> None:
    """Apply ``changes`` to the file at ``path`` and save it.

    ``ext`` is the file extension (compared case-insensitively).  Raises
    :class:`UnsupportedFormat` when ``ext`` is not in :data:`SUPPORTED_EXTS`
    and ``ValueError`` when a key of ``changes`` is not in :data:`FIELD_MAP`;
    both are raised before the file is opened, so a rejected write leaves the
    file untouched.  A ``None`` value clears the field.

    Plan C7: for mp3 the save passes ``v1=1`` explicitly, so an existing
    ID3v1 block is updated but never added and a v1-free file gains none
    (pinned against a mutagen default change, finding F-1 of the mau.2
    review).  m4a's ``MP4Tags.save`` takes no ``v1`` kwarg, so the argument
    is passed on the mp3 branch only.
    """
    ext_l = ext.lower()
    if ext_l not in SUPPORTED_EXTS:
        raise UnsupportedFormat(f"cannot write tags into a .{ext} file")
    for field in changes:
        if field not in FIELD_MAP:
            raise ValueError(f"unknown field: {field!r}")
    mf = _open(path, ext_l)
    for field, value in changes.items():
        setattr(mf, FIELD_MAP[field], value)
    if ext_l == "mp3":
        mf.save(v1=1)  # plan C7: update existing ID3v1, never add one
    else:
        mf.save()


def read_fields(path: Path) -> dict[str, str | int | None]:
    """Read the mapped fields from ``path`` via :class:`MediaFile`.

    Returns a dict keyed by :data:`FIELD_MAP` keys (the internal field names);
    absent values are ``None``.  ``track_number``/``disc_number``/``year`` are
    ``int``; the rest are ``str``.
    """
    mf = MediaFile(str(path))
    return {field: getattr(mf, attr) for field, attr in FIELD_MAP.items()}
