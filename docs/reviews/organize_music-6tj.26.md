# Review: repo rules on the CSRF and Host changes (organize_music-6tj.26)

(c/3) split of `organize_music-6tj.15` (which stalled twice with no result).
Scope: confirm the per-session CSRF token (`organize_music-6tj.14`) and the
Host/Origin allowlist (`organize_music-6tj.23`) follow the **repo rules** and
record evidence — not re-review the plan conformance, which the siblings did:
(a/3) `organize_music-6tj.24` (CSRF code, **APPROVE**, filed `organize_music-ex1`)
and (b/3) `organize_music-6tj.25` (Host code, **APPROVE**, filed
`organize_music-6tj.27`).

Reviewer: Hermes unattended run, **model qwen3.8-27** (`Youssofal/Qwen3.8-27B-
MTPLX-Optimized-Speed`); the issue is labelled `model:opus-5.5` — see
*Discrepancy* below.

## Verdict

**Approve.** Both changes comply with every repo rule in scope: all touched
`src/` files are within `hermes-file-limit`, every function signature is
typed, there is no dead code, no unsafe filesystem call outside `fsops/`
(PLAN §6.1), no silent `except` handler, and the full quality gate passes.
**No new findings.** The two findings the siblings already filed
(`organize_music-ex1`, `organize_music-6tj.27`) are both still open in the
queue; this review neither re-files nor blocks on them (both are
non-safety: availability and functional dead-config respectively).

The "two changes" as they sit on `origin/main` (`62865f1`):

| commit | change | touched `src/` files |
|---|---|---|
| `0a5ed3d` (feat 6tj.14) | per-session CSRF token | `web/csrf.py` (new, 197 lines), `web/app.py`, `web/templates/base.html` |
| `1fa050c` (feat 6tj.23) | Host allowlist + Origin check | `web/hosts.py` (new, 126 lines), `web/app.py`, `config.py`, `config.example.yaml` |

The follow-up `852b95a` (fix 9g4: unparseable Origin ports → 403, not 500)
also lives in `hosts.py` (now 133 lines on main) and was already reviewed by
6tj.25; it is included in the file-limit and typing checks below.

## Checklist (every in-scope item ticked, with evidence)

### (a) Guard tests pass; manual grep for unsafe calls

`.venv/bin/pytest -q tests/test_no_unsafe_calls.py tests/test_no_silent_except.py
tests/test_file_length.py` → **8 passed** in 0.14 s. The unsafe-call guard
(`test_no_unsafe_calls.py:109`) `rglob`s **every** `src/organize_music/**/*.py`
file, so the two new modules are scanned, not just the diff.

Manual grep, word-boundary `rename|replace|unlink|remove|rmtree|move` over the
two commit diffs (`git show <commit> -- src/`):

- `0a5ed3d`: **one hit** — `errors="replace"` in `_form_token`
  (`web/csrf.py:138`), the UTF-8 *decode error strategy*, not a filesystem
  call.
- `1fa050c`: **zero hits**.
- Full diffs incl. tests: the remaining 6tj.14 hits are the route URL string
  `/files/{file_id}/rename` in `tests/web/test_rename_one.py` (a URL, not a
  call). No `os.*`/`shutil.*`/`Path` mutation call anywhere in either change.

### (b) File limits, typed signatures, no dead code

File limit (`AGENTS_LOCAL.md`: new file ≤ 200 lines; existing file ≤ max(+10 %,
+15 lines) of its size before the change; nothing past 300; glob
`src/**/*.py`):

| file | kind | size | limit | ok |
|---|---|---|---|---|
| `web/csrf.py` | new | 197 | 200 | ✓ (3 under the cap) |
| `web/hosts.py` | new | 133 on main (126 at `1fa050c`) | 200 | ✓ |
| `web/app.py` | existing | 142→146 (`1fa050c`) | max(156.2, 157) = 157 | ✓ |
| `web/app.py` | existing | 146→156 (`0a5ed3d`) | max(160.6, 161) = 161 | ✓ |
| `config.py` | existing | 181→187 (`1fa050c`) | max(199.1, 196) = 199 | ✓ |

All sizes below the 300 hard cap. (`base.html` and `config.example.yaml` are
outside the `src/**/*.py` glob.)

Typed signatures: **every** function in the two new modules is fully
annotated (parameters and return): `csrf.py` — `ensure_token`, `context`,
`_matches`, `_header`, `_session_token`, `_drain`, `_replay` (incl. its nested
`receive`), `_form_token`, `_refuse`, `CsrfMiddleware.__init__`,
`CsrfMiddleware.__call__`, `install`; `hosts.py` — `allowed_hosts`, `_header`,
`_strip_port`, `_origin_allowed`, `HostsMiddleware.__init__`,
`HostsMiddleware.__call__`, `install_hosts`. `config.py` adds
`extra_hosts: tuple[str, ...]` to the dataclass and feeds it through the
existing typed `_as_str_list(key: str, value: object) -> tuple[str, ...]`
(`config.py:110`); the `app.py` hunks add an import and two wiring calls,
no new signatures.

Dead code: **none**. Every symbol in both modules has ≥ 2 references
(definition + use): `csrf.install`/`csrf.context` are used in `app.py:89`/
`app.py:84`; `hosts.install_hosts` in `app.py:96`; `hosts.allowed_hosts` in
`tests/web/test_hosts.py:338`; every private helper and module constant
(`_EXEMPT`, `_HEADER_NAME`, `FIELD`, `TOKEN_KEY`, `MESSAGE`, `STATUS`,
`_LOOPBACK`, the two status/message constants) is read somewhere in the
module. `__all__` matches the public surface of each module.

### (c) Full quality gate

`.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -q`
on `bd/organize_music-6tj.26` (created from `origin/main` `62865f1`), project
venv (Python 3.13):

```
ruff check .          -> All checks passed!
ruff format --check . -> 191 files already formatted
pytest -q             -> 793 passed, 1 skipped, 5 warnings in 13.09s
```

The 1 skip is the known case-sensitive-filesystem test (meant for the Pi);
the 5 warnings are third-party deprecations — the same totals the sibling
reviews recorded.

### (d) Crash matrices / precondition checks

**Not applicable**, recorded per the issue: neither change touches the disk.
Evidence: `grep -nE 'open(|Path(|os.|shutil|fsops|write_|mkdir|unlink|
remove|rename'` over `web/csrf.py` and `web/hosts.py` → **zero matches**;
the modules operate only on ASGI scopes, session mappings and header bytes.
`csrf.py` contains **zero** `try`/`except` blocks (its helpers fail closed by
construction); `hosts.py` contains exactly one handler, the explicit
`except ValueError` (`hosts.py:82`) that *rejects* a malformed Origin
(`False` → 403) — nothing swallowed (re-confirms 6tj.24 (c) and 6tj.25 (c)).

## Findings

**None new.** Not re-filing the two findings the siblings already filed while
reviewing the same code: `organize_music-ex1` (P3: unbounded body buffering
in the CSRF drain) and `organize_music-6tj.27` (P2: non-canonical configured
`extra_hosts`/`bind_host` entries are dead). Both are open in the queue and
`discovered-from` the sibling beads.

## Considered and not filed

- **`_header` duplicated** between `csrf.py:85-90` and `hosts.py:41-46`
  (identical 6-line header lookup). A DRY nit across two *new* modules, each
  within its 200-line limit; extracting a shared helper would be churn to
  reviewed code with no rule violation behind it. Consistent with the
  "noted, not filed" bar the siblings applied to equivalent nits.
- **`csrf.py` at 197 of 200 lines** is close to the new-file cap: any future
  growth (e.g. the `organize_music-ex1` body-cap fix) must either stay
  ≤ 200 or split into a helper module. Informational, not a violation today.

## Discrepancy (operational, noted not blocking)

The `model:opus-5.5` label expects this review by a stronger model than the
one that performed it (this run is **qwen3.8-27**). The review is mechanical
— three guard-test files, a word-boundary grep of both commit diffs, size
table against the file-limit rule, a signature sweep of both modules, a
per-symbol reference count, and the full quality gate — so the model choice
does not change the technical verdict. Same situation as the sibling
reviews, for the record.
