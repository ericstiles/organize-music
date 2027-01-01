"""Tests for the duplicates page (issue organize_music-8su.9, P3-6, PLAN §9.2/§9.3).

``GET /dupes`` renders one page (20 groups) of the duplicate groups of the
``songs`` view (issue organize_music-8su.8), biggest reclaimable first, with
a summary header (groups, extra copies, reclaimable GB) and each group's
members (path, size, bitrate, artist, title); every path links to
``/files/{id}``. No keeper choice or quarantine (cpc, Phase 9). Read-only:
a missing database is a 503, never a created file, never a 500.

The fingerprint (likely-duplicates) advisory section is tested in
``test_likely_dupes_page.py`` (split out in organize_music-5hq); both files
share their setup helpers in ``dupes_test_helpers``.
"""

from __future__ import annotations

from pathlib import Path

from tests.web.dupes_test_helpers import (
    HTML,
    Spec,
    anon_client,
    client_with,
    group_specs,
    logged_in,
)

# --- the page ---------------------------------------------------------------


def test_dupes_requires_login(tmp_path: Path) -> None:
    # No session: the JSON client gets 401, a browser is redirected to /login.
    c = anon_client(tmp_path)
    assert c.get("/dupes").status_code == 401
    resp = c.get("/dupes", headers=HTML, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"


def test_dupes_missing_db_does_not_create_it(tmp_path: Path) -> None:
    # A fresh state_dir has no library.db; a read-only request must not create
    # one, and must answer 503 rather than 500 with a traceback.
    c = logged_in(tmp_path)
    db = tmp_path / "library.db"
    resp = c.get("/dupes")
    assert resp.status_code == 503
    assert not db.exists(), "GET /dupes must not create library.db"


def test_dupes_empty_state(tmp_path: Path) -> None:
    # Hashed files with distinct hashes form no group: the empty message shows
    # and no group section is rendered.
    c = client_with(
        tmp_path,
        [
            ("a/one.mp3", 2048, {"audio_hash": "h1", "hash_kind": "audio"}),
            ("b/two.mp3", 4096, {"audio_hash": "h2", "hash_kind": "audio"}),
        ],
    )
    resp = c.get("/dupes")
    assert resp.status_code == 200
    text = resp.text
    assert "no duplicate" in text.lower()
    assert "dupe-group" not in text
    assert text.count("data-file-id=") == 0


def test_dupes_page_lists_groups_with_members(tmp_path: Path) -> None:
    # Two groups; the bigger reclaimable (group "B", 500 MiB extra) comes first.
    specs: list[Spec] = group_specs(
        "hA", [("x/a1.mp3", 10_000_000), ("x/a2.mp3", 10_000_000)]
    ) + group_specs(
        "hB",
        [("y/b1.mp3", 100_000_000), ("y/b2.mp3", 150_000_000)],
        bitrate_kbps=192,
    )
    c = client_with(tmp_path, specs)
    resp = c.get("/dupes")
    assert resp.status_code == 200
    text = resp.text
    # Both groups render, biggest reclaimable first (the b paths before the a).
    assert text.count('class="dupe-group"') == 2
    assert text.index("y/b1.mp3") < text.index("x/a1.mp3")
    # Every member is listed with its path and a link to /files/{id}.
    for name in ("x/a1.mp3", "x/a2.mp3", "y/b1.mp3", "y/b2.mp3"):
        assert name in text
    assert 'href="/files/1"' in text
    assert 'href="/files/2"' in text
    assert 'href="/files/3"' in text
    assert 'href="/files/4"' in text
    # Sizes render per member (raw bytes, as the files table does).
    assert "150000000" in text
    # The set bitrate renders; member rows carry a stable data-file-id.
    assert "192" in text
    assert text.count("data-file-id=") == 4


def test_dupes_member_without_bitrate_renders_em_dash(tmp_path: Path) -> None:
    # bitrate_kbps is NULL until the hash read; the cell shows an em dash,
    # never the double-escaped &amp;mdash; form.
    c = client_with(
        tmp_path,
        group_specs("hA", [("x/a1.mp3", 10_000_000), ("x/a2.mp3", 10_000_000)]),
    )
    resp = c.get("/dupes")
    assert resp.status_code == 200
    text = resp.text
    assert "—" in text or "&mdash;" in text
    assert "&amp;mdash;" not in text


def test_dupes_summary_header(tmp_path: Path) -> None:
    # 2 groups, 2 extra copies; reclaimable = (20 MB - 10 MB) + (250 MB - 150 MB)
    # = 110 MB = 0.11 GB in decimal GB, rendered with two decimals.
    c = client_with(
        tmp_path,
        group_specs("hA", [("x/a1.mp3", 10_000_000), ("x/a2.mp3", 10_000_000)])
        + group_specs("hB", [("y/b1.mp3", 100_000_000), ("y/b2.mp3", 150_000_000)]),
    )
    resp = c.get("/dupes")
    assert resp.status_code == 200
    text = resp.text
    assert "2 groups" in text
    assert "2 extra copies" in text
    assert "0.11 GB" in text


def test_dupes_page_zero_and_non_int_are_422(tmp_path: Path) -> None:
    c = client_with(tmp_path, group_specs("hA", [("x/a1.mp3", 10_000_000), ("x/a2.mp3", 1)]))
    assert c.get("/dupes?page=0").status_code == 422
    assert c.get("/dupes?page=abc").status_code == 422


def test_dupes_paging_20_groups_per_page(tmp_path: Path) -> None:
    # 25 groups of 2 files: page 1 holds 20 groups, page 2 the last 5.
    specs: list[Spec] = []
    for i in range(25):
        specs += group_specs(f"h{i:02d}", [(f"g{i:02d}/m1.mp3", 1000), (f"g{i:02d}/m2.mp3", 1000)])
    c = client_with(tmp_path, specs)
    page1 = c.get("/dupes")
    assert page1.status_code == 200
    assert page1.text.count('class="dupe-group"') == 20
    assert "Page 1 of 2" in page1.text
    page2 = c.get("/dupes?page=2")
    assert page2.status_code == 200
    assert page2.text.count('class="dupe-group"') == 5
    assert "Page 2 of 2" in page2.text


def test_dupes_out_of_range_page_redirects_to_last_page(tmp_path: Path) -> None:
    # 3 groups -> 1 page; page=99 must bounce to the real last page (303).
    specs: list[Spec] = []
    for i in range(3):
        specs += group_specs(f"h{i}", [(f"g{i}/m1.mp3", 1000), (f"g{i}/m2.mp3", 1000)])
    c = client_with(tmp_path, specs)
    resp = c.get("/dupes?page=99", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/dupes?page=1"


def test_dupes_escapes_html_in_tag_values(tmp_path: Path) -> None:
    payload = "<script>alert(1)</script>"
    c = client_with(
        tmp_path,
        group_specs("hA", [("x/a1.mp3", 10_000_000), ("x/a2.mp3", 10_000_000)], title=payload),
    )
    resp = c.get("/dupes")
    assert resp.status_code == 200
    # Autoescape on: the raw markup never reaches the response...
    assert payload not in resp.text
    # ...but its escaped form does, so the value is still shown.
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in resp.text


def test_dupes_page_shows_keeper_radios_and_action(tmp_path: Path) -> None:
    # cpc.3: each group's members carry a keeper radio (one per member) with
    # the D3 suggested keeper checked by default (a full tie here: both mp3s,
    # no bitrate, equal size -> the smallest (path_key, file_id), x/a1.mp3),
    # and a "Quarantine copies" action posts to /dupes/quarantine.
    c = client_with(
        tmp_path,
        group_specs("hA", [("x/a1.mp3", 10_000_000), ("x/a2.mp3", 10_000_000)]),
    )
    resp = c.get("/dupes")
    assert resp.status_code == 200
    text = resp.text
    assert text.count('name="keeper"') == 2  # one radio per member
    # x/a1.mp3 is file_id 1 (inserted first) and the suggested keeper.
    assert 'value="1" checked' in text
    assert 'value="2" checked' not in text
    assert "Quarantine copies" in text
    assert 'action="/dupes/quarantine"' in text
