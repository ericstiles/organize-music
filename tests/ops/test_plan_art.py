"""Tests for the pure art-follows-audio planner (PLAN §6.8/§6.9; issue P4-2b).

``plan_art`` turns the batch's audio units (``plan_pattern``'s output), the
folder audio counts, the art rows, the taken collision keys and a
byte-identity callback into a list of :class:`PlannedUnit`, one per art
row. It is pure: no disk access, no DB writes — the route (P4-6) appends
the result after the audio units in the draft batch, so the art runs
after its audio (PLAN §6.8).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import FrozenInstanceError

import pytest

from organize_music import paths
from organize_music.db.files_repo import FileRow
from organize_music.ops.plan_art import plan_art
from organize_music.ops.plan_types import MOVE, PlannedStep, PlannedUnit

_MOVING = {"ok", "renamed_copy"}


def _unit(file_id: int, status: str, current: str, proposed: str | None) -> PlannedUnit:
    """One audio unit as ``plan_pattern`` would produce it."""
    steps: tuple[PlannedStep, ...] = ()
    if status in _MOVING and proposed is not None:
        steps = (
            PlannedStep(
                MOVE,
                {
                    "src": current,
                    "dst": proposed,
                    "via": None,
                    "created_dirs": [],
                    "dst_root": "library",
                },
            ),
        )
    return PlannedUnit(file_id, status, current, proposed, steps)


def _art(
    file_id: int,
    path: str | None,
    *,
    last_path: str = "",
    status: str = "present",
) -> FileRow:
    return FileRow(
        file_id=file_id,
        path=path,
        path_key=paths.path_key(path) if path is not None else None,
        last_path=last_path,
        status=status,
        kind="art",
        size=500,
        mtime_ns=1,
        ext="jpg",
        row_version=1,
        artist=None,
        album=None,
        title=None,
        track_number=None,
        audio_hash=None,
    )


def _keys(*rels: str) -> set[str]:
    return {paths.path_key(r) for r in rels}


def _identical(pairs: set[tuple[int, str]]) -> Callable[[FileRow, str], bool]:
    def identical(row: FileRow, dest: str) -> bool:
        return (row.file_id, dest) in pairs

    return identical


def _emptied_scenario() -> tuple[list[PlannedUnit], dict[str, int]]:
    """The standard setup: a fully emptied album folder, two audio movers."""
    units = [
        _unit(1, "ok", "Old/Album/1 Intro.mp3", "New/Album/1 Intro.mp3"),
        _unit(2, "ok", "Old/Album/2 Outro.mp3", "New/Album/2 Outro.mp3"),
    ]
    counts = {"Old/Album": 2}
    return units, counts


# --- the required cases (from the issue) ------------------------------------


def test_folder_fully_emptied_art_moves_to_destination() -> None:
    """All of F's audio leaves in the batch: the art follows to the
    destination folder, keeping its filename (status ok)."""
    units, counts = _emptied_scenario()
    taken = _keys("Old/Album/1 Intro.mp3", "Old/Album/2 Outro.mp3")

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], taken, _identical(set()))

    (unit,) = result
    assert unit.file_id == 10
    assert unit.status == "ok"
    assert unit.current == "Old/Album/cover.jpg"
    assert unit.proposed == "New/Album/cover.jpg"
    assert len(unit.steps) == 1
    assert unit.steps[0].kind == MOVE
    assert unit.steps[0].params == {
        "src": "Old/Album/cover.jpg",
        "dst": "New/Album/cover.jpg",
        "via": None,
        "created_dirs": [],
        "dst_root": "library",
    }
    assert unit.message == ""


def test_audio_left_outside_batch_art_stays() -> None:
    """One audio file of the folder is outside the batch: audio remains in
    the folder, so the art stays (unchanged, no steps)."""
    units, counts = _emptied_scenario()
    counts = {"Old/Album": 3}  # a third file stays behind, outside the batch
    taken = _keys("Old/Album/1 Intro.mp3", "Old/Album/2 Outro.mp3")

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], taken, _identical(set()))

    (unit,) = result
    assert unit.status == "unchanged"
    assert unit.current == "Old/Album/cover.jpg"
    assert unit.proposed == "Old/Album/cover.jpg"
    assert unit.steps == ()
    assert unit.message == "the batch leaves 1 audio in this folder"


def test_split_audio_goes_with_majority() -> None:
    """F's audio splits 3/1 between two destination folders: the art goes
    with the 3."""
    units = [
        _unit(1, "ok", "Old/Album/1.mp3", "NewA/1.mp3"),
        _unit(2, "ok", "Old/Album/2.mp3", "NewA/2.mp3"),
        _unit(3, "ok", "Old/Album/3.mp3", "NewA/3.mp3"),
        _unit(4, "ok", "Old/Album/4.mp3", "NewB/4.mp3"),
    ]
    counts = {"Old/Album": 4}
    taken = _keys(*[f"Old/Album/{n}.mp3" for n in (1, 2, 3, 4)])

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], taken, _identical(set()))

    (unit,) = result
    assert unit.status == "ok"
    assert unit.proposed == "NewA/cover.jpg"


def test_root_art_never_moves() -> None:
    """Art directly in the library root never moves, even when the rest of
    the batch empties other folders."""
    units, counts = _emptied_scenario()
    taken = _keys("Old/Album/1 Intro.mp3", "Old/Album/2 Outro.mp3")

    result = plan_art(units, counts, [_art(10, "cover.jpg")], taken, _identical(set()))

    (unit,) = result
    assert unit.status == "unchanged"
    assert unit.current == "cover.jpg"
    assert unit.proposed == "cover.jpg"
    assert unit.steps == ()
    assert unit.message == "art at the library root never moves"


def test_identical_art_at_destination_gives_purge_step() -> None:
    """Byte-identical art already at the destination: the incoming copy moves
    to the purge folder at its original relative path (PLAN §6.9), one move
    step, dst_root 'purge', never deleted."""
    units, counts = _emptied_scenario()
    taken = _keys("Old/Album/1 Intro.mp3", "Old/Album/2 Outro.mp3")
    identical = _identical({(10, "New/Album/cover.jpg")})

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], taken, identical)

    (unit,) = result
    assert unit.status == "ok"
    assert unit.current == "Old/Album/cover.jpg"
    # proposed echoes the original relative path: the purge folder mirrors it.
    assert unit.proposed == "Old/Album/cover.jpg"
    assert len(unit.steps) == 1
    assert unit.steps[0].kind == MOVE
    assert unit.steps[0].params == {
        "src": "Old/Album/cover.jpg",
        "dst": "Old/Album/cover.jpg",
        "via": None,
        "created_dirs": [],
        "dst_root": "purge",
    }
    assert "purge" in unit.message


def test_different_art_at_destination_gives_copy_suffix() -> None:
    """Different art already at the destination: -copy-N via the C5 policy
    (status renamed_copy)."""
    units, counts = _emptied_scenario()
    taken = _keys("Old/Album/1 Intro.mp3", "Old/Album/2 Outro.mp3", "New/Album/cover.jpg")

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], taken, _identical(set()))

    (unit,) = result
    assert unit.status == "renamed_copy"
    assert unit.proposed == "New/Album/cover-copy-1.jpg"
    assert unit.steps[0].params["dst"] == "New/Album/cover-copy-1.jpg"
    assert unit.steps[0].params["dst_root"] == "library"
    assert unit.message == "target already taken; renamed to New/Album/cover-copy-1.jpg"


# --- when: the batch must leave no audio in the folder -----------------------


def test_folder_with_no_audio_at_all_stays() -> None:
    """A folder the DB knows no audio in has nothing for the art to follow."""
    counts: dict[str, int] = {}  # no key: the folder has no audio at all

    result = plan_art([], counts, [_art(10, "Empty/Album/cover.jpg")], set(), _identical(set()))

    (unit,) = result
    assert unit.status == "unchanged"
    assert unit.steps == ()
    assert unit.message == "no audio in this folder; nothing to follow"


def test_batch_moves_none_of_folder_audio_stays() -> None:
    """The folder's audio is in the batch but all of it stays put
    (unchanged units): the batch moves none of it, the art stays."""
    units = [_unit(1, "unchanged", "Old/Album/1.mp3", "Old/Album/1.mp3")]
    counts = {"Old/Album": 2}  # file 2 is outside the batch

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], set(), _identical(set()))

    (unit,) = result
    assert unit.status == "unchanged"
    assert unit.message == "the batch moves none of the folder's 2 audio"


def test_partial_move_stays_with_count_message() -> None:
    """Half of the folder's audio leaves: the art stays with the rest."""
    units, counts = _emptied_scenario()
    counts = {"Old/Album": 4}  # two more files are outside the batch

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], set(), _identical(set()))

    (unit,) = result
    assert unit.status == "unchanged"
    assert unit.message == "the batch leaves 2 audio in this folder"


def test_invalid_and_unsupported_audio_stay_in_folder() -> None:
    """Audio units that cannot move (invalid/unsupported) still occupy the
    folder, so the art stays."""
    units = [
        _unit(1, "ok", "Old/Album/1.mp3", "New/Album/1.mp3"),
        _unit(2, "invalid", "Old/Album/2.mp3", None),
        _unit(3, "unsupported", "Old/Album/3.mp3", None),
    ]
    counts = {"Old/Album": 3}

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], set(), _identical(set()))

    (unit,) = result
    assert unit.status == "unchanged"
    assert unit.message == "the batch leaves 2 audio in this folder"


def test_case_only_rename_within_folder_keeps_art() -> None:
    """A case-only rename keeps the audio in its folder (same exFAT key,
    same folder): the art stays."""
    units = [_unit(1, "ok", "Old/Album/A.mp3", "Old/Album/a.mp3")]
    counts = {"Old/Album": 1}

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], set(), _identical(set()))

    (unit,) = result
    assert unit.status == "unchanged"
    assert unit.message == "the batch moves none of the folder's 1 audio"


def test_within_folder_rename_keeps_art() -> None:
    """A plain rename within the same folder: the audio still occupies the
    folder, the art stays."""
    units = [_unit(1, "ok", "Old/Album/a.mp3", "Old/Album/b.mp3")]
    counts = {"Old/Album": 1}

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], set(), _identical(set()))

    (unit,) = result
    assert unit.status == "unchanged"
    assert unit.message == "the batch moves none of the folder's 1 audio"


def test_case_only_cross_folder_rename_keeps_art() -> None:
    """A case-only rename across a folder boundary (Old/Album -> old/album)
    keeps the audio in the folder on the case-insensitive deployment
    filesystem (same exFAT key): the folder is not emptied, the art stays.
    The dnl.8 review's P1 probe found the planner counting this as the
    folder's last audio leaving, 'moving' the art to the case variant and —
    with an identical callback that resolves True on the shared key —
    planning a purge step for the art."""
    units = [_unit(1, "ok", "Old/Album/1.mp3", "old/album/1.mp3")]
    counts = {"Old/Album": 1}
    taken = _keys("Old/Album/1.mp3", "old/album/1.mp3")
    identical = _identical({(10, "old/album/cover.jpg")})

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], taken, identical)

    (unit,) = result
    assert unit.status == "unchanged"
    assert unit.current == "Old/Album/cover.jpg"
    assert unit.proposed == "Old/Album/cover.jpg"
    assert unit.steps == ()  # in particular no dst_root: 'purge' step
    assert unit.message == "the batch moves none of the folder's 1 audio"


def test_counts_case_variant_spelling_applies_to_art_folder() -> None:
    """folder_audio_counts spells the folder in a different case than the art
    row (the route's DB spelling): same exFAT key, so the counts apply to the
    folder and a case-variant leaver still empties it (art follows out)."""
    units = [_unit(1, "ok", "old/album/1.mp3", "Else/1.mp3")]
    counts = {"Old/Album": 1}
    taken = _keys("old/album/1.mp3")

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], taken, _identical(set()))

    (unit,) = result
    assert unit.status == "ok"
    assert unit.proposed == "Else/cover.jpg"


# --- where: the majority destination -----------------------------------------


def test_destination_tie_goes_to_first_sort_order() -> None:
    """F's audio splits 2/2 between two folders: the tie goes to the first
    folder in sort order."""
    units = [
        _unit(1, "ok", "Old/Album/1.mp3", "BBB/Album/1.mp3"),
        _unit(2, "ok", "Old/Album/2.mp3", "BBB/Album/2.mp3"),
        _unit(3, "ok", "Old/Album/3.mp3", "AAA/Album/3.mp3"),
        _unit(4, "ok", "Old/Album/4.mp3", "AAA/Album/4.mp3"),
    ]
    counts = {"Old/Album": 4}
    taken = _keys(*[f"Old/Album/{n}.mp3" for n in (1, 2, 3, 4)])

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], taken, _identical(set()))

    (unit,) = result
    assert unit.status == "ok"
    assert unit.proposed == "AAA/Album/cover.jpg"


def test_case_variant_arrivals_grouped() -> None:
    """Arrivals to case variants of one folder are grouped by exFAT key: the
    majority/tie-break uses the grouped count, and the destination is the
    lexicographically first raw variant among the arrivals (a pure function
    of the input multiset, like the suffixer)."""
    units = [
        _unit(1, "ok", "Old/Album/1.mp3", "New/Album/1.mp3"),
        _unit(2, "ok", "Old/Album/2.mp3", "New/Album/2.mp3"),
        _unit(3, "ok", "Old/Album/3.mp3", "new/album/3.mp3"),
    ]
    counts = {"Old/Album": 3}
    taken = _keys(*[f"Old/Album/{n}.mp3" for n in (1, 2, 3)])

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], taken, _identical(set()))

    (unit,) = result
    assert unit.status == "ok"
    # the two spellings land in one destination; 'N' < 'n', so the
    # lexicographically first raw variant is the representative
    assert unit.proposed == "New/Album/cover.jpg"

    # grouping flips the majority: 1 + 2 case variants of one folder beat
    # 2 arrivals in a different folder (ungrouped, the 2/2 tie would go
    # to the lexicographically first raw string, 'Alpha/Album').
    units = [
        _unit(1, "ok", "Old/Album/1.mp3", "New/Album/1.mp3"),
        _unit(2, "ok", "Old/Album/2.mp3", "new/album/2.mp3"),
        _unit(3, "ok", "Old/Album/3.mp3", "new/album/3.mp3"),
        _unit(4, "ok", "Old/Album/4.mp3", "Alpha/Album/4.mp3"),
        _unit(5, "ok", "Old/Album/5.mp3", "Alpha/Album/5.mp3"),
    ]
    counts = {"Old/Album": 5}
    taken = _keys(*[f"Old/Album/{n}.mp3" for n in (1, 2, 3, 4, 5)])

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], taken, _identical(set()))

    (unit,) = result
    assert unit.status == "ok"
    assert unit.proposed == "New/Album/cover.jpg"  # grouped 3 > 2


# --- collision at the destination --------------------------------------------


def test_purged_art_not_suffixed_even_when_key_taken() -> None:
    """The purge step never goes through the C5 suffixer: even with the
    destination key taken, an identical copy goes to the purge mirror."""
    units, counts = _emptied_scenario()
    taken = _keys("Old/Album/1 Intro.mp3", "Old/Album/2 Outro.mp3", "New/Album/cover.jpg")
    identical = _identical({(10, "New/Album/cover.jpg")})

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], taken, identical)

    (unit,) = result
    assert unit.status == "ok"
    assert unit.proposed == "Old/Album/cover.jpg"
    assert unit.steps[0].params["dst_root"] == "purge"
    assert unit.steps[0].params["dst"] == "Old/Album/cover.jpg"  # mirrored, no -copy-N


def test_purged_unit_does_not_steal_keeper_slot() -> None:
    """A purged unit (byte-identical art at the destination) never enters the
    C5 claim set: it goes to the purge folder, so it must not win the keeper
    slot (lowest file_id) on a destination whose plain key the batch vacates,
    forcing a sibling with different bytes to -copy-1 although the plain
    name is free (the dnl.8 review's P2 probe)."""
    units = [
        _unit(1, "ok", "A/Album1/1.mp3", "Shared/1.mp3"),  # empties A/Album1
        _unit(2, "ok", "B/Album2/2.mp3", "Shared/2.mp3"),  # empties B/Album2
        _unit(8, "ok", "Shared/8.mp3", "Z/8.mp3"),  # empties Shared, vacating its art
    ]
    counts = {"A/Album1": 1, "B/Album2": 1, "Shared": 1}
    taken = _keys(
        "A/Album1/1.mp3",
        "B/Album2/2.mp3",
        "Shared/8.mp3",
        "A/Album1/cover.jpg",
        "B/Album2/cover.jpg",
        "Shared/cover.jpg",
    )
    identical = _identical({(3, "Shared/cover.jpg")})  # art 3 matches file 7's art
    rows = [
        _art(3, "A/Album1/cover.jpg"),
        _art(5, "B/Album2/cover.jpg"),
        _art(7, "Shared/cover.jpg"),
    ]

    result = plan_art(units, counts, rows, taken, identical)

    assert [u.file_id for u in result] == [3, 5, 7]  # input order
    by_id = {u.file_id: u for u in result}
    # The purged unit's step is unchanged: the original goes to the purge
    # mirror at its original relative path.
    purged = by_id[3]
    assert purged.status == "ok"
    assert purged.current == "A/Album1/cover.jpg"
    assert purged.proposed == "A/Album1/cover.jpg"
    assert len(purged.steps) == 1
    assert purged.steps[0].kind == MOVE
    assert purged.steps[0].params == {
        "src": "A/Album1/cover.jpg",
        "dst": "A/Album1/cover.jpg",
        "via": None,
        "created_dirs": [],
        "dst_root": "purge",
    }
    assert "purge" in purged.message
    # The sibling claims the same vacated destination with different bytes:
    # the plain name is free (file 7's art moves out), so it keeps it.
    sibling = by_id[5]
    assert sibling.status == "ok"
    assert sibling.current == "B/Album2/cover.jpg"
    assert sibling.proposed == "Shared/cover.jpg"
    assert len(sibling.steps) == 1
    assert sibling.steps[0].params["dst"] == "Shared/cover.jpg"
    assert sibling.steps[0].params["dst_root"] == "library"
    assert sibling.message == ""
    # The vacating art follows its folder's audio to its own destination.
    mover = by_id[7]
    assert mover.status == "ok"
    assert mover.proposed == "Z/cover.jpg"


def test_copy_one_taken_uses_copy_two() -> None:
    """When the plain destination and -copy-1 are both taken, the suffix
    skips to -copy-2 (C5)."""
    units, counts = _emptied_scenario()
    taken = _keys(
        "Old/Album/1 Intro.mp3",
        "Old/Album/2 Outro.mp3",
        "New/Album/cover.jpg",
        "New/Album/cover-copy-1.jpg",
    )

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], taken, _identical(set()))

    (unit,) = result
    assert unit.status == "renamed_copy"
    assert unit.proposed == "New/Album/cover-copy-2.jpg"


def test_two_art_rows_to_same_destination_suffix_by_file_id() -> None:
    """Two art rows from different emptied folders landing on the same
    destination: no byte-identity, the plain name is free — the lowest
    file_id keeps it (C5 keeper rule 3), the other is -copy-1."""
    units = [
        _unit(1, "ok", "A/Album1/1.mp3", "C/Shared/1.mp3"),
        _unit(2, "ok", "B/Album2/2.mp3", "C/Shared/2.mp3"),
    ]
    counts = {"A/Album1": 1, "B/Album2": 1}
    taken = _keys("A/Album1/1.mp3", "B/Album2/2.mp3", "A/Album1/cover.jpg", "B/Album2/cover.jpg")
    rows = [_art(2, "A/Album1/cover.jpg"), _art(5, "B/Album2/cover.jpg")]

    result = plan_art(units, counts, rows, taken, _identical(set()))

    assert [u.file_id for u in result] == [2, 5]  # input order
    by_id = {u.file_id: u for u in result}
    assert by_id[2].status == "ok"
    assert by_id[2].proposed == "C/Shared/cover.jpg"
    assert by_id[5].status == "renamed_copy"
    assert by_id[5].proposed == "C/Shared/cover-copy-1.jpg"


def test_case_only_audio_keeps_its_key_for_art_claim() -> None:
    """A case-only audio rename vacates nothing (it keeps its exFAT key): an
    art claiming that key is suffixed."""
    units = [
        _unit(1, "ok", "New/Album/COVER.jpg", "New/Album/cover.jpg"),  # case-only
        _unit(2, "ok", "Old/Album/1.mp3", "New/Album/1.mp3"),
    ]
    counts = {"Old/Album": 1, "New/Album": 1}
    taken = _keys("Old/Album/1.mp3", "New/Album/COVER.jpg", "Old/Album/cover.jpg")

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], taken, _identical(set()))

    (unit,) = result
    assert unit.status == "renamed_copy"
    assert unit.proposed == "New/Album/cover-copy-1.jpg"


def test_audio_vacated_key_allows_plain_claim() -> None:
    """An audio file currently sitting at the art's destination moves out in
    the batch: it vacates its key, so the art claims the plain name."""
    units = [
        _unit(3, "ok", "New/Album/cover.jpg", "Else/cover.jpg"),
        _unit(2, "ok", "Old/Album/1.mp3", "New/Album/1.mp3"),
    ]
    counts = {"Old/Album": 1, "New/Album": 1}
    taken = _keys("Old/Album/1.mp3", "New/Album/cover.jpg", "Old/Album/cover.jpg")

    result = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], taken, _identical(set()))

    (unit,) = result
    assert unit.status == "ok"
    assert unit.proposed == "New/Album/cover.jpg"


def test_art_vacates_its_own_key_for_other_art_claim() -> None:
    """Two art rows where one's destination is the other's current path:
    both move (both folders emptied), so each vacates its own key and both
    claim their plain destinations."""
    units = [
        _unit(1, "ok", "A/Album1/1.mp3", "B/Album2/1.mp3"),
        _unit(2, "ok", "B/Album2/2.mp3", "W/Out/2.mp3"),
    ]
    counts = {"A/Album1": 1, "B/Album2": 1}
    taken = _keys("A/Album1/1.mp3", "B/Album2/2.mp3", "A/Album1/cover.jpg", "B/Album2/cover.jpg")
    rows = [_art(10, "A/Album1/cover.jpg"), _art(11, "B/Album2/cover.jpg")]

    result = plan_art(units, counts, rows, taken, _identical(set()))

    by_id = {u.file_id: u for u in result}
    assert by_id[10].status == "ok"
    assert by_id[10].proposed == "B/Album2/cover.jpg"
    assert by_id[11].status == "ok"
    assert by_id[11].proposed == "W/Out/cover.jpg"


# --- robustness --------------------------------------------------------------


def test_missing_path_art_is_unsupported() -> None:
    """An art row with no recorded path cannot be planned; the last known
    path is echoed, like the pattern planner's unsupported units."""
    row = _art(10, None, last_path="Old/cover.jpg", status="missing")

    result = plan_art([], {}, [row], set(), _identical(set()))

    (unit,) = result
    assert unit.status == "unsupported"
    assert unit.current == "Old/cover.jpg"
    assert unit.proposed is None
    assert unit.steps == ()
    assert unit.message == "file has no recorded path; nothing to move"


def test_missing_path_and_last_path() -> None:
    row = _art(10, None, status="missing")

    result = plan_art([], {}, [row], set(), _identical(set()))

    (unit,) = result
    assert unit.status == "unsupported"
    assert unit.current == ""


def test_invalid_destination_too_long_is_invalid() -> None:
    """A destination that fails path validation (past the 400-char cap) is a
    per-row failure: the art stays (invalid), the rest of the batch plans."""
    deep = "Dest/" + "A" * 400
    units = [
        _unit(1, "ok", "A/B/1.mp3", f"{deep}/1.mp3"),
        _unit(2, "ok", "A/B/2.mp3", f"{deep}/2.mp3"),
        _unit(3, "ok", "A/B/3.mp3", f"{deep}/3.mp3"),
    ]
    counts = {"A/B": 3}

    result = plan_art(units, counts, [_art(10, "A/B/cover.jpg")], set(), _identical(set()))

    (unit,) = result
    assert unit.status == "invalid"
    assert unit.proposed is None
    assert unit.steps == ()
    assert "path too long" in unit.message


def test_identical_only_consulted_for_moving_art() -> None:
    """The byte-identity callback is only consulted for art that moves; a
    staying art never pays for a hash comparison."""
    units, counts = _emptied_scenario()
    counts = {"Old/Album": 2, "Kept/Album": 1}
    recorded: list[tuple[int, str]] = []

    def identical(row: FileRow, dest: str) -> bool:
        recorded.append((row.file_id, dest))
        return False

    taken = _keys(
        "Old/Album/1 Intro.mp3",
        "Old/Album/2 Outro.mp3",
        "Old/Album/cover.jpg",
        "Kept/Album/cover.jpg",
    )
    rows = [_art(10, "Old/Album/cover.jpg"), _art(20, "Kept/Album/cover.jpg")]

    result = plan_art(units, counts, rows, taken, identical)

    by_id = {u.file_id: u for u in result}
    assert by_id[10].status == "ok"
    assert by_id[20].status == "unchanged"
    assert recorded == [(10, "New/Album/cover.jpg")]


def test_empty_art_rows_give_empty_result() -> None:
    units, counts = _emptied_scenario()
    taken = _keys("Old/Album/1 Intro.mp3", "Old/Album/2 Outro.mp3")

    assert plan_art(units, counts, [], taken, _identical(set())) == []


def test_empty_audio_units_leave_art_in_audioless_folder() -> None:
    """No audio units at all and no audio in the folder: the art stays."""
    result = plan_art([], {}, [_art(10, "Empty/Album/cover.jpg")], set(), _identical(set()))

    (unit,) = result
    assert unit.status == "unchanged"
    assert unit.message == "no audio in this folder; nothing to follow"


def test_output_order_follows_input() -> None:
    """The result follows the input order, one unit per art row, whatever
    each row's outcome."""
    units, counts = _emptied_scenario()
    counts = {"Old/Album": 2, "Kept/Album": 1}
    taken = _keys("Old/Album/1 Intro.mp3", "Old/Album/2 Outro.mp3")
    rows = [_art(1, "Old/Album/cover.jpg"), _art(2, "Kept/Album/cover.jpg"), _art(3, "cover.jpg")]

    result = plan_art(units, counts, rows, taken, _identical(set()))

    assert [u.file_id for u in result] == [1, 2, 3]
    assert [u.status for u in result] == ["ok", "unchanged", "unchanged"]


def test_units_are_frozen() -> None:
    units, counts = _emptied_scenario()
    taken = _keys("Old/Album/1 Intro.mp3", "Old/Album/2 Outro.mp3")
    (unit,) = plan_art(units, counts, [_art(10, "Old/Album/cover.jpg")], taken, _identical(set()))

    with pytest.raises(FrozenInstanceError):
        unit.message = "nope"  # type: ignore[misc]
    assert isinstance(unit, PlannedUnit)


def test_deterministic_under_shuffled_input() -> None:
    """Shuffling the art rows changes the output order but not which file_id
    gets which status and destination (the C5 suffixer is a pure function
    of the claim multiset)."""
    units = [
        _unit(1, "ok", "A/Album1/1.mp3", "C/Shared/1.mp3"),
        _unit(2, "ok", "B/Album2/2.mp3", "C/Shared/2.mp3"),
    ]
    counts = {"A/Album1": 1, "B/Album2": 1}
    taken = _keys("A/Album1/1.mp3", "B/Album2/2.mp3", "A/Album1/cover.jpg", "B/Album2/cover.jpg")
    a1 = _art(2, "A/Album1/cover.jpg")
    a2 = _art(5, "B/Album2/cover.jpg")

    forward = plan_art(units, counts, [a1, a2], taken, _identical(set()))
    backward = plan_art(units, counts, [a2, a1], taken, _identical(set()))

    mapping = lambda units_: {u.file_id: (u.status, u.proposed) for u in units_}  # noqa: E731
    assert mapping(forward) == mapping(backward)
    assert {u.file_id for u in forward} == {u.file_id for u in backward}


def test_degenerate_moving_unit_without_proposed_is_ignored() -> None:
    """Defensive: a moving unit that lost its proposed path is not a leaver
    (it cannot be counted as audio leaving the folder) and vacates nothing."""
    units = [PlannedUnit(1, "ok", "F/A.mp3", None, (), "")]
    counts = {"F": 1}

    result = plan_art(units, counts, [_art(10, "F/cover.jpg")], set(), _identical(set()))

    (unit,) = result
    assert unit.status == "unchanged"
    assert unit.message == "the batch moves none of the folder's 1 audio"
