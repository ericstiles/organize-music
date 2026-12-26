"""Tests for the collision suffixer (PLAN C5, issue P4-2a / dnl.3).

``assign_suffixes`` is the pure half of the C5 collision policy: never
overwrite, never need a human mid-batch. Files that land on the same exFAT
collision key (NFC, case-insensitive) are grouped; the C5 keeper keeps the
plain name and the rest get a ``-copy-N`` suffix, N the lowest free integer.
No disk access — ``taken_keys`` arrives from the caller (DB keys plus a disk
listing). This module therefore has no filesystem of its own to run against, so
the tests are plain data in, dict out.
"""

from __future__ import annotations

from itertools import permutations

from organize_music.ops.copy_suffix import Claim, assign_suffixes, with_copy
from organize_music.paths import path_key

# --- with_copy -------------------------------------------------------------


def test_with_copy_inserts_suffix_before_extension() -> None:
    assert with_copy("a/01-T.mp3", 1) == "a/01-T-copy-1.mp3"


def test_with_copy_multi_digit_n() -> None:
    assert with_copy("a/01-T.mp3", 12) == "a/01-T-copy-12.mp3"


def test_with_copy_no_folder() -> None:
    assert with_copy("01-T.mp3", 1) == "01-T-copy-1.mp3"


def test_with_copy_nested_folder() -> None:
    assert with_copy("a/b/c.mp3", 3) == "a/b/c-copy-3.mp3"


def test_with_copy_no_extension() -> None:
    assert with_copy("a/README", 1) == "a/README-copy-1"
    assert with_copy("README", 1) == "README-copy-1"


def test_with_copy_only_last_extension() -> None:
    assert with_copy("archive.tar.gz", 1) == "archive.tar-copy-1.gz"


def test_with_copy_leading_dot_is_not_an_extension() -> None:
    # os.path.splitext does not treat a leading dot as an extension separator.
    assert with_copy(".gitignore", 1) == ".gitignore-copy-1"


# --- assign_suffixes: the required cases -----------------------------------


def test_three_incoming_highest_bitrate_keeps() -> None:
    """Three incoming to one target: highest bitrate keeps, others -copy-1/-2."""
    claims = [
        Claim(file_id=10, target="a/01-T.mp3", bitrate_kbps=320, already_there=False),
        Claim(file_id=20, target="a/01-T.mp3", bitrate_kbps=256, already_there=False),
        Claim(file_id=30, target="a/01-T.mp3", bitrate_kbps=192, already_there=False),
    ]
    result = assign_suffixes(claims, set())
    assert result == {
        10: "a/01-T.mp3",
        20: "a/01-T-copy-1.mp3",
        30: "a/01-T-copy-2.mp3",
    }


def test_existing_at_target_keeps_incoming_suffixed() -> None:
    """A file already at the target keeps it even if a louder incoming file
    wants the same key; every incoming file gets a suffix."""
    claims = [
        Claim(file_id=1, target="a/01-T.mp3", bitrate_kbps=128, already_there=True),
        Claim(file_id=2, target="a/01-T.mp3", bitrate_kbps=320, already_there=False),
        Claim(file_id=3, target="a/01-T.mp3", bitrate_kbps=256, already_there=False),
    ]
    result = assign_suffixes(claims, set())
    assert result == {
        1: "a/01-T.mp3",
        2: "a/01-T-copy-1.mp3",
        3: "a/01-T-copy-2.mp3",
    }


def test_copy_one_already_taken_uses_two() -> None:
    """When ``-copy-1`` is already taken on disk/DB, the first suffix skips it."""
    claims = [
        Claim(file_id=10, target="a/01-T.mp3", bitrate_kbps=320, already_there=False),
        Claim(file_id=20, target="a/01-T.mp3", bitrate_kbps=256, already_there=False),
    ]
    taken = {path_key("a/01-T-copy-1.mp3")}
    result = assign_suffixes(claims, taken)
    assert result == {
        10: "a/01-T.mp3",
        20: "a/01-T-copy-2.mp3",
    }


def test_case_insensitive_collision_groups() -> None:
    """'A.mp3' and 'a.mp3' share one key, so they collide and are resolved."""
    claims = [
        Claim(file_id=1, target="A.mp3", bitrate_kbps=320, already_there=False),
        Claim(file_id=2, target="a.mp3", bitrate_kbps=256, already_there=False),
    ]
    result = assign_suffixes(claims, set())
    # The higher-bitrate claim keeps its own (case-preserved) spelling; the
    # other is suffixed before the extension.
    assert result == {1: "A.mp3", 2: "a-copy-1.mp3"}


def test_deterministic_output() -> None:
    """Same multiset of claims -> same result, regardless of input order."""
    claims = [
        Claim(file_id=1, target="a/01-T.mp3", bitrate_kbps=320, already_there=False),
        Claim(file_id=2, target="a/01-T.mp3", bitrate_kbps=256, already_there=False),
        Claim(file_id=3, target="b/02-U.mp3", bitrate_kbps=256, already_there=True),
        Claim(file_id=4, target="b/02-U.mp3", bitrate_kbps=192, already_there=False),
        Claim(file_id=5, target="c/03-V.mp3", bitrate_kbps=128, already_there=False),
        Claim(file_id=6, target="c/03-V.mp3", bitrate_kbps=128, already_there=False),
    ]
    taken = {path_key("a/01-T-copy-1.mp3")}
    first = assign_suffixes(claims, taken)
    shuffled = [claims[i] for i in (3, 0, 5, 2, 4, 1)]
    second = assign_suffixes(shuffled, taken)
    assert first == second
    # And it is stable across repeated calls.
    assert first == assign_suffixes(claims, taken)


# --- assign_suffixes: branch coverage ---------------------------------------


def test_empty_claims_gives_empty_dict() -> None:
    assert assign_suffixes([], set()) == {}


def test_single_claim_no_collision_keeps_target() -> None:
    claims = [Claim(file_id=1, target="a/01-T.mp3", bitrate_kbps=320, already_there=False)]
    assert assign_suffixes(claims, set()) == {1: "a/01-T.mp3"}


def test_single_claim_taken_and_not_there_gets_suffix() -> None:
    """One incoming file whose target is already taken on disk/DB is suffixed."""
    claims = [Claim(file_id=1, target="a/01-T.mp3", bitrate_kbps=320, already_there=False)]
    taken = {path_key("a/01-T.mp3")}
    assert assign_suffixes(claims, taken) == {1: "a/01-T-copy-1.mp3"}


def test_single_claim_taken_but_there_keeps() -> None:
    """A file already at the target keeps it even when its key is in
    ``taken_keys`` (it is the file that makes the key taken)."""
    claims = [Claim(file_id=1, target="a/01-T.mp3", bitrate_kbps=320, already_there=True)]
    taken = {path_key("a/01-T.mp3")}
    assert assign_suffixes(claims, taken) == {1: "a/01-T.mp3"}


def test_bitrate_tie_goes_to_lowest_file_id() -> None:
    claims = [
        Claim(file_id=20, target="a/01-T.mp3", bitrate_kbps=256, already_there=False),
        Claim(file_id=10, target="a/01-T.mp3", bitrate_kbps=256, already_there=False),
    ]
    result = assign_suffixes(claims, set())
    assert result == {10: "a/01-T.mp3", 20: "a/01-T-copy-1.mp3"}


def test_none_bitrate_loses_to_any_real_bitrate() -> None:
    claims = [
        Claim(file_id=10, target="a/01-T.mp3", bitrate_kbps=None, already_there=False),
        Claim(file_id=20, target="a/01-T.mp3", bitrate_kbps=128, already_there=False),
    ]
    result = assign_suffixes(claims, set())
    assert result == {20: "a/01-T.mp3", 10: "a/01-T-copy-1.mp3"}


def test_both_none_bitrate_tie_goes_to_lowest_file_id() -> None:
    claims = [
        Claim(file_id=10, target="a/01-T.mp3", bitrate_kbps=None, already_there=False),
        Claim(file_id=20, target="a/01-T.mp3", bitrate_kbps=None, already_there=False),
    ]
    result = assign_suffixes(claims, set())
    assert result == {10: "a/01-T.mp3", 20: "a/01-T-copy-1.mp3"}


def test_already_there_beats_higher_bitrate_incoming() -> None:
    """Rule 1 (already at target) outranks rule 2 (highest bitrate)."""
    claims = [
        Claim(file_id=1, target="a/01-T.mp3", bitrate_kbps=64, already_there=True),
        Claim(file_id=2, target="a/01-T.mp3", bitrate_kbps=999, already_there=False),
    ]
    result = assign_suffixes(claims, set())
    assert result == {1: "a/01-T.mp3", 2: "a/01-T-copy-1.mp3"}


def test_multiple_groups_resolve_independently() -> None:
    claims = [
        Claim(file_id=1, target="a/01-T.mp3", bitrate_kbps=320, already_there=False),
        Claim(file_id=2, target="a/01-T.mp3", bitrate_kbps=256, already_there=False),
        Claim(file_id=3, target="b/02-U.mp3", bitrate_kbps=192, already_there=False),
        Claim(file_id=4, target="b/02-U.mp3", bitrate_kbps=128, already_there=False),
    ]
    result = assign_suffixes(claims, set())
    assert result == {
        1: "a/01-T.mp3",
        2: "a/01-T-copy-1.mp3",
        3: "b/02-U.mp3",
        4: "b/02-U-copy-1.mp3",
    }


def test_no_extension_file_is_suffixed() -> None:
    claims = [
        Claim(file_id=1, target="a/README", bitrate_kbps=320, already_there=False),
        Claim(file_id=2, target="a/README", bitrate_kbps=256, already_there=False),
    ]
    result = assign_suffixes(claims, set())
    assert result == {1: "a/README", 2: "a/README-copy-1"}


def test_nfc_variants_share_a_key() -> None:
    """NFD 'e-acute' and NFC 'e-acute' normalise to one key, so they collide."""
    nfd = "a/caf" + "e\u0301" + ".mp3"  # 'e' + combining acute (decomposed)
    nfc = "a/caf\u00e9.mp3"  # precomposed 'e-acute'
    assert path_key(nfd) == path_key(nfc)
    claims = [
        Claim(file_id=1, target=nfd, bitrate_kbps=320, already_there=False),
        Claim(file_id=2, target=nfc, bitrate_kbps=256, already_there=False),
    ]
    result = assign_suffixes(claims, set())
    assert set(result) == {1, 2}
    # The two files must not be given the same final path.
    assert result[1] != result[2]


def test_assigned_suffix_blocks_later_claim_same_batch() -> None:
    """A suffix handed out earlier in the call is 'assigned' and cannot be
    reused by another claim in the same group."""
    claims = [
        Claim(file_id=10, target="a/01-T.mp3", bitrate_kbps=320, already_there=False),
        Claim(file_id=20, target="a/01-T.mp3", bitrate_kbps=256, already_there=False),
        Claim(file_id=30, target="a/01-T.mp3", bitrate_kbps=192, already_there=False),
    ]
    taken = {path_key("a/01-T-copy-1.mp3")}
    result = assign_suffixes(claims, taken)
    # 10 keeps; 20 skips the taken -copy-1 and takes -copy-2; 30 then takes
    # -copy-3 (not the -copy-2 just assigned to 20).
    assert result == {
        10: "a/01-T.mp3",
        20: "a/01-T-copy-2.mp3",
        30: "a/01-T-copy-3.mp3",
    }


# --- organize_music-rc8: keeper must not reuse an in-batch assigned key -----


def test_keeper_plain_key_assigned_in_batch_gets_suffixed() -> None:
    """A keeper whose plain key another claim in this call already holds must
    never be handed that same key.

    The three probe claims, the ``a/x.mp3`` group first in the input and
    nothing taken on disk/DB. Before the fix, file 3 took ``a/x-copy-1.mp3``
    from the first group and file 1 — keeper of its own group — was then
    handed ``a/x-copy-1.mp3`` as well: two claims, one key. After the fix the
    keys are unique: groups are consumed in sorted-key order, so file 1's
    group is processed first and the keeper keeps ``a/x-copy-1.mp3``, while
    file 3's lowest free suffix is bumped to ``-copy-2``.
    """
    claims = [
        Claim(file_id=2, target="a/x.mp3", bitrate_kbps=320, already_there=False),
        Claim(file_id=3, target="a/x.mp3", bitrate_kbps=128, already_there=False),
        Claim(file_id=1, target="a/x-copy-1.mp3", bitrate_kbps=320, already_there=False),
    ]
    result = assign_suffixes(claims, set())
    keys = [path_key(value) for value in result.values()]
    assert len(keys) == len(set(keys)), f"duplicate final keys: {result}"
    assert result == {
        1: "a/x-copy-1.mp3",
        2: "a/x.mp3",
        3: "a/x-copy-2.mp3",
    }


def test_keeper_plain_key_assigned_in_batch_suffixed_no_extension() -> None:
    """Same collision with names that have no extension: the keeper's plain
    key really is handed out in-batch before its group is reached (``a/x``
    sorts before ``a/x-copy-1``), so the keeper itself is suffixed."""
    claims = [
        Claim(file_id=2, target="a/x", bitrate_kbps=320, already_there=False),
        Claim(file_id=3, target="a/x", bitrate_kbps=128, already_there=False),
        Claim(file_id=1, target="a/x-copy-1", bitrate_kbps=320, already_there=False),
    ]
    result = assign_suffixes(claims, set())
    # File 1's keeper keeps nothing: ``a/x-copy-1`` went to file 3, so file 1
    # is suffixed to the lowest free name of its own target.
    assert result == {
        1: "a/x-copy-1-copy-1",
        2: "a/x",
        3: "a/x-copy-1",
    }
    keys = [path_key(value) for value in result.values()]
    assert len(keys) == len(set(keys)), f"duplicate final keys: {result}"


def test_result_independent_of_claim_order() -> None:
    """All six permutations of the probe's three claims give one identical
    dict, and no two values share an NFC-casefolded key."""
    c1 = Claim(file_id=1, target="a/x-copy-1.mp3", bitrate_kbps=320, already_there=False)
    c2 = Claim(file_id=2, target="a/x.mp3", bitrate_kbps=320, already_there=False)
    c3 = Claim(file_id=3, target="a/x.mp3", bitrate_kbps=128, already_there=False)
    first: dict[int, str] | None = None
    for order in permutations((c1, c2, c3), 3):
        result = assign_suffixes(list(order), set())
        keys = [path_key(value) for value in result.values()]
        assert len(keys) == len(set(keys)), f"duplicate final keys: {result}"
        if first is None:
            first = result
        else:
            assert result == first, f"order {[c.file_id for c in order]} differs"
    assert first == {
        1: "a/x-copy-1.mp3",
        2: "a/x.mp3",
        3: "a/x-copy-2.mp3",
    }
