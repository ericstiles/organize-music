"""Multi-disc albums over the whole library (plan C6 rule N3, issue dnl.2).

Rule N3 prefixes a track with its disc number when the album spans more than
one disc, and it must apply to a disc 1 file even when that file's own tags
carry no disc total. ``multi_disc_albums`` answers that from the DB: the set
of album keys — the ``naming_vocab.album_key`` semantics (album artist
falling back to artist, album, both casefolded) — of every present audio row
whose ``disc_number`` is >= 2 or whose raw tags carry a disc total > 1
(``naming_vocab.totals``). Read-only and uncached: the planner looks each
rendered track's key up in the returned set.
"""

from __future__ import annotations

import json
import re
import sqlite3

from organize_music.naming_vocab import totals

# Present audio rows only: a missing or gone copy must not make its album
# multi-disc, and art files never carry disc tags.
_ROWS = (
    "SELECT album_artist, artist, album, disc_number, raw_tags FROM files "
    "WHERE kind = 'audio' AND status = 'present'"
)

# The leading number of a stored disc value ('2', ' 07 ', '2/3' -> 2/7/2).
_LEADING_INT = re.compile(r"\s*(\d+)")


def _norm(value: str | int | None) -> str | None:
    """A stored field value with ``naming_vocab._text`` semantics: strip, and
    an empty result becomes ``None`` (so a whitespace-only value falls through
    the album-artist -> artist fallback exactly like a missing one)."""
    if value is None:
        return None
    return str(value).strip() or None


def album_key(
    album_artist: str | int | None, artist: str | int | None, album: str | int | None
) -> tuple[str, str]:
    """The ``naming_vocab.album_key`` semantics computed from stored columns:
    (album artist falling back to artist, album), both casefolded."""
    key_artist = _norm(album_artist) or _norm(artist) or ""
    return (key_artist.casefold(), (_norm(album) or "").casefold())


def _disc_number(value: str | int | None) -> int | None:
    """The disc ordinal of a stored ``disc_number`` (an int, or its leading
    number when stored as text); zero and junk become ``None``."""
    if value is None:
        return None
    if isinstance(value, int):
        return value or None
    match = _LEADING_INT.match(str(value))
    return (int(match.group(1)) or None) if match else None


def _raw_tags(raw: str | None) -> dict[str, str]:
    """The stored raw_tags JSON as a mapping (empty when NULL or invalid)."""
    if raw is None:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _is_multi_disc(disc_number: str | int | None, raw: dict[str, str]) -> bool:
    """Whether one row signals a multi-disc album.

    ``disc_number >= 2`` (the row sits on a later disc) or the raw tags'
    disc total > 1 (the disc 1 row knows the album spans discs).
    """
    if (disc := _disc_number(disc_number)) is not None and disc >= 2:
        return True
    disc_total = totals(raw)[1]
    return disc_total is not None and disc_total > 1


def multi_disc_albums(conn: sqlite3.Connection) -> frozenset[tuple[str, str]]:
    """The album keys of every multi-disc album over present audio rows.

    An album is in the result when any of its present audio rows has
    ``disc_number >= 2`` or a raw-tags disc total > 1; the key is
    :func:`album_key` of the row's stored columns. Read-only: commits
    nothing.
    """
    result: set[tuple[str, str]] = set()
    for row in conn.execute(_ROWS):
        if _is_multi_disc(row["disc_number"], _raw_tags(row["raw_tags"])):
            result.add(album_key(row["album_artist"], row["artist"], row["album"]))
    return frozenset(result)
