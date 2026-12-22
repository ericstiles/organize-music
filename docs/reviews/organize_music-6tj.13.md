# Review: Auth: single password and session (organize_music-6tj.13)

Paired review of `organize_music-6tj.12` (PR #115, merged into main as
`8eed30f` + `dbf4678`, tip `feat(organize_music-6tj.12): complete web auth
guard and set-password`), which added `src/organize_music/web/auth.py` (199
lines) and `src/organize_music/web/auth_store.py` (129 lines) plus
`src/organize_music/web/templates/login.html` (16 lines), wired the CLI
`set-password` (`cli.py`, `cli_commands.py`), gated the app (`web/app.py`),
and added `tests/web/test_auth.py` (339 lines) with CLI tests in
`tests/test_cli.py` (786 insertions across 11 files in the two-commit PR).
Catalogue id P2-9-R.

Reviewer: Hermes unattended run (session
`local-1a23b7299f9f48c84f10408786de5706f6c51e971337ca2882ee7f1504f2f9c0`,
**model qwen3.8-27** — not the `model:opus-5.5` the issue is labelled for; see
*Discrepancy* below).

## Verdict

**Approve.** No safety findings in the checklist's sense: the guard tests
pass and a hand search of the 786-line diff confirms no code path can replace
or delete a library file (the only filesystem calls in the whole diff are
`os.open(O_CREAT|O_TRUNC)` + `os.fdopen` + `os.chmod` inside
`auth_store._write_private`, aimed at `state_dir/auth.json` and
`state_dir/secret.key` — state files, never library files). One non-safety P2
finding filed:

- **`organize_music-d9n`** (P2 bug, `discovered-from: organize_music-6tj.13`):
  `ensure_secret_key` treats any existing `secret.key` as valid
  (`auth_store.py:118-129`: `if not path.is_file()` is the only gate). A
  crash (kill / power loss / ENOSPC) during the first 45-byte write leaves a
  zero-byte or truncated file that every later start keeps. Probe: with a
  zero-byte `secret.key` the app signs sessions with an **empty** key, and a
  session cookie forged with the same empty key
  (`itsdangerous.TimestampSigner("")` — exactly what this Starlette
  `SessionMiddleware` uses) is accepted: `GET /files` → 200, no password — a
  full auth bypass, trivially probeable by an attacker (no brute force).
  Probability is low (sub-millisecond first-run window) and the trigger is a
  local crash, so it is non-blocking for `organize_music-6tj.14` (CSRF) and
  `organize_music-6tj.19` (end-of-phase review); it should land before the
  server binds to the LAN (P2-12+ wiring, PLAN §9.4). A torn `auth.json` has
  the same crash window but fails *closed* (probe: every login 401) — no
  finding.

## Checklist (every item ticked, with evidence)

- **Plan §9.4 read, code compared line by line.** Every §9.4 Auth spec point
  maps onto the code: "one password, scrypt hash in `state/auth.json` (mode
  0600), set by `organize-music set-password`" → `hash_password`
  (`auth_store.py:51-70`: `hashlib.scrypt`, n=2^14, r=8, p=1, 16-byte salt,
  dklen 64, base64 — the issue's exact record shape) + `save_password`
  (`:97-102`, `_write_private` `:42-48` = `os.open(0o600)` + `os.chmod(0o600)`)
  + CLI `run_set_password` (`cli_commands.py:129-138`: `getpass` twice,
  mismatch → `UsageError` "nothing was written", empty refused, tested in
  `tests/test_cli.py:399-434`). "Signed session cookie via Starlette
  `SessionMiddleware`: secret in `state/secret.key` (0600), HttpOnly,
  SameSite=Strict, 12 h max age" → `install` (`auth.py:188-194`):
  `SessionMiddleware(secret_key=ensure_secret_key(...), max_age=12*3600,
  same_site="strict", https_only=False)`; `ensure_secret_key`
  (`auth_store.py:118-129`) creates 32 random bytes 0600, never rotates a
  valid key. `HttpOnly` is the middleware default and is asserted on the real
  `Set-Cookie` (`test_auth.py:181-185`: `httponly`, `samesite=strict`,
  `max-age=43200`). "Five failed logins a minute lock login for a minute" →
  `LoginRateLimiter` (`auth.py:41-85`): 5 failures in a 60 s window set
  `_locked_until = now + 60`, the 6th attempt answers 429 *without checking
  the password* (`auth.py:143-144`), a success clears the client
  (`record_success`, `:78-81`); unit-tested with a fake clock
  (`test_auth.py:308-339`), end-to-end at `:227-251`. "Compare hashes with
  `hmac.compare_digest`" → `auth_store.py:94` (bytes vs bytes,
  `dklen=len(expected)` keeps lengths equal). Routes "GET/POST `/login`,
  POST `/logout`" → `auth.py:122-128,131-158,171-177`; "a dependency
  `require_login` on every route except `/login`, `/healthz`, `/static`" →
  `app.py:70-75`: both routers mounted with `dependencies=[Depends(require_login)]`,
  `/healthz` added without the dependency, `/static` is a mount, and the `/`
  redirect lives in `routes_files` (`routes_files.py:59`) so it is guarded
  too (`test_auth.py:154-159` asserts 303 → `/login`).
- **Crash-matrix test (FaultyFs before/after each fs call) + recovery +
  `assert_consistent`, where the module performs disk changes.** N/A for
  multi-step transitions: the module has no state machine — its only disk
  writes are single-shot state-file creations (`auth.json` via
  `set-password`; `secret.key` at `create_app`), and the login path itself
  touches no disk (in-memory limiter + cookie). Corruption tolerance is
  tested instead: `test_load_password_record_absent_and_corrupt`
  (`test_auth.py:107-112`) and `test_verify_password_rejects_malformed_records`
  (`:82-93`) pin the fail-closed behaviour. Live probes: a torn `auth.json`
  (invalid JSON) → `load_password_record` None → every login 401, including
  the correct password and the empty one (fail closed, no free attempts);
  a tampered record with n=2^26 (64 GiB scrypt) → `hashlib.scrypt` raises
  `ValueError` (CPython passes `maxmem=0` → OpenSSL's 32 MiB guard rejects it
  *before allocating*; confirmed against CPython 3.13 `_hashopenssl.c:1430,1508`)
  → caught by the explicit `except (KeyError, TypeError, ValueError,
  binascii.Error)` at `auth_store.py:92` → verifies False, no 500, no memory
  spike (probe under a capped address space returned False in ms). The one
  gap the crash window leaves — a zero-byte/truncated `secret.key` kept as a
  weak/empty signing key — is filed as `organize_music-d9n`.
- **No code path can replace or delete a library file.** Verified two ways.
  1. *The guard tests.* `.venv/bin/pytest -q
  tests/test_no_unsafe_calls.py tests/test_no_silent_except.py` →
  `7 passed`. 2. *A hand search of the PR #115 diff* (786 added lines):
  `grep -E "os\.|shutil"` over the added `src/` lines matches only the five
  `_write_private` tokens (`os.open`, `os.O_WRONLY|os.O_CREAT|os.O_TRUNC`,
  `os.fdopen`, `os.chmod` — plus their docstring), aimed at the two state
  files; a grep for `rename|replace(|unlink|remove(|rmtree` over all added
  lines matches only the *module name* `routes_rename_one` (import, router
  mount, test file header) — zero filesystem renames. `O_TRUNC` on
  `auth.json` is the designed `set-password` overwrite of a state file, not a
  library file.
- **Preconditions (path, size, mtime_ns, row_version) checked before the
  first disk change.** N/A by design: the module performs no library-file
  changes (the precondition vocabulary belongs to the batch/mutation path,
  e.g. `files_write.py:50-74`); its disk writes are the two state files above,
  single-shot and fail-closed on corruption (previous item).
- **Errors are explicit and use the documented codes; no bare except, no
  `except: pass`, nothing swallowed.** Exactly two `except` clauses in the
  new code, both explicit tuples: `auth_store.py:92` (malformed record →
  False, documented in the `verify_password` docstring `:73-78`) and
  `auth_store.py:113` (absent/unreadable `auth.json` → None, documented in
  `load_password_record` `:105-110`) — both are specified fail-closed
  semantics with tests, not swallowing. `cli_commands.py` raises
  `UsageError` (exit 2, nothing written) for mismatch/empty passwords. The
  envelope codes `UNAUTHENTICATED` (401) and `RATE_LIMITED` (429)
  (`auth.py:114-115,167`) sit in PLAN §8's "Web-level guard codes" category
  (explicitly outside the batch vocabulary, `WEB_UI_PLAN.md` §8 bullet 4),
  presented in the §8 envelope shape. `_LoginRequired` (`auth.py:88-97`)
  raises from the dependency (a returned Response would not stop the route)
  and is answered by the registered handler: the PLAN §8 `_ErrorMiddleware`
  (outermost user middleware, `presentation.py:133-181`) only sees the
  resulting 401/303 response, so an unauthenticated request is never a 500 —
  the ordering claim in `auth.py:91-93` holds (`auth.install` runs before
  `install_handlers` in `app.py:69,77`; both handlers are in
  `app.exception_handlers` when the stack builds; proven live: 401 JSON and
  303 HTML both returned, never 500). One deviation noted, not filed (see
  *Considered*): 401/429 bypass `log_error`, so lockouts leave no log line.
- **Tests written first, covering the failure cases listed in
  organize_music-6tj.12.** All six scenarios the issue names to write first
  are present: unauthenticated GET `/files` → 303 HTML / 401 JSON
  (`test_auth.py:136,144`); correct password sets session, `/files` 200
  (`:173`); wrong password 401 (`:198`); 6th failure in a minute → 429, even
  with the correct password while locked (`:227-233`); `auth.json` and
  `secret.key` created 0600 (`:96,115,125`); `/healthz` needs no login
  (`:289`). Beyond the named set: no `auth.json` → every login 401 including
  the empty password (`:216-221`); malformed-record matrix (`:82-93`);
  cookie attributes asserted on `Set-Cookie` (`:181-185`); logout variants
  (`:257-283`); limiter unit tests with an injectable clock (`:308-339`).
  The PR is two commits (`8eed30f` wip, `dbf4678` feat) so history cannot
  prove order; the 6tj.12 notes record a first TIMEOUT run that left all
  files as untracked WIP — the same evidentiary standard the 6tj.9 review
  applied.
- **Files ≤ 200 lines, typed signatures, no dead code.** `wc -l` on this
  branch: `auth.py` 199 (new file, ≤ 200 ✓ with 1 line of headroom),
  `auth_store.py` 129 ✓, `templates/login.html` 16; the modified existing
  files are unchanged from `origin/main` by this review (no limit impact):
  `cli.py` 131, `cli_commands.py` 138, `app.py` 129. An AST check of every
  `def` in `auth.py`/`auth_store.py`/`cli_commands.py`: all parameters and
  returns annotated (`self` unannotated, the project convention). No dead
  code: all five `auth_store.__all__` names are used in code or tests, every
  `auth.py` name is reachable, `ruff` (unused checks) green.

## Quality gate

`.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -q`
on `bd/organize_music-6tj.13` (branch created from `origin/main` `2ddcfc3`,
which includes merged PR #115), run under the project venv:

```
ruff check .          -> All checks passed!
ruff format --check . -> 177 files already formatted
pytest -q             -> 725 passed, 1 skipped, 5 warnings in 11.67s
```

The 1 skip is the known case-sensitive-filesystem test (meant for the Pi's
exFAT/APFS), the same skip the 6tj.5/6tj.7/6tj.9 reviews recorded; the 5
warnings are third-party deprecations (starlette/fastapi/httpx,
yoyo-migrations).

## Findings

- **`organize_music-d9n`** (filed, P2 bug, `discovered-from:
  organize_music-6tj.13`): `ensure_secret_key` (`auth_store.py:118-129`)
  returns any existing `secret.key` as-is — `if not path.is_file()` is the
  only gate. Probe (script in the review run; summarized in the issue):
  state dir migrated + password stored, then `secret.key` zeroed (a crash
  between `os.open(O_CREAT)` and the 45-byte write finishing — kill, power
  loss, or ENOSPC are all reachable there), app booted: the app signs
  sessions with the empty key; a forged session cookie
  (`TimestampSigner("")` — exactly this Starlette's signer) → `GET /files`
  **200**, no password; the app even re-issues a new empty-key cookie on it.
  Truncated variant: a 16-base64-char prefix is kept (16-byte key, 2^128 —
  not brute-forceable, but the same missing validation; the app still
  serves, unauthenticated `/files` 401). Fix prescribed in the issue:
  validate the existing file (decodes to exactly 32 bytes) and regenerate on
  mismatch, keeping the never-rotate-a-valid-key invariant. Non-safety
  (state file, local-crash precondition, never touches library files);
  sequenced before the LAN bind, not a blocker for 6tj.14/6tj.19.

Considered and not filed (no behavior worth a bead this phase):

- **Rate-limiter dict is never pruned.** Probe (fake clock): 256 spoofed
  source IPs, windows long expired → `len(lim._failures)` still 256
  (`record_failure` prunes each IP's *list*, and `record_success` pops that
  IP, but nothing deletes expired entries; one `record_success` cut 256 →
  255). Entries are ~a few hundred bytes, a success cleans them, and the
  attack surface is a flat home LAN — slow growth under sustained IP
  spoofing, not a leak worth a bead (a periodic sweep would be a one-liner
  if it ever matters).
- **401/429 bypass the PLAN §8 structured error log** (`log_error`): failed
  logins and, notably, lockout events leave no server-side log line
  (`auth.py:114-116,167-168` build the envelope directly). Defensible as
  control flow (a 401 on every unauthenticated request would flood logs;
  per-failure logging under attack is worse), but the *lockout* is the
  security event worth one line; left to the owner.
- **`_write_private`'s umask window**: between `os.open(0o600)` and
  `os.chmod(0o600)` the file exists with the umask-masked mode (0644 under
  umask 022) for microseconds. Standard pattern, single-user machine, state
  file — not worth a bead (an atomic temp+rename write would be the
  hardening if the owner wants it; note `d9n`'s regeneration reuses the
  same writer).
- **Timing oracle: "is a password set at all"** is distinguishable (no
  scrypt work when `auth.json` is absent, `auth.py:145-146` short-circuits).
  Reveals `set-password` was run, nothing more; plan-silent.
- **`request.client is None` → `"unknown"`** rate-limit key (`auth.py:141`):
  collapses all proxied clients into one bucket; the deployment is direct
  LAN (no proxy) per PLAN §9.1/§9.4, and a shared bucket only *tightens*
  the limit. Documented behaviour.
- The CLI help text says "state/auth.json" (`cli.py` `set-password` help) —
  the PLAN §9.4 shorthand; the real path is `config.state_dir` (default
  `~/.local/share/organize_music`), which is exactly where the code writes.
  Cosmetic, plan-aligned.

## Discrepancy (operational, noted not blocking)

The issue and its `model:opus-5.5` label expect this review by a stronger
model than the one that actually performed it (this run is **qwen3.8-27**,
`Youssofal/Qwen3.8-27B`). The review is mechanical — a line-by-line
code/plan comparison, live probes of the edge semantics (torn `auth.json`,
tampered scrypt parameters, zero-byte/truncated `secret.key` with an
attacker-forged cookie, limiter entry lifecycle), a hand search of the
diff, the guard tests, and the quality gate — so the model choice does not
change the technical verdict. The owner may decide whether to have this
paired review re-run by the labelled model; it does not block the phase.
