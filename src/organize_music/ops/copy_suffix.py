"""Collision suffixer: the pure C5 ``-copy-N`` policy (PLAN C5, issue P4-2a).

The web engine never overwrites and never needs a human mid-batch (owner
decision Q-1). When several files land on the same exFAT collision key —
NFC-normalised, then case-insensitive — the C5 keeper keeps the plain name and
the rest get a ``-copy-N`` suffix, N being the lowest free integer. This module
is pure: no disk access. ``taken_keys`` (arrived from the caller as the DB keys
plus a disk listing) and the batch itself define what counts as taken.
"""

from __future__ import annotations

import os
from collections.abc import Sequence, Set
from dataclasses import dataclass

from organize_music.paths import path_key


@dataclass(frozen=True)
class Claim:
    """A file's claim on a target path during a preview.

    ``file_id`` is the stable identity; ``target`` is the relative POSIX path
    the file wants (or already occupies); ``bitrate_kbps`` is the source
    quality (``None`` when unknown); ``already_there`` is true when the file
    already sits at ``target`` rather than being an incoming move.
    """

    file_id: int
    target: str
    bitrate_kbps: int | None
    already_there: bool


def with_copy(target: str, n: int) -> str:
    """Insert ``-copy-N`` before the extension of the last component.

    ``a/01-T.mp3`` becomes ``a/01-T-copy-1.mp3``. A name with no extension (or
    a leading-dot dotfile, which :func:`os.path.splitext` does not treat as an
    extension) takes the suffix after the whole last component. Pure string
    manipulation; the caller validates the target.
    """
    folder, sep, name = target.rpartition("/")
    stem, ext = os.path.splitext(name)
    suffixed = f"{stem}-copy-{n}{ext}"
    return f"{folder}/{suffixed}" if sep else suffixed


def _c5_sort_key(claim: Claim) -> tuple[int, float, int]:
    """The C5 keeper order as an ascending sort key (best claim first).

    Rule 1: a file already at the target ranks above every incoming file.
    Rule 2: among the rest the highest bitrate wins; an unknown bitrate (``None``)
    ranks below any real value. Rule 3: ties fall to the lowest ``file_id``.
    """
    first = 0 if claim.already_there else 1
    br = claim.bitrate_kbps
    br_key = float("inf") if br is None else -br
    return (first, br_key, claim.file_id)


def assign_suffixes(claims: Sequence[Claim], taken_keys: Set[str]) -> dict[int, str]:
    """Resolve collisions among ``claims``; return ``{file_id: final target}``.

    Claims are grouped by ``path_key(target)`` (NFC, case-insensitive) and the
    groups are processed in sorted-key order, so the result is a pure function
    of the claim multiset: it is identical for every ordering of ``claims``.
    In each group the C5 keeper keeps the plain name, except when the keeper
    is not ``already_there`` and its key is in ``taken_keys`` or was already
    assigned to another claim in this call — then it is suffixed too. Every
    other claim in the group gets ``with_copy(target, N)`` with the lowest
    ``N >= 1`` whose key is free of ``taken_keys`` and of the keys already
    assigned in this call. No two claims ever receive the same final
    ``path_key``. No disk access; ``taken_keys`` comes from the caller.
    """
    groups: dict[str, list[Claim]] = {}
    for claim in claims:
        groups.setdefault(path_key(claim.target), []).append(claim)

    result: dict[int, str] = {}
    assigned: set[str] = set()
    for key in sorted(groups):
        group = groups[key]
        ordered = sorted(group, key=_c5_sort_key)
        keeper = ordered[0]
        keeper_keeps = keeper.already_there or (key not in taken_keys and key not in assigned)
        if keeper_keeps:
            result[keeper.file_id] = keeper.target
            assigned.add(key)
            to_suffix = ordered[1:]
        else:
            to_suffix = ordered
        for claim in to_suffix:
            n = 1
            while True:
                candidate = with_copy(claim.target, n)
                cand_key = path_key(candidate)
                if cand_key not in taken_keys and cand_key not in assigned:
                    break
                n += 1
            assigned.add(cand_key)
            result[claim.file_id] = candidate
    return result
