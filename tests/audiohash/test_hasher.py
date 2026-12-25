"""Tests for the audio hasher (plan C3, P3-3).

``audio_hash`` is the single function that produces the song hash.  For an mp3
or m4a it hashes only the audio payload (the tag-free range(s)) and returns
the ``'audio'`` kind; for any other extension, or when the payload range is
ambiguous (``HashRangeError``), it hashes the whole file and returns the
``'file'`` kind.  Tag-insensitivity is exercised by editing a copy of a real
fixture's title with mutagen and asserting the ``'audio'`` hash is unchanged
while the whole-file hash differs.
"""

import hashlib
import shutil
from pathlib import Path

import mutagen
from mutagen.id3 import TIT2

from organize_music.audiohash import AUDIO_KINDS, audio_hash

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _blake2b128(data: bytes) -> str:
    """An independent whole-bytes BLAKE2b-128 reference digest."""
    return hashlib.blake2b(data, digest_size=16).hexdigest()


# --- synthetic tag / box builders -------------------------------------------


def _syncsafe(value: int) -> bytes:
    """Encode ``value`` as a 4-byte ID3v2 syncsafe integer (7 bits/byte)."""
    return bytes([(value >> shift) & 0x7F for shift in (21, 14, 7, 0)])


def _id3v2_tag(tag_size: int, fill: int = 0xEE) -> bytes:
    """A complete ID3v2.3 tag: 10-byte header + ``tag_size`` data bytes."""
    header = b"ID3" + b"\x03\x00" + b"\x00" + _syncsafe(tag_size)
    return header + bytes([fill]) * tag_size


def _atom(box_type: bytes, payload: bytes) -> bytes:
    """A box with an explicit 32-bit size (``len(payload) + 8``)."""
    return (len(payload) + 8).to_bytes(4, "big") + box_type + payload


# --- contract ----------------------------------------------------------------


def test_audio_kinds_contract() -> None:
    assert AUDIO_KINDS == {"mp3", "m4a"}


# --- tag edit leaves the 'audio' hash unchanged ------------------------------


def test_mp3_title_edit_keeps_audio_hash(tmp_path: Path) -> None:
    a, b = tmp_path / "a.mp3", tmp_path / "b.mp3"
    shutil.copy(_FIXTURES / "silence.mp3", a)
    shutil.copy(_FIXTURES / "silence.mp3", b)
    audio = mutagen.File(str(b))
    audio["TIT2"] = TIT2(encoding=3, text=["Hermes"])
    audio.save()

    hex_a, kind_a = audio_hash(a, "mp3")
    hex_b, kind_b = audio_hash(b, "mp3")
    assert kind_a == "audio"
    assert kind_b == "audio"
    assert hex_a == hex_b  # a tag edit must not change the audio hash
    # ...but the whole files (and their whole-file hashes) differ
    assert a.read_bytes() != b.read_bytes()
    assert _blake2b128(a.read_bytes()) != _blake2b128(b.read_bytes())


def test_m4a_title_edit_keeps_audio_hash(tmp_path: Path) -> None:
    a, b = tmp_path / "a.m4a", tmp_path / "b.m4a"
    shutil.copy(_FIXTURES / "silence.m4a", a)
    shutil.copy(_FIXTURES / "silence.m4a", b)
    audio = mutagen.File(str(b))
    audio["\xa9nam"] = ["Hermes"]
    audio.save()

    hex_a, kind_a = audio_hash(a, "m4a")
    hex_b, kind_b = audio_hash(b, "m4a")
    assert kind_a == "audio"
    assert kind_b == "audio"
    assert hex_a == hex_b
    assert a.read_bytes() != b.read_bytes()
    assert _blake2b128(a.read_bytes()) != _blake2b128(b.read_bytes())


# --- whole-file fallback ------------------------------------------------------


def test_wav_named_file_gets_file_kind(tmp_path: Path) -> None:
    wav = tmp_path / "sample.wav"
    shutil.copy(_FIXTURES / "silence.mp3", wav)
    hex, kind = audio_hash(wav, "wav")
    assert kind == "file"
    assert hex == _blake2b128(wav.read_bytes())


def test_corrupt_mp3_header_falls_back_to_file(tmp_path: Path) -> None:
    p = tmp_path / "corrupt.mp3"
    # An ID3v2 header advertising a tag far larger than the file leaves no
    # unambiguous payload (HashRangeError) -> whole-file fallback.
    header = b"ID3\x03\x00\x00" + b"\x7f\x7f\x7f\x7f"
    p.write_bytes(header + b"\xab" * 100)
    hex, kind = audio_hash(p, "mp3")
    assert kind == "file"
    assert hex == _blake2b128(p.read_bytes())


# --- the 'audio' path is meaningful and correct ------------------------------


def test_mp3_audio_hash_excludes_the_tag(tmp_path: Path) -> None:
    p = tmp_path / "a.mp3"
    shutil.copy(_FIXTURES / "silence.mp3", p)
    hex, kind = audio_hash(p, "mp3")
    assert kind == "audio"
    assert hex != _blake2b128(p.read_bytes())  # tag bytes are not hashed


def test_digest_is_128bit_hex(tmp_path: Path) -> None:
    p = tmp_path / "a.m4a"
    shutil.copy(_FIXTURES / "silence.m4a", p)
    hex, _ = audio_hash(p, "m4a")
    assert len(hex) == 32  # 16-byte digest -> 32 hex chars
    int(hex, 16)  # valid hex, must not raise


def test_mp3_payload_over_1mib_hashes_by_chunks(tmp_path: Path) -> None:
    tag = _id3v2_tag(90)  # 100-byte tag
    payload = b"\xab" * (2 * (1 << 20) + 1234)  # just over 2 MiB
    p = tmp_path / "big.mp3"
    p.write_bytes(tag + payload)
    hex, kind = audio_hash(p, "mp3")
    assert kind == "audio"
    assert hex == _blake2b128(payload)  # chunked read == whole-read digest


def test_m4a_multiple_mdat_atoms_are_concatenated(tmp_path: Path) -> None:
    data = (
        _atom(b"mdat", b"\xab" * 100) + _atom(b"moov", b"\x00" * 50) + _atom(b"mdat", b"\xcd" * 60)
    )
    p = tmp_path / "multi.m4a"
    p.write_bytes(data)
    hex, kind = audio_hash(p, "m4a")
    assert kind == "audio"
    # both mdat data ranges, in file order, are hashed together
    assert hex == _blake2b128(b"\xab" * 100 + b"\xcd" * 60)
