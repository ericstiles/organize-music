"""Group fingerprinted files into "likely duplicate" clusters (hpg.7).

Two encodings of the same recording (128 kbps mp3 vs 256 kbps m4a) produce
Chromaprint fingerprints that are *similar* but not byte-identical, so the
Phase 3 ``songs`` view's exact-hash ``GROUP BY`` cannot cluster them.  This
pure module does the clustering in Python: a bit-level similarity metric plus
a duration gate, and an advisory keeper rule (lossless > higher bitrate >
larger size) that tells the caller which copy to keep.

Nothing here touches disk, a database, or fpcalc: it operates on already-
stored fingerprints, mutates no input, and is deterministic (same input,
same output).  Choosing a keeper is advisory only; acting on it (quarantine,
move) is a Phase 9 concern.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Sequence
from dataclasses import dataclass

__all__ = ["LOSSLESS_EXTS", "FingerprintRow", "LikelyGroup", "similarity", "likely_groups"]

# fpcalc (chromaprint) base64-encodes with the URL-safe alphabet, unpadded.
_URLSAFE_TO_STD = str.maketrans("-_", "+/")

# Grouping thresholds: tunable constants (a config knob is a follow-up).
# Both bounds are *inclusive*: a similarity exactly at the threshold, and a
# duration difference exactly at the gate, still cluster.
SIM_THRESHOLD = 0.9
MAX_DURATION_DELTA_S = 5.0

# Extensions treated as lossless by the keeper rule.  ``m4a`` is deliberately
# absent: the extension cannot tell lossless ALAC from lossy AAC apart.
LOSSLESS_EXTS = frozenset({"flac", "wav", "aiff", "aif", "alac", "ape", "wv", "tta"})


@dataclass(frozen=True)
class FingerprintRow:
    """One fingerprinted ``files`` row, as fetched for grouping (hpg.9).

    ``fingerprint`` is the base64 Chromaprint fingerprint (``None`` or empty
    when the file is not fingerprinted) and ``duration_seconds`` the stored
    tag duration; both may be absent, in which case the row cannot be grouped.
    """

    file_id: int
    path_key: str | None
    fingerprint: str | None
    duration_seconds: float | None
    ext: str
    bitrate_kbps: int | None
    size: int


@dataclass(frozen=True)
class LikelyGroup:
    """A cluster of rows likely to be the same recording.

    ``members`` is sorted by ``(path_key or '', file_id)``.  ``keeper`` is the
    ``file_id`` the keeper rule prefers (advisory, never applied).
    ``similarity`` is the minimum pairwise fingerprint similarity in the group
    — the worst match, so the group's certainty is not over-stated.
    """

    members: tuple[FingerprintRow, ...]
    keeper: int
    similarity: float


def _decode_fingerprint(value: str) -> bytes:
    """Strictly decode a stored Chromaprint fingerprint.

    fpcalc (chromaprint) base64-encodes with the URL-safe alphabet and
    no ``=`` padding: translate, pad to a multiple of four, and decode
    strictly (anything else, and a 4k+1 length, raises binascii.Error).
    """
    if len(value) % 4 == 1:
        raise binascii.Error("Invalid base64-encoded string: length")
    padded = value + "=" * (-len(value) % 4)
    return base64.b64decode(padded.translate(_URLSAFE_TO_STD), validate=True)


def similarity(a: str, b: str) -> float:
    """Normalized bit-level similarity of two base64 Chromaprint fingerprints.

    Both values are base64-decoded (strict; fpcalc's URL-safe alphabet
    with padding restored — _decode_fingerprint) and viewed as big-endian
    integers; the shorter is zero-padded at the head (start-of-file
    alignment — different fpcalc versions emit different lengths).  The result
    is ``1.0 - hamming_distance / (8 * max(len(a), len(b)))``, in ``[0, 1]``
    with ``1.0`` for identical fingerprints.  Two empty fingerprints are
    identical (``1.0``); one empty and one not score ``0.0``.

    Raises:
        binascii.Error: when a value is not valid base64.
    """
    a_bytes = _decode_fingerprint(a)
    b_bytes = _decode_fingerprint(b)
    if not a_bytes and not b_bytes:
        return 1.0
    if not a_bytes or not b_bytes:
        return 0.0
    a_int = int.from_bytes(a_bytes, "big")
    b_int = int.from_bytes(b_bytes, "big")
    shift = 8 * (len(a_bytes) - len(b_bytes))
    if shift > 0:
        b_int <<= shift
    elif shift < 0:
        a_int <<= -shift
    total_bits = 8 * max(len(a_bytes), len(b_bytes))
    return 1.0 - (a_int ^ b_int).bit_count() / total_bits


class _UnionFind:
    """Deterministic union-find: the smaller root absorbs the larger one."""

    def __init__(self, size: int) -> None:
        self._parent = list(range(size))

    def find(self, index: int) -> int:
        parent = self._parent
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(self, a: int, b: int) -> None:
        root_a, root_b = self.find(a), self.find(b)
        if root_a != root_b:
            if root_a < root_b:
                self._parent[root_b] = root_a
            else:
                self._parent[root_a] = root_b


def _pick_keeper(members: Sequence[FingerprintRow]) -> FingerprintRow:
    """Prefer lossless ext, then higher ``bitrate_kbps``, then larger ``size``.

    On a full tie the smallest ``(path_key or '', file_id)`` wins — ``max``
    over the pre-sorted list returns the first maximal element.
    """
    ordered = sorted(members, key=lambda r: (r.path_key or "", r.file_id))
    return max(
        ordered,
        key=lambda r: (r.ext.lower() in LOSSLESS_EXTS, r.bitrate_kbps or 0, r.size),
    )


def likely_groups(
    rows: Sequence[FingerprintRow],
    sim_threshold: float = SIM_THRESHOLD,
    max_duration_delta: float = MAX_DURATION_DELTA_S,
) -> list[LikelyGroup]:
    """Cluster ``rows`` into likely-duplicate groups (pure and deterministic).

    A row is eligible only when it has a non-empty ``fingerprint`` and a
    ``duration_seconds`` (an absent duration means the gate cannot be applied,
    and an absent fingerprint has nothing to compare).  Eligible rows are
    sorted by ``(duration_seconds, file_id)``; each row is similarity-tested
    only against later rows whose duration lies within ``max_duration_delta``
    seconds (inclusive) of its own — the duration pre-bucket that keeps the
    work off O(n^2) for a 100k-row library.  A pair joins one group when its
    similarity is at least ``sim_threshold`` (inclusive); unions chain
    transitively, so a chain of similar encodings lands in one group.

    Only components of at least two members are returned — a lone row is not a
    "likely duplicate".  Groups come back ordered by their smallest member's
    ``(path_key or '', file_id)``.  The keeper is advisory (never applied) and
    no input is mutated.
    """
    eligible: list[tuple[FingerprintRow, str, float]] = [
        (row, row.fingerprint, row.duration_seconds)
        for row in rows
        if row.fingerprint and row.duration_seconds is not None
    ]
    eligible.sort(key=lambda item: (item[2], item[0].file_id))
    parents = _UnionFind(len(eligible))
    for i, (_row_i, fp_i, dur_i) in enumerate(eligible):
        for j in range(i + 1, len(eligible)):
            _row_j, fp_j, dur_j = eligible[j]
            if dur_j - dur_i > max_duration_delta:
                break  # sorted by duration: later rows are only farther
            if similarity(fp_i, fp_j) >= sim_threshold:
                parents.union(i, j)
    components: dict[int, list[int]] = {}
    for i in range(len(eligible)):
        components.setdefault(parents.find(i), []).append(i)
    groups: list[LikelyGroup] = []
    for indices in components.values():
        if len(indices) < 2:
            continue  # a single row is not a "likely duplicate"
        members = sorted(
            (eligible[i][0] for i in indices),
            key=lambda r: (r.path_key or "", r.file_id),
        )
        sims = [
            similarity(eligible[i][1], eligible[j][1])
            for i in range(len(indices))
            for j in range(i + 1, len(indices))
        ]
        groups.append(
            LikelyGroup(
                members=tuple(members),
                keeper=_pick_keeper(members).file_id,
                similarity=min(sims),
            )
        )
    groups.sort(key=lambda g: (g.members[0].path_key or "", g.members[0].file_id))
    return groups
