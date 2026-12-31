"""Test-first for P5-1: the tag writer (the only module that may write tags).

These are written before ``src/organize_music/tags/writer.py`` exists, so they
FAIL (the import cannot resolve) until the writer is implemented.  Every test
runs on a *copy* of the silence fixtures in a fresh ``tmp_path``; the git-tracked
fixture files are never mutated.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from mutagen.id3 import ID3, ID3NoHeaderError

from organize_music.audiohash import audio_hash
from organize_music.tags.writer import (
    FIELD_MAP,
    UnsupportedFormat,
    read_fields,
    write_fields,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

SAMPLE: dict[str, str | int] = {
    "artist": "The Artist",
    "album_artist": "The Album Artist",
    "album": "The Album",
    "title": "The Title",
    "track_number": 7,
    "disc_number": 2,
    "year": 1999,
    "genre": "Rock",
}


def _copy(ext: str, tmp_path: Path) -> Path:
    """Copy the silence fixture for ``ext`` into a throwaway file."""
    dest = tmp_path / f"track.{ext}"
    shutil.copyfile(FIXTURES / f"silence.{ext}", dest)
    return dest


def _id3_version(path: Path) -> tuple[int, int, int] | None:
    try:
        return ID3(str(path)).version
    except ID3NoHeaderError:
        return None


# --- write then read round-trips every field ------------------------------------


@pytest.mark.parametrize("ext", ["mp3", "m4a"])
def test_write_then_read_round_trips_every_field(tmp_path: Path, ext: str) -> None:
    path = _copy(ext, tmp_path)
    write_fields(path, ext, dict(SAMPLE))

    got = read_fields(path)

    assert set(got) == set(FIELD_MAP)
    for field, value in SAMPLE.items():
        assert got[field] == value, f"{field}: read {got[field]!r} != written {value!r}"


# --- a None value clears the field ----------------------------------------------


@pytest.mark.parametrize("ext", ["mp3", "m4a"])
def test_write_none_clears_a_field(tmp_path: Path, ext: str) -> None:
    path = _copy(ext, tmp_path)
    write_fields(path, ext, {"title": "Real Title", "year": 1999})
    write_fields(path, ext, {"title": None, "year": None})

    got = read_fields(path)

    # "Cleared" means no value: None (mp3) or the empty string (m4a quirk).
    assert got["title"] != "Real Title"
    assert got["year"] != 1999
    assert got["title"] in (None, "")
    assert got["year"] in (None, "")


# --- the song hash is unchanged by a tag write ----------------------------------


@pytest.mark.parametrize("ext", ["mp3", "m4a"])
def test_audio_hash_unchanged_after_writing(tmp_path: Path, ext: str) -> None:
    path = _copy(ext, tmp_path)
    before, kind = audio_hash(path, ext)
    write_fields(path, ext, dict(SAMPLE))
    after, kind_after = audio_hash(path, ext)

    assert kind == "audio"
    assert kind_after == "audio"
    assert after == before, "a tag write must not alter the audio payload"


# --- an mp3's ID3 version is preserved ------------------------------------------


def test_mp3_id3v24_file_stays_v24(tmp_path: Path) -> None:
    path = _copy("mp3", tmp_path)
    assert _id3_version(path) == (2, 4, 0)  # the silence fixture is ID3v2.4
    write_fields(path, "mp3", {"title": "V24 Title"})
    assert _id3_version(path) == (2, 4, 0)


def test_mp3_id3v23_file_stays_v23(tmp_path: Path) -> None:
    path = _copy("mp3", tmp_path)
    ID3(str(path)).save(str(path), v2_version=3)  # downgrade the fixture to v2.3
    assert _id3_version(path) == (2, 3, 0)
    write_fields(path, "mp3", {"title": "V23 Title"})
    assert _id3_version(path) == (2, 3, 0)


def test_mp3_untagged_file_defaults_to_v23(tmp_path: Path) -> None:
    path = _copy("mp3", tmp_path)
    ID3(str(path)).delete(str(path))  # strip the ID3v2 tag entirely
    assert _id3_version(path) is None
    write_fields(path, "mp3", {"title": "Fresh Title"})
    assert _id3_version(path) == (2, 3, 0)  # no tag -> v2.3 per the spec


# --- unsupported extension and unknown field ------------------------------------


def test_unsupported_extension_raises(tmp_path: Path) -> None:
    path = _copy("mp3", tmp_path)
    with pytest.raises(UnsupportedFormat):
        write_fields(path, "wma", {"title": "X"})


def test_unsupported_extension_does_not_touch_the_file(tmp_path: Path) -> None:
    path = _copy("m4a", tmp_path)
    before = path.read_bytes()
    with pytest.raises(UnsupportedFormat):
        write_fields(path, "wma", {"title": "X"})
    assert path.read_bytes() == before


def test_unknown_field_raises_value_error(tmp_path: Path) -> None:
    path = _copy("mp3", tmp_path)
    before = path.read_bytes()
    with pytest.raises(ValueError):
        write_fields(path, "mp3", {"not_a_field": "X"})
    assert path.read_bytes() == before  # a bad field writes nothing
