"""Tests for the migration runner with online backup (PLAN §5, issue b8p.5).

library.db is the system of record. Migrations are forward-only numbered SQL
files in ``db/migrations/NNNN_name.sql``; a DB newer than the code refuses to
open (``SchemaTooNew``), and before applying any migration on an existing
schema the runner takes an online backup. Nothing ever drops a table.

Step 1a (issue b8p.37.1.1): the runner is now built on yoyo-migrations 9.0.0.
yoyo records applied migrations in its own ``_yoyo_migration`` table, so a
successful ``migrate`` leaves that record behind. A DB made by the old runner
(``user_version`` > 0 but no ``_yoyo_migration`` table) is not adopted in this
step: the runner raises ``RuntimeError`` before touching anything, so 0001 is
never re-run on it. Step 1b replaces that refusal with adoption.
"""

import hashlib
import logging
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
from support.faulty_fs import SimulatedCrash

from organize_music.db import WriterBusy, WriterLock
from organize_music.db import migrations as migrations_mod
from organize_music.db.migrations import (
    MigrationChanged,
    SchemaTooNew,
    available,
    migrate,
)

# A token that appears in no other column, so an FTS match isolates the artist.
ARTIST = "Marblehead"
NEW_ARTIST = "OtherBand"


def open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _file_values(**overrides: object) -> dict[str, object]:
    """A fully-populated, valid ``files`` row; override any column to probe it."""
    values: dict[str, object] = {
        "path": "Carbon Leaf/Echo Echo/01 Learn To Fly.mp3",
        "path_key": "carbon leaf/echo echo/01 learn to fly.mp3",
        "last_path": "Carbon Leaf/Echo Echo/01 Learn To Fly.mp3",
        "status": "present",
        "kind": "audio",
        "size": 1024,
        "mtime_ns": 1_700_000_000_000_000_000,
        "ext": "mp3",
        "raw_tags": None,
        "read_error": None,
        "duration_seconds": 4.0,
        "bitrate_kbps": 192,
        "artist": ARTIST,
        "artist_src": "tag",
        "album_artist": "Carbon Leaf",
        "album_artist_src": "tag",
        "album": "Echo Echo",
        "album_src": "tag",
        "title": "Learn To Fly",
        "title_src": "tag",
        "track_number": "1",
        "track_number_src": "tag",
        "disc_number": "1",
        "disc_number_src": "tag",
        "year": "2001",
        "year_src": "tag",
        "genre": "Rock",
        "genre_src": "tag",
        "audio_hash": None,
        "hash_kind": None,
        "hash_size": None,
        "hash_mtime_ns": None,
        "row_version": 1,
        "first_seen_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    }
    values.update(overrides)
    return values


def insert_file(conn: sqlite3.Connection, **overrides: object) -> int:
    vals = _file_values(**overrides)
    cols = ", ".join(vals)
    placeholders = ", ".join("?" for _ in vals)
    cur = conn.execute(f"INSERT INTO files ({cols}) VALUES ({placeholders})", list(vals.values()))
    conn.commit()
    return int(cur.lastrowid)


def files_columns(conn: sqlite3.Connection) -> set[str]:
    """The column names of ``files``, from PRAGMA table_info."""
    return {r[1] for r in conn.execute("PRAGMA table_info(files)").fetchall()}


def fingerprint_columns(conn: sqlite3.Connection) -> set[str]:
    """The three 0002 fingerprint columns actually present on ``files``."""
    wanted = {"fingerprint", "fingerprint_size", "fingerprint_mtime_ns"}
    return wanted & files_columns(conn)


def objects(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    rows = conn.execute(
        "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {(r["type"], r["name"]) for r in rows}


def test_fresh_db_reaches_version_3_with_all_schema_objects(tmp_path):
    path = tmp_path / "library.db"
    conn = open_conn(path)
    try:
        version = migrate(conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z")
        assert version == 3
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        present = objects(conn)
        # Tables from PLAN §5.
        for table in ("settings", "files", "batches", "operations", "events", "jobs"):
            assert ("table", table) in present
        # The songs view and the FTS virtual table.
        assert ("view", "songs") in present
        assert ("table", "files_fts") in present
        # A representative index and the FTS sync triggers.
        assert ("index", "files_path_key") in present
        assert ("trigger", "files_ai") in present
        assert ("trigger", "files_au") in present
        assert ("trigger", "files_ad") in present
        # No backups on a fresh DB (nothing to back up yet): the dir may not
        # even exist because the runner only creates it when a backup is taken.
        backups = tmp_path / "backups"
        assert not backups.exists() or list(backups.iterdir()) == []
    finally:
        conn.close()


def test_fresh_db_reaches_version_3_with_fingerprint_columns(tmp_path):
    """A fresh DB migrates to v3 and files gains the fingerprint columns.

    The shipped dir now holds 0002_fingerprint and 0003_purged, so a fresh
    DB lands on ``user_version`` 3 with ``fingerprint``, ``fingerprint_size``
    and ``fingerprint_mtime_ns`` present. All three are nullable with no
    default, so rows that exist when 0002 applies keep NULL.
    """
    path = tmp_path / "library.db"
    conn = open_conn(path)
    try:
        version = migrate(conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z")
        assert version == 3
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        cols = files_columns(conn)
        assert {
            "fingerprint",
            "fingerprint_size",
            "fingerprint_mtime_ns",
        } <= cols

        # Pre-existing row: a v1 DB (0001 only) with a row, then migrate the
        # rest of the way to v2 -- the row's fingerprint columns stay NULL.
        only_0001 = tmp_path / "only_0001"
        only_0001.mkdir()
        _copy_shipped_0001(only_0001)
        v1_path = tmp_path / "library_v1.db"
        conn2 = open_conn(v1_path)
        try:
            assert (
                migrate(
                    conn2,
                    v1_path,
                    tmp_path / "backups",
                    "2026-01-01T00:00:00Z",
                    migrations_dir=only_0001,
                )
                == 1
            )
            file_id = insert_file(conn2)
            assert fingerprint_columns(conn2) == set()
            assert migrate(conn2, v1_path, tmp_path / "backups", "2026-01-02T00:00:00Z") == 3
            row = conn2.execute(
                "SELECT fingerprint, fingerprint_size, fingerprint_mtime_ns "
                "FROM files WHERE file_id = ?",
                (file_id,),
            ).fetchone()
            assert (
                row["fingerprint"],
                row["fingerprint_size"],
                row["fingerprint_mtime_ns"],
            ) == (None, None, None)
        finally:
            conn2.close()

        # And the new columns accept a value plus its (size, mtime_ns) stamp,
        # mirroring the audio_hash/hash_size/hash_mtime_ns pattern.
        insert_file(conn)
        conn.execute(
            "UPDATE files SET fingerprint = ?, fingerprint_size = ?, "
            "fingerprint_mtime_ns = ? WHERE path_key = ?",
            (
                "AQACAAQ",
                1024,
                1_700_000_000_000_000_000,
                "carbon leaf/echo echo/01 learn to fly.mp3",
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT fingerprint, fingerprint_size, fingerprint_mtime_ns FROM files"
        ).fetchone()
        assert (row["fingerprint"], row["fingerprint_size"], row["fingerprint_mtime_ns"]) == (
            "AQACAAQ",
            1024,
            1_700_000_000_000_000_000,
        )
    finally:
        conn.close()


def test_migrate_twice_is_a_noop(tmp_path):
    path = tmp_path / "library.db"
    conn = open_conn(path)
    try:
        assert migrate(conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z") == 3
        before = conn.execute("PRAGMA user_version").fetchone()[0]
        second = migrate(conn, path, tmp_path / "backups", "2026-01-02T00:00:00Z")
        assert second == 3
        after = conn.execute("PRAGMA user_version").fetchone()[0]
        assert before == after == 3
    finally:
        conn.close()


def test_user_version_newer_than_code_refuses_to_open(tmp_path):
    path = tmp_path / "library.db"
    conn = open_conn(path)
    conn.execute("PRAGMA user_version = 99")
    conn.commit()
    backups = tmp_path / "backups"
    with pytest.raises(SchemaTooNew):
        migrate(conn, path, backups, "2026-01-01T00:00:00Z")
    # The DB is untouched: still version 99, and no backup was taken.
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 99
    assert not backups.exists() or list(backups.iterdir()) == []
    conn.close()


def test_backup_is_taken_before_a_pending_migration_applies(tmp_path):
    """A second migration on an existing schema is preceded by an online backup."""
    path = tmp_path / "library.db"
    now = "2026-03-01T12:00:00Z"
    backups = tmp_path / "backups"

    conn = open_conn(path)
    try:
        # A 0001-only dir lands the fresh DB on v1 (the shipped dir now holds
        # 0002); from there the fake 0002 is pending on an existing schema.
        only_0001 = tmp_path / "only_0001"
        only_0001.mkdir()
        _copy_shipped_0001(only_0001)
        assert migrate(conn, path, backups, now, migrations_dir=only_0001) == 1

        # A temporary migrations dir with the real 0001 plus a fake 0002 marker.
        fake_dir = tmp_path / "migrations"
        fake_dir.mkdir()
        _copy_shipped_0001(fake_dir)
        _fake_0002(fake_dir)

        # Second migrate picks up the pending 0002: user_version 1 > 0, so a
        # backup is taken BEFORE 0002 applies.
        assert migrate(conn, path, backups, now, migrations_dir=fake_dir) == 2
        backup = backups / f"library-v1-{now}.db"
        assert backup.exists()
        # 0002's table is in the live DB ...
        assert "marker_0002" in {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master").fetchall()
        }
        # ... but not in the backup, proving the backup preceded 0002.
        backup_conn = open_conn(backup)
        try:
            names = {r[0] for r in backup_conn.execute("SELECT name FROM sqlite_master").fetchall()}
            assert "marker_0002" not in names
        finally:
            backup_conn.close()
    finally:
        conn.close()


def test_status_gone_with_a_path_fails_the_check(tmp_path):
    path = tmp_path / "library.db"
    conn = open_conn(path)
    try:
        migrate(conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z")
        with pytest.raises(sqlite3.IntegrityError):
            insert_file(conn, status="gone", path="some/where.mp3")
    finally:
        conn.close()


def test_casefolded_path_keys_collide_in_the_unique_index(tmp_path):
    path = tmp_path / "library.db"
    conn = open_conn(path)
    try:
        migrate(conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z")
        insert_file(conn, path="a", path_key="a".casefold())
        # 'A'.casefold() == 'a': a second row with the same collision key must fail.
        with pytest.raises(sqlite3.IntegrityError):
            insert_file(conn, path="A", path_key="A".casefold())
    finally:
        conn.close()


def test_fts_syncs_with_insert_and_update(tmp_path):
    path = tmp_path / "library.db"
    conn = open_conn(path)
    try:
        migrate(conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z")
        file_id = insert_file(conn, artist=ARTIST)
        # The row is findable in the FTS index by its artist.
        found = conn.execute(
            "SELECT rowid FROM files_fts WHERE files_fts MATCH ?", (ARTIST,)
        ).fetchall()
        assert [r["rowid"] for r in found] == [file_id]
        # After the artist changes, the old token no longer matches.
        conn.execute("UPDATE files SET artist = ? WHERE file_id = ?", (NEW_ARTIST, file_id))
        conn.commit()
        found_after = conn.execute(
            "SELECT rowid FROM files_fts WHERE files_fts MATCH ?", (ARTIST,)
        ).fetchall()
        assert found_after == []
        # The new artist is indexed.
        found_new = conn.execute(
            "SELECT rowid FROM files_fts WHERE files_fts MATCH ?", (NEW_ARTIST,)
        ).fetchall()
        assert [r["rowid"] for r in found_new] == [file_id]
    finally:
        conn.close()


# --- yoyo-migrations internals (issue b8p.37, step 1a) --------------------
#
# The runner is now built on yoyo-migrations 9.0.0. yoyo records each applied
# migration in its own ``_yoyo_migration`` table (a hash of the migration *id*,
# not its contents). Content checksums and edited-migration detection arrive in
# a later step, so these tests assert only the yoyo record and ``user_version``.


def _copy_shipped_0001(dir: Path) -> None:
    """Write the real 0001_initial.sql into a temp migrations dir."""
    (dir / "0001_initial.sql").write_text(available()[0][1], encoding="utf-8")


def _copy_shipped_0003(dir: Path) -> None:
    """Write the real 0003_purged.sql into a temp migrations dir."""
    (dir / "0003_purged.sql").write_text(available()[2][1], encoding="utf-8")


def _fake_0002(dir: Path) -> None:
    """Add a trivial second migration to a temp migrations dir."""
    (dir / "0002_fake.sql").write_text("CREATE TABLE marker_0002 (x INTEGER);\n", encoding="utf-8")


def test_fresh_db_records_yoyo_migration_and_checksum(tmp_path):
    path = tmp_path / "library.db"
    conn = open_conn(path)
    try:
        migrate(conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z")
        # yoyo's own record of the applied migrations (0001, 0002 and 0003).
        yoyo_rows = conn.execute("SELECT migration_id FROM _yoyo_migration").fetchall()
        assert [r["migration_id"] for r in yoyo_rows] == [
            "0001_initial",
            "0002_fingerprint",
            "0003_purged",
        ]
        # The applied versions are reflected in PRAGMA user_version.
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        # The runner's content checksum table.
        checks = conn.execute("SELECT migration_id, sha256 FROM migration_checksums").fetchall()
        by_id = {r["migration_id"]: r["sha256"] for r in checks}
        assert set(by_id) == {"0001_initial", "0002_fingerprint", "0003_purged"}
        # Each stored checksum is the sha256 of its shipped file's bytes.
        shipped = available()[0][1].encode("utf-8")
        assert by_id["0001_initial"] == hashlib.sha256(shipped).hexdigest()
        shipped_0002 = available()[1][1].encode("utf-8")
        assert by_id["0002_fingerprint"] == hashlib.sha256(shipped_0002).hexdigest()
        shipped_0003 = available()[2][1].encode("utf-8")
        assert by_id["0003_purged"] == hashlib.sha256(shipped_0003).hexdigest()
    finally:
        conn.close()


def test_migrate_twice_takes_no_backup(tmp_path):
    path = tmp_path / "library.db"
    backups = tmp_path / "backups"
    conn = open_conn(path)
    try:
        assert migrate(conn, path, backups, "2026-01-01T00:00:00Z") == 3
        first = list(backups.iterdir()) if backups.exists() else []
        # Second migrate: nothing pending, so no new backup and still version 3.
        assert migrate(conn, path, backups, "2026-01-02T00:00:00Z") == 3
        second = list(backups.iterdir()) if backups.exists() else []
        assert first == second  # no backups on either call
        # No extra yoyo migration row was created.
        assert conn.execute("SELECT COUNT(*) FROM _yoyo_migration").fetchone()[0] == 3
    finally:
        conn.close()


def test_backup_exists_before_pending_migration_applies(tmp_path):
    path = tmp_path / "library.db"
    now = "2026-03-01T12:00:00Z"
    backups = tmp_path / "backups"

    conn = open_conn(path)
    try:
        # A 0001-only dir lands the fresh DB on v1 (the shipped dir now
        # holds 0002); from there the fake 0002 is pending.
        only_0001 = tmp_path / "only_0001"
        only_0001.mkdir()
        _copy_shipped_0001(only_0001)
        assert migrate(conn, path, backups, now, migrations_dir=only_0001) == 1

        fake_dir = tmp_path / "migrations"
        fake_dir.mkdir()
        _copy_shipped_0001(fake_dir)
        _fake_0002(fake_dir)

        assert migrate(conn, path, backups, now, migrations_dir=fake_dir) == 2

        backup = backups / f"library-v1-{now}.db"
        assert backup.exists()
        assert "marker_0002" in {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master").fetchall()
        }
    finally:
        conn.close()


def test_failing_migration_rolls_back_and_is_not_recorded(tmp_path):
    path = tmp_path / "library.db"
    conn = open_conn(path)
    try:
        # A 0001-only dir lands the fresh DB on v1 (the shipped dir now
        # holds 0002); from there the bad 0002 is pending.
        only_0001 = tmp_path / "only_0001"
        only_0001.mkdir()
        _copy_shipped_0001(only_0001)
        assert (
            migrate(
                conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z", migrations_dir=only_0001
            )
            == 1
        )

        fake_dir = tmp_path / "migrations"
        fake_dir.mkdir()
        _copy_shipped_0001(fake_dir)
        # 0002 fails part-way: a duplicate table name.
        (fake_dir / "0002_bad.sql").write_text(
            "CREATE TABLE dup (x INTEGER);\nCREATE TABLE dup (y INTEGER);\n",
            encoding="utf-8",
        )
        with pytest.raises(sqlite3.OperationalError):
            migrate(
                conn,
                path,
                tmp_path / "backups",
                "2026-01-01T00:00:00Z",
                migrations_dir=fake_dir,
            )

        # The failed migration left nothing: not recorded in _yoyo_migration,
        # no checksum row, and user_version is unchanged.
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        applied = {
            r[0] for r in conn.execute("SELECT migration_id FROM _yoyo_migration").fetchall()
        }
        assert "0002_bad" not in applied
        checksum_ids = {
            r["migration_id"]
            for r in conn.execute("SELECT migration_id FROM migration_checksums").fetchall()
        }
        assert "0002_bad" not in checksum_ids
        # The partial table was rolled back, so it does not exist either.
        assert "dup" not in {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master").fetchall()
        }
    finally:
        conn.close()


def _old_runner_db(path: Path) -> None:
    """Build a DB exactly as b8p.5's hand-rolled runner did.

    The old runner executed ``0001_initial.sql`` directly and set
    ``PRAGMA user_version = 1`` -- so the schema is present but yoyo's
    applied-migration table is not. Simulating it here (instead of calling
    ``migrate``) is what proves adoption never re-runs 0001.
    """
    raw = sqlite3.connect(str(path))
    try:
        raw.executescript(available()[0][1])
        raw.execute("PRAGMA user_version = 1")
        raw.commit()
    finally:
        raw.close()


def test_old_runner_db_is_adopted_without_rerunning_0001(tmp_path):
    """A DB made by the old runner is adopted in step 1b, not refused.

    ``user_version`` 1 but no ``_yoyo_migration`` table: the runner marks the
    already-shipped 0001 applied WITHOUT executing it, so 0001 is never
    re-run (no duplicate-``CREATE`` error) and the schema is untouched. The
    migrate is pointed at a dir holding only 0001, so nothing is pending and
    no backup is taken; the shipped dir now also holds 0002, which would be
    pending on this v1 DB.
    """
    path = tmp_path / "library.db"
    _old_runner_db(path)
    conn = open_conn(path)
    backups = tmp_path / "backups"
    try:
        only_0001 = tmp_path / "only_0001"
        only_0001.mkdir()
        _copy_shipped_0001(only_0001)
        # No exception: 0001 is not re-executed on top of the existing schema.
        assert migrate(conn, path, backups, "2026-01-01T00:00:00Z", migrations_dir=only_0001) == 1
        # yoyo now records 0001 as applied ...
        ids = [r[0] for r in conn.execute("SELECT migration_id FROM _yoyo_migration").fetchall()]
        assert ids == ["0001_initial"]
        # ... user_version is still 1, and the schema was not recreated.
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        # No backup: nothing pending.
        assert not backups.exists() or list(backups.iterdir()) == []
    finally:
        conn.close()


def test_old_runner_db_adopted_then_pending_migration_applies(tmp_path):
    """Adoption first, then the next pending migration applies normally.

    Same old-runner DB plus a fake 0002: the runner marks 0001 applied
    (adoption) and then applies 0002. Because something is pending on an
    existing schema, an online backup is taken first -- before 0002, and so
    0002's table is absent from the backup.
    """
    path = tmp_path / "library.db"
    now = "2026-03-01T12:00:00Z"
    backups = tmp_path / "backups"
    _old_runner_db(path)

    fake_dir = tmp_path / "migrations"
    fake_dir.mkdir()
    _copy_shipped_0001(fake_dir)
    _fake_0002(fake_dir)

    conn = open_conn(path)
    try:
        assert migrate(conn, path, backups, now, migrations_dir=fake_dir) == 2
        # 0001 was adopted (marked, not run) and 0002 was applied.
        ids = [r[0] for r in conn.execute("SELECT migration_id FROM _yoyo_migration").fetchall()]
        assert ids == ["0001_initial", "0002_fake"]
        assert "marker_0002" in {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master").fetchall()
        }
        backup = backups / f"library-v1-{now}.db"
        assert backup.exists()
        # The backup predates 0002, so its table is not in the backup.
        backup_conn = open_conn(backup)
        try:
            names = {r[0] for r in backup_conn.execute("SELECT name FROM sqlite_master").fetchall()}
            assert "marker_0002" not in names
        finally:
            backup_conn.close()
    finally:
        conn.close()


def test_package_has_no_rollback_files_and_no_drop_statements():
    import subprocess

    migrations_dir = migrations_mod._MIGRATIONS_DIR
    assert migrations_dir.is_dir()
    for path in migrations_dir.glob("*.sql"):
        assert not path.name.endswith(".rollback.sql")
    assert not (migrations_dir / "0001_initial.rollback.sql").exists()
    # No DROP anywhere in the shipped db module (forward-only).
    result = subprocess.run(
        ["grep", "-rn", "DROP", "src/organize_music/db/"],
        capture_output=True,
        text=True,
    )
    assert result.stdout == ""


def test_applied_id_unknown_to_code_refuses_and_touches_nothing(tmp_path):
    path = tmp_path / "library.db"
    conn = open_conn(path)
    # Land on v1 with a 0001-only dir: the shipped dir now holds 0002, and a
    # v2 DB would refuse on the user_version check before the unknown-applied
    # guard this test is about.
    only_0001 = tmp_path / "only_0001"
    only_0001.mkdir()
    _copy_shipped_0001(only_0001)
    migrate(conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z", migrations_dir=only_0001)

    # Simulate a DB that has an applied migration the shipped code does not know:
    # a newer migration recorded by _yoyo_migration with no matching file.
    conn.execute(
        "INSERT INTO _yoyo_migration (migration_hash, migration_id, applied_at_utc) "
        "VALUES (?, '0002_ghost', '2026-01-01T00:00:00')",
        (hashlib.sha256(b"0002_ghost").hexdigest(),),
    )
    conn.commit()
    # Snapshot AFTER the setup write: the guard must not change the file further,
    # so the byte-identical check is taken right before the guarded migrate().
    db_bytes = path.read_bytes()
    # Point the runner at a migrations dir that has only 0001 (no 0002_ghost).
    sparse = tmp_path / "migrations"
    sparse.mkdir()
    _copy_shipped_0001(sparse)
    with pytest.raises(SchemaTooNew):
        migrate(conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z", migrations_dir=sparse)
    # The DB is untouched by the guard: still the post-setup bytes, no backup taken.
    assert path.read_bytes() == db_bytes
    backups = tmp_path / "backups"
    assert not backups.exists() or list(backups.iterdir()) == []
    conn.close()


def test_user_version_newer_than_code_refuses_and_touches_nothing(tmp_path):
    path = tmp_path / "library.db"
    conn = open_conn(path)
    conn.execute("PRAGMA user_version = 99")
    conn.commit()
    backups = tmp_path / "backups"
    with pytest.raises(SchemaTooNew):
        migrate(conn, path, backups, "2026-01-01T00:00:00Z")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 99
    assert not backups.exists() or list(backups.iterdir()) == []
    conn.close()


# --- issue b8p.37.5: pick pending migrations from yoyo state, not user_version ---
#
# yoyo records each migration on its own connection (backend.apply_one), while
# user_version is bumped on the caller's conn afterwards. A crash between those
# two writes leaves _yoyo_migration holding the id while user_version is still
# the old number. A runner that recomputes pending from user_version then
# re-applies the already-applied migration and fails (duplicate CREATE TABLE).
# The fix picks pending migrations from yoyo's own state (backend.to_apply) and
# repairs user_version to the highest applied number.


def _crash_between_yoyo_and_user_version(path: Path, mdir: Path) -> None:
    """Reproduce a crash after 0002 recorded in yoyo but before user_version was bumped.

    0001 is applied through the real runner; then 0002_fake is recorded in
    ``_yoyo_migration`` and its SQL is run on the caller's connection, but
    ``user_version`` is left at 1 -- exactly the post-crash state.
    """
    conn = open_conn(path)
    try:
        # Apply the real 0001 through the runner (creates the schema + yoyo
        # table), landing on v1. A 0001-only dir: the shipped dir now holds
        # 0002, and the hand-recorded 0002_fake below needs the DB to sit at
        # v1 so user_version lags the yoyo record.
        only_0001 = path.parent / "only_0001"
        only_0001.mkdir()
        _copy_shipped_0001(only_0001)
        migrate(
            conn, path, path.parent / "backups", "2026-01-01T00:00:00Z", migrations_dir=only_0001
        )
        # Hand-record 0002_fake as applied, exactly as a backend.apply_one would,
        # and run its SQL -- but do NOT bump user_version (the crash point).
        conn.execute(
            "INSERT INTO _yoyo_migration (migration_hash, migration_id, applied_at_utc) "
            "VALUES (?, ?, ?)",
            (
                hashlib.sha256(b"0002_fake").hexdigest(),
                "0002_fake",
                "2026-01-01T00:00:00Z",
            ),
        )
        conn.execute("CREATE TABLE marker_0002 (x INTEGER);")
        conn.commit()
        # user_version is still 1: the 0002 bump was the write that crashed.
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        conn.close()


def test_lagging_user_version_is_repaired_not_reapplied(tmp_path):
    """A crash between the yoyo write and the user_version bump is repaired.

    The DB has 0002_fake recorded in _yoyo_migration and its table present, but
    user_version is still 1. Re-running migrate() must NOT re-apply 0002_fake
    (which would fail with "table already exists"); it must recognize 0002 as
    applied from yoyo's state and repair user_version up to 2.
    """
    path = tmp_path / "library.db"

    fake_dir = tmp_path / "migrations"
    fake_dir.mkdir()
    _copy_shipped_0001(fake_dir)
    _fake_0002(fake_dir)

    _crash_between_yoyo_and_user_version(path, fake_dir)

    conn = open_conn(path)
    try:
        # Returns 2 (highest applied version), no exception, and repairs
        # user_version to 2 without re-running 0002_fake's SQL.
        result = migrate(
            conn, path, tmp_path / "backups", "2026-01-02T00:00:00Z", migrations_dir=fake_dir
        )
        assert result == 2
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        # 0002_fake was not re-applied: it was already recorded, so still one
        # row for it and its table exists exactly once.
        ids = [r[0] for r in conn.execute("SELECT migration_id FROM _yoyo_migration").fetchall()]
        assert ids == ["0001_initial", "0002_fake"]
        assert "marker_0002" in {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master").fetchall()
        }
    finally:
        conn.close()


def test_yoyo_backend_connection_is_closed(tmp_path):
    """The yoyo backend's own connection is closed when migrate() returns.

    yoyo opens its own connection to the same file (via get_backend). If it is
    left open the DB file can stay locked / leaked; migrate() must close it on
    every return path. We hand migrate() a real yoyo backend whose connection is
    wrapped in a spy, and assert that migrate() closed it for real.
    """
    path = tmp_path / "library.db"
    conn = open_conn(path)
    # Capture the real get_backend BEFORE patching, so we can build a real
    # backend (and a real connection) inside the patch context.
    real_get_backend = migrations_mod.yoyo.get_backend
    with mock.patch.object(migrations_mod.yoyo, "get_backend") as get_backend:
        real_backend = real_get_backend(f"sqlite:///{path}")
        real_conn = real_backend.connection
        # Wrap the connection so we can observe close() without breaking yoyo.
        closed = {"n": 0}

        class _Spy:
            def __init__(self, real):
                self._real = real

            def close(self) -> None:
                self._real.close()
                closed["n"] += 1

            def __getattr__(self, name: str) -> object:
                return getattr(self._real, name)

        fake_backend = mock.Mock(wraps=real_backend)
        fake_backend.connection = _Spy(real_conn)
        get_backend.return_value = fake_backend

        result = migrate(conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z")
        assert result == 3
        # The backend's connection was closed by migrate() ...
        assert closed["n"] >= 1
        # ... and it is really closed: executing on it now fails.
        with pytest.raises(sqlite3.ProgrammingError):
            real_conn.execute("SELECT 1")
    conn.close()


# --- issue b8p.37.4: MigrationChanged guard and checksum backfill ---------
#
# yoyo records only a migration's *id*, so an edited migration file is invisible
# to yoyo. The runner keeps its own sha256 per applied migration. On open it
# compares each applied id's stored checksum against the shipped file: a mismatch
# raises MigrationChanged and touches nothing; an applied id with no checksum row
# (a crash between yoyo's record and ours, or a DB from an earlier step) is
# backfilled with the current file's hash and a warning is logged.


def test_edited_applied_migration_raises_migration_changed(tmp_path):
    path = tmp_path / "library.db"
    conn = open_conn(path)
    # Apply the real 0001 (through a 0001-only dir: the shipped dir now
    # holds 0002), which records its content checksum.
    only_0001 = tmp_path / "only_0001"
    only_0001.mkdir()
    _copy_shipped_0001(only_0001)
    migrate(conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z", migrations_dir=only_0001)

    # Now "edit" 0001 after it was applied: a migrations dir whose 0001 differs.
    edited_dir = tmp_path / "migrations"
    edited_dir.mkdir()
    edited_dir.joinpath("0001_initial.sql").write_text(
        "CREATE TABLE hacked (x INTEGER);\n", encoding="utf-8"
    )
    with pytest.raises(MigrationChanged) as exc:
        migrate(conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z", migrations_dir=edited_dir)
    assert str(exc.value) == "0001_initial"
    # Nothing was applied: user_version is still 1, the DB gained no new schema.
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    assert "hacked" not in {r[0] for r in conn.execute("SELECT name FROM sqlite_master").fetchall()}
    conn.close()


def test_missing_checksum_row_is_backfilled_with_warning(tmp_path, caplog):
    path = tmp_path / "library.db"
    conn = open_conn(path)
    try:
        migrate(conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z")
        # Simulate a crash between yoyo recording the migrations and the
        # runner writing their checksum rows: delete the checksums but keep
        # the yoyo records.
        conn.execute("DELETE FROM migration_checksums")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM migration_checksums").fetchone()[0] == 0

        with caplog.at_level(logging.WARNING, logger="organize_music.db.migrations"):
            again = migrate(conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z")
        assert again == 3
        # The row was backfilled with the current file's hash.
        row = conn.execute(
            "SELECT sha256 FROM migration_checksums WHERE migration_id = '0001_initial'"
        ).fetchone()
        assert row is not None
        shipped = available()[0][1].encode("utf-8")
        assert row["sha256"] == hashlib.sha256(shipped).hexdigest()
        # A warning was logged about the backfill.
        assert any("checksum" in rec.message.lower() for rec in caplog.records)
    finally:
        conn.close()


# --- issue l2o: apply any number of pending migrations in one migrate() call --
#
# Before the fix, migrate() committed the caller's connection only after the
# whole apply loop. record_checksum() INSERTed on the caller's conn without
# committing, so the next iteration's backend.apply_one (which runs on yoyo's
# own connection to the same file) could not get the write lock the caller held
# and blocked until sqlite's busy timeout: "database is locked". Every prior
# test applies exactly one migration per call, so none caught it.


def _fake_0003(dir: Path) -> None:
    """Add a trivial third migration to a temp migrations dir."""
    (dir / "0003_fake.sql").write_text("CREATE TABLE marker_0003 (x INTEGER);\n", encoding="utf-8")


def test_two_pending_migrations_apply_in_one_call(tmp_path):
    """A fresh DB with 0001 and 0002 both pending applies both in one migrate().

    The regression: two pending migrations in a single call left the caller's
    connection holding an open write transaction across the second
    apply_one, so the second migration deadlocked on the busy timeout. The call
    must instead apply both and land on user_version 2 with a checksum row for
    each migration.
    """
    path = tmp_path / "library.db"
    conn = open_conn(path)
    try:
        fake_dir = tmp_path / "migrations"
        fake_dir.mkdir()
        _copy_shipped_0001(fake_dir)
        _fake_0002(fake_dir)

        version = migrate(
            conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z", migrations_dir=fake_dir
        )
        assert version == 2
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        # Both migrations are recorded in yoyo's own table ...
        ids = [r[0] for r in conn.execute("SELECT migration_id FROM _yoyo_migration").fetchall()]
        assert ids == ["0001_initial", "0002_fake"]
        # ... and both have a content checksum row.
        checksum_ids = {
            r[0] for r in conn.execute("SELECT migration_id FROM migration_checksums").fetchall()
        }
        assert checksum_ids == {"0001_initial", "0002_fake"}
        # Both migrations' schema landed.
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master").fetchall()}
        assert "marker_0002" in names
        assert "files" in names
    finally:
        conn.close()


def test_db_two_versions_behind_catches_up_in_one_call(tmp_path):
    """A DB at version 1 with 0002 and 0003 pending catches up to 3 in one call."""
    path = tmp_path / "library.db"
    now = "2026-03-01T12:00:00Z"
    backups = tmp_path / "backups"

    fake_dir = tmp_path / "migrations"
    fake_dir.mkdir()
    _copy_shipped_0001(fake_dir)
    _fake_0002(fake_dir)
    _fake_0003(fake_dir)

    conn = open_conn(path)
    try:
        # Land the DB at version 1 with a single-migration dir (no deadlock).
        single = tmp_path / "only_0001"
        single.mkdir()
        _copy_shipped_0001(single)
        assert migrate(conn, path, backups, now, migrations_dir=single) == 1

        # Now two migrations are pending at once: the caller must apply both
        # and reach user_version 3 without deadlocking on the busy timeout.
        version = migrate(conn, path, backups, now, migrations_dir=fake_dir)
        assert version == 3
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        ids = [r[0] for r in conn.execute("SELECT migration_id FROM _yoyo_migration").fetchall()]
        assert ids == ["0001_initial", "0002_fake", "0003_fake"]
        checksum_ids = {
            r[0] for r in conn.execute("SELECT migration_id FROM migration_checksums").fetchall()
        }
        assert checksum_ids == {"0001_initial", "0002_fake", "0003_fake"}
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master").fetchall()}
        assert "marker_0002" in names
        assert "marker_0003" in names
    finally:
        conn.close()


# --- issue dy0: MigrationChanged leaves no open transaction -----------------
#
# verify_checksums walked applied ids in sorted order and backfilled a missing
# checksum row (an uncommitted INSERT) before a later id's mismatch could
# raise MigrationChanged. That left the caller's connection holding an open
# write transaction: a later conn.commit() would persist the backfill row,
# and the DB stayed write-locked until the caller rolled back.


def test_migration_changed_after_a_missing_row_writes_nothing(tmp_path):
    """A mismatch that lands after a backfill leaves nothing written.

    Repro: 0001 and 0002 applied in two calls; then DELETE 0001's checksum
    row and commit, and edit 0002's file. migrate() must raise
    MigrationChanged('0002_fake') with the caller's connection holding no
    transaction, so no backfill row exists and nothing can be committed.
    """
    path = tmp_path / "library.db"
    conn = open_conn(path)
    backups = tmp_path / "backups"
    fake_dir = tmp_path / "migrations"
    fake_dir.mkdir()
    _copy_shipped_0001(fake_dir)
    _fake_0002(fake_dir)

    single = tmp_path / "only_0001"
    single.mkdir()
    _copy_shipped_0001(single)
    try:
        # Apply 0001 and 0002 in two calls (the issue's repro).
        assert migrate(conn, path, backups, "2026-01-01T00:00:00Z", migrations_dir=single) == 1
        assert migrate(conn, path, backups, "2026-01-02T00:00:00Z", migrations_dir=fake_dir) == 2
        checksum_ids = {
            r[0] for r in conn.execute("SELECT migration_id FROM migration_checksums").fetchall()
        }
        assert checksum_ids == {"0001_initial", "0002_fake"}

        # DELETE the 0001 checksum row (keep yoyo's record) and commit ...
        conn.execute("DELETE FROM migration_checksums WHERE migration_id = '0001_initial'")
        conn.commit()
        # ... then edit 0002's file after it applied.
        fake_dir.joinpath("0002_fake.sql").write_text(
            "CREATE TABLE marker_0002_edited (x INTEGER);\n", encoding="utf-8"
        )
        # Snapshot the DB file AFTER the setup writes: the refused call must
        # leave it byte-identical.
        db_bytes = path.read_bytes()

        with pytest.raises(MigrationChanged) as exc:
            migrate(conn, path, backups, "2026-01-03T00:00:00Z", migrations_dir=fake_dir)
        assert str(exc.value) == "0002_fake"

        # The caller's connection holds no open write transaction ...
        assert conn.in_transaction is False
        # ... so the backfill row does not exist in the caller's view: only
        # 0002's checksum row is there.
        rows = [
            r[0]
            for r in conn.execute(
                "SELECT migration_id FROM migration_checksums ORDER BY migration_id"
            ).fetchall()
        ]
        assert rows == ["0002_fake"]
        # ... and nothing was persisted either: a fresh connection (no
        # transaction of its own) sees the same single row.
        second = open_conn(path)
        try:
            rows_second = [
                r[0]
                for r in second.execute(
                    "SELECT migration_id FROM migration_checksums ORDER BY migration_id"
                ).fetchall()
            ]
            assert rows_second == ["0002_fake"]
        finally:
            second.close()
        # The file on disk is byte-identical to the pre-call snapshot.
        assert path.read_bytes() == db_bytes
        # No backup was taken: the refusal happens before any backup.
        backups_second = [p for p in backups.iterdir() if p.name.startswith("library-v2")]
        assert backups_second == []
    finally:
        conn.close()


# --- issue 3yw: migrate() runs under the single-writer lock -----------------
#
# b8p.37 item 1: "Run only inside WriterLock (db/connection.py)". migrate()
# takes an optional ``lock_path``; when given it acquires ``WriterLock`` on
# that path before anything happens and releases it on every exit (success,
# refusal, crash). A second concurrent migrate() on the same lock -- another
# process, or another fd in this one (flock conflicts per open file
# description) -- is refused with WriterBusy before touching the database.
# The crash matrix for the backup step: a crash during or right after the
# backup write is recovered by re-running migrate() on a fresh connection.


def _pending_setup(tmp_path: Path) -> tuple[Path, sqlite3.Connection, Path, Path]:
    """A v1 DB (real 0001 applied) plus a temp migrations dir holding 0001+0002.

    Returns (db_path, conn, migrations_dir, backups_dir): 0002_fake is pending
    on an existing schema, so a migrate() takes a backup and then applies it.
    """
    path = tmp_path / "library.db"
    conn = open_conn(path)
    # Land on v1 with a 0001-only dir: the shipped dir now holds 0002, and a
    # v2 DB would leave nothing pending in fake_dir below.
    only_0001 = tmp_path / "only_0001"
    only_0001.mkdir()
    _copy_shipped_0001(only_0001)
    migrate(conn, path, tmp_path / "backups", "2026-01-01T00:00:00Z", migrations_dir=only_0001)
    fake_dir = tmp_path / "migrations"
    fake_dir.mkdir()
    _copy_shipped_0001(fake_dir)
    _fake_0002(fake_dir)
    return path, conn, fake_dir, tmp_path / "backups"


def _schema_names(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master").fetchall()}


def _yoyo_ids(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT migration_id FROM _yoyo_migration").fetchall()]


def _checksum_ids(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT migration_id FROM migration_checksums").fetchall()}


def test_migrate_runs_under_writer_lock(tmp_path):
    """migrate(lock_path=...) holds WriterLock for the whole call.

    While the lock is held by someone else (the server), a concurrent
    migrate() is refused with WriterBusy and touches nothing. When the lock
    is free the call migrates, holds the lock at its first disk change, and
    releases it on return.
    """
    path, conn, fake_dir, backups = _pending_setup(tmp_path)
    now = "2026-03-01T12:00:00Z"
    lock_path = tmp_path / "state" / "writer.lock"
    lock_path.parent.mkdir()  # the state dir exists (owned by the state holder)
    try:
        # Refused: another holder has the writer lock.
        with WriterLock(lock_path):
            with pytest.raises(WriterBusy):
                migrate(conn, path, backups, now, migrations_dir=fake_dir, lock_path=lock_path)
        # The refused call touched nothing: still v1, no backup, no 0002.
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert not backups.exists() or list(backups.iterdir()) == []
        assert "marker_0002" not in _schema_names(conn)
        # Free lock: the call runs. At its first disk change (the backup) it
        # must already hold the lock: a fresh fd cannot take it.
        real_backup = migrations_mod._backup

        def held_probe(c, b, old, t):
            with pytest.raises(WriterBusy):
                with WriterLock(lock_path):
                    pass
            real_backup(c, b, old, t)

        with mock.patch.object(migrations_mod, "_backup", side_effect=held_probe):
            version = migrate(
                conn, path, backups, now, migrations_dir=fake_dir, lock_path=lock_path
            )
        assert version == 2
        # The lock is released on return: re-acquirable.
        with WriterLock(lock_path):
            pass
    finally:
        conn.close()


def test_second_concurrent_migrate_is_refused(tmp_path):
    """A second PROCESS holding the lock refuses this process's migrate().

    The server-vs-CLI scenario: a holder takes the flock in another process;
    while it is held, migrate(lock_path=...) raises WriterBusy and touches
    nothing. Once the holder exits, the same call completes.
    """
    path, conn, fake_dir, backups = _pending_setup(tmp_path)
    now = "2026-03-01T12:00:00Z"
    lock_path = tmp_path / "state" / "writer.lock"
    lock_path.parent.mkdir()  # the state dir exists (owned by the state holder)
    holder_src = (
        "import fcntl, os, sys, time\n"
        f"fd = os.open({str(lock_path)!r}, os.O_RDWR | os.O_CREAT)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "sys.stdout.write('held\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(60)\n"
    )
    holder = subprocess.Popen([sys.executable, "-c", holder_src], stdout=subprocess.PIPE, text=True)
    try:
        try:
            assert holder.stdout.readline().strip() == "held"
            with pytest.raises(WriterBusy):
                migrate(conn, path, backups, now, migrations_dir=fake_dir, lock_path=lock_path)
            # The refused call touched nothing.
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
            assert not backups.exists() or list(backups.iterdir()) == []
            assert "marker_0002" not in _schema_names(conn)
        finally:
            holder.kill()
            holder.wait()
        # The holder is gone: the same call now completes.
        assert migrate(conn, path, backups, now, migrations_dir=fake_dir, lock_path=lock_path) == 2
    finally:
        conn.close()


def test_crash_after_backup_before_apply_recovers(tmp_path):
    """Crash right after the backup is written; recovery = re-run migrate().

    The backup step completes (the file is on disk), then power dies before
    any migration applies. The live DB is untouched. A fresh connection
    re-runs migrate(): it backs up again, applies 0002, and lands on a
    consistent v2 -- and the writer lock is released by the crashed call.
    """
    path, conn, fake_dir, backups = _pending_setup(tmp_path)
    now = "2026-03-01T12:00:00Z"
    lock_path = tmp_path / "state" / "writer.lock"
    real_backup = migrations_mod._backup

    def crash_after(c, b, old, t):
        real_backup(c, b, old, t)
        raise SimulatedCrash("crash after the backup, before apply")

    try:
        with mock.patch.object(migrations_mod, "_backup", side_effect=crash_after):
            with pytest.raises(SimulatedCrash):
                migrate(conn, path, backups, now, migrations_dir=fake_dir, lock_path=lock_path)
        # The crash left the backup on disk ...
        assert (backups / f"library-v1-{now}.db").exists()
        # ... but the live DB is untouched: still v1, 0002 absent and unrecorded.
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert "marker_0002" not in _schema_names(conn)
        assert _yoyo_ids(conn) == ["0001_initial"]
    finally:
        conn.close()
    # The crashed call released the writer lock: it is re-acquirable.
    with WriterLock(lock_path):
        pass
    # Recovery: a fresh connection re-runs migrate and reaches consistent v2.
    conn2 = open_conn(path)
    try:
        assert migrate(conn2, path, backups, "2026-03-02T00:00:00Z", migrations_dir=fake_dir) == 2
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == 2
        assert "marker_0002" in _schema_names(conn2)
        assert _yoyo_ids(conn2) == ["0001_initial", "0002_fake"]
        assert _checksum_ids(conn2) == {"0001_initial", "0002_fake"}
    finally:
        conn2.close()


def test_crash_during_backup_recovers(tmp_path):
    """Crash in the middle of writing the backup; recovery = re-run migrate().

    The backup write is interrupted before the file is complete; the live DB
    is untouched. Re-running migrate() takes a fresh backup and applies 0002.
    """
    path, conn, fake_dir, backups = _pending_setup(tmp_path)
    now = "2026-03-01T12:00:00Z"
    lock_path = tmp_path / "state" / "writer.lock"

    def crash_during(c, b, old, t):
        raise SimulatedCrash("crash during the backup write")

    try:
        with mock.patch.object(migrations_mod, "_backup", side_effect=crash_during):
            with pytest.raises(SimulatedCrash):
                migrate(conn, path, backups, now, migrations_dir=fake_dir, lock_path=lock_path)
        # The live DB is untouched: still v1, 0002 absent and unrecorded.
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert "marker_0002" not in _schema_names(conn)
        assert _yoyo_ids(conn) == ["0001_initial"]
    finally:
        conn.close()
    # The crashed call released the writer lock: it is re-acquirable.
    with WriterLock(lock_path):
        pass
    # Recovery: a fresh connection re-runs migrate and reaches consistent v2.
    conn2 = open_conn(path)
    try:
        assert migrate(conn2, path, backups, "2026-03-02T00:00:00Z", migrations_dir=fake_dir) == 2
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == 2
        assert "marker_0002" in _schema_names(conn2)
        assert _yoyo_ids(conn2) == ["0001_initial", "0002_fake"]
        assert _checksum_ids(conn2) == {"0001_initial", "0002_fake"}
    finally:
        conn2.close()


# --- issue 1bf: pin the shipped 0002_fingerprint end-to-end ------------------
#
# The hpg.2 review of the fingerprint schema (hpg.1) found the shipped 0002 is
# only checked for column presence and checksum recording; backup-first with
# the real 0002 and the edited-real-0002 refusal were proven by review-time
# probes only. The generic mechanisms are pinned for 0001 and for a fake 0002,
# but a future change that special-cased 0002_fingerprint would slip through.
# These two tests pin the shipped file itself end-to-end.


def test_v1_db_backups_before_the_real_0002_applies(tmp_path):
    """A v1 DB takes an online backup before the shipped 0002 applies.

    The generic backup-first behavior is pinned with a fake 0002
    (test_backup_is_taken_before_a_pending_migration_applies); this pins it
    with the real 0002_fingerprint, so a change that special-cased the shipped
    file would be caught. The backup must predate 0002: its files table has
    none of the three fingerprint columns.
    """
    path = tmp_path / "library.db"
    now = "2026-03-01T12:00:00Z"
    backups = tmp_path / "backups"

    conn = open_conn(path)
    try:
        # Land on v1 with a 0001-only dir (the shipped dir now holds 0002);
        # from there the real 0002 is pending on an existing schema.
        only_0001 = tmp_path / "only_0001"
        only_0001.mkdir()
        _copy_shipped_0001(only_0001)
        assert migrate(conn, path, backups, now, migrations_dir=only_0001) == 1

        # The shipped dir applies the real 0002 and 0003: user_version 1 > 0,
        # so a backup is taken BEFORE they apply.
        assert migrate(conn, path, backups, now) == 3
        backup = backups / f"library-v1-{now}.db"
        assert backup.exists()
        # The backup predates 0002: its files table has none of the three
        # fingerprint columns ...
        backup_conn = open_conn(backup)
        try:
            assert fingerprint_columns(backup_conn) == set()
        finally:
            backup_conn.close()
        # ... and the live files table has all three.
        assert fingerprint_columns(conn) == {
            "fingerprint",
            "fingerprint_size",
            "fingerprint_mtime_ns",
        }
    finally:
        conn.close()


def test_edited_applied_0002_raises_migration_changed(tmp_path):
    """An edited applied 0002_fingerprint.sql is refused with MigrationChanged.

    The generic refusal is pinned for 0001 (test_edited_applied_migration_
    raises_migration_changed) and a fake 0002
    (test_migration_changed_after_a_missing_row_writes_nothing); this pins it
    with the real 0002_fingerprint, so a change that special-cased the shipped
    file would be caught. The refusal comes from the content checksum: the
    edit appends a comment only, with the same filename and same SQL effect.
    """
    path = tmp_path / "library.db"
    conn = open_conn(path)
    backups = tmp_path / "backups"
    # A fresh DB through the shipped dir: all migrations apply and their
    # checksum rows are recorded (a fresh DB takes no backup).
    assert migrate(conn, path, backups, "2026-01-01T00:00:00Z") == 3

    # Now "edit" 0002_fingerprint.sql after it was applied: a migrations dir
    # with the real 0001 plus the shipped 0002 with one comment line
    # appended. Same filename, same SQL effect -- only the content checksum
    # differs. The unedited 0003 stays in the dir: without it the call would
    # be refused as SchemaTooNew (a version-3 DB against version-2 code)
    # before the checksum check runs.
    edited_dir = tmp_path / "migrations"
    edited_dir.mkdir()
    _copy_shipped_0001(edited_dir)
    (edited_dir / "0002_fingerprint.sql").write_text(
        available()[1][1].rstrip("\n") + "\n-- edited after it applied\n",
        encoding="utf-8",
    )
    _copy_shipped_0003(edited_dir)
    # Snapshot AFTER the setup writes: the refused call must leave the file
    # byte-identical.
    db_bytes = path.read_bytes()

    with pytest.raises(MigrationChanged) as exc:
        migrate(conn, path, backups, "2026-01-02T00:00:00Z", migrations_dir=edited_dir)
    assert str(exc.value) == "0002_fingerprint"
    # The DB file is byte-identical: the refusal happens before any write.
    assert path.read_bytes() == db_bytes
    # No backup was taken: the refusal happens before any backup.
    assert not backups.exists() or list(backups.iterdir()) == []
    conn.close()
