"""Tests for the Phase 4 naming vocabulary (plan C6): placeholders, N1-N5."""

from pathlib import Path

import pytest

from organize_music import paths
from organize_music.models import MISSING, Field, FileRecord, Source, TrackMetadata
from organize_music.naming_vocab import (
    DEFAULT_TEMPLATE,
    PLACEHOLDERS,
    InvalidTemplate,
    _placeholder_value,
    album_key,
    number_prefix,
    render_path,
    totals,
    validate_template,
)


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
        bitrate_kbps=None,
        error=None,
        raw_tags=raw_tags or {},
    )


def _album_keys(*tracks: TrackMetadata) -> frozenset[tuple[str, str]]:
    return frozenset(album_key(t) for t in tracks)


# ---------------------------------------------------------------- constants


def test_default_template():
    assert DEFAULT_TEMPLATE == "${artist}/${album}/${track}-${title}.${ext}"


def test_placeholders_constant():
    assert PLACEHOLDERS == {
        "artist",
        "album_artist",
        "album",
        "title",
        "genre",
        "track",
        "disc",
        "year",
        "ext",
        "dir",
        "stem",
    }


# --------------------------------------------------------- validate_template


def test_validate_template_default_ok():
    validate_template(DEFAULT_TEMPLATE)  # no raise


def test_validate_template_unknown_placeholder():
    for template in ("${nope}", "${artist}/${nope}"):
        with pytest.raises(InvalidTemplate, match="unknown placeholder"):
            validate_template(template)


def test_validate_template_empty():
    for template in ("", "   "):
        with pytest.raises(InvalidTemplate, match="empty"):
            validate_template(template)


def test_validate_template_non_string():
    with pytest.raises(InvalidTemplate, match="empty"):
        validate_template(None)  # type: ignore[arg-type]


def test_validate_template_absolute():
    with pytest.raises(InvalidTemplate, match="absolute"):
        validate_template("/x/${title}.mp3")


def test_validate_template_parent_traversal():
    for template in ("${artist}/../x.mp3", "../x.mp3"):
        with pytest.raises(InvalidTemplate, match=r"\.\."):
            validate_template(template)


# ----------------------------------------------------------------- album_key


def test_album_key_prefers_album_artist():
    t = _track(artist="Feat Artist", album_artist="Main Artist", album="A")
    assert album_key(t) == ("main artist", "a")


def test_album_key_falls_back_to_artist():
    assert album_key(_track(album_artist=None, album="A")) == ("carbon leaf", "a")


def test_album_key_casefolded():
    assert album_key(_track(artist="AC/DC", album="Back In Black")) == (
        "ac/dc",
        "back in black",
    )


def test_album_key_missing():
    t = _track(artist=None, album_artist=None, album=None)
    assert album_key(t) == ("", "")


# -------------------------------------------------------------------- totals


def test_totals_from_slash_forms():
    assert totals({"tracknumber": "3/12", "discnumber": "1/2"}) == (12, 2)


def test_totals_from_m4a_tuple_forms():
    assert totals({"trkn": "(3, 12)", "disk": "(1, 2)"}) == (12, 2)


def test_totals_single_numbers_have_no_totals():
    assert totals({"tracknumber": "3", "discnumber": "1"}) == (None, None)


def test_totals_missing_or_junk():
    assert totals({}) == (None, None)
    assert totals({"tracknumber": "abc", "discnumber": "nope"}) == (None, None)


def test_totals_zero_total_is_none():
    assert totals({"tracknumber": "3/0"}) == (None, None)


def test_totals_first_present_key_wins():
    assert totals({"tracknumber": "3", "trkn": "(3, 12)"}) == (None, None)


# -------------------------------------------------------------- number_prefix


def test_n1_track_number_min_two_digits():
    assert number_prefix(_track(track=1), False, None, None) == "01"
    assert number_prefix(_track(track=12), False, None, None) == "12"


def test_n1_three_digits_when_number_is_at_least_100():
    assert number_prefix(_track(track=100), False, None, None) == "100"
    assert number_prefix(_track(track=101), False, None, 120) == "101"


def test_n1_three_digits_when_track_total_is_at_least_100():
    assert number_prefix(_track(track=5), False, 100, None) == "005"
    assert number_prefix(_track(track=1), False, 100, None) == "001"


def test_n2_no_track_number_means_no_prefix():
    assert number_prefix(_track(track=None, disc=2), True, None, 2) == ""


def test_n4_multi_disc_prefix():
    assert number_prefix(_track(track=1, disc=1), True, None, None) == "1-01"
    # A disc with one song still shows its track.
    assert number_prefix(_track(track=1, disc=2), True, None, 2) == "2-01"


def test_n4_two_digit_disc_when_disc_total_is_at_least_10():
    assert number_prefix(_track(track=1, disc=1), True, None, 12) == "01-01"


def test_n5_single_disc_is_track_only():
    assert number_prefix(_track(track=1, disc=1), False, None, None) == "01"


def test_n5_multi_disc_but_disc_missing_or_zero():
    assert number_prefix(_track(track=1, disc=None), True, None, 2) == "01"
    assert number_prefix(_track(track=1, disc=0), True, None, 2) == "01"


def test_number_prefix_parses_string_values():
    t = _track()
    track_str = Field(value="07", source=Source.FILENAME)
    t = TrackMetadata(
        record=t.record,
        artist=t.artist,
        album_artist=t.album_artist,
        album=t.album,
        title=t.title,
        track_number=track_str,
        disc_number=Field(value="2/3", source=Source.TAG),
        year=t.year,
        genre=t.genre,
        duration_seconds=None,
        bitrate_kbps=None,
        error=None,
    )
    assert number_prefix(t, True, None, None) == "2-07"


def test_number_prefix_junk_string_is_no_number():
    t = _track()
    t = TrackMetadata(
        record=t.record,
        artist=t.artist,
        album_artist=t.album_artist,
        album=t.album,
        title=t.title,
        track_number=Field(value="abc", source=Source.FILENAME),
        disc_number=t.disc_number,
        year=t.year,
        genre=t.genre,
        duration_seconds=None,
        bitrate_kbps=None,
        error=None,
    )
    assert number_prefix(t, True, 12, 2) == ""


# ---------------------------------------------------------------- render_path


def test_render_default_template():
    result = render_path(DEFAULT_TEMPLATE, _track(track=1), "a/01.mp3", frozenset())
    assert result == "Carbon_Leaf/Echo_Echo/01-Learn_To_Fly.mp3"


def test_render_missing_artist_becomes_unknown_artist():
    result = render_path(DEFAULT_TEMPLATE, _track(artist=None), "a.mp3", frozenset())
    assert result == "Unknown_Artist/Echo_Echo/01-Learn_To_Fly.mp3"


def test_render_missing_album_becomes_unknown_album():
    result = render_path(DEFAULT_TEMPLATE, _track(album=None), "a.mp3", frozenset())
    assert result == "Carbon_Leaf/Unknown_Album/01-Learn_To_Fly.mp3"


def test_render_album_artist_falls_back_to_artist():
    template = "${album_artist}/${title}.${ext}"
    both = _track(artist="A", album_artist="B")
    fallback = _track(artist="A", album_artist=None)
    assert render_path(template, both, "a.mp3", frozenset()) == "B/Learn_To_Fly.mp3"
    assert render_path(template, fallback, "a.mp3", frozenset()) == "A/Learn_To_Fly.mp3"


def test_render_slash_in_tag_value_becomes_underscore():
    result = render_path(DEFAULT_TEMPLATE, _track(artist="AC/DC"), "a.mp3", frozenset())
    assert result == "AC_DC/Echo_Echo/01-Learn_To_Fly.mp3"


def test_render_empty_track_eats_separator():
    result = render_path(DEFAULT_TEMPLATE, _track(track=None), "a.mp3", frozenset())
    assert result == "Carbon_Leaf/Echo_Echo/Learn_To_Fly.mp3"


def test_render_no_track_on_multi_disc_album():
    t = _track(track=None, disc=2, title="Bonus")
    result = render_path(DEFAULT_TEMPLATE, t, "a.mp3", _album_keys(t))
    assert result == "Carbon_Leaf/Echo_Echo/Bonus.mp3"


def test_render_disc_two_with_one_song():
    t = _track(track=1, disc=2, title="Bonus")
    result = render_path(DEFAULT_TEMPLATE, t, "a.mp3", _album_keys(t))
    assert result == "Carbon_Leaf/Echo_Echo/2-01-Bonus.mp3"


def test_render_pads_track_when_track_total_at_least_100():
    t = _track(track=5, raw_tags={"tracknumber": "5/100"})
    result = render_path(DEFAULT_TEMPLATE, t, "a.mp3", frozenset())
    assert result == "Carbon_Leaf/Echo_Echo/005-Learn_To_Fly.mp3"


def test_render_pads_track_with_m4a_tuple_totals():
    t = _track(track=3, raw_tags={"trkn": "(3, 120)"})
    result = render_path(DEFAULT_TEMPLATE, t, "a.mp3", frozenset())
    assert result == "Carbon_Leaf/Echo_Echo/003-Learn_To_Fly.mp3"


def test_render_pads_disc_when_disc_total_at_least_10():
    tags = {"tracknumber": "7/12", "discnumber": "1/12"}
    t = _track(track=7, disc=1, title="Bonus", raw_tags=tags)
    result = render_path(DEFAULT_TEMPLATE, t, "a.mp3", _album_keys(t))
    assert result == "Carbon_Leaf/Echo_Echo/01-07-Bonus.mp3"


def test_render_without_totals_keeps_two_digit_track():
    result = render_path(DEFAULT_TEMPLATE, _track(track=5), "a.mp3", frozenset())
    assert result == "Carbon_Leaf/Echo_Echo/05-Learn_To_Fly.mp3"


def test_render_multi_disc_lookup_is_casefolded():
    t = _track(artist="AC/DC", album="Back In Black", track=1, disc=2)
    result = render_path(DEFAULT_TEMPLATE, t, "a.mp3", _album_keys(t))
    assert result == "AC_DC/Back_In_Black/2-01-Learn_To_Fly.mp3"


def test_render_title_capped_at_120_with_extension_kept():
    t = _track(title="T" * 130)
    result = render_path(DEFAULT_TEMPLATE, t, "a.mp3", frozenset())
    last = result.split("/")[-1]
    assert len(last) == 120
    assert last.endswith(".mp3")


def test_render_long_folder_capped_at_120():
    t = _track(album="A" * 130)
    result = render_path(DEFAULT_TEMPLATE, t, "a.mp3", frozenset())
    assert len(result.split("/")[1]) == 120


def test_render_whole_path_capped_at_400():
    t = _track(
        artist="A" * 120,
        album_artist="B" * 120,
        album="C" * 120,
        genre="D" * 120,
        title="T" * 120,
    )
    template = "${artist}/${album_artist}/${album}/${genre}/${title}.${ext}"
    with pytest.raises(InvalidTemplate, match="too long"):
        render_path(template, t, "a.mp3", frozenset())


def test_render_dir_and_stem_from_current_rel():
    template = "${dir}/${stem}.${ext}"
    t = _track()
    assert render_path(template, t, "My Folder/01 Song.mp3", frozenset()) == "My_Folder/01_Song.mp3"


def test_render_dir_of_root_file_is_empty():
    template = "${dir}/${stem}.${ext}"
    assert render_path(template, _track(), "x.mp3", frozenset()) == "x.mp3"


def test_render_disc_placeholder():
    template = "${disc}-${title}.${ext}"
    assert (
        render_path(template, _track(disc=2, track=1), "a.mp3", frozenset()) == "2-Learn_To_Fly.mp3"
    )
    assert render_path(template, _track(disc=None, track=1), "a.mp3", frozenset()) == (
        "Learn_To_Fly.mp3"
    )


def test_render_year_placeholder():
    t = _track(year=1999)
    assert (
        render_path("${year}-${title}.${ext}", t, "a.mp3", frozenset()) == "1999-Learn_To_Fly.mp3"
    )
    assert (
        render_path("${year}-${title}.${ext}", _track(), "a.mp3", frozenset()) == "Learn_To_Fly.mp3"
    )


def test_render_ext_is_lower_cased():
    t = _track(ext="MP3")
    assert render_path("${title}.${ext}", t, "a.MP3", frozenset()) == "Learn_To_Fly.mp3"


def test_render_interior_empty_segment_dropped():
    t = _track(genre=None)
    assert (
        render_path("${artist}/${genre}/${album}/x.mp3", t, "a.mp3", frozenset())
        == "Carbon_Leaf/Echo_Echo/x.mp3"
    )


def test_render_constant_template():
    assert render_path("Fixed/Folder/x.mp3", _track(), "a.mp3", frozenset()) == "Fixed/Folder/x.mp3"


def test_render_no_extension_final_segment():
    assert (
        render_path("${title}-${genre}", _track(genre=None), "a.mp3", frozenset()) == "Learn_To_Fly"
    )


def test_render_trailing_literal_dot_drops_empty_ext():
    assert render_path("${title}.", _track(title="abc"), "a.mp3", frozenset()) == "abc"


def test_render_huge_extension_is_rejected():
    t = _track(ext="E" * 130)
    with pytest.raises(InvalidTemplate, match="segment too long"):
        render_path("${title}.${ext}", t, "a.mp3", frozenset())


def test_render_unknown_placeholder_raises():
    with pytest.raises(InvalidTemplate, match="unknown placeholder"):
        render_path("${nope}/${title}.${ext}", _track(), "a.mp3", frozenset())


def test_render_leading_empty_segment_dropped():
    # A leading '/' left by an empty genre is an empty folder, dropped: the
    # result stays relative and valid.
    t = _track(genre=None)
    assert render_path("${genre}/${title}.${ext}", t, "a.mp3", frozenset()) == "Learn_To_Fly.mp3"


def test_render_empty_result_raises():
    t = _track(genre=None, track=None, title=None)
    with pytest.raises(InvalidTemplate):
        render_path("${genre}", t, "a.mp3", frozenset())


def test_render_empty_final_name_raises():
    t = _track(title=None)
    with pytest.raises(InvalidTemplate, match="empty file name"):
        render_path("${artist}/${album}/${title}.${ext}", t, "a.mp3", frozenset())
    # No track AND no title: the swallowed separator leaves '.mp3' — no stem.
    t = _track(track=None, title=None)
    with pytest.raises(InvalidTemplate, match="empty file name"):
        render_path(DEFAULT_TEMPLATE, t, "a.mp3", frozenset())


def test_render_whitespace_only_title_is_missing():
    # A title that sanitises to nothing behaves like a missing one.
    t = _track(title="   ", track=1)
    assert render_path("${track}-${title}.${ext}", t, "a.mp3", frozenset()) == "01.mp3"


def test_render_dots_in_title_are_not_an_extension():
    t = _track(title="a.b", track=1)
    assert render_path("${track}-${title}.${ext}", t, "a.mp3", frozenset()) == "01-a.b.mp3"


def test_render_result_passes_validate_relative():
    t = _track(artist="AC/DC", title='has "quotes" & <angles>', track=1, disc=2)
    result = render_path(DEFAULT_TEMPLATE, t, "a.mp3", _album_keys(t))
    assert paths.validate_relative(result) is not None


# --------------------------------------------------------- whitebox helpers


def test_placeholder_value_disc_forms():
    t = _track()
    assert _placeholder_value(_track(disc=2), "disc", "a.mp3", False) == "2"
    assert _placeholder_value(_track(disc=0), "disc", "a.mp3", False) == ""
    assert _placeholder_value(t, "disc", "a.mp3", False) == ""


def test_placeholder_value_dir_and_stem():
    t = _track()
    assert _placeholder_value(t, "dir", "My Folder/01 Song.mp3", False) == "My Folder"
    assert _placeholder_value(t, "dir", "01 Song.mp3", False) == ""
    assert _placeholder_value(t, "stem", "My Folder/01 Song.mp3", False) == "01 Song"


def test_placeholder_value_unknown_name_raises():
    with pytest.raises(InvalidTemplate, match="unknown placeholder"):
        _placeholder_value(_track(), "nope", "a.mp3", False)


def test_placeholder_value_track_uses_totals():
    t = _track(track=5, raw_tags={"tracknumber": "5/100"})
    assert _placeholder_value(t, "track", "a.mp3", False) == "005"
    tags = {"tracknumber": "7/12", "discnumber": "1/12"}
    t = _track(track=7, disc=1, raw_tags=tags)
    assert _placeholder_value(t, "track", "a.mp3", True) == "01-07"
    assert _placeholder_value(_track(track=5), "track", "a.mp3", False) == "05"
