"""The pure rename-by-pattern preview builder (P4-6, part 1.1).

``build_preview`` composes the two pure planners into one frozen
:class:`Preview` that the route (P4-6) renders and persists as a draft
batch: :func:`~organize_music.ops.plan_pattern.plan_pattern` plans the
selected audio rows, then
:func:`~organize_music.ops.plan_art.plan_art` plans the folders' art
(art follows its audio, PLAN §6.8) on top of the audio units.

Pure: no disk access, no DB access, no web framework import — the route
supplies everything (the rows, the taken collision keys, the per-folder
audio counts, the byte-identical callback). A template that is invalid as
a whole propagates :class:`~organize_music.naming_vocab.InvalidTemplate`
from ``plan_pattern``; the route maps it to 422 (part 3). Per-row
failures stay units with status ``invalid``/``unsupported``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import dataclass

from organize_music.db.files_repo import FileRow
from organize_music.db.track_rows import TrackRow
from organize_music.ops.plan_art import plan_art
from organize_music.ops.plan_pattern import plan_pattern
from organize_music.ops.plan_types import UNIT_STATUSES, PlannedUnit


@dataclass(frozen=True)
class Preview:
    """The planned units and their status counts.

    ``units``: the audio units (``plan_pattern``'s output, in the
    selection's order) followed by the art units (``plan_art``'s output,
    in the art rows' order) — the order a draft batch runs them in.
    ``counts``: every unit status mapped to how many units have it (all
    five statuses are always present, zero included) for the preview
    header.
    """

    units: tuple[PlannedUnit, ...]
    counts: Mapping[str, int]


def build_preview(
    rows: Sequence[TrackRow],
    template: str,
    overrides: Mapping[int, str],
    taken_keys: Set[str],
    multi_disc_albums: frozenset[tuple[str, str]],
    art_rows: Sequence[FileRow],
    folder_audio_counts: Mapping[str, int],
    identical: Callable[[FileRow, str], bool],
) -> Preview:
    """Plan the selection's audio and the folders' art into one Preview.

    ``rows`` are the selected audio rows; ``template`` the rename
    pattern; ``overrides`` per-file hand-typed destinations (file_id ->
    path); ``taken_keys`` the taken exFAT collision keys (plan C5);
    ``multi_disc_albums`` the multi-disc album set for the N4 prefix;
    ``art_rows`` the art rows of the batch's folders (``kind='art'``);
    ``folder_audio_counts`` every folder's total audio count (batch or
    not); ``identical`` whether the art at a destination is
    byte-identical to the row's file.

    Raises :class:`~organize_music.naming_vocab.InvalidTemplate` when the
    template itself is invalid (a whole-request failure the route maps to
    422).
    """
    audio_units = plan_pattern(rows, template, overrides, taken_keys, multi_disc_albums)
    art_units = plan_art(audio_units, folder_audio_counts, art_rows, taken_keys, identical)
    units = tuple(audio_units) + tuple(art_units)
    counts = {status: 0 for status in sorted(UNIT_STATUSES)}
    for unit in units:
        counts[unit.status] += 1
    return Preview(units, counts)
