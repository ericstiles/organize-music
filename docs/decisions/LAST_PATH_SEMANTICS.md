# Decision: `files.last_path` semantics

- **Bead:** `organize_music-10g`
- **Date:** 2026-12-22
- **Status:** decided
- **Decision:** `last_path` means **the path the most recent write set** (the
  last written path, i.e. the last known location). The codebase's existing
  last-written-path convention is kept; no code change is made.

## The question

`organize_music-cy0` — the open `review-fix` for the merged scan job (PR #114 /
`organize_music-6tj.8`) — prescribes that `files_scan._update_row`'s
`moved_externally` branch write `last_path = row.path` (the **old** path, the
path before this move) "to correctly preserve the history of the move". Every
existing path writer and consumer in the codebase implements the opposite
convention: `last_path = <the path this write set>`. This decision adjudicates
which meaning `last_path` has, and aligns the writers and consumers with it.

## Decision

**`last_path` = the path the most recent write set** (the last written path).
Concretely, `last_path` always equals the value just written into `path`:
- a fresh insert sets `last_path = path` (both meanings agree);
- an app-initiated move (`files_write.update_path`) sets `last_path = new_path`;
- a scan-detected external move (`files_scan._update_row`, `moved_externally`)
  sets `last_path = entry.path` (the new location).

The net effect: `last_path` is the **last known location** of the file. It is
what the gone-row display fallback (`row.path or row.last_path`) shows when
`path → NULL`. Move history is **not** the job of `last_path`; it lives in the
`events` table.

## Evidence (all verified on `origin/main`)

**Writers — all already set `last_path = <the path written>`:**

| writer | location | writes |
|---|---|---|
| `FilesRepo.insert_scanned` | `db/files_repo.py:87` | `last_path = rel` (path at insert) |
| `update_path` (b8p.14) | `db/files_write.py:59-62` | `last_path = new_path` |
| `_update_row` `moved_externally` | `db/files_scan.py:93-99` | `last_path = entry.path` (new path) |

**Consumers — all read `last_path` as the last known location:**

- Schema: `last_path TEXT NOT NULL, -- kept after the file is gone`
  (`db/migrations/0001_initial.sql:10`; mirrored in `docs/WEB_UI_PLAN.md:205`),
  with `CHECK ((status='gone') = (path IS NULL))` and
  `CHECK ((path IS NULL) = (path_key IS NULL))` (lines 26-27). It survives
  `path → NULL`, which only makes sense as the last known location.
- UI display fallback for gone rows: `row.path or row.last_path` in
  `web/templates/files.html:28`, `web/templates/rename_one.html:2,7`, and
  `web/routes_rename_one.py:69` (`_basename`).
- Readers projecting the column: `db/files_repo.py:136,147`,
  `db/files_query.py:158,169`.

**Tests already pin the last-written-path convention:**
`tests/db/test_files_write.py:68`, `tests/db/test_files_repo.py:52`,
`tests/db/test_files_scan.py:124`.

**Move history already exists, in the column designed for it:**
`files_scan._detail_json` writes `detail_json["from"] = row.path` for
`moved_externally` (`db/files_scan.py:130-133`), pinned at
`tests/db/test_files_scan.py:130`. The `events` table
(`0001_initial.sql:100-106`) is the history mechanism.

## Rationale (why the convention wins)

1. **The column's documented purpose is the gone-row display, not move history.**
   The schema comment ("kept after the file is gone") and the `CHECK`
   constraints make its job explicit: when `path → NULL`, `last_path` is what
   the UI shows the user. Under old-path, a file moved `A→B` then deleted would
   display `A` (a place it last *left*), not `B` (where it actually went
   missing) — the wrong answer for someone hunting a missing file.

2. **The history `cy0` wants is already preserved — in `events`.** The
   reviewer's stated goal ("correctly preserve the history of the move") is
   already satisfied by the `moved_externally` event's `detail_json["from"]`.
   Duplicating the `from` into `last_path` stores history in the wrong column
   and breaks that column's actual job.

3. **Consistency across every writer and consumer.** The three writers agree and
   every UI consumer relies on "last known location". An old-path exception in
   `files_scan` alone would make `moved_externally` rows disagree with every
   other row: the *same physical move* would yield a different `last_path`
   depending on whether the app performed it (`update_path`) or the scan
   detected it (`files_scan`).

4. **Multiple moves decide it.** A file moved `A→B→C` then gone shows `C`
   (correct last location) under the convention, but `B` under old-path — wrong
   for the display in both the single- and multi-move cases after a deletion.
   The full chain `A→B→C` is preserved in `events` regardless.

5. **It keeps reviewed, approved code stable.** `update_path` was approved under
   this semantics in `docs/reviews/organize_music-b8p.15.md`. Flipping it would
   re-litigate approved code and rewrite passing tests for no functional gain —
   the gain (history) already lives in `events`.

## Alternative rejected (old-path) and its trade-off

If the old path won, `last_path` would be "the path before the last path
change". The explicit trade-off (accepted/declared per the issue design): a
gone-after-move row displays the **pre-move** path, and after multiple moves it
displays the **immediately-preceding** path (the final location is lost from the
column, though retained in `events`). That display trade-off conflicts with the
schema comment and every existing consumer, which is why it is rejected. Had it
been chosen, `files_write.update_path` + `insert_scanned`-dependent tests +
`test_files_scan.py:124` + the display templates + the schema comment would have
had to change together in one coordinated pass.

## Edge cases

- **Fresh insert:** both semantics agree (`last_path = path`). No divergence.
- **Single move `A→B`:** the only divergence. Convention → `last_path = B`
  (correct last location); old-path → `last_path = A`.
- **Move then further move `A→B→C`:** convention → `last_path = C` (correct);
  old-path → `last_path = B` (intermediate, wrong for display after a later
  deletion). `events` keep the full chain in both cases.
- **`rename_one` preview fallback for gone files**
  (`web/routes_rename_one.py:69`): renders the last known location under the
  convention; would render the pre-move path under old-path.

## Consequence

- **No code diff.** `origin/main` already implements the convention
  consistently; this decision confirms it. The only change is this note.
- **`organize_music-cy0`:** its prescription is based on a misdiagnosis (it
  wants history in a column whose job is the last-known-location display; the
  history already exists in `events`). Additionally, `cy0` is stale: its PR #114
  is merged (`organize_music-6tj.8` closed "merged PR #114"), so its "fix on the
  PR / do not open a new PR" framing no longer applies. **Owner action:**
  update or close `cy0` with this rationale. This agent does not close it.

## References

- `organize_music-cy0` (review-fix, PR #114) — the dissenting prescription.
- `docs/reviews/organize_music-6tj.9.md` (findings, filed `organize_music-10g`).
- `docs/reviews/organize_music-b8p.15.md` (approval of `files_write.update_path`).
- `db/migrations/0001_initial.sql`, `db/files_repo.py`, `db/files_write.py`,
  `db/files_scan.py`, `web/templates/files.html`,
  `web/templates/rename_one.html`, `web/routes_rename_one.py`.
