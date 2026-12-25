"""Table-driven tests for the mp3 audio-payload range (plan C3, P3-1).

``payload_range`` is a pure byte-string consumer: it takes a file's head
(first 10 bytes), tail (last 256 bytes) and total size, and returns the
``(start, end)`` range of the audio payload to hash.  Every case here is
built from synthetic byte strings, so no files are touched.  The builders
assemble the full region layout (ID3v2 tag, audio, APEv2 tag, ID3v1 block)
so the head/tail the function sees match a real file.
"""

import pytest

from organize_music.audiohash import HashRangeError, payload_range

# A byte that can never begin "ID3", "TAG" or "APETAGEX".
_AUDIO = b"\xab"
# A distinct filler for APEv2 item data.
_APE_BODY = b"\xcd"


def _syncsafe(value: int) -> bytes:
    """Encode ``value`` as a 4-byte ID3v2 syncsafe integer (7 bits/byte)."""
    return bytes([(value >> shift) & 0x7F for shift in (21, 14, 7, 0)])


def _id3v2_header(tag_size: int, footer: bool = False, version: int = 3) -> bytes:
    """A 10-byte ID3v2 header advertising ``tag_size`` bytes of tag data."""
    flags = 0x10 if footer else 0x00
    return b"ID3" + bytes([version, 0]) + bytes([flags]) + _syncsafe(tag_size)


def _id3v2_tag(tag_size: int, footer: bool = False, fill: int = 0xEE) -> bytes:
    """A complete ID3v2 tag: header, ``tag_size`` data bytes, optional footer.

    A v2.4 footer (flag bit 4) is a further 10 bytes; for it the header's
    ``tag_size`` excludes the footer as well as the header, so the whole tag
    is ``10 + tag_size + (10 if footer)`` bytes.
    """
    version = 4 if footer else 3
    tag = _id3v2_header(tag_size, footer=footer, version=version)
    tag += bytes([fill]) * tag_size
    if footer:
        tag += b"3DI" + bytes([version, 0]) + bytes([0x10]) + _syncsafe(tag_size)
    return tag


def _id3v1() -> bytes:
    """A 128-byte ID3v1 ``TAG`` block."""
    return b"TAG" + b"\x00" * 125


def _ape_block(version: int, tag_size: int, items: int, flags: int) -> bytes:
    """A 32-byte APEv2 header/footer block (mutagen/SDL_mixer field layout)."""
    return (
        b"APETAGEX"
        + version.to_bytes(4, "little")
        + tag_size.to_bytes(4, "little")
        + items.to_bytes(4, "little")
        + flags.to_bytes(4, "little")
        + b"\x00" * 8
    )


def _ape_tag(body: bytes, with_header: bool) -> bytes:
    """An APEv2 tag of ``body`` item bytes, with or without a header.

    The ``tag_size`` field covers the body plus the 32-byte footer, never the
    header (the published APE layout); bit 31 of the flags marks a preceding
    32-byte header, so the whole tag is ``tag_size + (32 if has_header)``.
    """
    tag_size = len(body) + 32
    footer = _ape_block(2000, tag_size, 1, 0x80000000 if with_header else 0x00)
    if not with_header:
        return body + footer
    header = _ape_block(2000, tag_size, 1, 0x80000000 | 0x20000000)
    return header + body + footer


def _audio(n: int) -> bytes:
    return _AUDIO * n


def call(data: bytes) -> tuple[int, int]:
    """Feed ``data``'s head, tail and size to ``payload_range``."""
    return payload_range(data[:10], data[-256:], len(data))


# --- no tags -----------------------------------------------------------------


def test_no_tags_hashes_the_whole_file() -> None:
    assert call(_audio(500)) == (0, 500)


# --- ID3v2 -------------------------------------------------------------------


def test_id3v2_only_skips_header_and_data() -> None:
    data = _id3v2_tag(100) + _audio(400)
    assert call(data) == (110, 510)


def test_id3v2_with_footer_skips_header_data_and_footer() -> None:
    data = _id3v2_tag(100, footer=True) + _audio(400)
    assert call(data) == (120, 520)


def test_syncsafe_of_all_0x7f_bytes_overruns_the_file() -> None:
    # Four 0x7F syncsafe bytes decode to the maximum, 0x0FFFFFFF (~268 MiB).
    # That cannot fit any realistic file, so no payload range remains.  The
    # point is that the decode path handles 0x7F bytes, not a small value.
    header = b"ID3" + b"\x03\x00" + b"\x00" + b"\x7f\x7f\x7f\x7f"
    data = header + _audio(20)
    with pytest.raises(HashRangeError):
        call(data)


# --- ID3v1 -------------------------------------------------------------------


def test_id3v1_only_skips_the_trailing_tag_block() -> None:
    data = _audio(400) + _id3v1()
    assert call(data) == (0, 400)


# --- APEv2 -------------------------------------------------------------------


def test_apev2_with_header() -> None:
    body = _APE_BODY * 64
    data = _audio(400) + _ape_tag(body, with_header=True)
    assert call(data) == (0, 400)


def test_apev2_without_header() -> None:
    body = _APE_BODY * 64
    data = _audio(400) + _ape_tag(body, with_header=False)
    assert call(data) == (0, 400)


# --- combined ----------------------------------------------------------------


def test_id3v2_and_apev2_and_id3v1_combined() -> None:
    id3 = _id3v2_tag(80)  # 90 bytes
    ape = _ape_tag(_APE_BODY * 40, with_header=True)  # 104 bytes
    data = id3 + _audio(300) + ape + _id3v1()
    assert call(data) == (90, 390)


# --- error / edge cases ------------------------------------------------------


def test_truncated_header_leaves_no_payload() -> None:
    # The header declares 1000 bytes of tag data but only 20 follow.
    data = _id3v2_header(1000) + _audio(20)
    with pytest.raises(HashRangeError):
        call(data)


def test_tag_covers_the_whole_file() -> None:
    # An ID3v2 tag whose data exactly fills the rest of the file: start == end.
    data = _id3v2_tag(90)  # 10-byte header + 90 data = 100 bytes, no audio
    with pytest.raises(HashRangeError):
        call(data)


def test_short_file_starting_with_id3_is_all_payload() -> None:
    # A file shorter than the 10-byte ID3v2 header has no valid tag to skip,
    # so its whole body is the payload (and the short head must not crash).
    data = b"ID3\x00\x00"  # 5 bytes
    assert call(data) == (0, 5)
