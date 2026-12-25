"""Pin the mp3 tag byte layouts to mutagen (plan C3, P3-1 robustness).

The synthetic builders in ``test_mp3_range.py`` hardcode the same APEv2/ID3v2
field layout (tag_size @12, flags @20, syncsafe size @6) that
``src/organize_music/audiohash/mp3_range.py`` reads, so the two could be
wrong together: the committed tests are self-consistent, and the only check
pinning them to the real-world layout was the one-off mutagen cross-check in
PR #140.  This module makes that cross-check permanent: each builder here
serializes a tag with mutagen (the project's own tag library) and asserts
that ``payload_range`` excludes the mutagen-written bytes byte-exactly, i.e.
``data[start:end]`` is identical to the original audio.

No files are touched: tags are serialized to in-memory streams, and each
synthetic "mp3" is one byte string (ID3v2 tag, audio, APEv2 tag, ID3v1
block) concatenated in the order the reader assumes.
"""

from io import BytesIO

from mutagen.apev2 import APEv2
from mutagen.id3 import ID3, TIT2, MakeID3v1

from organize_music.audiohash import payload_range

# A byte that can never begin "ID3", "TAG" or "APETAGEX".
_AUDIO = b"\xab"
# A distinct filler for APEv2 item data.
_APE_BODY = b"\xcd"
# APEv2 item body: at least 200 bytes, so the 256-byte tail window always
# contains the APEv2 footer (``_skip_trailing_tags`` needs tail_len >= k + 32
# for k in {0, 128}).
_APE_BODY_SIZE = 300


def _save(tag: ID3 | APEv2) -> bytes:
    """Serialize a mutagen tag object to bytes via an in-memory stream."""
    fp = BytesIO()
    tag.save(fp)
    return fp.getvalue()


def _audio(n: int = 1000) -> bytes:
    return _AUDIO * n


def _id3v2(version: int) -> bytes:
    """A mutagen-written ID3v2 tag (v2.3 or v2.4) holding one TIT2 frame.

    Mutagen writes the ID3v2 header with flags 0, so the v2.4 tag is
    footerless; the v2.4 footer path stays covered by the synthetic tests.
    """
    tag = ID3()
    tag.add(TIT2(encoding=0, text=["Pin"]))
    fp = BytesIO()
    tag.save(fp, v1=0, v2_version=version)
    return fp.getvalue()


def _id3v1() -> bytes:
    """A 128-byte ID3v1 ``TAG`` block made by mutagen from a TIT2 frame."""
    return MakeID3v1({"TIT2": TIT2(encoding=0, text=["Pin"])})


def _apev2() -> bytes:
    """A mutagen-written APEv2 tag (header + items + footer).

    Mutagen sets the HAS_HEADER flag, so the tag carries its 32-byte header.
    """
    tag = APEv2()
    tag["Comment"] = _APE_BODY * _APE_BODY_SIZE
    return _save(tag)


def _range(data: bytes) -> tuple[int, int]:
    """Feed ``data``'s head, tail and size to ``payload_range``."""
    return payload_range(data[:10], data[-256:], len(data))


def test_id3v2_v23_excluded() -> None:
    """A mutagen-written ID3v2.3 tag is excluded byte-exactly."""
    audio = _audio()
    data = _id3v2(version=3) + audio
    start, end = _range(data)
    assert data[start:end] == audio


def test_id3v2_v24_excluded() -> None:
    """A mutagen-written ID3v2.4 tag (footerless) is excluded byte-exactly."""
    audio = _audio()
    data = _id3v2(version=4) + audio
    start, end = _range(data)
    assert data[start:end] == audio


def test_id3v1_excluded() -> None:
    """A mutagen-written ID3v1 block is excluded byte-exactly."""
    audio = _audio()
    data = audio + _id3v1()
    start, end = _range(data)
    assert data[start:end] == audio


def test_apev2_excluded() -> None:
    """A mutagen-written APEv2 tag (with header) is excluded byte-exactly."""
    audio = _audio()
    data = audio + _apev2()
    start, end = _range(data)
    assert data[start:end] == audio


def test_id3v2_apev2_id3v1_combined_excluded() -> None:
    """The full layout (ID3v2 + audio + APEv2 + ID3v1), all tags written by
    mutagen, is excluded byte-exactly."""
    audio = _audio()
    data = _id3v2(version=4) + audio + _apev2() + _id3v1()
    start, end = _range(data)
    assert data[start:end] == audio
