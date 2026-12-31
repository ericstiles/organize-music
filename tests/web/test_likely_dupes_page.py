"""Tests for the likely-duplicates advisory section of ``GET /dupes`` (hpg.9).

The likely-duplicates query groups files with similar Chromaprint fingerprints
and (near-)equal durations into advisory groups. Each group suggests a keeper
(the lossless copy over a lossy one) but applies nothing: no POST controls, no
quarantine. Read-only: a missing database is a 503, never a created file, never
a 500. Split out of ``test_dupes_page.py`` (organize_music-5hq) so each file
stays under the repo's 200-line test-file guideline; setup helpers are shared
via ``dupes_test_helpers``.
"""

from __future__ import annotations

from pathlib import Path

from tests.web.dupes_test_helpers import _FP_A, _FP_B, _FP_C, client_with, logged_in


def test_likely_dupes_page_lists_groups_advisory(tmp_path: Path) -> None:
    # A lossless + a lossy encoding of one recording (similar fingerprints,
    # equal durations) form one likely-duplicate group; a dissimilar file is
    # on its own. None carry an audio_hash, so the exact-hash section is empty.
    c = client_with(
        tmp_path,
        [
            (
                "a/one.flac",
                9_000_000,
                {"ext": "flac", "fingerprint": _FP_A, "duration_seconds": 200.0},
            ),
            (
                "b/one.mp3",
                4_000_000,
                {"fingerprint": _FP_B, "duration_seconds": 200.0, "bitrate_kbps": 192},
            ),
            (
                "c/unique.mp3",
                5_000_000,
                {"fingerprint": _FP_C, "duration_seconds": 300.0, "bitrate_kbps": 192},
            ),
        ],
    )
    resp = c.get("/dupes")
    assert resp.status_code == 200
    text = resp.text
    # The advisory "Likely duplicates" section is present and marked needs-review.
    assert "Likely duplicates" in text
    assert "needs review" in text
    # The group's members are listed, each linking to /files/{id}...
    assert "a/one.flac" in text
    assert "b/one.mp3" in text
    assert 'href="/files/1"' in text
    assert 'href="/files/2"' in text
    # ...and the keeper is suggested (the lossless copy is marked to keep)...
    assert "keep" in text
    # ...while the dissimilar unique file is not part of the likely section.
    assert "c/unique.mp3" not in text
    # No keeper application or quarantine control is exposed: no POST forms.
    assert 'method="post"' not in text


def test_likely_dupes_missing_db_is_503(tmp_path: Path) -> None:
    # A fresh state_dir has no library.db; the read-only /dupes request (which
    # also reads the fingerprint rows) must answer 503, never 500, and must not
    # create the file.
    c = logged_in(tmp_path)
    db = tmp_path / "library.db"
    resp = c.get("/dupes")
    assert resp.status_code == 503
    assert not db.exists()
