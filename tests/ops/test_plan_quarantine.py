"""Tests for the pure quarantine planner (cpc.2; QUARANTINE_PLAN.md D3/D4).

``plan_quarantine`` takes exact-hash duplicate groups
(:class:`QuarantineGroup`, the planner's view of
``db.dupes_query.DupGroup``), an optional per-group keeper choice, member
bitrates and the taken quarantine-side collision keys (``taken_keys``,
keyword-only), and produces one :class:`PlannedUnit` per non-keeper member:
a single move step mirroring the original path under the quarantine root
(``dst_root='quarantine'``, C5 ``-copy-N`` when the destination is taken).
Pure: no disk access, no DB writes — the route (cpc.3) supplies
``taken_keys`` and persists the units as a draft batch.
"""

from __future__ import annotations

import unicodedata

from organize_music import paths
from organize_music.db.files_repo import FileRow
from organize_music.ops.copy_suffix import with_copy
from organize_music.ops.plan_quarantine import (
    QuarantineGroup,
    plan_quarantine,
    quarantine_description,
)
from organize_music.ops.plan_types import MOVE

MB = 1_000_000

EMPTY: set[str] = set()


def _member(
    file_id: int,
    path: str | None,
    *,
    ext: str = "mp3",
    size: int = 1_000,
    audio_hash: str | None = "deadbeef",
    status: str = "present",
    last_path: str = "",
) -> FileRow:
    return FileRow(
        file_id=file_id,
        path=path,
        path_key=paths.path_key(path) if path is not None else None,
        last_path=last_path,
        status=status,
        kind="audio",
        size=size,
        mtime_ns=1,
        ext=ext,
        row_version=1,
        artist="Artist",
        album="Album",
        title="Track",
        track_number=1,
        audio_hash=audio_hash,
    )


def _group(
    members: tuple[FileRow, ...],
    *,
    hash_kind: str = "md5",
    audio_hash: str = "deadbeef",
) -> QuarantineGroup:
    sizes = [m.size for m in members]
    total = sum(sizes)
    return QuarantineGroup(
        hash_kind=hash_kind,
        audio_hash=audio_hash,
        copies=len(members),
        total_size=total,
        reclaimable=total - max(sizes),
        members=members,
    )


# --- the required cases (from the issue) ------------------------------------


def test_keeper_default_lossless_then_bitrate_then_size() -> None:
    """flac 30 MB / mp3 256 kbps 10 MB / mp3 128 kbps 5 MB -> keeper the flac."""
    members = (
        _member(1, "album/01.flac", ext="flac", size=30 * MB),
        _member(2, "album/01-256.mp3", size=10 * MB),
        _member(3, "album/01-128.mp3", size=5 * MB),
    )
    bitrates = {2: 256, 3: 128}  # the flac's bitrate is unknown (ranks 0)
    units = plan_quarantine([_group(members)], None, bitrates, taken_keys=EMPTY)

    # The flac is kept even without a known bitrate; units follow the
    # members' path_key order (01-128 < 01-256 < 01.flac), keeper excluded.
    assert [u.file_id for u in units] == [3, 2]
    for unit in units:
        assert unit.status == "ok"
        assert unit.current == unit.proposed  # mirrored: dst equals the path
        assert len(unit.steps) == 1
        step = unit.steps[0]
        assert step.kind == MOVE
        assert step.params["src"] == unit.current
        assert step.params["dst"] == unit.proposed
        assert step.params["dst_root"] == "quarantine"


def test_keeper_bitrate_beats_size_when_no_lossless() -> None:
    members = (
        _member(1, "b/256.mp3", size=5 * MB),
        _member(2, "b/128.mp3", size=10 * MB),
    )
    units = plan_quarantine([_group(members)], None, {1: 256, 2: 128}, taken_keys=EMPTY)

    # 256 kbps wins the keeper slot over the larger 128 kbps file.
    assert [u.file_id for u in units] == [2]
    assert units[0].status == "ok"
    assert units[0].current == "b/128.mp3"
    assert units[0].proposed == "b/128.mp3"


def test_keeper_full_tie_smallest_path_key_file_id() -> None:
    members = (
        _member(7, "z/x.mp3", size=1 * MB),
        _member(2, "a/x.mp3", size=1 * MB),
        _member(9, "a/y.mp3", size=1 * MB),
    )
    units = plan_quarantine([_group(members)], None, None, taken_keys=EMPTY)

    # Full tie (no lossless, no bitrates, equal sizes): the smallest
    # (path_key or '', file_id) keeps — 'a/x.mp3', file 2.
    assert [u.file_id for u in units] == [9, 7]
    for unit in units:
        assert unit.status == "ok"


def test_keeper_choice_honored() -> None:
    members = (
        _member(1, "album/01.flac", ext="flac", size=30 * MB),
        _member(2, "album/01-256.mp3", size=10 * MB),
        _member(3, "album/01-128.mp3", size=5 * MB),
    )
    units = plan_quarantine(
        [_group(members)], {("md5", "deadbeef"): 2}, {2: 256, 3: 128}, taken_keys=EMPTY
    )

    # The explicit choice beats the default rule (the flac would win it);
    # units follow the members' path_key order (01-128 < 01.flac).
    assert [u.file_id for u in units] == [3, 1]
    for unit in units:
        assert unit.status == "ok"


def test_keeper_not_a_member_marks_group_invalid() -> None:
    group_a = _group(
        (
            _member(1, "a/1.mp3", audio_hash="h1", size=10 * MB),
            _member(2, "a/2.mp3", audio_hash="h1", size=5 * MB),
        ),
        audio_hash="h1",
    )
    group_b = _group(
        (
            _member(3, "b/1.mp3", audio_hash="h2", size=10 * MB),
            _member(4, "b/2.mp3", audio_hash="h2", size=5 * MB),
        ),
        audio_hash="h2",
    )
    units = plan_quarantine([group_a, group_b], {("md5", "h1"): 99}, None, taken_keys=EMPTY)

    # Group A is not quarantined: every member is an invalid unit naming the
    # group and the bad id, with no steps. Group B is unaffected.
    assert [u.file_id for u in units] == [1, 2, 4]
    first, second, moving = units
    for unit in (first, second):
        assert unit.status == "invalid"
        assert unit.steps == ()
        assert unit.proposed is None
        assert "99" in unit.message
        assert "h1" in unit.message
    assert first.current == "a/1.mp3"
    assert second.current == "a/2.mp3"
    assert moving.status == "ok"
    assert moving.current == "b/2.mp3"
    assert moving.proposed == "b/2.mp3"


def test_taken_dst_gets_copy_suffix() -> None:
    members = (
        _member(1, "a/t.mp3", size=10 * MB),
        _member(2, "a/t2.mp3", size=5 * MB),
    )
    group = _group(members)

    one = plan_quarantine([group], None, None, taken_keys={paths.path_key("a/t2.mp3")})
    assert [u.file_id for u in one] == [2]
    assert one[0].status == "renamed_copy"
    assert one[0].proposed == "a/t2-copy-1.mp3"

    two = plan_quarantine(
        [group],
        None,
        None,
        taken_keys={paths.path_key("a/t2.mp3"), paths.path_key("a/t2-copy-1.mp3")},
    )
    assert two[0].status == "renamed_copy"
    # N is the lowest free integer (C5).
    assert two[0].proposed == "a/t2-copy-2.mp3"
    assert "renamed to a/t2-copy-2.mp3" in two[0].message


def test_step_params_full_five_keys() -> None:
    members = (
        _member(1, "a/t.mp3", size=10 * MB),
        _member(2, "a/t2.mp3", size=5 * MB),
    )
    unit = plan_quarantine([_group(members)], None, None, taken_keys=EMPTY)[0]
    step = unit.steps[0]
    assert step.kind == MOVE
    assert set(step.params) == {"src", "dst", "via", "created_dirs", "dst_root"}
    assert step.params["src"] == "a/t2.mp3"
    assert step.params["dst"] == "a/t2.mp3"
    assert step.params["via"] is None
    assert step.params["created_dirs"] == []
    assert step.params["dst_root"] == "quarantine"


def test_single_copy_group_produces_no_units() -> None:
    group = _group((_member(1, "a/solo.mp3", size=5 * MB),))
    assert plan_quarantine([group], None, None, taken_keys=EMPTY) == []


def test_result_follows_group_and_member_order() -> None:
    # Members passed in a shuffled order within each group.
    group_a = _group(
        (
            _member(10, "a/2.mp3", audio_hash="ga", size=1 * MB),
            _member(11, "a/1.mp3", audio_hash="ga", size=1 * MB),
            _member(12, "a/3.mp3", audio_hash="ga", size=1 * MB),
        ),
        audio_hash="ga",
    )
    group_b = _group(
        (
            _member(21, "b/9.mp3", audio_hash="gb", size=1 * MB),
            _member(22, "b/10.mp3", audio_hash="gb", size=1 * MB),
        ),
        audio_hash="gb",
    )
    units = plan_quarantine([group_a, group_b], None, None, taken_keys=EMPTY)

    # Groups in input order; members in path_key order, keeper excluded
    # (full ties keep 'a/1.mp3' and 'b/10.mp3').
    assert [u.file_id for u in units] == [10, 12, 21]
    again = plan_quarantine([group_a, group_b], None, None, taken_keys=EMPTY)
    assert units == again


def test_description_totals() -> None:
    group_1 = _group(
        (
            _member(1, "x/1.flac", ext="flac", audio_hash="d1", size=30 * MB),
            _member(2, "x/2.mp3", audio_hash="d1", size=10 * MB),
            _member(3, "x/3.mp3", audio_hash="d1", size=5 * MB),
        ),
        audio_hash="d1",
    )
    group_2 = _group(
        (
            _member(4, "y/1.mp3", audio_hash="d2", size=10 * MB),
            _member(5, "y/2.mp3", audio_hash="d2", size=5 * MB),
        ),
        audio_hash="d2",
    )
    units = plan_quarantine([group_1, group_2], None, None, taken_keys=EMPTY)
    desc = quarantine_description(units, [group_1, group_2])

    # 3 moving copies, 2 groups, 15 MB + 5 MB reclaimable.
    assert desc == "Quarantine 3 copies from 2 duplicate groups (reclaims 0.02 GB)"
    assert "3 copies" in desc
    assert "2 duplicate groups" in desc
    assert "0.02 GB" in desc


# --- edge cases --------------------------------------------------------------


def test_missing_path_member_is_unsupported() -> None:
    members = (
        _member(1, "a/1.mp3", size=10 * MB),
        _member(2, None, last_path="a/2.mp3", status="missing", size=5 * MB),
    )
    units = plan_quarantine([_group(members)], None, None, taken_keys=EMPTY)

    assert [u.file_id for u in units] == [2]
    unit = units[0]
    assert unit.status == "unsupported"
    assert unit.current == "a/2.mp3"
    assert unit.proposed is None
    assert unit.steps == ()


def test_existing_copy_suffix_chains() -> None:
    members = (
        _member(1, "a/x-copy-1.mp3", size=10 * MB),
        _member(2, "a/y-copy-2.mp3", size=5 * MB),
    )
    units = plan_quarantine(
        [_group(members)], None, None, taken_keys={paths.path_key("a/y-copy-2.mp3")}
    )

    assert units[0].file_id == 2
    assert units[0].status == "renamed_copy"
    assert units[0].proposed == with_copy("a/y-copy-2.mp3", 1)


def test_unicode_paths_collide_on_path_key() -> None:
    nfc = unicodedata.normalize("NFC", "a/e\u0301tude.mp3")
    nfd = unicodedata.normalize("NFD", "a/e\u0301tude.mp3")
    assert paths.path_key(nfc) == paths.path_key(nfd)
    group_a = _group(
        (
            _member(1, "a/big.mp3", audio_hash="u1", size=10 * MB),
            _member(2, nfc, audio_hash="u1", size=5 * MB),
        ),
        audio_hash="u1",
    )
    group_b = _group(
        (
            _member(3, "b/big.mp3", audio_hash="u2", size=10 * MB),
            _member(4, nfd, audio_hash="u2", size=5 * MB),
        ),
        audio_hash="u2",
    )
    units = plan_quarantine([group_a, group_b], None, None, taken_keys=EMPTY)

    # Both moving members claim the same exFAT key: the smaller file_id
    # keeps the plain name, the other is suffixed (C5).
    assert [u.file_id for u in units] == [2, 4]
    assert units[0].status == "ok"
    assert units[0].proposed == nfc
    assert units[1].status == "renamed_copy"
    assert units[1].proposed == with_copy(nfd, 1)
