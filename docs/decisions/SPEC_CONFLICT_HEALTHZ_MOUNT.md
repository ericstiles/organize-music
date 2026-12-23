# Record: spec conflict in `test_healthz_returns_200_json` (g5v mount fix)

- **Bead:** `organize_music-ef8`
- **Date:** 2026-12-22
- **Status:** recorded
- **Discovered from:** `organize_music-g5v` (fixed in PR #65, merged)
- **Rule:** the spec-conflict rule — AGENTS_NEW_ISSUE.md §9 ("if a test
  contradicts the issue, say which and file it as a spec conflict")

## What happened

`organize_music-g5v` reported that `/healthz` kept answering
`library_mounted: true` after the library drive was unmounted: the check was
folder **existence** (`Path(mount).exists()`), and a mount point lingers as an
empty directory after the SSD is unmounted or unplugged, so the probe never
saw the outage. The fix (PR #65, commit b4e632e) made the check probe a real
mount — `os.path.ismount()` — with a docstring recording the chosen semantics
(the configured `library_mount` must be the mount point itself). That check
now lives in `src/organize_music/mount.py::is_mount_point` (wrapping
`os.path.ismount`), used by `_healthz` in `src/organize_music/web/app.py`.

Applying that fix required updating one pre-existing test whose assertion
contradicted the issue text. This document records why, so a future reviewer
understands the change without re-deriving it.

## The conflict

Before the fix, `tests/web/test_files_page.py::test_healthz_returns_200_json`
pointed `library_mount` at a **plain tmp directory** (no `ismount` patch) and
asserted `body["library_mounted"] is True`:

    def test_healthz_returns_200_json(tmp_path: Path) -> None:
        c = client(tmp_path)
        resp = c.get("/healthz")
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["db"] is True
        assert body["library_mounted"] is True

Issue `organize_music-g5v` requires the opposite for that input: a plain tmp
directory *exists* but is *not* a mount point, so under the corrected
`os.path.ismount()` check it must report `library_mounted: false`. The old
assertion (`True` for a plain directory) encodes the old existence-based
behavior the fix exists to remove. The pre-fix test and the issue text
directly contradict.

Per the spec-conflict rule, a pre-existing test that contradicts the issue text
and is changed as a result must be named in the PR body and filed as a
spec-conflict record. The change was named in PR #65's "Spec conflict (one
pre-existing test changed)" section; this bead and this document are the filed
record.

## Resolution

PR #65 changed the test's **setup, not its assertions.** It now simulates the
mounted state the corrected check requires —
`monkeypatch.setattr("os.path.ismount", <fake that returns True for the
configured path>)` — instead of relying on a plain directory's existence. The
assertions (`200`, `ok`, `db`, `library_mounted`) are unchanged; only the
mechanism that reaches the mounted state changed. The plain-directory →
not-mounted case the issue demands is now pinned by the new regression tests in
`tests/web/test_healthz.py` (`test_healthz_plain_dir_is_not_mounted`,
`test_healthz_reports_mounted_when_ismount_true`,
`test_healthz_missing_mount_dir_is_not_mounted`, and
`test_healthz_reports_unmounted_when_ismount_false_for_mounted_path`).

This is not a weakening of the test: the mounted behavior it asserts is
unchanged, and the case it previously reached only by accident (a plain
directory reporting mounted) is now explicitly covered as *not* mounted.

## Invariant preserved

The monkeypatch-based mount tests introduced by g5v (`tests/web/test_healthz.py`)
keep passing, and the updated `test_healthz_returns_200_json` passes under the
quality gate. No code, config, or dependency changes ship with this record — the
only change is this note (per the issue: "Expected to modify: None; if acted on,
only a docs note or bead note").

## References

- `organize_music-g5v` — the bug (closed: "PRs #63, #65, #66 rebased onto main
  and rebase-merged").
- PR #65, `fix(organize_music-g5v): probe a real mount, not folder existence, in
  /healthz` (merged; commit b4e632e) — the fix; its body's "Spec conflict"
  section names the changed test and why.
- `tests/web/test_files_page.py::test_healthz_returns_200_json` — the updated
  test (before: plain dir, no patch, asserts True; after: `ismount` patched
  True for the configured path, asserts True).
- `tests/web/test_healthz.py` — the new regression tests (plain dir, ismount
  true, missing dir, ismount false for a mounted path).
- `src/organize_music/mount.py::is_mount_point` — the corrected
  `os.path.ismount()` check; used by `_healthz` in
  `src/organize_music/web/app.py`.
- `docs/AGENTS_NEW_ISSUE.md` §9 — the spec-conflict rule.
