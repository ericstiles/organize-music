"""Tests for fingerprint grouping: similarity + duration gate + keeper rule.

Fingerprints are constructed as known base64 bit-strings in the shape real
fpcalc emits (URL-safe alphabet, no ``=`` padding), so no real fpcalc or
audio files are needed (hpg.7).
"""

from __future__ import annotations

import base64
import binascii

import pytest

from organize_music.fingerprint.grouping import (
    FingerprintRow,
    likely_groups,
    similarity,
)

# A 64-byte (512-bit) fingerprint space; each helper flips a small, known
# number of bits of an all-zero fingerprint.
_FP_LEN = 64


def _fp(value: int, length: int = _FP_LEN) -> str:
    """Encode ``value`` as a fingerprint of ``length`` bytes, real fpcalc shape.

    fpcalc (chromaprint) base64-encodes with the URL-safe alphabet and no
    ``=`` padding; the fixtures model that so the strict decode is exercised.
    """
    return base64.urlsafe_b64encode(value.to_bytes(length, "big")).rstrip(b"=").decode()


_ZERO = _fp(0)
_BYTE0 = _fp(0xFF << (8 * (_FP_LEN - 1)))  # 8 bits differ (byte 0)
_BYTE1 = _fp(0xFF << (8 * (_FP_LEN - 2)))  # 8 bits differ (byte 1)
_INVERTED = _fp((1 << (8 * _FP_LEN)) - 1)  # every bit differs


def _row(
    file_id: int,
    path_key: str,
    fingerprint: str | None,
    duration: float | None = 200.0,
    ext: str = "mp3",
    bitrate: int | None = 128,
    size: int = 1_000_000,
) -> FingerprintRow:
    return FingerprintRow(
        file_id=file_id,
        path_key=path_key,
        fingerprint=fingerprint,
        duration_seconds=duration,
        ext=ext,
        bitrate_kbps=bitrate,
        size=size,
    )


def test_similarity_identical_is_one() -> None:
    assert similarity(_ZERO, _ZERO) == 1.0


def test_similarity_disjoint_is_low() -> None:
    assert similarity(_ZERO, _INVERTED) < 0.9


def test_similarity_empty_both_is_one_and_one_empty_is_zero() -> None:
    assert similarity("", "") == 1.0
    assert similarity("", _ZERO) == 0.0


def test_similarity_invalid_base64_raises() -> None:
    with pytest.raises(binascii.Error):
        similarity("!!!not-base64!!!", _ZERO)


def test_similarity_decodes_real_fpcalc_shape() -> None:
    # 61 bytes of 0xFB encode to 82 URL-safe chars (2 mod 4, no padding)
    # built from '-', '_' and 'v' — the exact shape of a real fpcalc
    # -json fingerprint field.
    a = base64.urlsafe_b64encode(b"\xfb" * 61).rstrip(b"=").decode()
    b = base64.urlsafe_b64encode(b"\x00" * 61).rstrip(b"=").decode()
    assert "-" in a and "_" in a
    assert a != b
    assert similarity(a, a) == 1.0
    assert similarity(a, b) < 0.9  # 5 of 8 bits per byte differ


def test_similarity_length_1_mod_4_raises() -> None:
    # All-valid characters, but 5 = 4k+1 is not a decodable base64 length
    # (a real fpcalc value is never this shape); padding alone must not
    # paper over it.
    with pytest.raises(binascii.Error):
        similarity("AAAAA", _ZERO)


def test_similarity_invalid_padding_raises() -> None:
    # Well-formed characters but misplaced padding is not base64 either.
    with pytest.raises(binascii.Error):
        similarity("QQ==QQ", _ZERO)


def test_similarity_unequal_lengths_pad_at_the_head() -> None:
    # The shorter fingerprint is zero-padded at the head (start-of-file
    # alignment), so a truncated zero fingerprint is still identical.
    assert similarity(_fp(0, 64), _fp(0, 32)) == 1.0
    # A flip in byte 0 of the 32-byte form lands on byte 0 of the 64-byte
    # form after head-padding (a tail alignment would put it in byte 33 and
    # score 1 - 16/512): the two are still identical.
    assert similarity(_BYTE0, _fp(0xFF << (8 * 31), 32)) == 1.0
    # A flip in byte 1 of the 32-byte form differs from byte 0 of the 64-byte
    # form in 16 of 512 bits.
    assert similarity(_BYTE0, _fp(0xFF << (8 * 30), 32)) == pytest.approx(1 - 16 / 512)


def test_similarity_shorter_first_arg_pads_at_head() -> None:
    # The mirror of test_similarity_unequal_lengths_pad_at_the_head with the
    # argument order swapped: the FIRST argument is the shorter (32-byte)
    # fingerprint, so similarity() head-pads the a side (the
    # ``a_int <<= -shift`` branch) instead of the b side.
    # Head-aligned: a flip in byte 0 of the 32-byte form lands on byte 0 of
    # the 64-byte form after head-padding, so the two are still identical.
    assert similarity(_fp(0xFF << (8 * 31), 32), _BYTE0) == 1.0
    # A flip in byte 1 of the 32-byte form differs from byte 0 of the
    # 64-byte form in 16 of 512 bits.
    assert similarity(_fp(0xFF << (8 * 30), 32), _BYTE0) == pytest.approx(1 - 16 / 512)


def test_similar_different_encoding_groups() -> None:
    rows = [
        _row(1, "album/track.mp3", _ZERO, 200.0, "mp3", 128, 1_000_000),
        _row(2, "album/track.m4a", _BYTE0, 201.0, "m4a", 256, 2_000_000),
    ]
    groups = likely_groups(rows)
    assert len(groups) == 1
    (group,) = groups
    assert len(group.members) == 2
    # Neither file is lossless: the higher bitrate wins.
    assert group.keeper == 2


def test_duration_gate_separates() -> None:
    rows = [
        _row(1, "a", _ZERO, 200.0),
        _row(2, "b", _BYTE0, 206.0),  # 6 s apart: beyond the 5 s gate
    ]
    assert likely_groups(rows) == []


def test_gate_and_threshold_boundaries_are_inclusive() -> None:
    # 40-bit fingerprints: exactly 4 differing bits == the 0.9 threshold.
    four_bit = _fp(0x0F << 32, 5)
    assert similarity(_fp(0, 5), four_bit) == pytest.approx(0.9)
    rows = [
        _row(1, "a", _fp(0, 5), 200.0),
        _row(2, "b", four_bit, 205.0),  # exactly the 5 s duration gate
    ]
    groups = likely_groups(rows)
    assert len(groups) == 1
    assert len(groups[0].members) == 2


def test_keeper_prefers_lossless_then_bitrate() -> None:
    rows = [
        # Group A (~100 s): lossless flac beats the 256 kbps m4a.
        _row(1, "g1/1.mp3", _ZERO, 100.0, "mp3", 128, 1_000_000),
        _row(2, "g1/2.m4a", _BYTE0, 100.2, "m4a", 256, 2_000_000),
        _row(3, "g1/3.flac", _BYTE1, 100.4, "flac", None, 9_000_000),
        # Group B (~300 s): no lossless -> the higher bitrate wins.
        _row(4, "g2/1.mp3", _ZERO, 300.0, "mp3", 128, 5_000_000),
        _row(5, "g2/2.m4a", _BYTE0, 300.1, "m4a", 256, 1_000_000),
        # Group C (~500 s): same ext and bitrate -> the larger file wins.
        _row(6, "g3/1.mp3", _ZERO, 500.0, "mp3", 128, 1_000_000),
        _row(7, "g3/2.mp3", _BYTE0, 500.2, "mp3", 128, 1_500_000),
        # Group D (~700 s): fully tied -> the smallest path_key wins.
        _row(8, "g4/d2.mp3", _ZERO, 700.0, "mp3", 128, 1_000_000),
        _row(9, "g4/d1.mp3", _BYTE0, 700.3, "mp3", 128, 1_000_000),
        # A dissimilar fingerprint: stays out of every group.
        _row(10, "other/solo.flac", _INVERTED, 900.0, "flac", None, 8_000_000),
    ]
    groups = likely_groups(rows)
    assert [g.keeper for g in groups] == [3, 5, 7, 9]


def test_group_similarity_is_min_pairwise() -> None:
    rows = [
        _row(1, "a", _ZERO, 100.0),
        _row(2, "b", _BYTE0, 101.0),
        _row(3, "c", _BYTE1, 102.0),
    ]
    groups = likely_groups(rows)
    assert len(groups) == 1
    # _BYTE0 vs _BYTE1 differ in 16 of 512 bits: the worst pair in the group.
    assert groups[0].similarity == pytest.approx(1 - 16 / 512)


def test_rows_without_fingerprint_or_duration_are_excluded() -> None:
    rows = [
        _row(1, "a", _ZERO, 200.0),
        _row(2, "b", _BYTE0, 200.0),
        _row(3, "c", None, 200.0),  # NULL fingerprint
        _row(4, "d", "", 200.0),  # empty fingerprint
        _row(5, "e", _BYTE1, None),  # no duration: the gate cannot apply
    ]
    groups = likely_groups(rows)
    assert len(groups) == 1
    assert [m.file_id for m in groups[0].members] == [1, 2]


def test_single_member_is_not_a_likely_group() -> None:
    assert likely_groups([_row(1, "a", _ZERO, 200.0)]) == []


def test_grouping_is_deterministic() -> None:
    rows = [
        _row(1, "a", _ZERO, 200.0, "mp3", 128, 1_000_000),
        _row(2, "b", _BYTE0, 201.0, "m4a", 256, 2_000_000),
        _row(3, "c", _BYTE1, 202.0, "mp3", 128, 3_000_000),
        _row(4, "d", _INVERTED, 200.0, "flac", None, 4_000_000),
    ]
    first = likely_groups(rows)
    second = likely_groups(list(reversed(rows)))
    assert first == second
    assert [m.file_id for m in first[0].members] == [1, 2, 3]
    assert isinstance(first[0].members, tuple)


def test_union_smaller_root_absorbs_larger() -> None:
    # Triangle of 40-bit (5-byte) fingerprints: each of fp0 and fp1 differs
    # from the all-zero fp2 by exactly 4 bits — similarity exactly at the
    # inclusive 0.9 threshold — but fp0 and fp1 differ from each other by
    # 8 bits (0.8 < threshold), so the three cluster only transitively
    # through fp2.  Sorted by (duration, file_id) the order is (0, 1, 2):
    # i=0 unions (0, 2) and the component keeps root 0; i=1 then unions
    # (1, 2) with find(1) = 1 > find(2) = 0 — the branch where the smaller
    # root absorbs the larger one.
    fp0 = _fp(0x0F << 32, 5)  # 4 bits flipped
    fp1 = _fp(0x0F << 24, 5)  # 4 different bits flipped
    fp2 = _fp(0, 5)  # all zero
    rows = [
        _row(1, "a", fp0, 100.0, "mp3", 128, 1_000_000),
        _row(2, "b", fp1, 101.0, "mp3", 256, 2_000_000),
        _row(3, "c", fp2, 102.0, "flac", None, 9_000_000),
    ]
    groups = likely_groups(rows)
    assert len(groups) == 1
    (group,) = groups
    # The transitive closure keeps all three in one group.
    assert [m.file_id for m in group.members] == [1, 2, 3]
    # Group similarity is the worst pairwise: the 0.8 between fp0 and fp1.
    assert group.similarity == pytest.approx(0.8)
    # Lossless flac beats the lossy encodings for the advisory keeper.
    assert group.keeper == 3
