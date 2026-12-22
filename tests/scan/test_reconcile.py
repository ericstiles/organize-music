"""Tests for the pure reconcile diff (PLAN §7, issue organize_music-6tj.6).

``diff`` compares a stat-only walk (:class:`~organize_music.scan.reconcile.DiskEntry`)
against the ``files`` rows (:class:`~organize_music.db.files_repo.FileRow`) and
returns the :class:`~organize_music.scan.reconcile.Action` list the ``scan`` job
applies: ``unchanged``, ``changed``, ``missing``, ``returned``,
``moved_externally`` and ``discovered``. It is pure: no DB writes, no I/O (audio
hashes are injected through ``hashes_for``).

The output has a stable order (row-backed actions by ``file_id``, then
``discovered`` by path), so multi-action tests compare order-insensitive
signatures; a dedicated test pins the determinism of the full list.
"""

from organize_music.db.files_repo import FileRow
from organize_music.paths import path_key
from organize_music.scan.dedupe import PATH_KEY_TAKEN, DroppedEntry
from organize_music.scan.reconcile import (
    ART_EXTS,
    AUDIO_EXTS,
    Action,
    DiskEntry,
    classify_kind,
    diff,
)


def make_entry(
    path: str, *, size: int = 1024, mtime_ns: int = 1_700, kind: str = "audio"
) -> DiskEntry:
    return DiskEntry(path=path, size=size, mtime_ns=mtime_ns, kind=kind)


def make_row(
    file_id: int,
    path: str | None,
    *,
    status: str = "present",
    kind: str = "audio",
    size: int = 1024,
    mtime_ns: int = 1_700,
    audio_hash: str | None = None,
) -> FileRow:
    pk = path_key(path) if path is not None else None
    return FileRow(
        file_id=file_id,
        path=path,
        path_key=pk,
        last_path=path or "",
        status=status,
        kind=kind,
        size=size,
        mtime_ns=mtime_ns,
        ext="mp3",
        row_version=1,
        artist=None,
        album=None,
        title=None,
        track_number=None,
        audio_hash=audio_hash,
    )


def sig(actions: list[Action]) -> list[tuple[str, int | None]]:
    """Order-insensitive signature: sorted (kind, file_id) pairs."""
    return sorted((a.kind, a.file_id) for a in actions)


# --------------------------------------------------------------------------
# classify_kind
# --------------------------------------------------------------------------


def test_classify_kind_audio() -> None:
    for ext in AUDIO_EXTS:
        assert classify_kind(ext) == "audio"


def test_classify_kind_art() -> None:
    assert ART_EXTS == frozenset({"jpg", "jpeg", "png", "gif", "bmp", "webp"})
    for ext in ART_EXTS:
        assert classify_kind(ext) == "art"


def test_classify_kind_not_indexed() -> None:
    assert classify_kind("txt") is None
    assert classify_kind("md") is None
    assert classify_kind("") is None


# --------------------------------------------------------------------------
# unchanged / changed
# --------------------------------------------------------------------------


def test_unchanged_same_key_size_mtime() -> None:
    disk = [make_entry("a/b.mp3", size=100, mtime_ns=5)]
    rows = [make_row(1, "a/b.mp3", size=100, mtime_ns=5)]
    assert diff(disk, rows) == [Action("unchanged", 1, disk[0])]


def test_changed_size_differs() -> None:
    disk = [make_entry("a/b.mp3", size=200, mtime_ns=5)]
    rows = [make_row(1, "a/b.mp3", size=100, mtime_ns=5)]
    assert diff(disk, rows) == [Action("changed", 1, disk[0])]


def test_changed_mtime_differs() -> None:
    disk = [make_entry("a/b.mp3", size=100, mtime_ns=9)]
    rows = [make_row(1, "a/b.mp3", size=100, mtime_ns=5)]
    assert diff(disk, rows) == [Action("changed", 1, disk[0])]


# --------------------------------------------------------------------------
# missing
# --------------------------------------------------------------------------


def test_missing_present_row_absent() -> None:
    assert diff([], [make_row(1, "a/b.mp3")]) == [Action("missing", 1, None)]


def test_missing_changed_row_absent() -> None:
    assert diff([], [make_row(1, "a/b.mp3", status="changed")]) == [Action("missing", 1, None)]


def test_already_missing_row_absent_no_action() -> None:
    assert diff([], [make_row(1, "a/b.mp3", status="missing")]) == []


# --------------------------------------------------------------------------
# returned
# --------------------------------------------------------------------------


def test_returned_missing_row_reappears_same_size() -> None:
    disk = [make_entry("a/b.mp3", size=100, mtime_ns=999)]
    rows = [make_row(1, "a/b.mp3", status="missing", size=100, mtime_ns=5)]
    assert diff(disk, rows) == [Action("returned", 1, disk[0])]


def test_missing_row_reappears_different_size_is_changed() -> None:
    disk = [make_entry("a/b.mp3", size=200, mtime_ns=999)]
    rows = [make_row(1, "a/b.mp3", status="missing", size=100, mtime_ns=5)]
    assert diff(disk, rows) == [Action("changed", 1, disk[0])]


# --------------------------------------------------------------------------
# moved_externally
# --------------------------------------------------------------------------


def test_moved_externally_single_missing_candidate() -> None:
    disk = [make_entry("new/place.mp3", size=100)]
    rows = [make_row(1, "old/place.mp3", status="missing", size=100)]
    assert diff(disk, rows) == [Action("moved_externally", 1, disk[0])]


def test_moved_externally_vanishing_row() -> None:
    # A present row that vanished is a candidate; the unmatched entry of the
    # same size moves onto it, so the row takes exactly one action
    # (moved_externally), not both moved_externally and missing.
    disk = [make_entry("new/place.mp3", size=100)]
    rows = [make_row(1, "old/place.mp3", status="present", size=100)]
    assert diff(disk, rows) == [Action("moved_externally", 1, disk[0])]


def test_cross_kind_single_candidate_is_discovered() -> None:
    # A file moved externally keeps its name, hence its extension and kind, so
    # a size-only single-candidate match must never cross kinds
    # (organize_music-thv): the entry is discovered and the row missing.
    disk = [make_entry("new/cover.jpg", size=100, kind="art")]
    rows = [make_row(1, "old/a.mp3", status="present", size=100, kind="audio")]
    actions = diff(disk, rows)
    assert sig(actions) == [("discovered", None), ("missing", 1)]
    discovered = [a for a in actions if a.kind == "discovered"][0]
    assert discovered.entry == disk[0]

    # Reverse: an audio entry against a single vanished art row.
    disk = [make_entry("new/a.mp3", size=100, kind="audio")]
    rows = [make_row(1, "old/cover.jpg", status="present", size=100, kind="art")]
    actions = diff(disk, rows)
    assert sig(actions) == [("discovered", None), ("missing", 1)]
    discovered = [a for a in actions if a.kind == "discovered"][0]
    assert discovered.entry == disk[0]


def test_two_same_size_candidates_without_hashes_is_discovered() -> None:
    disk = [make_entry("new/place.mp3", size=100)]
    rows = [
        make_row(1, "a/one.mp3", status="present", size=100),
        make_row(2, "b/two.mp3", status="present", size=100),
    ]
    actions = diff(disk, rows)
    # No guessing: the entry is discovered; both vanishing rows are missing.
    assert sig(actions) == [("discovered", None), ("missing", 1), ("missing", 2)]
    discovered = [a for a in actions if a.kind == "discovered"][0]
    assert discovered.entry == disk[0]


def test_two_same_size_candidates_with_hash_picks_the_match() -> None:
    disk = [make_entry("new/place.mp3", size=100)]
    rows = [
        make_row(1, "a/one.mp3", status="present", size=100, audio_hash="H1"),
        make_row(2, "b/two.mp3", status="present", size=100, audio_hash="H2"),
    ]

    def hashes_for(e: DiskEntry) -> str | None:
        return "H2"

    actions = diff(disk, rows, hashes_for=hashes_for)
    # Row 2 is the hash match (moved); row 1 is vanishing (missing).
    assert sig(actions) == [("missing", 1), ("moved_externally", 2)]
    moved = [a for a in actions if a.kind == "moved_externally"][0]
    assert moved.entry == disk[0]


def test_two_same_size_candidates_hash_matches_none() -> None:
    disk = [make_entry("new/place.mp3", size=100)]
    rows = [
        make_row(1, "a/one.mp3", status="present", size=100, audio_hash="H1"),
        make_row(2, "b/two.mp3", status="present", size=100, audio_hash="H2"),
    ]

    def hashes_for(e: DiskEntry) -> str | None:
        return "NOPE"

    actions = diff(disk, rows, hashes_for=hashes_for)
    assert sig(actions) == [("discovered", None), ("missing", 1), ("missing", 2)]


def test_two_same_size_candidates_hash_is_none() -> None:
    disk = [make_entry("new/place.mp3", size=100)]
    rows = [
        make_row(1, "a/one.mp3", status="present", size=100, audio_hash="H1"),
        make_row(2, "b/two.mp3", status="present", size=100, audio_hash="H2"),
    ]

    def hashes_for(e: DiskEntry) -> str | None:
        return None

    actions = diff(disk, rows, hashes_for=hashes_for)
    assert sig(actions) == [("discovered", None), ("missing", 1), ("missing", 2)]


def test_two_same_size_candidates_hash_matches_multiple() -> None:
    disk = [make_entry("new/place.mp3", size=100)]
    rows = [
        make_row(1, "a/one.mp3", status="present", size=100, audio_hash="SAME"),
        make_row(2, "b/two.mp3", status="present", size=100, audio_hash="SAME"),
    ]

    def hashes_for(e: DiskEntry) -> str | None:
        return "SAME"

    actions = diff(disk, rows, hashes_for=hashes_for)
    assert sig(actions) == [("discovered", None), ("missing", 1), ("missing", 2)]


def test_discovered_entry_no_size_candidate() -> None:
    disk = [make_entry("brand/new.mp3", size=100)]
    rows = [make_row(1, "other/x.mp3", size=1024)]
    actions = diff(disk, rows)
    # The entry's size matches no row -> discovered; the row vanished -> missing.
    assert sig(actions) == [("discovered", None), ("missing", 1)]
    discovered = [a for a in actions if a.kind == "discovered"][0]
    assert discovered.entry == disk[0]


# --------------------------------------------------------------------------
# path_key (case-only differences)
# --------------------------------------------------------------------------


def test_case_only_path_difference_is_same_key() -> None:
    # 'A/B.mp3' and 'a/b.mp3' share a path_key, so they pair (unchanged), not
    # missing + discovered.
    disk = [make_entry("A/B.mp3", size=100, mtime_ns=5)]
    rows = [make_row(1, "a/b.mp3", size=100, mtime_ns=5)]
    assert diff(disk, rows) == [Action("unchanged", 1, disk[0])]


# --------------------------------------------------------------------------
# shared path_key: case / Unicode variants (organize_music-mph)
# --------------------------------------------------------------------------


def test_diff_case_variant_entries_single_discovered() -> None:
    # Two distinct files that casefold to one path_key yield exactly one
    # discovered action (the sort-order first twin) and one dropped entry;
    # no row or entry takes two actions.
    disk = [
        make_entry("z/A.mp3", size=100, mtime_ns=5),
        make_entry("z/a.mp3", size=250, mtime_ns=9),
    ]
    dropped: list[DroppedEntry] = []
    actions = diff(disk, [], dropped=dropped)
    assert [a.kind for a in actions] == ["discovered"]
    assert actions[0].entry == disk[0]  # 'z/A.mp3' sorts before 'z/a.mp3'
    assert [d.entry for d in dropped] == [disk[1]]
    assert all(d.reason == PATH_KEY_TAKEN for d in dropped)


def test_diff_case_variant_entries_with_row() -> None:
    # A row at 'z/A.mp3' while both twins are on disk: the row takes at most
    # one action, driven by its own file, and never by the twin's data.
    disk = [
        make_entry("z/A.mp3", size=100, mtime_ns=5),
        make_entry("z/a.mp3", size=250, mtime_ns=9),
    ]
    rows = [make_row(1, "z/A.mp3", size=100, mtime_ns=5)]
    dropped: list[DroppedEntry] = []
    actions = diff(disk, rows, dropped=dropped)
    assert len(actions) == 1
    assert actions[0].file_id == 1
    assert actions[0].kind == "unchanged"
    assert actions[0].entry == disk[0]  # the row's own file
    assert [d.entry for d in dropped] == [disk[1]]


def test_diff_case_variant_row_on_later_twin_wins_pairing() -> None:
    # The row is at 'z/a.mp3' (later in sort order): the entry that exactly
    # matches the row's path wins the pairing, not the sort-order first twin
    # (a different file) — the shape that corrupted the row before the fix.
    disk = [
        make_entry("z/A.mp3", size=250, mtime_ns=9),
        make_entry("z/a.mp3", size=100, mtime_ns=5),
    ]
    rows = [make_row(1, "z/a.mp3", size=100, mtime_ns=5)]
    dropped: list[DroppedEntry] = []
    actions = diff(disk, rows, dropped=dropped)
    assert len(actions) == 1
    assert actions[0].file_id == 1
    assert actions[0].kind == "unchanged"
    assert actions[0].entry == disk[1]  # the row's own file, 'z/a.mp3'
    assert [d.entry for d in dropped] == [disk[0]]


def test_diff_nfc_nfd_variant_entries_single_discovered() -> None:
    # Composed and decomposed 'e-acute' share a path_key (the NFC axis):
    # one discovered, one dropped — pinning the normalisation axis, not
    # only case.
    composed = "z/titled-\u00e9.mp3"
    decomposed = "z/titled-e\u0301.mp3"
    assert path_key(composed) == path_key(decomposed)
    disk = [
        make_entry(composed, size=100, mtime_ns=5),
        make_entry(decomposed, size=250, mtime_ns=9),
    ]
    dropped: list[DroppedEntry] = []
    actions = diff(disk, [], dropped=dropped)
    assert [a.kind for a in actions] == ["discovered"]
    # 'e' (U+0065) sorts before 'é' (U+00E9): the decomposed twin is kept.
    assert actions[0].entry == disk[1]
    assert [d.entry for d in dropped] == [disk[0]]


def test_diff_single_entry_per_key_drops_nothing() -> None:
    # One entry per key (a case-only rename of the row's file) is normal
    # pairing: unchanged, and nothing is dropped.
    disk = [make_entry("z/A.mp3", size=100, mtime_ns=5)]
    rows = [make_row(1, "z/a.mp3", size=100, mtime_ns=5)]
    dropped: list[DroppedEntry] = []
    actions = diff(disk, rows, dropped=dropped)
    assert actions == [Action("unchanged", 1, disk[0])]
    assert dropped == []


def test_diff_shared_key_without_dropped_param() -> None:
    # Without the dropped out-parameter the collapse is still applied (the
    # one-action-per-row invariant holds for every caller); the twin is
    # simply not surfaced.
    disk = [
        make_entry("z/A.mp3", size=100, mtime_ns=5),
        make_entry("z/a.mp3", size=250, mtime_ns=9),
    ]
    actions = diff(disk, [])
    assert [a.kind for a in actions] == ["discovered"]
    assert actions[0].entry == disk[0]


# --------------------------------------------------------------------------
# shared path_key twin tie-break (organize_music-k9y)
# --------------------------------------------------------------------------


def test_twin_case_rename_keeps_row_file() -> None:
    # A row at 'z/a.mp3' (size 100, mtime 5) with two on-disk twins that
    # casefold to the same key: 'z/a.MP3' is the row's own file (same size and
    # mtime), 'z/A.mp3' is an unrelated file. The sort-first twin ('z/A.mp3')
    # must not win the pairing: the row pairs with its own file and the
    # unrelated twin is dropped.
    row = make_row(1, "z/a.mp3", size=100, mtime_ns=5)
    row_file = make_entry("z/a.MP3", size=100, mtime_ns=5)  # the row's file
    twin = make_entry("z/A.mp3", size=250, mtime_ns=9)  # an unrelated file
    disk = [row_file, twin]
    dropped: list[DroppedEntry] = []
    actions = diff(disk, [row], dropped=dropped)
    assert len(actions) == 1
    assert actions[0].file_id == 1
    assert actions[0].kind == "unchanged"
    assert actions[0].entry == row_file
    assert [d.entry for d in dropped] == [twin]
    assert all(d.reason == PATH_KEY_TAKEN for d in dropped)


def test_twin_external_move_keeps_moved_file() -> None:
    # Row 7 at 'old/Song.mp3' (size 300) moved externally to 'new/song.mp3';
    # an unrelated 'new/Song.mp3' (size 50) shares the key. The sort-first twin
    # ('new/Song.mp3') must not win: the moved file is kept so row 7 takes
    # moved_externally, and the unrelated twin is dropped (row 7 is not
    # 'missing', the twin is not 'discovered').
    row = make_row(7, "old/Song.mp3", size=300, kind="audio", status="present")
    moved = make_entry("new/song.mp3", size=300, mtime_ns=5, kind="audio")
    twin = make_entry("new/Song.mp3", size=50, mtime_ns=9, kind="audio")
    disk = [moved, twin]
    dropped: list[DroppedEntry] = []
    actions = diff(disk, [row], dropped=dropped)
    assert sig(actions) == [("moved_externally", 7)]
    moved_action = [a for a in actions if a.kind == "moved_externally"][0]
    assert moved_action.entry == moved
    assert [d.entry for d in dropped] == [twin]
    assert all(d.reason == PATH_KEY_TAKEN for d in dropped)


def test_twin_no_row_no_candidate_keeps_sort_order() -> None:
    # No row and no moved_externally candidate for the key: the tie-break
    # falls back to path-sorted order, as before (no behavioural change).
    disk = [
        make_entry("z/A.mp3", size=100, mtime_ns=5),
        make_entry("z/a.mp3", size=250, mtime_ns=9),
    ]
    dropped: list[DroppedEntry] = []
    actions = diff(disk, [], dropped=dropped)
    assert [a.kind for a in actions] == ["discovered"]
    assert actions[0].entry == disk[0]  # 'z/A.mp3' sorts first
    assert [d.entry for d in dropped] == [disk[1]]


def test_twin_several_match_row_falls_back_to_sort_order() -> None:
    # Several twins match the row equally (same size and mtime): the pairing
    # is ambiguous, so the tie-break falls back to path-sorted order (no
    # guessing).
    row = make_row(1, "z/a.mp3", size=100, mtime_ns=5)
    first = make_entry("z/A.mp3", size=100, mtime_ns=5)
    second = make_entry("z/a.MP3", size=100, mtime_ns=5)
    disk = [first, second]
    dropped: list[DroppedEntry] = []
    actions = diff(disk, [row], dropped=dropped)
    assert len(actions) == 1
    assert actions[0].file_id == 1
    assert actions[0].entry == first  # sort-order fallback, no guessing
    assert [d.entry for d in dropped] == [second]


# --------------------------------------------------------------------------
# determinism / invariants
# --------------------------------------------------------------------------


def test_output_deterministic_regardless_of_input_order() -> None:
    disk = [
        make_entry("d4.mp3", size=10, mtime_ns=1),
        make_entry("d1.mp3", size=20, mtime_ns=2),
        make_entry("d3.mp3", size=30, mtime_ns=3),
        make_entry("newz.mp3", size=40),
    ]
    rows = [
        make_row(3, "r3.mp3", size=30, mtime_ns=3),
        make_row(1, "r1.mp3", size=20, mtime_ns=2),
        make_row(2, "r2.mp3", status="missing", size=10),
        make_row(4, "r4.mp3", status="present", size=999),
    ]
    fwd = diff(disk, rows)
    rev = diff(list(reversed(disk)), list(reversed(rows)))
    assert fwd == rev
    assert diff(disk, rows) == fwd


def test_at_most_one_action_per_row_and_entry() -> None:
    disk = [make_entry("new/place.mp3", size=100), make_entry("other/new.mp3", size=100)]
    rows = [make_row(1, "old/place.mp3", status="present", size=100)]
    actions = diff(disk, rows)
    # Each row is targeted by at most one action.
    file_ids = [a.file_id for a in actions if a.file_id is not None]
    assert len(file_ids) == len(set(file_ids))
    # Each disk entry drives at most one action.
    entries = [a.entry for a in actions if a.entry is not None]
    assert len(entries) == len(set(entries))


def test_gone_row_is_ignored() -> None:
    # A 'gone' row has a NULL path_key and never participates in reconciliation.
    rows = [make_row(1, None, status="gone", size=100)]
    disk = [make_entry("resurrect.mp3", size=100)]
    assert diff(disk, rows) == [Action("discovered", None, disk[0])]


def test_empty_inputs() -> None:
    assert diff([], []) == []
    e = make_entry("x.mp3")
    assert diff([e], []) == [Action("discovered", None, e)]
    assert diff([], [make_row(1, "y.mp3")]) == [Action("missing", 1, None)]
