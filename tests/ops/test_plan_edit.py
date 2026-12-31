"""Tests for the pure edit planner (PLAN §9.3 screen 4, Q-8; issue P5-5).

``plan_edit`` turns 'set <field> to <value> on these files' into per-file
planned units: a retag step (the original parks in the purge folder,
PLAN §6.9) plus, for a row the template already organises, a move step that
re-applies the pattern to the edited value. Pure: no disk access, no DB
writes — the route (P5-7) passes the taken collision keys and persists the
units as a draft batch.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from organize_music import paths
from organize_music.db.files_repo import FileRow
from organize_music.db.track_rows import TrackRow
from organize_music.models import MISSING, Field, FileRecord, Source, TrackMetadata
from organize_music.naming import sanitize
from organize_music.ops.copy_suffix import with_copy
from organize_music.ops.plan_edit import EDITABLE, RETAG, plan_edit
from organize_music.ops.plan_types import MOVE

# A simple template: the row is 'organised' when its path equals this render.
TEMPLATE = "${artist}/${album}/${title}.${ext}"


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


def _plan(rows, field, value, template=TEMPLATE, taken=None, purge=None, multi=None):
    return plan_edit(
        rows,
        field,
        value,
        template,
        taken or set(),
        purge or set(),
        multi or frozenset(),
    )


def _organised(**kw) -> TrackRow:
    """A row whose path equals the template's render (already organised).

    The components are sanitised the way ``render_path`` renders them, so
    'Carbon Leaf' becomes the ``Carbon_Leaf`` folder.
    """
    track = _track(**kw)
    path = "/".join(
        [sanitize(track.artist.value), sanitize(track.album.value)]
        + [f"{sanitize(track.title.value)}.mp3"]
    )
    return _row(1, track, path=path)


# --- the required cases (from the issue) ------------------------------------


def test_wma_row_is_unsupported() -> None:
    row = _row(1, _track(ext="wma", path="Old/a.wma"))

    units = _plan([row], "artist", "New Leaf")

    unit = units[0]
    assert unit.status == "unsupported"
    assert unit.steps == ()
    assert unit.proposed is None
    assert unit.current == "Old/a.wma"


def test_same_value_is_unchanged() -> None:
    row = _organised()

    units = _plan([row], "artist", "Carbon Leaf")

    unit = units[0]
    assert unit.status == "unchanged"
    assert unit.steps == ()
    assert unit.proposed == unit.current


def test_organised_file_with_repath_retags_then_moves() -> None:
    row = _organised(title="Learn To Fly")

    units = _plan([row], "artist", "New Leaf")

    unit = units[0]
    assert unit.status == "ok"
    assert [step.kind for step in unit.steps] == [RETAG, MOVE]
    retag = unit.steps[0].params
    assert retag["before"] == {"artist": "Carbon Leaf"}
    assert retag["after"] == {"artist": "New Leaf"}
    assert retag["parked"] == unit.current  # the purge folder mirrors the path
    move = unit.steps[1].params
    assert move["src"] == unit.current
    assert move["dst"] == "New_Leaf/Echo_Echo/Learn_To_Fly.mp3"
    assert unit.proposed == move["dst"]


def test_unorganised_file_with_repath_retags_only() -> None:
    row = _row(1, _track(path="Rogue/Learn To Fly.mp3"))

    units = _plan([row], "artist", "New Leaf")

    unit = units[0]
    assert unit.status == "ok"
    assert [step.kind for step in unit.steps] == [RETAG]
    assert unit.proposed == unit.current


def test_new_path_collision_becomes_renamed_copy() -> None:
    row = _organised()
    dest = "New_Leaf/Echo_Echo/Learn_To_Fly.mp3"
    taken = {paths.path_key(dest)}

    units = _plan([row], "artist", "New Leaf", taken=taken)

    unit = units[0]
    assert unit.status == "renamed_copy"
    move = unit.steps[1].params
    assert move["dst"] == with_copy(dest, 1)
    assert unit.proposed == move["dst"]
    assert "target already taken" in unit.message


def test_purge_path_already_taken_gets_copy_suffix() -> None:
    row = _organised()
    current = row.path
    assert current is not None
    purge = {paths.path_key(current)}

    units = _plan([row], "artist", "New Leaf", purge=purge)

    unit = units[0]
    parked = unit.steps[0].params["parked"]
    assert parked == with_copy(current, 1)


def test_invalid_field_raises() -> None:
    row = _organised()
    with pytest.raises(ValueError, match="not editable"):
        _plan([row], "bitrate", 320, template=None)


# --- value validation (whole-request ValueError) ----------------------------


def test_editable_is_the_eight_fields() -> None:
    assert EDITABLE == (
        "artist",
        "album_artist",
        "album",
        "title",
        "track_number",
        "disc_number",
        "year",
        "genre",
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("artist", 123),
        ("title", "x" * 256),
        ("album", "a\x01b"),
        ("genre", "a\x7fb"),
    ],
)
def test_invalid_value_raises(field: str, value: object) -> None:
    row = _organised()
    with pytest.raises(ValueError):
        _plan([row], field, value, template=None)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("track_number", "3"),
        ("track_number", True),
        ("track_number", 0),
        ("track_number", 100),
        ("disc_number", 0),
        ("year", 1899),
        ("year", 2101),
        ("year", "2001"),
    ],
)
def test_int_field_values_outside_the_contract_raise(field: str, value: object) -> None:
    row = _organised()
    with pytest.raises(ValueError):
        _plan([row], field, value, template=None)


@pytest.mark.parametrize("field", EDITABLE)
def test_none_value_is_always_valid(field: str) -> None:
    row = _organised()
    units = _plan([row], field, None, template=None)
    assert units[0].status in {"ok", "unchanged"}


@pytest.mark.parametrize("template", ["${bogus}", "", "/abs", "../up"])
def test_invalid_repath_template_raises(template: str) -> None:
    row = _organised()
    with pytest.raises(ValueError):
        _plan([row], "artist", "New Leaf", template=template)


# --- unchanged semantics ------------------------------------------------------


def test_fractional_track_number_equals_its_number() -> None:
    row = _row(1, _track(track="3/12", path="Old/a.mp3"))

    units = _plan([row], "track_number", 3, template=None)

    assert units[0].status == "unchanged"


def test_fractional_track_number_with_a_different_number_is_a_change() -> None:
    row = _row(1, _track(track="3/12", path="Old/a.mp3"))

    units = _plan([row], "track_number", 4, template=None)

    assert units[0].status == "ok"
    assert units[0].steps[0].params["after"] == {"track_number": 4}


def test_unparsable_track_number_is_a_change() -> None:
    row = _row(1, _track(track="abc", path="Old/a.mp3"))

    units = _plan([row], "track_number", 3, template=None)

    assert units[0].status == "ok"
    assert units[0].steps[0].params["before"] == {"track_number": "abc"}


def test_text_equality_ignores_surrounding_space_only() -> None:
    row = _row(1, _track(title="Learn To Fly ", path="Old/a.mp3"))

    units = _plan([row], "title", "Learn To Fly", template=None)

    assert units[0].status == "unchanged"


def test_case_difference_is_a_change() -> None:
    row = _row(1, _track(title="Learn To Fly", path="Old/a.mp3"))

    units = _plan([row], "title", "learn to fly", template=None)

    assert units[0].status == "ok"


def test_clearing_an_absent_field_is_unchanged() -> None:
    row = _row(1, _track(genre=None, path="Old/a.mp3"))

    units = _plan([row], "genre", None, template=None)

    assert units[0].status == "unchanged"


def test_clearing_a_set_field_is_a_retag() -> None:
    row = _row(1, _track(title="Learn To Fly", path="Old/a.mp3"))

    units = _plan([row], "title", None, template=None)

    unit = units[0]
    assert unit.status == "ok"
    assert unit.steps[0].params["after"] == {"title": None}


# --- the retag step -----------------------------------------------------------


def test_retag_step_parks_the_original_at_the_same_relative_path() -> None:
    row = _row(1, _track(path="Artist/Album/01-a.mp3"))

    unit = _plan([row], "artist", "Other", template=None)[0]

    parked = unit.steps[0].params["parked"]
    assert parked == "Artist/Album/01-a.mp3"


def test_two_taken_purge_names_take_copy_two() -> None:
    row = _row(1, _track(path="Artist/Album/01-a.mp3"))
    current = row.path
    assert current is not None
    purge = {paths.path_key(current), paths.path_key(with_copy(current, 1))}

    unit = _plan([row], "artist", "Other", template=None, purge=purge)[0]

    assert unit.steps[0].params["parked"] == with_copy(current, 2)


def test_suffixed_parking_is_reported_in_the_message() -> None:
    row = _row(1, _track(path="Artist/Album/01-a.mp3"))
    current = row.path
    assert current is not None

    unit = _plan([row], "artist", "Other", template=None, purge={paths.path_key(current)})[0]

    assert with_copy(current, 1) in unit.message


# --- the move step -------------------------------------------------------------


def test_repath_of_a_field_absent_from_the_template_moves_nowhere() -> None:
    row = _organised(genre="Pop")  # ${genre} is not in TEMPLATE

    unit = _plan([row], "genre", "Rock")[0]

    assert unit.status == "ok"
    assert [step.kind for step in unit.steps] == [RETAG]
    assert unit.proposed == unit.current


def test_case_only_repath_keeps_the_name_and_sets_via() -> None:
    row = _organised()
    current = row.path
    assert current is not None
    taken = {paths.path_key(current)}  # the file's own key

    unit = _plan([row], "artist", "carbon leaf", taken=taken)[0]

    assert unit.status == "ok"
    move = unit.steps[1].params
    assert move["dst"].casefold() == current.casefold()
    assert move["dst"] != current
    assert move["via"] is not None


def test_two_rows_rendering_to_the_same_path_c5_keeps_the_better_source() -> None:
    a = _row(
        1,
        _track(artist="Old One", album="Shared", title="Same", path="Old_One/Shared/Same.mp3"),
        bitrate=320,
    )
    b = _row(
        2,
        _track(artist="Old Two", album="Shared", title="Same", path="Old_Two/Shared/Same.mp3"),
        bitrate=256,
    )

    units = _plan([a, b], "artist", "New Shared", taken=set())

    dest = "New_Shared/Shared/Same.mp3"
    statuses = {u.file_id: u.status for u in units}
    assert statuses == {1: "ok", 2: "renamed_copy"}  # the 320 kbps claim keeps the plain name
    by_id = {u.file_id: u for u in units}
    assert by_id[1].steps[1].params["dst"] == dest
    assert by_id[2].steps[1].params["dst"] == with_copy(dest, 1)


def test_destination_occupied_by_an_unchanged_file_gets_suffix() -> None:
    template = "${genre}/${album}/${title}.${ext}"
    a = _row(1, _track(artist="A", genre="X", album="Alb", title="T", path="X/Alb/T.mp3"))
    b = _row(2, _track(artist="B", genre="Y", album="Alb", title="T", path="Y/Alb/T.mp3"))
    taken = {paths.path_key(a.path), paths.path_key(b.path)}

    units = _plan([a, b], "genre", "Y", template=template, taken=taken)

    # b already has genre 'Y': unchanged, and its file stays at Y/Alb/T.mp3.
    assert units[1].status == "unchanged"
    # a renders to b's current path: the file really there keeps the name (C5),
    # so a's move is suffixed.
    assert units[0].status == "renamed_copy"
    assert units[0].steps[1].params["dst"] == with_copy("Y/Alb/T.mp3", 1)


# --- failures that stay units ----------------------------------------------------


def test_render_failure_of_the_current_row_is_not_organised() -> None:
    # "${title}.${ext}" cannot render a row whose title sanitises to nothing
    # ('.mp3' has no stem), so the row is not organised: retag only.
    row = _row(1, _track(title="...", path="Old/a.mp3"))

    unit = _plan([row], "title", "New Title", template="${title}.${ext}")[0]

    assert unit.status == "ok"
    assert [step.kind for step in unit.steps] == [RETAG]


def test_organised_row_the_template_cannot_render_with_the_new_value_is_invalid() -> None:
    template = "${artist}/${album}/${genre}/${title}.${ext}"
    a93, b93, g93 = "a" * 93, "b" * 93, "g" * 93
    title = "t" * 114  # the current render is exactly 400 chars long
    current = f"{a93}/{b93}/{g93}/{title}.mp3"
    assert len(current) == 400
    row = _row(1, _track(artist=a93, album=b93, genre=g93, title=title, path=current))

    unit = _plan([row], "title", "x" * 200, template=template)[0]

    assert unit.status == "invalid"
    assert unit.steps == ()
    assert unit.proposed is None
    assert "render" in unit.message


# --- shapes and order -------------------------------------------------------------


def test_empty_selection_plans_nothing() -> None:
    assert _plan([], "artist", "New Leaf") == []


def test_all_unchanged_selection_plans_nothing_and_claims_nothing() -> None:
    rows = [_organised(title=t) for t in ("A", "B")]

    units = _plan(rows, "artist", "Carbon Leaf")

    assert [u.status for u in units] == ["unchanged", "unchanged"]
    assert all(u.steps == () for u in units)


def test_result_follows_input_order_and_is_deterministic() -> None:
    rows = [_row(i, _track(title=f"T{i}", path=f"Old/{i}.mp3")) for i in range(1, 4)]
    first = _plan(rows, "artist", "New Leaf")
    second = _plan(rows, "artist", "New Leaf")
    assert [u.file_id for u in first] == [1, 2, 3]
    assert first == second


def test_retag_only_unit_carries_current_as_proposed() -> None:
    row = _row(1, _track(path="Old/a.mp3"))

    unit = _plan([row], "artist", "New Leaf", template=None)[0]

    assert unit.current == "Old/a.mp3"
    assert unit.proposed == "Old/a.mp3"
    assert unit.message == ""


def test_gone_row_is_unsupported() -> None:
    row = _row(1, _track(ext="mp3", path="Old/a.mp3"), path=None, last_path="Old/a.mp3")

    unit = _plan([row], "artist", "New Leaf")[0]

    assert unit.status == "unsupported"
    assert unit.current == "Old/a.mp3"
    assert unit.proposed is None
