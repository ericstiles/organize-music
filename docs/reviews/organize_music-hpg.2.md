# Review: Fingerprint schema, migration 0002 (hpg.1)

Paired review of `organize_music-hpg.1` (the fingerprint columns on `files`,
plan hpg, P3/phase3: `src/organize_music/db/migrations/0002_fingerprint.sql`
plus `tests/db/test_migrations.py`; PR #158, commit `b474a97`, merged
2026-12-26). The review target is the code as it is on `origin/main` after
hpg.1 landed (the diff `be64d38..b474a97`: 2 files, 200 insertions / 40
deletions — `0002_fingerprint.sql` +20 new, `test_migrations.py` +180/−40 —
all read line by line). At review time `origin/main` is `79e8ba8` (hpg.1 plus
the dnl.4 review doc and one unrelated `rc8` fix); the hpg.1 change is
unchanged from its merge.

## Verdict

**APPROVE.** No safety findings: the change is a pure additive schema
migration (three `ALTER TABLE ... ADD COLUMN` statements) plus test updates —
no code path can replace or delete a library file (checklist item 7 below),
and the diff is clean on the unsafe-token search. One P3 test-coverage
finding, **F-1** (the shipped 0002 is not pinned end-to-end by the in-repo
suite; both behaviors are probe-verified correct), filed as
`organize_music-1bf`; it is non-blocking — nothing about the fingerprinter
(hpg.3) depends on it.

## What the change does (and how it maps to the plan and the contract)

Sources compared line by line:

- Plan, tracker reconciliation: `docs/WEB_UI_PLAN.md:705-716` (§13) — the
  `hpg` row: "decomposed into 11 child issues `hpg.1`–`hpg.11` (schema,
  fingerprinter, fingerprint job, grouping, likely-duplicates presentation,
  paired reviews, end-of-phase review)"; the chain paragraph: "`hpg.1`
  (fingerprint columns, migration `0002`)" and "the fingerprint job reuses
  the existing `hash` job kind because a new `fingerprint` kind would need a
  `jobs`-table rebuild (a `DROP`), which the no-DROP guardrail forbids".
- Plan, motivation: `docs/PLAN.md:21-34` ("Why MD5, and what it misses") —
  "matching the same song at a different bitrate or encoding ... would need
  Chromaprint (`fpcalc`)". The fingerprint column is exactly that persistence.
- hpg.1 spec (the bead): in scope = one new migration adding three nullable
  columns mirroring the hash-stamp pattern; expected to modify = the two files
  above; forbidden = editing 0001, any DROP/rollback, a new `jobs.kind`, a new
  dependency or public API change.

Mapping (contract item → code → status):

| Contract item | Code | Status |
|---|---|---|
| One new migration `0002_fingerprint.sql` (§13: "fingerprint columns, migration `0002`") | new file, 20 lines | match |
| Three nullable columns: `fingerprint TEXT`, `fingerprint_size INTEGER`, `fingerprint_mtime_ns INTEGER` (hpg.1 §5) | `0002_fingerprint.sql:18-20`; probe P1: `PRAGMA table_info` shows the exact types, `notnull=0`, no default | match |
| `ALTER TABLE files ADD COLUMN` only — forward-only, no rebuild (hpg.1 §5, §10) | `:18-20` are the only non-comment statements | match |
| Mirrors the hash-stamp pattern: value + `(size, mtime_ns)` validity stamp | `fingerprint` ↔ `audio_hash` (`0001:21` TEXT), `fingerprint_size` ↔ `hash_size` (`0001:23` INTEGER), `fingerprint_mtime_ns` ↔ `hash_mtime_ns` (`0001:23`) | match |
| Fingerprint stored independently of `audio_hash`/`hash_kind`; no CHECK couples them (hpg.1 §7, §11) | no CHECK added in 0002; `0001:28`'s `(audio_hash IS NULL) = (hash_kind IS NULL)` untouched (probe P6: 0001 byte-identical) | match |
| Do NOT edit `0001_initial.sql` (hpg.1 §7; AGENTS_LOCAL) | `git diff --name-only be64d38..b474a97` lists only the two expected files; probe P6: identical git blob id (`3454e4d77401..`) | match |
| No DROP, no `*.rollback.sql` (hpg.1 §7; guardrail) | probe P6: no `DROP` anywhere under `src/organize_music/db/`, no `*.rollback.sql`; guardrail test passes (checklist 3) | match |
| Do NOT change 0001's `jobs.kind` CHECK (hpg.1 §7; §13: fingerprint job reuses `hash` kind) | `jobs` (`0001:108`) untouched by 0002 | match |
| No new dependency or public API change (hpg.1 §7) | probe P7: `migrations.py` diff in `b474a97` is empty; `__all__` = `["MigrationChanged", "SchemaTooNew", "available", "migrate"]` (`migrations.py:35`), matching the AGENTS_LOCAL contract; `pyproject.toml` untouched | match |
| Update the tests so the suite is green with a shipped 0002 (hpg.1 §5) | `test_migrations.py` +180/−40; 28 passed this run | match |
| Add a test asserting the new columns exist on a fresh DB (hpg.1 §5, §9) | `test_fresh_db_reaches_version_2_with_fingerprint_columns` (`:145`), incl. NULL-on-pre-existing-row | match |
| Expected to modify: exactly those two files (hpg.1 §6) | `git show b474a97 --shortstat`: 2 files changed, 200 insertions, 40 deletions | match |

## Checklist (every item answered, with evidence)

1. **Read the plan sections quoted in hpg.1 (WEB_UI_PLAN §13; PLAN "Why MD5,
   and what it misses") and compare the migration line by line.** [x] Both
   sections read in full (sources above). The migration adds exactly the
   Chromaprint persistence §13's `hpg.1` entry ("fingerprint columns,
   migration `0002`") and PLAN:30-31 ("would need Chromaprint") call for; the
   column names and types follow the hash-stamp pattern the hpg.1 spec fixes.
   No drift: the plan sections fix the what (fingerprint columns in migration
   0002), not the types; the bead fixes the types, and the code matches the
   bead line for line (mapping table above).
2. **0002_fingerprint.sql uses only ALTER TABLE files ADD COLUMN for
   fingerprint/fingerprint_size/fingerprint_mtime_ns; no DROP, no
   \*.rollback.sql, and 0001_initial.sql is byte-identical
   (git diff --name-only).** [x] `:18-20` are the only non-comment statements,
   with exactly the three named columns and types. No DROP: probe P6 (grep of
   `src/organize_music/db/` → empty) and the guardrail test (item 3). No
   `*.rollback.sql` under `src/organize_music/db/` (probe P6). 0001 byte-
   identical: `git diff --name-only be64d38..b474a97` lists only
   `0002_fingerprint.sql` and `tests/db/test_migrations.py`; probe P6 compares
   the working-tree blob id against `b474a97^` (`3454e4d77401..`, identical).
3. **The no-DROP guardrail test
   tests/db/test_migrations.py::test_package_has_no_rollback_files_and_no_drop_
   statements passes.** [x] `.venv/bin/pytest -q tests/db/test_migrations.py::
   test_package_has_no_rollback_files_and_no_drop_statements` → **1 passed**
   (this run).
4. **A fresh DB reaches user_version 2 with the three new columns (NULL on
   pre-existing rows); a v1 DB migrates with the runner's online backup taken
   first; a v2 DB is a no-op; a newer user_version still refuses with
   SchemaTooNew.** [x]
   - Fresh DB → v2 + columns: `test_fresh_db_reaches_version_2_with_
     fingerprint_columns` (`:145`) and `test_fresh_db_reaches_version_2_
     with_all_schema_objects` (`:118`); probe P1 (types TEXT/INTEGER/INTEGER,
     nullable, no default).
   - NULL on pre-existing rows: `:166-198` (a v1 DB holding a row keeps
     `(None, None, None)` after 0002 applies); probe P2 confirms.
   - v1 DB, backup first: probe P2 — `library-v1-<now>.db` exists, the
     backup's `files` table has none of the three fingerprint columns, the
     live DB has all three (the backup strictly predates 0002). The runner's
     backup path (`migrations.py:171-172`) is unchanged by hpg.1 (probe P7);
     the in-repo backup-first tests use a fake 0002 (`:254`, `:407`) — see F-1.
   - v2 DB no-op: `test_migrate_twice_is_a_noop` (`:226`) and
     `test_migrate_twice_takes_no_backup` (`:390`), both updated to 2.
   - Newer user_version: `test_user_version_newer_than_code_refuses_to_open`
     (`:240`) and `..._refuses_and_touches_nothing` (`:630`) — now stronger,
     since v99 is compared against max_available 2; probe P4 (v3 →
     `SchemaTooNew: database user_version 3 is newer than the code's schema
     version 2`, DB byte-identical, no backup).
5. **The content-checksum guard still protects both 0001 and 0002 (an edited
   applied 0002 raises MigrationChanged); db/migrations.py public API is
   unchanged.** [x]
   - 0001: `test_edited_applied_migration_raises_migration_changed` (`:783`)
     → passed.
   - 0002 checksum recorded: `test_fresh_db_records_yoyo_migration_and_
     checksum` (`:364`) now asserts `set(by_id) == {"0001_initial",
     "0002_fingerprint"}` and each stored sha256 equals the shipped file's
     bytes (strengthened from 0001-membership-only).
   - Edited applied 0002: probe P3 — a temp dir holding the real 0001 plus
     `0002_fingerprint.sql` with one appended comment line → `migrate()`
     raises `MigrationChanged("0002_fingerprint")`, the DB file is
     byte-identical, no backup is taken. The guard protects the real 0002; the
     in-repo pin for that direction is F-1 (`organize_music-1bf`).
   - Public API: probe P7 — `git diff b474a97^ b474a97 --
     src/organize_music/db/migrations.py` is empty; `__all__`
     (`migrations.py:35`) and the `available`/`migrate` signatures match the
     AGENTS_LOCAL contract (`lock_path` predates hpg.1).
6. **The existing version-1 test expectations were updated correctly (not
   weakened or deleted); every changed test still asserts what it asserted
   before, at the new version.** [x] All 40 deleted lines classified:
   (a) version-constant bumps 1→2 in `test_migrate_twice_is_a_noop`
   (`:230-235`), `test_migrate_twice_takes_no_backup` (`:395-402`, incl. the
   `_yoyo_migration` row count 1→2), `test_yoyo_backend_connection_is_closed`
   (`:764`) and `test_missing_checksum_row_is_backfilled_with_warning`
   (`:822`); (b) the rename `test_fresh_db_reaches_version_1_with_
   all_schema_objects` → `..._version_2_...` (`:118`), which keeps every
   schema-object assertion verbatim; (c) setup-only changes that point
   tests needing a v1 starting point at a 0001-only temp dir (the shipped
   dir now holds 0002): `test_backup_is_taken_before_a_pending_migration_
   applies` (`:262-267`), `test_backup_exists_before_pending_migration_
   applies` (`:414-419`), `test_failing_migration_rolls_back_and_is_not_
   recorded` (`:441-451`), `test_old_runner_db_is_adopted_without_rerunning_
   0001` (`:522-526`, docstring explains why), `test_applied_id_unknown_to_
   code_refuses_and_touches_nothing` (`:598-604` — deliberately lands on v1
   so the unknown-applied guard, not the user_version check, is what fires),
   `_crash_between_yoyo_and_user_version` (`:663-672`),
   `test_edited_applied_migration_raises_migration_changed` (`:786-791`) and
   `_pending_setup` (`:1032-1037`). In every (c) case every assertion
   downstream of the setup change is textually identical to before.
   `test_fresh_db_records_yoyo_migration_and_checksum` was strengthened
   (membership → equality, 0002 checksum added). No assertion was deleted or
   weakened; the rename is justified (the name now states the version the
   test actually verifies).
7. **No code path can replace or delete a library file (tests/
   test_no_unsafe_calls.py passes) and you searched the diff yourself for
   rename/replace/unlink/remove/rmtree/move.** [x]
   `.venv/bin/pytest -q tests/test_no_unsafe_calls.py` → **3 passed** (this
   run). Hand search of the full `b474a97` diff for
   `rename|replace|unlink|remove|rmtree|move|delete` → 8 hits, all prose or
   comments: the commit message ("nothing has to be removed", the test
   rename), the 0002 comment ("nothing has to be removed"), and test comments
   about deleting rows from `migration_checksums` (a bookkeeping table, not
   library data). No `rename`/`replace`/`unlink`/`rmtree`/`move` call
   anywhere.
8. **Typed signatures where Python changed; no dead code.** [x] The only
   Python changed is `tests/db/test_migrations.py`. New helpers are typed and
   used: `files_columns` (`:100`, used at `:159` and inside
   `fingerprint_columns`), `fingerprint_columns` (`:105`, used at `:185`).
   Pre-existing helpers (`_copy_shipped_0001` `:354`, `_fake_0002` `:359`,
   `_old_runner_db` `:490`, `_crash_between_yoyo_and_user_version` `:654`,
   `_pending_setup` `:1024`, `_schema_names`/`_yoyo_ids`/`_checksum_ids`
   `:1045-1054`) are unchanged and all remain in use. No dead code. File
   limit (AGENTS_LOCAL, `src/**/*.py`): no `src/` file is touched by this
   PR, so the check is unaffected.

## Probes (this run, `/tmp/probe_hpg2.py`)

All eight probes passed; abridged output:

```
PASS  P1 fresh DB -> v2, three nullable no-default columns: migrate()=2, user_version=2;
      fingerprint=('TEXT', 0, None); fingerprint_size=('INTEGER', 0, None);
      fingerprint_mtime_ns=('INTEGER', 0, None)
PASS  P2 v1 DB -> online backup first, columns NULL on pre-existing row:
      migrate()=2, user_version=2, backup exists=True; backup files cols have
      fingerprint=False (want False); live has all three; pre-existing row=(None,None,None)
PASS  P3 edited applied 0002 -> MigrationChanged('0002_fingerprint'), DB untouched:
      raised=MigrationChanged str=('0002_fingerprint',); checksum rows=2;
      byte-identical=True; backup dir=no
PASS  P4 user_version 3 -> SchemaTooNew, DB untouched:
      raised=SchemaTooNew (database user_version 3 is newer than the code's schema version 2)
PASS  P5 diff search rename|replace|unlink|remove|rmtree|move|delete:
      8 hits (all prose/comment, classified in checklist item 7)
PASS  P6 0001_initial.sql byte-identical to pre-hpg.1 (blob 3454e4d77401..);
      files=['0001_initial.sql', '0002_fingerprint.sql']; no *.rollback.sql under db/
PASS  P7 migrations.py unchanged in hpg.1; __all__ and signatures match AGENTS_LOCAL
PASS  P8 available() -> [(1,...),(2,...)] in version order
```

## Quality gate

This run (repo at `origin/main` `79e8ba8` + this review's doc):
`.venv/bin/ruff check .` → All checks passed; `.venv/bin/ruff format --check .`
→ 229 files already formatted; `.venv/bin/pytest -q` → **1065 passed, 1
skipped, 5 warnings**. `tests/db/test_migrations.py` → **28 passed**;
`tests/test_no_unsafe_calls.py` → **3 passed**. PR #158's RED paste (7 failed,
21 passed before the migration) is consistent with the seven version-bumped
tests in the diff; GREEN re-verified this run. No `src/` file is touched by
this PR, so the file-limit check is unaffected.

## Findings

**F-1 (P3 test-coverage, non-blocking) — filed as `organize_music-1bf`.**
The shipped 0002 is not pinned end-to-end by the in-repo suite. Backup-first
is tested only with a fake `0002` (the `marker_0002` table, `:254`, `:407`),
and edited-applied refusal only for 0001 (`:783`) and `0002_fake`
(`test_migration_changed_after_a_missing_row_writes_nothing`, `:936`). Both
behaviors with the *real* `0002_fingerprint.sql` were verified correct by
probes P2/P3 this run (backup predates the real 0002; an edited 0002 raises
`MigrationChanged("0002_fingerprint")` and touches nothing), so this is a
pinning gap, not a behavior bug: the guard and backup paths are generic over
migration ids, but a future change that special-cased the real 0002 would slip
through the suite. Classification: polish (P3), not safety; nothing blocks
hpg.3 (fingerprinter) — the issue is a two-test addition to
`tests/db/test_migrations.py`.

## Considered and not filed

- **Column types unspecified by the plan:** WEB_UI_PLAN §13 fixes only
  "fingerprint columns, migration `0002`"; the types come from the hpg.1 spec
  (mirroring the hash-stamp pattern). No drift to flag.
- **`fingerprint TEXT` with no length constraint:** a base64 Chromaprint is
  typically a few KB for a track; SQLite TEXT has no practical limit. Matches
  "nullable with no default"; no constraint added.
- **No index on `fingerprint`:** grouping (hpg.7) reads over present rows
  rather than point lookups, and the plan specifies no index here (0001's
  `files_hash` serves the audio hash, `0001:31`). An index is hpg.7's
  decision, not this schema's.
- **Forward references in the 0002 comment** (hpg.5/hpg.7/hpg.9): accurate
  against §13's chain; comments carry no guardrail risk.
- **The version-1→2 test rename:** the name now states the version verified;
  the intent and every schema-object assertion are preserved. Not a finding.
