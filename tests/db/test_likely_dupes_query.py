"""Tests for the likely-duplicates query (hpg.9, PLAN §9.2/§9.3).

``likely_dupes_query.likely_dupes`` selects the fingerprinted ``files`` rows
(``kind='audio'``, ``status <> 'gone'``, non-NULL ``fingerprint``), hands them to
the pure ``likely_groups`` (hpg.7), and returns the groups plus a summary (group
count, member count, advisory reclaimable estimate) and a ``file_id -> path``
map for display. The query commits nothing. A database with no fingerprint
groups returns zero groups.
"""

from __future__ import annotations

import base64
import sqlite3
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from organize_music.db import migrate
from organize_music.db.files_repo import FilesRepo
from organize_music.db.likely_dupes_query import LikelyDupes, likely_dupes
from organize_music.models import FileRecord

NOW = "2026-01-01T00:00:00Z"

# Valid, URL-safe, unpadded base64 Chromaprint fingerprints (8 bytes each).
# _FP_B differs from _FP_A by a single bit (similarity 1 - 1/64 = 0.984 >= 0.9);
# _FP_C differs from both by many bits, so it never clusters with them.
_FP_A = base64.urlsafe_b64encode(bytes.fromhex("0000000000000000")).decode().rstrip("=")
_FP_B = base64.urlsafe_b64encode(bytes.fromhex("0000000000000001")).decode().rstrip("=")
_FP_C = base64.urlsafe_b64encode(bytes.fromhex("ffffffffffffffff")).decode().rstrip("=")
_SIM_AB = 1.0 - 1 / 64


def open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def migrated(tmp_path: Path) -> sqlite3.Connection:
    """A fresh, migrated library.db with a writer connection."""
    path = tmp_path / "library.db"
    conn = open_conn(path)
    migrate(conn, path, tmp_path / "backups", NOW)
    return conn


def insert_file(conn: sqlite3.Connection, repo: FilesRepo, name: str, **tags: object) -> int:
    """Insert a freshly scanned file of the given name, then set ``tags``."""
    kind = str(tags.pop("kind", "audio"))
    ext = str(tags.pop("ext", "mp3"))
    size = int(tags.pop("size", 1024))
    fid = repo.insert_scanned(FileRecord(path=name, size=size, mtime_ns=1_700, ext=ext), kind, NOW)
    if tags:
        cols = ", ".join(f"{c} = ?" for c in tags)
        conn.execute(f"UPDATE files SET {cols} WHERE file_id = ?", (*tags.values(), fid))
    return fid


def fingerprinted(
    conn: sqlite3.Connection, repo: FilesRepo, name: str, fp: str, **tags: object
) -> int:
    """Insert an audio file and stamp it with fingerprint ``fp`` plus ``tags``."""
    fid = insert_file(conn, repo, name, **tags)
    conn.execute("UPDATE files SET fingerprint = ? WHERE file_id = ?", (fp, fid))
    return fid


def test_query_returns_fingerprint_groups(tmp_path: Path) -> None:
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # Two encodings of the same recording: similar fingerprints (0.984) and
    # matching durations -> one likely-duplicate group.
    f1 = fingerprinted(
        conn, repo, "a/one.flac", _FP_A, ext="flac", size=9_000_000, duration_seconds=200.0
    )
    f2 = fingerprinted(
        conn,
        repo,
        "b/one.mp3",
        _FP_B,
        ext="mp3",
        size=4_000_000,
        bitrate_kbps=192,
        duration_seconds=200.0,
    )
    # A fingerprint dissimilar to both: a lone row is not a "likely duplicate".
    fingerprinted(
        conn,
        repo,
        "c/unique.mp3",
        _FP_C,
        ext="mp3",
        size=5_000_000,
        bitrate_kbps=192,
        duration_seconds=300.0,
    )
    repo.commit()

    result = likely_dupes(conn)
    assert result.group_count == 1
    assert len(result.groups) == 1
    group = result.groups[0]
    assert sorted(m.file_id for m in group.members) == [f1, f2]
    assert group.keeper == f1  # the lossless flac copy is the advisory keeper
    assert group.similarity == pytest.approx(_SIM_AB)
    # summary: one group, two members, reclaimable = total - keeper size.
    assert result.member_count == 2
    assert result.reclaimable == (9_000_000 + 4_000_000) - 9_000_000
    # The file_id -> path map covers exactly the two group members.
    assert result.paths == {f1: "a/one.flac", f2: "b/one.mp3"}


def test_no_fingerprint_groups_returns_zero(tmp_path: Path) -> None:
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # Hashed but not fingerprinted: the query sees no fingerprinted rows.
    insert_file(conn, repo, "a/one.mp3", audio_hash="h1", hash_kind="audio", duration_seconds=200.0)
    # Fingerprinted but a lone row (nothing similar): no group either.
    fingerprinted(conn, repo, "b/solo.mp3", _FP_A, duration_seconds=200.0)
    repo.commit()

    result = likely_dupes(conn)
    assert result.group_count == 0
    assert result.groups == ()
    assert result.member_count == 0
    assert result.reclaimable == 0
    assert result.paths == {}


def test_gone_rows_and_art_excluded(tmp_path: Path) -> None:
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    f1 = fingerprinted(conn, repo, "g/one.mp3", _FP_A, duration_seconds=200.0)
    f2 = fingerprinted(conn, repo, "g/two.mp3", _FP_B, duration_seconds=200.0)
    gone = fingerprinted(conn, repo, "g/three.mp3", _FP_A, duration_seconds=200.0)
    # The CHECK constraints require NULL path and path_key on a gone row.
    conn.execute(
        "UPDATE files SET status = 'gone', path = NULL, path_key = NULL WHERE file_id = ?",
        (gone,),
    )
    # An art row carrying a fingerprint is never a candidate (kind != 'audio').
    fingerprinted(conn, repo, "g/cover.jpg", _FP_B, kind="art", ext="jpg", duration_seconds=200.0)
    repo.commit()

    result = likely_dupes(conn)
    assert result.group_count == 1
    assert sorted(m.file_id for m in result.groups[0].members) == [f1, f2]


def test_duration_gate_separates_differently_long_tracks(tmp_path: Path) -> None:
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # Similar fingerprints but durations 5.1 s apart: the gate (hpg.7) keeps
    # them out of the same group, so no likely-duplicate group forms.
    fingerprinted(conn, repo, "d/short.mp3", _FP_A, duration_seconds=100.0)
    fingerprinted(conn, repo, "d/long.mp3", _FP_B, duration_seconds=105.1)
    repo.commit()

    result = likely_dupes(conn)
    assert result.group_count == 0
    assert result.groups == ()


def test_missing_duration_row_is_not_grouped(tmp_path: Path) -> None:
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    # A fingerprint without a stored duration cannot pass the gate, so only one
    # eligible row remains: no group.
    fingerprinted(conn, repo, "e/one.mp3", _FP_A, size=1000)
    fingerprinted(conn, repo, "e/two.mp3", _FP_B, size=2000, duration_seconds=200.0)
    repo.commit()

    result = likely_dupes(conn)
    assert result.group_count == 0


def test_result_is_frozen() -> None:
    result = LikelyDupes(groups=(), paths={}, group_count=0, member_count=0, reclaimable=0)
    with pytest.raises(FrozenInstanceError):
        result.group_count = 5  # type: ignore[misc]
