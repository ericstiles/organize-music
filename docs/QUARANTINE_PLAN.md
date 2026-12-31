# Quarantine Plan (cpc)

How the Phase 9 quarantine slice (`organize_music-cpc`) is built, per plan C4
(`WEB_UI_PLAN.md` §4 "Who may modify files" and §13 "Tracker reconciliation"):
quarantine is **a batch of `move` operations whose destination root is the
quarantine folder** — an allowed second root on the same device — executed by
the single job worker, previewed then confirmed, journaled, undoable.

The rewrite of `cpc` into concrete issues lives in the bead tree
(`organize_music-cpc.1` … `.5`); this document is their shared reference.

## What it is

After files are organized, the owner acts on duplicate groups (the `songs`
view, P3-5): for each group a **keeper** is chosen; every other copy moves to
the **quarantine folder** at its original relative path. Nothing is deleted:
files in the quarantine folder stay until the owner deletes them by hand or
the batch is undone. Dry-run is the default: a preview is a draft, and
nothing moves until the owner confirms.

## Decisions

### D1. The quarantine move shape

Each non-keeper member of a group is one `move` operation:

```
params_json = {src: <original library-relative path>,
               dst: <same relative path>,
               via: None, created_dirs: [], dst_root: "quarantine"}
```

The file lands at `quarantine_dir/<original path>`, mirroring the folder
structure — the same convention as the purge folder (§6.9). The keeper stays
where it is. `batches.kind CHECK` already includes `'quarantine'`
(`db/migrations/0001_initial.sql:68`; `web/drafts.py:38`): no schema change.

### D2. Row representation of a quarantined copy

Parked exactly like a purged original: `status='gone'`, `path`/`path_key`
NULL (the row yields its collision key, I1), `last_path` = the
quarantine-relative path, `purged_at` set, `row_version+1`
(`files_write.update_path(parked=True)`). No new column, no migration.

Consequences: the `songs` view filters `status <> 'gone'`, so the group
disappears from the Duplicates page once the batch commits (the de-dup is
visible); the lifecycle is identical to a purged original (the owner deletes
by hand; the UI marks it "not found" once it is gone). `purged_at` is
repurposed as "parked at a second root". If the owner later wants to
distinguish quarantined from purged rows, a `quarantined_at` column is a
separate bead.

### D3. Keeper rule (default suggestion)

Reuse the fingerprint keeper ordering from `fingerprint/grouping.py`
(`_pick_keeper`, hpg.7): **lossless ext > higher `bitrate_kbps` > larger
`size`**, full tie to the smallest `(path_key or '', file_id)`.

- It is the **default suggestion only**: the UI shows the suggested keeper,
  the owner may pick any member, and nothing moves without an explicit
  confirm (preview-then-confirm, §6.4).
- For exact-hash groups the audio is byte-identical; the rule prefers the
  lossless container, then bitrate, then size.

### D4. Collision policy (C5)

The planned `dst` is taken — a live `files` row owns its `path_key`, or the
planner's `taken_keys` carries it — so the destination gets a rule-based
`-copy-N` suffix (`ops/copy_suffix.assign_suffixes`), fixed at preview time.
If the name is taken **only on disk** by the time the move runs (an external
change), the op fails `COLLISION` (the move's existing `entry_exists` check):
the unit fails, the batch continues, "Retry failed" re-previews with a new N
(C5, §4). The realistic case: a file earlier quarantined from path `X` sits
at `quarantine/X`; a later file re-added at `X` is quarantined with
`-copy-1`.

### D5. Dry-run default; no CLI mutations

Preview = draft in `drafts.db`; confirm enqueues the `batch` job (C4: the UI
is the only mutation path). The old CLI `quarantine --apply` does not come
back (the `rename` subcommand was removed in P0-3 for the same reason).

### D6. Scope boundary: exact-hash groups only

Quarantine acts on `songs`-view groups (P3-5, `db/dupe_groups_query.py`).
The Chromaprint "likely duplicates" section stays **advisory with no action**
(hpg.9: "never auto-quarantine on a fingerprint match alone"). Acting on
fingerprint-similar groups, if the owner wants it, is a separate bead.

### D7. Undo

Undo of a quarantine batch is Phase 6 undo (d6y) applied to quarantine ops:
each committed quarantine move inverts to a move from
`quarantine_dir/<dst>` back to the original path (`dst_root='library'`).
Two things must hold for the inverse:

1. The **undo planner** (d6y.1) emits the inverse for a committed quarantine
   op: `src` = the op's `dst` (under the quarantine root — the planner reads
   `dst_root` from `params_json`), `dst` = the op's `src` (the original
   path), `dst_root='library'`, preconditions the op's post-state (the move
   changes no bytes: size/mtime unchanged, `row_version` +1).
2. The **move op** must accept a `'gone'` (parked) source row for such
   inverse moves and restore it to `'present'` on commit (the mirror of
   `update_path(parked=True)`, including clearing `purged_at`). Today both
   the precondition (`ops/move.py:83-87`) and the compare-and-set
   (`db/files_write.py:63-81`) require `status='present'`, so the inverse
   cannot run or commit as-is. The §6.2 crash matrix applies unchanged
   (a crash leaves content at exactly one of `{src, via, dst}`; rollback
   leaves the row parked).

The UI undo action lands with the Phase 6 undo pages (d6y.4); the engine and
planner work here (cpc.4).

## The flow (web)

```
/dupes ── keeper selector per group (default = D3) ──> POST /dupes/quarantine
        ── plan_quarantine (D3/D4, pure) + draft (kind 'quarantine') in drafts.db
        ──> preview page: each move source -> quarantine/<path>, the kept
            file, reclaimable space, confirm button
        ──> confirm (reservation row, existing pattern) -> batch job
        ──> job worker: staleness check, copy to library.db, run_batch
        ──> result page (existing) -> undo (Phase 6, D7)
```

## What already exists (verified on origin/main)

- `batches` kind CHECK includes `'quarantine'` (`db/migrations/0001_initial.sql:68`, `web/drafts.py:38`).
- Config carries the quarantine path: `quarantine` setting, `$MUSIC_QUARANTINE`
  else `library.parent / "_quarantine"` (`config.py:57,152-154`); validated
  outside the library (`config.py:45,134-141`).
- Move op: the §6.2 state table, `dst_root` `'library'`/`'purge'`
  (`ops/move.py:39-44` `_dest_base`; `:71-113` planned checks, including
  `resolve_target` escape refusal, DB `path_key` collision, disk
  `entry_exists`, `same_device` CROSS_DEVICE; `:145-170` applied/commit);
  `plan_move_params` (`ops/move.py:26-36`).
- Crash recovery: `ops/recover_move.py` (the §6.2 table, generic over the
  destination base; parked detection `:111`).
- Row parking: `db/files_write.py:41-83` (`update_path(parked=True)`).
- Duplicate groups: `db/dupe_groups_query.py` (`DupGroup`, `groups`,
  `summary`, `group_count` — read-only, P3-5).
- Duplicates page: `web/routes_dupes.py` + `web/templates/dupes.html`
  (read-only today, by design).
- Preview/confirm pattern: `web/rename_preview.py`,
  `web/rename_preview_store.py`, `web/rename_draft_rows.py`,
  `web/rename_confirm_batch.py` (reservation row + batch job),
  `web/drafts.py` (scratch DB); the batch job handler and runner
  (`ops/batch_handler.py`, `ops/batch_runner.py`, P4-4).
- `-copy-N`: `ops/copy_suffix.py` (C5); the pure-planner precedents
  `ops/plan_pattern.py`, `ops/plan_art.py` (load-bearing `dst_root` in step
  params; `ops/plan_types.py` docstring), the fingerprint keeper ordering
  `fingerprint/grouping.py:138-148`.
- `OpContext` carries `root`/`work_dir`/`purge_dir` (`ops/context.py:22-38`);
  `quarantine_dir` is added by cpc.1.

## Not in this slice

- **No global startup `st_dev` gate** for the quarantine folder (plan §6.5
  mentions it for `work_dir`/quarantine): it does not exist today for
  `purge` either — the per-op `CROSS_DEVICE` check in `move._planned`
  is the enforcement point. A startup same-device gate covering
  work/purge/quarantine alike is a separate bead.
- **No schema change**: no `quarantined_at` column, no new `files` status.
- **No CLI** quarantine command (D5).
- **No acting on fingerprint "likely duplicates"** (D6).
- **No byte-exact restore command** for the quarantine folder (the purge
  restore is 2ft.1; the owner deletes quarantine contents by hand, like
  purge).

## Slices (one PR each, under `organize_music-cpc`)

| Bead | Slice | Depends on |
|------|-------|------------|
| cpc.1 | Engine: `quarantine` destination root for the move op (crash matrix + collisions) | — |
| cpc.2 | Pure planner: keeper rule, mirrored paths, `-copy-N` | cpc.1 |
| cpc.3 | Web: keeper choice on `/dupes`, preview and confirm | cpc.2 |
| cpc.4 | Undo: inverse move over a parked row + undo-planner contract | cpc.1, d6y.1 (P6-1) |
| cpc.5 | End-of-slice review (advisory) | cpc.1–cpc.4 |
