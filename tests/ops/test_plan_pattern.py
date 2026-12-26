"""Tests for the pure pattern planner (PLAN §12 phase 4, C5/C6; issue P4-2).

``plan_pattern`` turns a selection of :class:`TrackRow` plus a template,
per-file overrides, the library's taken collision keys and the multi-disc
album set into a list of :class:`PlannedUnit` for the preview. It is pure:
no disk access, no DB writes — the route (P4-6) persists the units as a
draft batch.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from organize_music import paths
from organize_music.db.files_repo import FileRow
from organize_music.db.track_rows import TrackRow
from organize_music.models import MISSING, Field, FileRecord, Source, TrackMetadata
from organize_music.naming_vocab import DEFAULT_TEMPLATE, InvalidTemplate
from organize_music.ops.plan_pattern import plan_pattern
from organize_music.ops.plan_types import MOVE, UNIT_STATUSES, PlannedUnit


def _track(
    artist="Carbon Leaf",
    album_artist=None,
    album="Echo Echo",
    title="Learn To Fly",
    track=1,
    disc=None,
    year=None,
    genre=None,
    ext="mp3",
    path="01 Learn To Fly.mp3",
    bitrate=None,
    raw_tags=None,
) -> TrackMetadata:
    record = FileRecord(path=Path(path), size=1, mtime_ns=1, ext=ext)

    def field(value) -> Field:
        return MISSING if value is None else Field(value=value, source=Source.TAG)

    return TrackMetadata(
        record=record,
        artist=field(artist),
        album_artist=field(album_artist),
        album=field(album),
        title=field(title),
        track_number=field(track),
        disc_number=field(disc),
        year=field(year),
        genre=field(genre),
        duration_seconds=None,
        bitrate_kbps=bitrate,
        error=None,
        raw_tags=raw_tags or {},
    )


def _file_row(
    file_id: int,
    path: str | None,
    status: str = "present",
    last_path: str = "",
    ext: str = "mp3",
    artist: str | int | None = "Carbon Leaf",
    album: str | int | None = "Echo Echo",
    title: str | int | None = "Learn To Fly",
    track_number: str | int | None = 1,
) -> FileRow:
    return FileRow(
        file_id=file_id,
        path=path,
        path_key=paths.path_key(path) if path else None,
        last_path=last_path,
        status=status,
        kind="audio",
        size=1000,
        mtime_ns=1,
        ext=ext,
        row_version=1,
        artist=artist,
        album=album,
        title=title,
        track_number=track_number,
        audio_hash=None,
    )


_UNSET = object()


def _row(
    file_id: int,
    track: TrackMetadata,
    *,
    status: str = "present",
    path: object = _UNSET,
    last_path: str = "",
    bitrate: int | None = None,
) -> TrackRow:
    if path is _UNSET:
        path = str(track.record.path)
    return TrackRow.from_file(
        _file_row(file_id, path, status=status, last_path=last_path, ext=track.record.ext),
        track,
        bitrate_kbps=bitrate,
    )


# --- constants -------------------------------------------------------------


def test_unit_statuses_constant() -> None:
    assert UNIT_STATUSES == {"ok", "unchanged", "renamed_copy", "invalid", "unsupported"}
    assert MOVE == "move"


# --- the required cases (from the issue) ------------------------------------


def test_default_template_two_disc_album() -> None:
    """The default pattern over a 2-disc album: the N4 '<disc>-<track>' prefix."""
    t1 = _track(
        track=1,
        disc=1,
        title="Intro",
        path="Old/1 Intro.mp3",
        raw_tags={"TPOS": "1/2"},
        bitrate=320,
    )
    t2 = _track(
        track=1,
        disc=2,
        title="Bonus",
        path="Old/2 Bonus.mp3",
        raw_tags={"TPOS": "2/2"},
        bitrate=256,
    )
    multi = frozenset({("carbon leaf", "echo echo")})
    rows = [_row(1, t1), _row(2, t2)]
    taken = {paths.path_key(str(t1.record.path)), paths.path_key(str(t2.record.path))}

    units = plan_pattern(rows, DEFAULT_TEMPLATE, {}, taken, multi)

    assert [u.file_id for u in units] == [1, 2]
    u1, u2 = units
    assert u1.status == "ok"
    assert u1.current == "Old/1 Intro.mp3"
    assert u1.proposed == "Carbon_Leaf/Echo_Echo/1-01-Intro.mp3"
    assert u2.status == "ok"
    assert u2.proposed == "Carbon_Leaf/Echo_Echo/2-01-Bonus.mp3"
    for u in units:
        assert len(u.steps) == 1
        step = u.steps[0]
        assert step.kind == MOVE
        assert step.params["src"] == u.current
        assert step.params["dst"] == u.proposed
        assert step.params["via"] is None
        assert u.message == ""


def test_swap_of_two_files_in_one_batch_is_allowed() -> None:
    """Two files swapping targets in one batch: each vacates its own key, so
    neither is suffixed."""
    ta = _track(title="A", path="a/x.mp3")
    tb = _track(title="B", path="b/y.mp3")
    rows = [_row(1, ta), _row(2, tb)]
    taken = {paths.path_key("a/x.mp3"), paths.path_key("b/y.mp3")}

    units = plan_pattern(rows, DEFAULT_TEMPLATE, {1: "b/y.mp3", 2: "a/x.mp3"}, taken, frozenset())

    u1, u2 = units
    assert u1.status == "ok"
    assert u1.proposed == "b/y.mp3"
    assert u2.status == "ok"
    assert u2.proposed == "a/x.mp3"
    assert u1.steps[0].params["dst"] == "b/y.mp3"
    assert u2.steps[0].params["dst"] == "a/x.mp3"


def test_collision_with_existing_unrelated_file_gives_renamed_copy() -> None:
    """A file whose target is taken by an unrelated (unchanged) file gets a
    -copy-N suffix and status renamed_copy."""
    ta = _track(title="A", path="a/x.mp3")
    tc = _track(title="C", path="c/z.mp3")
    rows = [_row(1, ta), _row(3, tc)]
    taken = {paths.path_key("a/x.mp3"), paths.path_key("c/z.mp3")}

    units = plan_pattern(rows, DEFAULT_TEMPLATE, {1: "c/z.mp3", 3: "c/z.mp3"}, taken, frozenset())

    u1, u3 = units
    assert u1.status == "renamed_copy"
    assert u1.proposed == "c/z-copy-1.mp3"
    assert u1.steps[0].params["dst"] == "c/z-copy-1.mp3"
    assert u3.status == "unchanged"
    assert u3.steps == ()


def test_override_parent_traversal_is_invalid() -> None:
    ta = _track(title="A", path="a/x.mp3")

    units = plan_pattern([_row(1, ta)], DEFAULT_TEMPLATE, {1: "../x.mp3"}, set(), frozenset())

    u = units[0]
    assert u.status == "invalid"
    assert u.proposed == "../x.mp3"
    assert u.steps == ()
    assert u.message


def test_case_only_change_sets_via() -> None:
    """A case-only rename keeps the plain target (its own key is already at
    the target) and its one step carries the intermediate ``via`` name."""
    ta = _track(title="A", path="a/X.mp3")
    taken = {paths.path_key("a/X.mp3")}  # the file's own current key

    units = plan_pattern([_row(1, ta)], DEFAULT_TEMPLATE, {1: "a/x.mp3"}, taken, frozenset())

    u = units[0]
    assert u.status == "ok"
    assert u.proposed == "a/x.mp3"
    params = u.steps[0].params
    assert params["src"] == "a/X.mp3"
    assert params["dst"] == "a/x.mp3"
    assert params["via"] == "a/.om-1.tmp"


def test_case_only_change_without_folder_sets_via() -> None:
    tb = _track(title="B", path="X.mp3")

    units = plan_pattern([_row(2, tb)], DEFAULT_TEMPLATE, {2: "x.mp3"}, set(), frozenset())

    assert units[0].steps[0].params["via"] == ".om-2.tmp"


def test_unchanged_file_produces_no_steps() -> None:
    """An override to the file's own current path: unchanged, no steps."""
    ta = _track(title="A", path="a/x.mp3")

    units = plan_pattern([_row(1, ta)], DEFAULT_TEMPLATE, {1: "a/x.mp3"}, set(), frozenset())

    u = units[0]
    assert u.status == "unchanged"
    assert u.current == "a/x.mp3"
    assert u.proposed == "a/x.mp3"
    assert u.steps == ()


def test_template_rendering_current_path_is_unchanged() -> None:
    """No override, and the template already renders the current path."""
    t = _track(path="Carbon_Leaf/Echo_Echo/01-Learn_To_Fly.mp3")

    units = plan_pattern([_row(7, t)], DEFAULT_TEMPLATE, {}, set(), frozenset())

    assert units[0].status == "unchanged"
    assert units[0].steps == ()


# --- the whole-request template check ---------------------------------------


@pytest.mark.parametrize("template", ["${nope}", "", "   ", "/abs", "a/../b"])
def test_invalid_template_raises(template: str) -> None:
    with pytest.raises(InvalidTemplate):
        plan_pattern([_row(1, _track())], template, {}, set(), frozenset())


# --- unsupported rows -------------------------------------------------------


def test_missing_row_is_unsupported() -> None:
    t = _track(path="a/x.mp3")
    row = _row(1, t, status="missing")

    units = plan_pattern([row], DEFAULT_TEMPLATE, {}, set(), frozenset())

    u = units[0]
    assert u.status == "unsupported"
    assert u.current == "a/x.mp3"
    assert u.proposed is None
    assert u.steps == ()
    assert u.message


def test_gone_row_unsupported_falls_back_to_last_path() -> None:
    t = _track(path="a/x.mp3")
    row = _row(1, t, status="gone", path=None, last_path="Old/x.mp3")

    units = plan_pattern([row], DEFAULT_TEMPLATE, {}, set(), frozenset())

    u = units[0]
    assert u.status == "unsupported"
    assert u.current == "Old/x.mp3"


def test_unsupported_row_with_no_paths_at_all() -> None:
    t = _track(path="a/x.mp3")
    row = _row(1, t, status="missing", path=None, last_path="")

    units = plan_pattern([row], DEFAULT_TEMPLATE, {}, set(), frozenset())

    assert units[0].current == ""


def test_present_row_without_path_is_unsupported() -> None:
    """Defensive: a present row that lost its path cannot be moved."""
    t = _track(path="a/x.mp3")
    row = _row(1, t, path=None, last_path="Old/x.mp3")

    units = plan_pattern([row], DEFAULT_TEMPLATE, {}, set(), frozenset())

    u = units[0]
    assert u.status == "unsupported"
    assert u.current == "Old/x.mp3"
    assert u.message


# --- changed rows are still planned -----------------------------------------


def test_changed_row_is_planned() -> None:
    """A 'changed' row (stale, disk differs) is planned; the move op re-checks
    the precondition at run time (plan C5: PRECONDITION_FAILED, retry)."""
    t = _track(title="A", path="a/x.mp3")
    row = _row(1, t, status="changed")

    units = plan_pattern([row], DEFAULT_TEMPLATE, {1: "b/x.mp3"}, set(), frozenset())

    assert units[0].status == "ok"
    assert units[0].proposed == "b/x.mp3"


# --- per-row render failures --------------------------------------------------


def test_render_empty_title_is_invalid() -> None:
    """A title that sanitises to nothing leaves an empty file name with a
    title-only template; the unit is invalid and the rest of the batch
    still plans. (With the default template the empty placeholder eats its
    adjacent '-', so '01.mp3' would still render — the failure needs the
    stem itself to be empty.)"""
    t = _track(title="...", path="a/x.mp3")
    tb = _track(title="B", path="b/y.mp3")
    rows = [_row(1, t), _row(2, tb)]

    units = plan_pattern(rows, "${title}.${ext}", {}, set(), frozenset())

    u1, u2 = units
    assert u1.status == "invalid"
    assert u1.proposed is None
    assert "empty file name" in u1.message
    assert u1.steps == ()
    assert u2.status == "ok"  # the batch continues around the failure


def test_render_path_too_long_is_invalid() -> None:
    """A template that renders past the 400-char total cap for one track is a
    per-row failure (invalid), not a request failure."""
    t = _track(album="B" * 130, path="a/x.mp3")
    template = "/".join(["${album}"] * 5)  # 5 x 120-char segments > 400

    units = plan_pattern([_row(1, t)], template, {}, set(), frozenset())

    u = units[0]
    assert u.status == "invalid"
    assert u.proposed is None
    assert "path too long" in u.message


# --- in-batch collisions ------------------------------------------------------


def test_batch_collision_highest_bitrate_keeps() -> None:
    """Two selected files rendering to one target: the higher bitrate keeps
    the plain name (status ok), the other is renamed_copy."""
    ta = _track(title="A", path="a/1.mp3", bitrate=128)
    tb = _track(title="B", path="b/2.mp3", bitrate=320)
    rows = [_row(1, ta), _row(2, tb)]

    units = plan_pattern(rows, DEFAULT_TEMPLATE, {1: "c/T.mp3", 2: "c/T.mp3"}, set(), frozenset())

    by_id = {u.file_id: u for u in units}
    assert by_id[2].status == "ok"
    assert by_id[2].proposed == "c/T.mp3"
    assert by_id[1].status == "renamed_copy"
    assert by_id[1].proposed == "c/T-copy-1.mp3"


def test_bitrate_tie_goes_to_lowest_file_id() -> None:
    ta = _track(title="A", path="a/1.mp3", bitrate=256)
    tb = _track(title="B", path="b/2.mp3", bitrate=256)
    rows = [_row(5, ta), _row(2, tb)]

    units = plan_pattern(rows, DEFAULT_TEMPLATE, {5: "c/T.mp3", 2: "c/T.mp3"}, set(), frozenset())

    by_id = {u.file_id: u for u in units}
    assert by_id[2].status == "ok"
    assert by_id[5].status == "renamed_copy"
    assert by_id[5].proposed == "c/T-copy-1.mp3"


def test_none_bitrate_loses_to_real_bitrate() -> None:
    ta = _track(title="A", path="a/1.mp3", bitrate=None)
    tb = _track(title="B", path="b/2.mp3", bitrate=128)
    rows = [_row(1, ta), _row(2, tb)]

    units = plan_pattern(rows, DEFAULT_TEMPLATE, {1: "c/T.mp3", 2: "c/T.mp3"}, set(), frozenset())

    by_id = {u.file_id: u for u in units}
    assert by_id[2].status == "ok"
    assert by_id[1].status == "renamed_copy"


def test_explicit_row_bitrate_overrides_metadata() -> None:
    """The row's explicit bitrate (e.g. read from the files table) is what the
    C5 keeper ranking uses, not the metadata's value."""
    ta = _track(title="A", path="a/1.mp3", bitrate=128)
    tb = _track(title="B", path="b/2.mp3", bitrate=320)
    rows = [_row(1, ta, bitrate=320), _row(2, tb)]  # 320 vs 320 -> lowest id

    units = plan_pattern(rows, DEFAULT_TEMPLATE, {1: "c/T.mp3", 2: "c/T.mp3"}, set(), frozenset())

    by_id = {u.file_id: u for u in units}
    assert by_id[1].status == "ok"
    assert by_id[2].status == "renamed_copy"


def test_copy_one_already_taken_uses_copy_two() -> None:
    """When the plain target and -copy-1 are both taken, the suffix skips to
    -copy-2."""
    ta = _track(title="A", path="a/1.mp3")
    taken = {paths.path_key("c/T.mp3"), paths.path_key("c/T-copy-1.mp3")}

    units = plan_pattern([_row(1, ta)], DEFAULT_TEMPLATE, {1: "c/T.mp3"}, taken, frozenset())

    u = units[0]
    assert u.status == "renamed_copy"
    assert u.proposed == "c/T-copy-2.mp3"


def test_renamed_copy_message() -> None:
    ta = _track(title="A", path="a/1.mp3")
    taken = {paths.path_key("c/T.mp3")}

    units = plan_pattern([_row(1, ta)], DEFAULT_TEMPLATE, {1: "c/T.mp3"}, taken, frozenset())

    assert units[0].message == "target already taken; renamed to c/T-copy-1.mp3"


def test_case_only_unit_keeps_even_when_its_key_is_taken() -> None:
    """A case-only rename's key is taken by the file itself, so it is never
    suffixed (its claim counts as already-there for the collision policy)."""
    ta = _track(title="A", path="a/X.mp3")
    tb = _track(title="B", path="z/q.mp3")
    rows = [_row(1, ta), _row(2, tb)]
    taken = {paths.path_key("a/X.mp3"), paths.path_key("z/q.mp3")}

    units = plan_pattern(rows, DEFAULT_TEMPLATE, {1: "a/x.mp3", 2: "a/x.mp3"}, taken, frozenset())

    by_id = {u.file_id: u for u in units}
    assert by_id[1].status == "ok"
    assert by_id[1].proposed == "a/x.mp3"
    assert by_id[2].status == "renamed_copy"
    assert by_id[2].proposed == "a/x-copy-1.mp3"


# --- invalid overrides --------------------------------------------------------


def test_override_absolute_path_is_invalid() -> None:
    ta = _track(title="A", path="a/x.mp3")

    units = plan_pattern([_row(1, ta)], DEFAULT_TEMPLATE, {1: "/abs/x.mp3"}, set(), frozenset())

    u = units[0]
    assert u.status == "invalid"
    assert u.proposed == "/abs/x.mp3"
    assert u.steps == ()
    assert u.message


def test_override_empty_string_is_invalid() -> None:
    ta = _track(title="A", path="a/x.mp3")

    units = plan_pattern([_row(1, ta)], DEFAULT_TEMPLATE, {1: ""}, set(), frozenset())

    u = units[0]
    assert u.status == "invalid"
    assert u.proposed == ""
    assert "empty path" in u.message


# --- shapes and ordering ------------------------------------------------------


def test_empty_rows_give_empty_result() -> None:
    assert plan_pattern([], DEFAULT_TEMPLATE, {}, set(), frozenset()) == []


def test_output_order_follows_input_and_all_rows_are_planned() -> None:
    t_missing = _track(title="M", path="m/x.mp3")
    t_changed = _track(title="C", path="c/x.mp3")
    t_bad = _track(title="B", path="b/x.mp3")
    t_same = _track(title="S", path="s/x.mp3")
    t_copy = _track(title="P", path="p/x.mp3")
    t_case = _track(title="K", path="k/X.mp3")
    rows = [
        _row(1, t_missing, status="missing"),
        _row(2, t_changed, status="changed"),
        _row(3, t_bad),
        _row(4, t_same),
        _row(5, t_copy),
        _row(6, t_case),
    ]
    taken = {paths.path_key("q/T.mp3")}
    overrides = {2: "d/x.mp3", 3: "../x.mp3", 4: "s/x.mp3", 5: "q/T.mp3", 6: "k/x.mp3"}

    units = plan_pattern(rows, DEFAULT_TEMPLATE, overrides, taken, frozenset())

    assert [u.file_id for u in units] == [1, 2, 3, 4, 5, 6]
    assert [u.status for u in units] == [
        "unsupported",
        "ok",
        "invalid",
        "unchanged",
        "renamed_copy",
        "ok",
    ]
    assert units[5].steps[0].params["via"] is not None  # case-only
    assert units[1].steps[0].params["via"] is None  # plain move


def test_overrides_for_unselected_files_are_ignored() -> None:
    ta = _track(title="A", path="a/x.mp3")

    units = plan_pattern([_row(1, ta)], DEFAULT_TEMPLATE, {99: "z.mp3"}, set(), frozenset())

    assert [u.file_id for u in units] == [1]
    assert len(units) == 1


def test_units_are_frozen() -> None:
    ta = _track(title="A", path="a/x.mp3")
    units = plan_pattern([_row(1, ta)], DEFAULT_TEMPLATE, {1: "b/x.mp3"}, set(), frozenset())
    with pytest.raises(FrozenInstanceError):
        units[0].message = "nope"  # type: ignore[misc]
    assert isinstance(units[0], PlannedUnit)
