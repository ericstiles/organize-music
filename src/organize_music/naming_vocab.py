"""Pattern vocabulary for Phase 4 renames: placeholders and number prefixes.

Plan C6 (owner decision): the placeholder table, default template, N1-N5 number
prefix rules, Unknown_ substitutes, 120-char segment caps, 400-char total cap.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from pathlib import PurePosixPath

from organize_music import paths
from organize_music.models import Field, TrackMetadata
from organize_music.naming import sanitize

PLACEHOLDERS: frozenset[str] = frozenset({"artist", "album_artist", "album", "title", "genre"})
PLACEHOLDERS = PLACEHOLDERS | frozenset({"track", "disc", "year", "ext", "dir", "stem"})
DEFAULT_TEMPLATE = "${artist}/${album}/${track}-${title}.${ext}"

_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_TRACK_KEYS = ("tracknumber", "track", "trkn", "TRCK")
_DISC_KEYS = ("discnumber", "disc", "disk", "TPOS")


class InvalidTemplate(ValueError):
    """Raised when a template is invalid or it cannot render a safe path."""


def _text(field: Field) -> str | None:
    if field.value is None:
        return None
    return str(field.value).strip() or None


def _as_int(value: str | int | None) -> int | None:
    if isinstance(value, int):
        return value or None
    match = re.match(r"\s*(\d+)", "" if value is None else str(value))
    return (int(match.group(1)) or None) if match else None


def validate_template(template: str) -> None:
    """Raise InvalidTemplate for an empty, absolute, '..' or unknown template."""
    if not isinstance(template, str) or not template.strip():
        raise InvalidTemplate(f"empty template: {template!r}")
    if template.startswith("/"):
        raise InvalidTemplate(f"absolute path: {template!r}")
    if ".." in template.split("/"):
        raise InvalidTemplate(f"parent traversal: {template!r}")
    for name in _PLACEHOLDER.findall(template):
        if name not in PLACEHOLDERS:
            raise InvalidTemplate(f"unknown placeholder: ${{{name}}}")


def album_key(track: TrackMetadata) -> tuple[str, str]:
    """Rule N3 key: (album artist falling back to artist, album), casefolded."""
    artist = _text(track.album_artist) or _text(track.artist) or ""
    return (artist.casefold(), (_text(track.album) or "").casefold())


def totals(raw_tags: Mapping[str, str]) -> tuple[int | None, int | None]:
    """(track_total, disc_total) from raw tag strings ('3/12', m4a '(3, 12)')."""

    def total(keys: tuple[str, ...]) -> int | None:
        for key in keys:
            text = raw_tags.get(key)
            if text is None:
                continue
            numbers = [int(part) for part in re.findall(r"\d+", text)]
            return (numbers[1] or None) if len(numbers) >= 2 else None
        return None

    return (total(_TRACK_KEYS), total(_DISC_KEYS))


def number_prefix(
    track: TrackMetadata,
    multi_disc: bool,
    track_total: int | None,
    disc_total: int | None,
) -> str:
    """The '${track}' prefix per rules N1-N5; '' when there is no track (N2)."""
    track_no = _as_int(track.track_number.value)
    if track_no is None:
        return ""
    wide = track_no >= 100 or (track_total is not None and track_total >= 100)
    track_part = f"{track_no:0{3 if wide else 2}d}"
    if multi_disc and (disc_no := _as_int(track.disc_number.value)):
        wide_disc = disc_total is not None and disc_total >= 10
        return f"{disc_no:0{2 if wide_disc else 1}d}-{track_part}"
    return track_part


def render_path(
    template: str,
    track: TrackMetadata,
    current_rel: str,
    multi_disc_albums: frozenset[tuple[str, str]],
) -> str:
    """Render template for one track; '${dir}'/'${stem}' come from current_rel."""
    validate_template(template)
    multi = album_key(track) in multi_disc_albums
    return _finalise(_interpolate(template, track, current_rel, multi))


def _placeholder_value(track: TrackMetadata, name: str, current_rel: str, multi_disc: bool) -> str:
    if name in ("title", "genre", "year"):
        return sanitize(_text(getattr(track, name)) or "")
    if name == "artist":
        return sanitize(_text(track.artist) or "Unknown_Artist")
    if name == "album_artist":
        return sanitize(_text(track.album_artist) or _text(track.artist) or "Unknown_Artist")
    if name == "album":
        return sanitize(_text(track.album) or "Unknown_Album")
    if name == "track":
        track_total, disc_total = totals(track.raw_tags)
        return number_prefix(track, multi_disc, track_total, disc_total)
    if name == "disc":
        return str(_as_int(track.disc_number.value) or "")
    if name == "ext":
        return sanitize(track.record.ext.lower())
    if name in ("dir", "stem"):
        parts = PurePosixPath(unicodedata.normalize("NFC", current_rel)).parts
        return "/".join(parts[:-1]) if name == "dir" else parts[-1].rsplit(".", 1)[0]
    raise InvalidTemplate(f"unknown placeholder: ${{{name}}}")


def _interpolate(template: str, track: TrackMetadata, current_rel: str, multi_disc: bool) -> str:
    """Substitute placeholders; an empty one swallows an adjacent - or _ separator."""
    tokens: list[tuple[str, str]] = []
    pos = 0
    for match in _PLACEHOLDER.finditer(template):
        if match.start() > pos:
            tokens.append(("lit", template[pos : match.start()]))
        tokens.append(("ph", match.group(1)))
        pos = match.end()
    if pos < len(template):
        tokens.append(("lit", template[pos:]))

    def eat(index: int, rendered: list[str], out: list[str]) -> None:
        nxt = index + 1
        if nxt < len(tokens) and tokens[nxt][0] == "lit" and rendered[nxt][:1] in ("-", "_"):
            rendered[nxt] = rendered[nxt][1:]
            return
        prev = index - 1
        if prev >= 0 and tokens[prev][0] == "lit" and rendered[prev][-1:] in ("-", "_"):
            rendered[prev] = rendered[prev][:-1]
            out[-1] = rendered[prev]

    rendered = [
        name if kind == "lit" else _placeholder_value(track, name, current_rel, multi_disc)
        for kind, name in tokens
    ]
    out: list[str] = []
    for index, (kind, _) in enumerate(tokens):
        if not rendered[index] and kind == "ph":
            eat(index, rendered, out)
        out.append(rendered[index])
    return "".join(out)


def _clean_segment(segment: str) -> str:
    cleaned = unicodedata.normalize("NFC", sanitize(segment))
    if len(cleaned) > paths.MAX_SEGMENT:
        cleaned = unicodedata.normalize("NFC", cleaned[: paths.MAX_SEGMENT])
    return cleaned


def _clean_last(segment: str) -> str:
    dot = segment.rfind(".")
    if dot == -1:
        cleaned = _clean_segment(segment)
        if not cleaned:
            raise InvalidTemplate("empty file name")
        return cleaned
    stem, ext = segment[:dot], segment[dot + 1 :]
    stem_cleaned = _clean_segment(stem)
    if not stem_cleaned:
        raise InvalidTemplate("empty file name")
    ext_cleaned = _clean_segment(ext)
    if not ext_cleaned:
        return stem_cleaned
    budget = paths.MAX_SEGMENT - len(ext_cleaned) - 1
    if budget < 1:
        raise InvalidTemplate(f"segment too long: {paths.MAX_SEGMENT}")
    if len(stem_cleaned) > budget:
        stem_cleaned = unicodedata.normalize("NFC", stem_cleaned[:budget])
    return f"{stem_cleaned}.{ext_cleaned}"


def _finalise(rendered: str) -> str:
    segments = rendered.split("/")
    out = [s for s in (_clean_segment(x) for x in segments[:-1]) if s]
    out.append(_clean_last(segments[-1]))
    path = "/".join(out)
    if len(path) > paths.MAX_PATH:
        raise InvalidTemplate(f"path too long: {len(path)} > {paths.MAX_PATH}")
    return str(paths.validate_relative(path))
