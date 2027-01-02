"""Pin tests for the tag writer's ID3v1 rule (plan C7, review finding F-1).

Follow-up of ``organize_music-mau.2`` (docs/reviews/organize_music-mau.2.md):
on the pinned mutagen the plan C7 rule ("existing ID3v1 blocks are updated,
never added") is already correct, but nothing pins it.  A dependency upgrade
that flips the save's default (``v1=0`` deletes existing v1 blocks, ``v1=2``
adds them to v1-free files) must be caught here.  These are pinning tests,
not a bug fix: they pass before and after the explicit ``v1=1`` save
argument lands in ``writer.py``.

Every test runs on a *copy* of the silence fixtures in a fresh ``tmp_path``;
the git-tracked fixture files are never mutated.  The ``b"TAG"`` v1 block is
parsed straight from the file's last 128 bytes on purpose, so the pin does
not rely on mutagen's own v1 parser.
"""

from __future__ import annotations

from pathlib import Path

from mutagen.id3 import ID3, TIT2, TPE1

from organize_music.tags.writer import write_fields

from .test_writer import SAMPLE, _copy, _id3_version


def _v1_block(path: Path) -> tuple[str, str] | None:
    """Parse the ID3v1 block from the file's last 128 bytes.

    Returns ``(title, artist)`` decoded as latin-1, or ``None`` when the
    final bytes do not start with the ``b"TAG"`` magic (no v1 block).
    """
    data = path.read_bytes()[-128:]
    if data[:3] != b"TAG":
        return None
    title = data[3:33].split(b"\x00", 1)[0].decode("latin-1")
    artist = data[33:63].split(b"\x00", 1)[0].decode("latin-1")
    return title, artist


# --- an existing ID3v1 block is updated in place, never removed -----------------


def test_mp3_existing_v1_block_is_updated_not_removed(tmp_path: Path) -> None:
    path = _copy("mp3", tmp_path)
    tag = ID3(str(path))
    tag.setall("TIT2", [TIT2(encoding=1, text="Old Title")])
    tag.setall("TPE1", [TPE1(encoding=1, text="Old Artist")])
    tag.save(str(path), v1=2)  # v1=2: create the block in the setup
    assert _v1_block(path) == ("Old Title", "Old Artist")

    write_fields(path, "mp3", {"title": "New Title", "artist": "New Artist"})

    assert _v1_block(path) == ("New Title", "New Artist")  # updated, not removed


# --- a v1-free file gains no ID3v1 block ----------------------------------------


def test_mp3_without_v1_block_gains_no_v1_block(tmp_path: Path) -> None:
    path = _copy("mp3", tmp_path)
    assert _v1_block(path) is None  # the silence fixture has no v1 block
    write_fields(path, "mp3", dict(SAMPLE))
    assert _v1_block(path) is None  # C7: a v1 block is never added


# --- a fully untagged file gets v2.3 and still no v1 block ----------------------


def test_untagged_mp3_gets_v23_and_no_v1_block(tmp_path: Path) -> None:
    path = _copy("mp3", tmp_path)
    ID3(str(path)).delete(str(path))  # strip the ID3v2 tag entirely
    assert _id3_version(path) is None
    write_fields(path, "mp3", dict(SAMPLE))
    assert _id3_version(path) == (2, 3, 0)
    assert _v1_block(path) is None  # C7: no v1 block on an untagged file
