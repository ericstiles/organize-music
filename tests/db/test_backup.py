"""Online DB backups with retention pruning (PLAN C1, catalogue P2-13).

``db.backup`` copies a database through sqlite3's online backup API into
``library-<now>.db`` in a managed backups directory and prunes the oldest
``library-*.db`` files beyond ``keep`` (name order: names embed a
timestamp, so name order is chronological). Pruning touches only files
named ``library-*.db``: DB backups are not library files. The CLI command
``organize-music db backup [--also DIR]`` opens a *new read-only*
connection and takes no writer lock, so it is safe while the server runs;
a missing or unopenable database exits 2.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from organize_music import cli
from organize_music.db import WriterLock
from organize_music.db.backup import backup
from organize_music.db.connection import open_reader

ROWS = {"files": 7, "other": 3}


def make_source(tmp_path: Path) -> Path:
    """A small database with two tables of known row counts."""
    path = tmp_path / "library.db"
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE files (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
        conn.executemany(
            "INSERT INTO files (name) VALUES (?)", [(f"file {i}",) for i in range(ROWS["files"])]
        )
        conn.execute("CREATE TABLE other (id INTEGER PRIMARY KEY)")
        conn.executemany("INSERT INTO other (id) VALUES (?)", [(i,) for i in range(ROWS["other"])])
        conn.commit()
    finally:
        conn.close()
    return path


def table_counts(path: Path) -> dict[str, int]:
    conn = open_reader(path)
    try:
        return {
            "files": conn.execute("SELECT count(*) FROM files").fetchone()[0],
            "other": conn.execute("SELECT count(*) FROM other").fetchone()[0],
        }
    finally:
        conn.close()


def test_backup_writes_openable_copy_with_same_row_counts(tmp_path: Path) -> None:
    src = make_source(tmp_path)
    conn = sqlite3.connect(src)
    try:
        dest = backup(conn, tmp_path / "backups", "2026-03-01T00:00:00Z")
    finally:
        conn.close()

    assert dest == tmp_path / "backups" / "library-2026-03-01T00:00:00Z.db"
    assert dest.is_file()
    assert table_counts(dest) == ROWS  # the copy opens and matches row for row


def test_backup_copy_carries_the_same_rows(tmp_path: Path) -> None:
    src = make_source(tmp_path)
    conn = sqlite3.connect(src)
    try:
        dest = backup(conn, tmp_path / "backups", "2026-03-01T00:00:00Z")
    finally:
        conn.close()

    names = open_reader(dest).execute("SELECT name FROM files ORDER BY name").fetchall()
    assert [r[0] for r in names] == [f"file {i}" for i in range(ROWS["files"])]


def test_backup_does_not_change_the_source(tmp_path: Path) -> None:
    src = make_source(tmp_path)
    conn = sqlite3.connect(src)
    try:
        backup(conn, tmp_path / "backups", "2026-03-01T00:00:00Z")
    finally:
        conn.close()
    assert table_counts(src) == ROWS


def test_backup_from_a_read_only_connection(tmp_path: Path) -> None:
    """The CLI's source: a query-only reader, as opened by open_reader."""
    src = make_source(tmp_path)
    conn = open_reader(src)
    try:
        dest = backup(conn, tmp_path / "backups", "2026-03-01T00:00:00Z")
    finally:
        conn.close()
    assert table_counts(dest) == ROWS


def test_backup_creates_the_dest_dir_and_replaces_on_same_now(tmp_path: Path) -> None:
    src = make_source(tmp_path)
    conn = sqlite3.connect(src)
    try:
        deep = tmp_path / "nested" / "backups"
        first = backup(conn, deep, "2026-03-01T00:00:00Z")
        second = backup(conn, deep, "2026-03-01T00:00:00Z")  # same name
    finally:
        conn.close()
    assert first == second
    assert [p.name for p in deep.iterdir()] == [first.name]  # replaced, not accumulated
    assert table_counts(first) == ROWS


def test_sixteen_backups_prune_to_fourteen_oldest_first(tmp_path: Path) -> None:
    src = make_source(tmp_path)
    conn = sqlite3.connect(src)
    dest_dir = tmp_path / "backups"
    try:
        for day in range(1, 17):  # default keep=14
            backup(conn, dest_dir, f"2026-02-{day:02d}T03:00:00Z")
    finally:
        conn.close()

    names = sorted(p.name for p in dest_dir.iterdir())
    assert len(names) == 14
    assert names[0] == "library-2026-02-03T03:00:00Z.db"  # the two oldest are gone
    assert names[-1] == "library-2026-02-16T03:00:00Z.db"
    assert table_counts(dest_dir / names[0]) == ROWS


def test_fewer_than_keep_backups_prunes_nothing(tmp_path: Path) -> None:
    src = make_source(tmp_path)
    conn = sqlite3.connect(src)
    try:
        for day in range(1, 4):
            backup(conn, tmp_path / "backups", f"2026-02-{day:02d}T03:00:00Z")
    finally:
        conn.close()
    assert len(list((tmp_path / "backups").iterdir())) == 3


def test_files_not_matching_library_glob_are_never_pruned(tmp_path: Path) -> None:
    src = make_source(tmp_path)
    dest_dir = tmp_path / "backups"
    conn = sqlite3.connect(src)
    try:
        backup(conn, dest_dir, "2026-02-01T03:00:00Z")  # creates the directory
    finally:
        conn.close()
    keepers = ["readme.txt", "library-db", "my-library.db", "library-x.db~"]
    for name in keepers:  # planted after the first backup; none match library-*.db
        (dest_dir / name).write_text("keep me")
    (dest_dir / "library-dir.db").mkdir()  # a directory is not a backup file
    conn = sqlite3.connect(src)
    try:
        for day in range(2, 17):
            backup(conn, dest_dir, f"2026-02-{day:02d}T03:00:00Z")
    finally:
        conn.close()

    names = {p.name for p in dest_dir.iterdir()}
    assert set(keepers) <= names  # every non-matching file survived
    assert (dest_dir / "library-dir.db").is_dir()
    backups = [
        p.name
        for p in dest_dir.iterdir()
        if p.is_file() and p.name.startswith("library-") and p.name.endswith(".db")
    ]
    assert len(backups) == 14  # only the matching files count toward keep


# ---------------------------------------------------------------- the CLI --


class BackupEnv:
    """A state dir with a small library.db and a minimal config.yaml."""

    def __init__(self, tmp_path: Path) -> None:
        self.state = tmp_path / "state"
        self.state.mkdir()
        self.db = self.state / "library.db"
        conn = sqlite3.connect(self.db)
        try:
            conn.execute("CREATE TABLE files (id INTEGER PRIMARY KEY, name TEXT NOT NULL)")
            conn.executemany(
                "INSERT INTO files (name) VALUES (?)", [(f"file {i}",) for i in range(5)]
            )
            conn.commit()
        finally:
            conn.close()
        self.config = tmp_path / "config.yaml"
        self.config.write_text(f"state_dir: {self.state}\n", encoding="utf-8")

    def run(self, *argv: str) -> int:
        return cli.main(["db", "backup", *argv, "--config", str(self.config)])

    def hold_lock(self) -> WriterLock:
        """Acquire the writer lock (as a running server would) and keep it."""
        lock = WriterLock(self.state / "writer.lock")
        lock.__enter__()
        return lock

    def unlock(self, lock: WriterLock) -> None:
        lock.__exit__(None, None, None)


def test_cli_db_backup_writes_state_backups(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = BackupEnv(tmp_path)
    assert env.run() == 0
    assert "backup:" in capsys.readouterr().err

    backups = env.state / "backups"
    names = [p.name for p in backups.iterdir()]
    assert len(names) == 1
    assert names[0].startswith("library-") and names[0].endswith(".db")
    conn = open_reader(backups / names[0])
    try:
        assert conn.execute("SELECT count(*) FROM files").fetchone()[0] == 5
    finally:
        conn.close()


def test_cli_db_backup_needs_no_writer_lock(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The server holds the writer lock; the backup must still succeed."""
    env = BackupEnv(tmp_path)
    lock = env.hold_lock()
    try:
        code = env.run()
    finally:
        env.unlock(lock)
    assert code == 0
    assert len(list((env.state / "backups").iterdir())) == 1


def test_cli_db_backup_also_writes_a_second_copy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = BackupEnv(tmp_path)
    other = tmp_path / "ssd" / "db_backups"
    assert env.run("--also", str(other)) == 0
    capsys.readouterr()

    state_names = [p.name for p in (env.state / "backups").iterdir()]
    other_names = [p.name for p in other.iterdir()]
    assert len(state_names) == 1 and state_names == other_names  # same timestamp
    conn = open_reader(other / other_names[0])
    try:
        assert conn.execute("SELECT count(*) FROM files").fetchone()[0] == 5
    finally:
        conn.close()


def test_cli_db_backup_prunes_the_backups_dir_to_keep(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = BackupEnv(tmp_path)
    backups = env.state / "backups"
    backups.mkdir()
    for day in range(1, 16):  # fifteen old backups plus the new one = sixteen
        (backups / f"library-2026-01-{day:02d}T00:00:00Z.db").write_bytes(b"old")
    (backups / "readme.txt").write_text("keep me")

    assert env.run() == 0
    capsys.readouterr()

    names = [p.name for p in backups.iterdir()]
    assert "readme.txt" in names
    kept = [n for n in names if n.startswith("library-")]
    assert len(kept) == 14
    assert "library-2026-01-01T00:00:00Z.db" not in kept  # oldest pruned
    assert "library-2026-01-02T00:00:00Z.db" not in kept


def test_cli_db_backup_missing_database_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = BackupEnv(tmp_path)
    env.db.unlink()

    assert env.run() == 2
    assert "error:" in capsys.readouterr().err
    assert not (env.state / "backups").exists()  # nothing was written


def test_cli_db_without_subcommand_exits_2() -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["db"])
    assert exc.value.code == 2


def test_cli_db_unknown_subcommand_exits_2() -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["db", "wipe"])
    assert exc.value.code == 2
