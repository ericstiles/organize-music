"""Tests for safe FTS5 MATCH expressions (PLAN §9.5, issue 6tj.11).

``match_expr`` turns user text into a quoted-phrase FTS5 MATCH expression
(operators and quotes in the input stay inert), and ``files_query`` applies
it as ``file_id IN (SELECT rowid FROM files_fts WHERE files_fts MATCH ?)``:
``q`` filters the library by path, artist, album or title (implicit AND).
"""

import sqlite3
from pathlib import Path

from organize_music.db import migrate
from organize_music.db.files_query import FileQuery, count, query
from organize_music.db.files_repo import FilesRepo
from organize_music.db.search import match_expr
from organize_music.models import FileRecord

NOW = "2026-01-01T00:00:00Z"


def open_conn(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def migrated(tmp_path: Path) -> sqlite3.Connection:
    """A fresh, migrated library.db (version 1) with a writer connection."""
    path = tmp_path / "library.db"
    conn = open_conn(path)
    migrate(conn, path, tmp_path / "backups", NOW)
    return conn


def record(name: str, **overrides: object) -> FileRecord:
    vals: dict[str, object] = {"path": name, "size": 1024, "mtime_ns": 1_700, "ext": "mp3"}
    vals.update(overrides)
    return FileRecord(**vals)


def insert_file(conn: sqlite3.Connection, repo: FilesRepo, name: str, **tags: object) -> int:
    """Insert a freshly scanned file, then set the ``tags`` columns on the row."""
    kind = str(tags.pop("kind", "audio"))
    fid = repo.insert_scanned(record(name), kind, NOW)
    if tags:
        cols = ", ".join(f"{c} = ?" for c in tags)
        conn.execute(f"UPDATE files SET {cols} WHERE file_id = ?", (*tags.values(), fid))
    return fid


def ids(rows) -> list[int]:
    return [r.file_id for r in rows]


# --- match_expr (pure) -------------------------------------------------------


def test_empty_input_yields_none():
    assert match_expr("") is None
    assert match_expr("   ") is None
    assert match_expr("\t\n  ") is None


def test_single_token_becomes_a_quoted_phrase():
    assert match_expr("carbon") == '"carbon"'


def test_multiple_tokens_join_with_implicit_and():
    assert match_expr("carbon leaf") == '"carbon" "leaf"'
    # Runs of any whitespace split the text; no empty tokens survive.
    assert match_expr("  carbon \t leaf\n") == '"carbon" "leaf"'


def test_internal_quotes_are_doubled():
    # A token containing two quotes gets each one doubled, then is wrapped.
    assert match_expr('say "hi"') == '"say" """hi"""'
    # A lone double quote becomes an escaped quote inside a phrase.
    assert match_expr('"') == '""""'


def test_fts5_operators_are_inert_when_quoted():
    assert match_expr("*") == '"*"'
    assert match_expr("OR") == '"OR"'
    assert match_expr("NEAR(") == '"NEAR("'
    assert match_expr("-") == '"-"'
    # Operator words between real tokens stay their own quoted literals.
    assert match_expr("a OR b") == '"a" "OR" "b"'


def test_more_than_ten_tokens_are_capped_at_ten():
    ten = " ".join(f"t{i}" for i in range(10))
    ten_quoted = " ".join(f'"t{i}"' for i in range(10))
    assert match_expr(ten) == ten_quoted  # exactly ten: all kept
    assert match_expr(" ".join(f"t{i}" for i in range(11))) == ten_quoted
    assert match_expr(" ".join(f"t{i}" for i in range(30))) == ten_quoted


# --- files_query wiring (FTS against a migrated library.db) --------------------


def test_carbon_leaf_finds_the_carbon_leaf_rows(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    a = insert_file(conn, repo, "cl/01.mp3", artist="Carbon Leaf", artist_src="tag")
    b = insert_file(
        conn,
        repo,
        "cl/02.mp3",
        artist="Carbon Leaf",
        artist_src="tag",
        album="Echo Echo",
        album_src="tag",
    )
    # Each word appears, but never in the same row: AND finds neither.
    c = insert_file(conn, repo, "cs/01.mp3", artist="Carbon Steel", artist_src="tag")
    d = insert_file(conn, repo, "lf/01.mp3", title="Leaf", title_src="tag")
    insert_file(conn, repo, "zz/01.mp3")
    fq = FileQuery(q="carbon leaf")
    assert set(ids(query(conn, fq, 0, 10))) == {a, b}
    assert count(conn, fq) == 2
    # One word alone finds its rows (AND is not OR).
    assert set(ids(query(conn, FileQuery(q="carbon"), 0, 10))) == {a, b, c}
    assert set(ids(query(conn, FileQuery(q="leaf"), 0, 10))) == {a, b, d}


def test_operator_like_input_never_raises(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    insert_file(conn, repo, "x/01.mp3", artist="Carbon Leaf", artist_src="tag")
    insert_file(conn, repo, "x/02.mp3")
    for q in ('"', "*", "OR", "NEAR(", "-", 'say "hi"', "a OR b", "NEAR(a, b)", "->", "x:"):
        fq = FileQuery(q=q)
        # A bare call: any exception (e.g. a sqlite3.OperationalError from
        # MATCH) fails the test; we expect none of these to raise.
        rows = query(conn, fq, 0, 10)
        n = count(conn, fq)
        assert isinstance(rows, list) and isinstance(n, int), q


def test_diacritics_beyonce_finds_beyonce_accented(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    a = insert_file(conn, repo, "be/01.mp3", artist="Beyonc\u00e9", artist_src="tag")
    b = insert_file(conn, repo, "be/02.mp3", artist="Beyonce Knowles", artist_src="tag")
    insert_file(conn, repo, "be/03.mp3")
    fq = FileQuery(q="beyonce")
    assert set(ids(query(conn, fq, 0, 10))) == {a, b}
    assert count(conn, fq) == 2


def test_empty_q_applies_no_filter(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    insert_file(conn, repo, "a/01.mp3")
    insert_file(conn, repo, "a/02.mp3")
    base = FileQuery()
    for q in ("", "   ", "\t"):
        fq = FileQuery(q=q)
        assert ids(query(conn, fq, 0, 10)) == ids(query(conn, base, 0, 10)), q
        assert count(conn, fq) == count(conn, base) == 2


def test_q_matching_nothing_returns_no_rows(tmp_path: Path):
    conn = migrated(tmp_path)
    repo = FilesRepo(conn)
    insert_file(conn, repo, "a/01.mp3", artist="Carbon Leaf", artist_src="tag")
    insert_file(conn, repo, "a/02.mp3")
    fq = FileQuery(q="carbon zzz")
    assert query(conn, fq, 0, 10) == []
    assert count(conn, fq) == 0
