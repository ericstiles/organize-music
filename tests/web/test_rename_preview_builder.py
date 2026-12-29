"""Tests for the pure rename-by-pattern preview builder (P4-6, part 1.1).

``build_preview`` composes the two pure planners — ``plan_pattern`` for the
selected audio rows and ``plan_art`` for the folders' art — into a single
frozen ``Preview`` that the route (P4-6) renders and persists. Pure: no
disk access, no DB writes, no web framework import.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from organize_music import paths
from organize_music.db.files_repo import FileRow
from organize_music.db.track_rows import TrackRow
from organize_music.models import MISSING, Field, FileRecord, Source, TrackMetadata
from organize_music.naming_vocab import DEFAULT_TEMPLATE, InvalidTemplate
from organize_music.ops.plan_types import PlannedUnit
from organize_music.web.rename_preview import Preview, build_preview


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
    kind: str = "audio",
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
        kind=kind,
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


def _art_row(file_id: int, path: str, ext: str = "jpg") -> FileRow:
    return _file_row(
        file_id, path, ext=ext, kind="art", artist=None, album=None, title=None, track_number=None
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


def _not_identical(row: FileRow, dest: str) -> bool:
    return False


def _preview(
    rows: list[TrackRow],
    template: str = DEFAULT_TEMPLATE,
    overrides: dict[int, str] | None = None,
    taken: set[str] | None = None,
    multi: frozenset[tuple[str, str]] = frozenset(),
    art_rows: list[FileRow] | None = None,
    folder_counts: dict[str, int] | None = None,
    identical: Callable[[FileRow, str], bool] | None = None,
) -> Preview:
    return build_preview(
        rows,
        template,
        overrides or {},
        taken or set(),
        multi,
        art_rows or [],
        folder_counts or {},
        identical or _not_identical,
    )


# --- the required cases (from the issue) ------------------------------------


def test_two_row_selection_plans_the_template_names() -> None:
    """A two-row selection plans the proposed names for the template."""
    t1 = _track(title="Learn To Fly", path="Old/x.mp3")
    t2 = _track(title="Another Song", path="Old/y.mp3", track=2)
    rows = [_row(1, t1), _row(2, t2)]
    taken = {paths.path_key("Old/x.mp3"), paths.path_key("Old/y.mp3")}

    preview = _preview(rows, taken=taken)

    assert [u.file_id for u in preview.units] == [1, 2]
    u1, u2 = preview.units
    assert u1.status == "ok"
    assert u1.current == "Old/x.mp3"
    assert u1.proposed == "Carbon_Leaf/Echo_Echo/01-Learn_To_Fly.mp3"
    assert u2.status == "ok"
    assert u2.current == "Old/y.mp3"
    assert u2.proposed == "Carbon_Leaf/Echo_Echo/02-Another_Song.mp3"


def test_two_rows_that_collide_give_one_ok_and_one_renamed_copy() -> None:
    """Two selected files rendering to one target: the higher bitrate keeps
    the plain name (status ok), the other is renamed_copy."""
    ta = _track(title="A", path="a/1.mp3", bitrate=128)
    tb = _track(title="B", path="b/2.mp3", bitrate=320)
    rows = [_row(1, ta), _row(2, tb)]
    overrides = {1: "c/T.mp3", 2: "c/T.mp3"}

    preview = _preview(rows, overrides=overrides)

    by_id = {u.file_id: u for u in preview.units}
    assert by_id[2].status == "ok"
    assert by_id[2].proposed == "c/T.mp3"
    assert by_id[1].status == "renamed_copy"
    assert by_id[1].proposed == "c/T-copy-1.mp3"


def test_moving_audio_makes_its_folders_art_follow() -> None:
    """When the batch leaves no audio in a folder, the folder's art unit
    follows its audio (a plan_art unit appears in the preview)."""
    t1 = _track(title="A", path="Album/01-A.mp3", bitrate=320)
    t2 = _track(title="B", path="Album/02-B.mp3", bitrate=128)
    rows = [_row(1, t1), _row(2, t2)]
    overrides = {1: "New/Album/01-A.mp3", 2: "New/Album/02-B.mp3"}
    taken = {paths.path_key("Album/01-A.mp3"), paths.path_key("Album/02-B.mp3")}
    art = [_art_row(9, "Album/cover.jpg")]
    folder_counts = {"Album": 2}

    preview = _preview(
        rows, overrides=overrides, taken=taken, art_rows=art, folder_counts=folder_counts
    )

    assert [u.file_id for u in preview.units] == [1, 2, 9]
    art_unit = preview.units[2]
    assert art_unit.status == "ok"
    assert art_unit.current == "Album/cover.jpg"
    assert art_unit.proposed == "New/Album/cover.jpg"
    assert len(art_unit.steps) == 1
    assert art_unit.steps[0].params["src"] == "Album/cover.jpg"
    assert art_unit.steps[0].params["dst"] == "New/Album/cover.jpg"


def test_counts_add_up_to_the_number_of_units() -> None:
    """A mixed batch: the status counts add up to the number of units, with
    all five statuses present."""
    t_missing = _track(title="M", path="m/x.mp3")
    t_changed = _track(title="C", path="c/x.mp3")
    t_bad = _track(title="B", path="b/x.mp3")
    t_same = _track(title="S", path="s/x.mp3")
    t_copy = _track(title="P", path="p/x.mp3")
    rows = [
        _row(1, t_missing, status="missing"),
        _row(2, t_changed, status="changed"),
        _row(3, t_bad),
        _row(4, t_same),
        _row(5, t_copy),
    ]
    taken = {paths.path_key("q/T.mp3")}
    overrides = {2: "d/x.mp3", 3: "../x.mp3", 4: "s/x.mp3", 5: "q/T.mp3"}
    # The art stays: the batch moves none of the folder's audio.
    art = [_art_row(9, "Album/cover.jpg")]
    folder_counts = {"Album": 2}

    preview = _preview(
        rows, overrides=overrides, taken=taken, art_rows=art, folder_counts=folder_counts
    )

    assert len(preview.units) == 6
    assert sum(preview.counts.values()) == len(preview.units)
    assert preview.counts == {
        "ok": 1,
        "unchanged": 2,
        "renamed_copy": 1,
        "invalid": 1,
        "unsupported": 1,
    }


@pytest.mark.parametrize("template", ["${nope}", "", "   ", "/abs", "a/../b"])
def test_invalid_template_raises(template: str) -> None:
    """An invalid template is a whole-request failure: InvalidTemplate
    propagates (the route maps it to 422 in part 3)."""
    with pytest.raises(InvalidTemplate):
        _preview([_row(1, _track())], template=template)


# --- shapes and ordering ------------------------------------------------------


def test_preview_is_frozen_and_units_are_planned_units() -> None:
    t1 = _track(title="A", path="a/1.mp3")
    t2 = _track(title="B", path="b/2.mp3")
    rows = [_row(1, t1), _row(2, t2)]
    art = [_art_row(9, "a/cover.jpg")]
    folder_counts = {"a": 1, "b": 1}

    preview = _preview(rows, art_rows=art, folder_counts=folder_counts)

    assert isinstance(preview, Preview)
    assert all(isinstance(u, PlannedUnit) for u in preview.units)
    with pytest.raises(FrozenInstanceError):
        preview.units = ()  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        preview.counts = {}  # type: ignore[misc]


def test_units_are_audio_then_art_in_order() -> None:
    """The audio units come first (selection order), the art units after
    (art rows order)."""
    t1 = _track(title="A", path="a/1.mp3", bitrate=320)
    t2 = _track(title="B", path="a/2.mp3", bitrate=128)
    rows = [_row(1, t1), _row(2, t2)]
    overrides = {1: "New/a/1.mp3", 2: "New/a/2.mp3"}
    taken = {paths.path_key("a/1.mp3"), paths.path_key("a/2.mp3")}
    art = [_art_row(9, "a/cover.jpg"), _art_row(10, "a/poster.jpg")]
    folder_counts = {"a": 2}

    preview = _preview(
        rows, overrides=overrides, taken=taken, art_rows=art, folder_counts=folder_counts
    )

    assert [u.file_id for u in preview.units] == [1, 2, 9, 10]
    assert preview.counts["ok"] == 4
