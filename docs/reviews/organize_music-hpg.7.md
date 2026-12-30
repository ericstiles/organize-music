# Review: Fingerprint Grouping: Similarity + Duration Gate + Keeper Rule (hpg.7)

Paired review of `organize_music-hpg.7` (Fingerprint grouping: similarity +
duration gate + keeper rule; PR #193, merged into `main` as `8f3954d`).
Review target is the code on `origin/main` (`8f3954d`) as of 2026-12-30.
Files read line by line: `src/organize_music/fingerprint/grouping.py`
(193 lines, new), `tests/fingerprint/test_grouping.py` (183 lines, new),
plus context: `src/organize_music/fingerprint/fingerprinter.py` (115,
reviewed by `organize_music-hpg.4`), `src/organize_music/scan/
fingerprint_step.py` (61, reviewed by `organize_music-hpg.6`),
`0002_fingerprint.sql` (reviewed by `organize_music-hpg.2`), the `songs`
view (`0001_initial.sql:37-40`), and the plan sections quoted in hpg.7
(hpg epic description: "group by fingerprint similarity + duration. Keeper
rule prefers lossless > higher bitrate"; WEB_UI_PLAN §13 hpg decomposition;
Phase 3 `songs` view as the exact-hash `GROUP BY` that cannot do
similarity).

## Verdict

**APPROVE with two findings (filed: `organize_music-hpg.13`,
`organize_music-hpg.14`).** The implementation matches the hpg.7 spec
(goal, in-scope functions, approach, invariants, edge cases, produces)
sentence for sentence in its merged state: pure and deterministic,
strict-base64 head-padded similarity, inclusive documented thresholds,
duration pre-bucket, lossless > bitrate > size keeper with a documented
deterministic tiebreak, advisory-only, 193 lines, fully typed, tests
first with all six named failure cases. One coverage finding (97%, two
untested branches) and one write/read contract finding (the ingest path
stores unvalidated base64; the strict decoder can raise out of the whole
grouping call). No safety finding; nothing blocks the next slice
(`organize_music-hpg.9`).

## What the diff does

One commit, two files (PR #193; `git diff --stat 8f3954d^..8f3954d`):

- `src/organize_music/fingerprint/grouping.py` (new, 193 lines):
  `__all__` (`:22`); constants `SIM_THRESHOLD = 0.9` (`:27`) and
  `MAX_DURATION_DELTA_S = 5.0` (`:28`) with documented inclusive-boundary
  semantics (`:24-26`); `LOSSLESS_EXTS` frozenset (`:32`); frozen
  `FingerprintRow` (`:35-50`) and `LikelyGroup` (`:53-65`) dataclasses;
  `similarity(a, b) -> float` (`:68-95`): strict `base64.b64decode(
  validate=True)` (`:81-82`), defined empty handling (`:83-86`: both empty
  → 1.0, one empty → 0.0), big-endian integer view (`:87-88`), the shorter
  value zero-padded at the head / start-of-file alignment (`:89-93`),
  `1.0 - hamming / (8 * max_len)` (`:94-95`); `_UnionFind` (`:98-117`,
  deterministic: the smaller root absorbs the larger); `_pick_keeper`
  (`:120-130`); `likely_groups(rows, sim_threshold, max_duration_delta) ->
  list[LikelyGroup]` (`:133-193`): eligibility filter (non-empty
  fingerprint AND non-None duration, `:155-159`), sort by
  `(duration_seconds, file_id)` (`:160`), the duration-window early-break
  pairwise loop (`:162-168`), component collection (`:169-171`), the
  ≥ 2 members filter (`:173-175`), members sorted by
  `(path_key or '', file_id)` (`:176-179`), min-pairwise group similarity
  (`:180-189`), groups sorted by their smallest member (`:192`).
- `tests/fingerprint/test_grouping.py` (new, 183 lines): 13 tests — the six
  named in hpg.7 §9 plus seven extra (empty/invalid-base64 handling,
  unequal-length head-padding, inclusive boundaries, min-pairwise group
  similarity, exclusion of NULL/empty/no-duration rows, single-member
  rejection, determinism including input-order reversal). Fingerprints are
  constructed as known base64 bit-strings via a `_fp` helper (`:25-33`);
  no real fpcalc or audio files are needed.

No other file changed; the diff matches the spec's "Expected to modify"
exactly (hpg.9 owns the row-fetching query and the presentation).

## Mapping (spec item → code → status)

| Contract item (hpg.7) | Code | Status |
|---|---|---|
| "A pure module that groups fingerprinted files into 'likely duplicate' groups by fingerprint similarity combined with a duration gate, and picks a keeper per group (lossless > higher bitrate)" | module docstring (`:1-14`) states the same contract; `similarity` (`:68-95`), `likely_groups` (`:133-193`), `_pick_keeper` (`:120-130`) | match |
| "(a) a fingerprint similarity metric — decode two base64 Chromaprint fingerprints to bits and return a normalized similarity in [0,1] (1.0 = identical)" | `similarity` `:68-95`: strict decode `:81-82`, big-endian ints `:87-88`, `1.0 - bit_count(xor) / (8 * max_len)` `:94-95`; `similarity(x, x)` is exactly 1.0 (probe + `test:56`) | match |
| "Guard unequal lengths (pad or use the shorter; document the choice)" | head (start-of-file) zero-padding, documented in the docstring `:71-76`; pinned by `test:74-84` (a head-aligned truncated zero scores 1.0; an offset flip scores `1 - 16/512`) | match (choice documented) |
| "(b) likely_groups(rows) -> list[LikelyGroup] that clusters … by similarity above a threshold AND a duration gate, and attaches to each group a keeper … with a deterministic tiebreak (path_key/file_id)" | `:133-193`; window `:162-168`; keeper key `(is_lossless(ext), bitrate_kbps or 0, size)` `:129` over the pre-sorted list so `max` returns the first maximal element = smallest `(path_key or '', file_id)` on a full tie (documented `:123-124`); group order pinned at `:192` | match |
| "LikelyGroup is a frozen dataclass: members: tuple[FingerprintRow, ...], keeper: int, similarity: float (the min pairwise, or a representative value)" | `:53-65` frozen; `similarity` is the min pairwise (the stricter of the spec's two options), computed `:180-189`, documented `:59-60` | match |
| "bucket candidates by a coarse key (e.g. rounded duration) to avoid O(n^2) over 100k rows, then within buckets pairwise-test … and union into groups (a simple union-find …)" | equivalent documented bound: duration-sorted early-break window (`:143-148`, `:162-166`) — each row is similarity-tested only against later rows within the gate; union-find `:98-117`. Measured: 100k rows, durations spread over 10 min → 69.3 s; the degenerate all-identical-durations case scales exactly quadratically (0.08/0.34/1.33 s at n = 500/1000/2000). See "Considered and not filed" | match (equivalent documented bound) |
| "Keeper: score each member by (is_lossless(ext), bitrate_kbps or 0, size) and take the max, tiebreaking on path_key then file_id. Document the lossless extension set (e.g. flac, wav, aiff, alac)" | `_pick_keeper` `:127-129` is exactly that key; `LOSSLESS_EXTS` `:32` = {flac, wav, aiff, aif, alac, ape, wv, tta} — a documented superset of the "e.g." list; `m4a` deliberately absent (the extension cannot tell ALAC from AAC, `:30-31`) | match |
| "Document … that thresholds are constants at the top of the module (tunable, not config — a config knob is a follow-up)" | `:24-28`; inclusive semantics documented `:25-26`; a config knob is already tracked as an hpg.11 follow-up candidate | match |
| "Keep <= 200 lines; if the metric + clustering + keeper rule do not fit, split the metric into fingerprint/similarity.py" | 193 lines (`wc -l`) — inside `new_max = 200`; no split needed; `scripts/check_repo_rules.py` → exit 0 this run | match |
| "Invariants: Pure and deterministic (same input → same output). No disk/DB/subprocess. No mutation of inputs. The keeper is advisory (never applied). … Typed signatures." | imports are `base64`, `collections.abc`, `dataclasses`, `__future__` only (AST scan; zero `organize_music` runtime deps — the module is fully standalone); frozen dataclasses, no write/mutation call anywhere; probe: 220-row random input, 10 runs over shuffled input orders → 0 mismatches; pytest run twice → identical output; AST scan: zero unannotated params/returns (excl. conventional `self`/`cls`) | match |
| "Edge cases: A row with a NULL/empty fingerprint is excluded" | truthiness filter `:155-158`; pinned by `test:155-165` (NULL and `""` both excluded, the remaining pair still groups) | match |
| "A single-member 'group' … is NOT a likely-duplicate group (needs >= 2 members)" | `:173-175`; `test:168-169`; probe confirmed min member size 2 | match |
| "Thresholds at the boundary (similarity exactly == threshold) → document inclusive/exclusive" | inclusive, documented `:25-26` and `:147`; pinned by `test:108-118` (exactly-0.9 similarity AND exactly the 5 s gate both still cluster) | match |
| "Produces for downstream: likely_groups(rows, ...) -> list[LikelyGroup] … consumed by the likely-duplicates query + presentation (hpg.9). The similarity() metric is reusable." | `__all__` `:22` exports `LOSSLESS_EXTS`, `FingerprintRow`, `LikelyGroup`, `similarity`, `likely_groups`; hpg.9's spec names `likely_groups` as its upstream (one downstream note: hpg.9's fetch also selects `path` for display, which `FingerprintRow` does not carry — a display-mapping detail for hpg.9, not a grouping concern) | match |
| "Tests first … (the six named tests)" | all six exist with the spec's exact names (`test:56, :60, :87, :100, :121, :172`) plus seven extras; hpg.7 notes: "PROGRESS: tests written (tests/fingerprint/test_grouping.py, RED confirmed)". One process deviation: PR #193's body is empty (AGENTS.md step 9 requires the body to name the new tests and paste the failing output; PR #190 did paste its RED run) — see "Considered and not filed" | match (process deviation noted) |
| "git diff --stat shows only the Expected-to-modify paths" | `git diff --stat 8f3954d^..8f3954d`: exactly `grouping.py` (193 +) and `test_grouping.py` (183 +), 2 files, 376 insertions | match |

## Checklist (every item answered, with evidence)

1. **Read the plan sections quoted in hpg.7 and compare
   `grouping.py` line by line.** [x] Done: `grouping.py` (193) and
   `test_grouping.py` (183) read in full; the hpg epic description
   ("group by fingerprint similarity + duration. Keeper rule prefers
   lossless > higher bitrate"), WEB_UI_PLAN §13 (the hpg decomposition
   chain) and the Phase 3 `songs` view (`0001_initial.sql:37-40`) compared
   against the module's stated purpose; the mapping table above covers
   hpg.7 items 1–14 sentence for sentence.

2. **The module is pure … Deterministic (same input → same groups/order) —
   run a test twice and diff.** [x] Purity: AST import scan of
   `grouping.py` → only `base64` / `collections.abc` / `dataclasses` /
   `__future__`; a clean re-import pulls in zero `organize_music` modules
   (no disk, no DB, no subprocess, no fpcalc — the fingerprinter lives in a
   sibling module this one never imports). Determinism: probe with a 220-row
   randomized input (mixed 32/64/128-byte fingerprints, ~40 near-duplicate
   clusters, missing fingerprints/durations, random bitrates/sizes), 10 runs
   over shuffled input orders → serialized groups/members/keepers/
   similarities identical in all 10 (0 mismatches, 11 groups, all member
   sizes ≥ 2). `pytest -q tests/fingerprint/test_grouping.py` run twice →
   output identical (13 passed both runs; only the timing digits differ).
   `test_grouping_is_deterministic` (`test:172-183`) also asserts equality
   under reversed input order.

3. **`similarity(x, x) == 1.0`; clearly different fingerprints score below
   the group threshold; the threshold and duration-gate constants are named
   at the top of the module (documented, tunable).** [x] Probe:
   `similarity(x, x) == 1.0` exactly; an all-inverted 64-byte fingerprint
   scores 0.0 < 0.9; `test:56` and `test:60` pin both. Constants at the top:
   `SIM_THRESHOLD = 0.9` (`:27`), `MAX_DURATION_DELTA_S = 5.0` (`:28`), with
   the inclusive-boundary semantics documented (`:24-26`) and the "tunable,
   not config — a config knob is a follow-up" comment (`:24`).

4. **Similar-different-encoding rows with matching durations cluster into
   one group; similar-but-differently-long tracks are separated by the
   duration gate; NULL-fingerprint rows are excluded; a single member never
   forms a "group".** [x] `test:87-97` (a 1-bit-byte mp3 + m4a pair, 1 s
   apart → one 2-member group); `test:100-105` (same fingerprints, 6 s
   apart → `[]`); `test:108-118` (exactly-at-boundary still clusters, so the
   gate is the separator, not the threshold); `test:155-165` (NULL, empty,
   and no-duration rows excluded — the valid pair still groups);
   `test:168-169` (single row → `[]`); probe: no returned group has fewer
   than 2 members.

5. **The keeper rule prefers a lossless extension, then higher
   `bitrate_kbps`, then larger `size`, then the documented deterministic
   tiebreak; it is advisory only (no application, no mutation).** [x]
   `test:121-140` drives all four tiers across four groups (keepers
   `[3, 5, 7, 9]`: flac-over-256k-m4a; 256k-over-128k when no lossless;
   larger size on equal ext+bitrate; smallest `path_key` on a full tie —
   including a lone dissimilar outlier row that stays out of every group).
   Advisory-only: the module returns frozen dataclasses and performs no
   write of any kind (the only mutation is on its own local `_UnionFind`
   arrays); acting on a keeper is Phase 9 (`cpc`), per the module
   docstring `:12-13`.

6. **O(n^2) is avoided by the duration pre-bucket (or an equivalent
   documented bound); the module is <= 200 lines with typed signatures; no
   dead code.** [x] The equivalent bound is documented in the
   `likely_groups` docstring (`:143-148`: "each row is similarity-tested
   only against later rows whose duration lies within `max_duration_delta`
   seconds (inclusive) of its own — the duration pre-bucket") and
   implemented as the sorted early-break (`:162-166`); measured 100k rows
   with durations spread over 10 min in 69.3 s (600 groups). 193 lines
   (`wc -l`) ≤ 200. AST scan: every public and private function has full
   parameter and return annotations (the only unannotated names are the
   conventional `self` of the two `_UnionFind` methods). No dead code:
   `_UnionFind` (`:98`) and `_pick_keeper` (`:120`) are each used by
   `likely_groups`; `LOSSLESS_EXTS` is used by `_pick_keeper` and exported
   for hpg.9; `SIM_THRESHOLD`/`MAX_DURATION_DELTA_S` are the documented
   public knobs and the default arguments of `likely_groups` (`:135-136`).

7. **Tests were written first and cover the failure cases listed in hpg.7
   (identical, disjoint, similar, duration-separated, keeper precedence,
   determinism).** [x] hpg.7 notes: "PROGRESS: tests written
   (tests/fingerprint/test_grouping.py, RED confirmed)". All six named
   cases exist with the spec's exact test names and construct fingerprints
   as known base64 bit-strings (no real fpcalc), plus seven extra pins
   (empty/invalid base64, head-padding alignment, inclusive boundaries,
   min-pairwise group similarity, exclusions, single member, order
   reversal). 13 passed this run.

8. **No code path can replace or delete a library file
   (`tests/test_no_unsafe_calls.py` passes) and you searched the diff
   yourself for rename/replace/unlink/remove/rmtree/move.** [x]
   `pytest -q tests/test_no_unsafe_calls.py` → **3 passed** this run. Hand
   search of every `+` line of `git diff 8f3954d^..8f3954d` for
   `rename(|replace(|unlink(|os.remove|shutil.move|rmtree|remove(|os.rename|
   send2trash|truncate(` → **zero hits**; the entire production diff is
   base64 decoding, integer arithmetic and dataclass returns, and the test
   diff is pure in-memory construction. No filesystem, DB or subprocess
   contact anywhere in the diff.

## Quality gate

This run (repo at `origin/main` `8f3954d` + this review's doc):
`.venv/bin/ruff check .` → All checks passed; `.venv/bin/ruff format
--check .` → 272 files already formatted; `.venv/bin/pytest -q` →
**1272 passed, 2 skipped** (the two pre-existing environment skips: root
user, case-sensitive filesystem). `scripts/check_repo_rules.py` → exit 0
(no violations). Targeted: `pytest -q tests/fingerprint/test_grouping.py`
→ **13 passed** (twice, identical output); `pytest -q
tests/test_no_unsafe_calls.py` → **3 passed**;
`pytest -q tests/fingerprint/test_grouping.py --cov=organize_music.
fingerprint.grouping --cov-report=term` → **79 statements, 2 missed
(97%), lines 93 and 117** — the two uncovered branches filed as
`organize_music-hpg.13`; with the two candidate tests from that issue
added, the same run reports **100% (0 missed), 15 passed**.

## Findings

- **`organize_music-hpg.13` (P3, filed, non-blocking)**: two of 79
  statements in `grouping.py` are untested — `:93` (the
  `a_int <<= -shift` arm of `similarity()`, i.e. the FIRST argument shorter
  than the second; the existing unequal-length test at `test:74-84` only
  exercises the second-argument-shorter direction) and `:117` (the
  `_UnionFind.union` branch where the a-side root is the larger index,
  reachable through a non-transitive similarity triangle — verified
  reachable and coverable: a 40-bit triangle with sim(0,2) = sim(1,2) =
  exactly 0.9 but sim(0,1) = 0.8 drives it). Both branches are correct as
  written; the module simply misses the "100% coverage expected" of the
  review acceptance (and hpg.11 requires 100% on the pure modules). The
  issue specifies both tests (candidate tests verified to lift coverage to
  100% before filing).
- **`organize_music-hpg.14` (P2, filed, non-blocking)**: write/read
  contract gap for `files.fingerprint`. The ingest path accepts any
  non-empty string as the fingerprint value — `fingerprinter.py:112-115`
  checks `isinstance(raw, str) and raw` only (no base64 validation) and
  `fingerprint_step.py:55` stores it verbatim — while `similarity()`
  decodes strictly (`grouping.py:81-82`) and raises `binascii.Error`
  (documented, pinned by `test:69`). One malformed stored value therefore
  aborts the entire `likely_groups()` call (verified: a row holding
  `"!!!not-base64!!!"` alongside valid rows raises
  `binascii.Error: Only base64 data is allowed` out of `likely_groups()`),
  which would take down the whole likely-duplicates query/report that
  hpg.9 builds. The issue offers two fixes — validate at ingest (recommended,
  one small change in the fingerprinter's existing degrade pattern) or a
  documented skip-in-grouping behaviour — and hpg.9 can rely on whichever
  lands. No safety finding; nothing is moved, replaced or deleted on any
  path.

## Considered and not filed

- **PR #193's body is empty**: AGENTS.md step 9 requires the PR body to
  name the new tests and paste their failing (RED) output; PR #190 (hpg.5)
  pasted its RED run, PR #193 did not — the RED evidence exists only as the
  one-line "RED confirmed" in hpg.7's notes. Process deviation with no code
  impact; recorded here rather than filed (there is no code fix to make).
- **Transitive chaining across the duration gate**: a chain A–B–C where
  A and C are farther apart than the gate (e.g. 200/204/209 s) lands in one
  group, because unions chain transitively. This is the documented behaviour
  (`:147-148`), the spec's own approach suggests exactly this ("union into
  groups (a simple union-find or greedy cluster)"), and the group's
  reported similarity is the min pairwise value, so the certainty is not
  over-stated. Spec-compliant; not filed.
- **The worst case is O(n × window), not strictly sub-quadratic**: with
  every row at the same duration the window covers the whole list (measured
  quadratic scaling: 0.08/0.34/1.33 s at n = 500/1000/2000; extrapolated to
  100k ≈ 55 min). This bound is inherent to the spec's own bucketing
  approach — any duration-bucket scheme has the same degenerate case — and
  real 100k-row libraries spread durations across minutes, which the
  measured 69.3 s case models. The two documented tunable constants
  (`SIM_THRESHOLD`, `MAX_DURATION_DELTA_S`) are the lever if hpg.9 ever
  finds the cost painful in a job. Operational note for hpg.9, not a
  deviation; not filed.
- **Rows with a stored fingerprint but no `duration_seconds` are excluded
  from grouping** (stricter than the spec's minimum, which only requires
  excluding NULL/empty fingerprints): documented in the module (`:40-41`,
  `:140-142` — "an absent duration means the gate cannot be applied"); the
  spec's own `FingerprintRow` description ("both may be absent, in which
  case the row cannot be grouped") anticipates it. Spec-compliant; not
  filed.
- **`LOSSLESS_EXTS` is a superset of the spec's example list**: adds
  `aif`, `ape`, `wv`, `tta` beyond the spec's "e.g. flac, wav, aiff,
  alac" (a non-normative example) and deliberately excludes `m4a` with a
  stated reason (the extension cannot tell ALAC from AAC, `:30-31`).
  Tuning the set is already an hpg.11 follow-up candidate. Not filed.
- **`FingerprintRow` has no `path` field** although hpg.9's planned fetch
  also selects `path` for display: the dataclass is the grouping input
  (identity = `path_key`/`file_id`); hpg.9 maps display fields at its own
  layer. A one-line alignment note for hpg.9; not filed.
