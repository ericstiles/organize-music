# Review: per-session CSRF token (organize_music-6tj.24)

Paired review of `organize_music-6tj.14` (catalogue P2-10-R): PR #126 was
closed as superseded by **PR #128** (bead `organize_music-8go`, merged; the
change sits on main as `0a5ed3d` "feat(organize_music-6tj.14): per-session
CSRF token for the web UI"). The change adds `src/organize_music/web/csrf.py`
(197 lines), renders `<meta name="csrf-token">` and the htmx/form injection in
`templates/base.html` (54 lines), and registers `tests/web/test_csrf.py`
(157 lines) plus token-fed POSTs in `tests/web/test_rename_one.py`. This bead
is the (a/3) split of `organize_music-6tj.15`, which stalled twice; its
(b/3) and (c/3) siblings are `organize_music-6tj.25` and `organize_music-6tj.26`.

Reviewer: Hermes unattended run, **model qwen3.8-27** (the issue is labelled
`model:opus-5.5`; see *Discrepancy* below).

## Verdict

**Approve.** No safety findings: every unsafe-method route is covered by the
global middleware, a missing or wrong token answers the documented 403
`INVALID_INPUT`, the comparison is constant-time, nothing in the module can
swallow an error (it has no `except` at all), and the token never reaches the
logs. One non-safety finding filed:

- **`organize_music-ex1`** (P3 bug, `discovered-from: organize_music-6tj.24`):
  `_drain` (`web/csrf.py:101-109`) accumulates the **entire** request body and
  `__call__` joins it (`web/csrf.py:184`) before the 403 — no size cap, and the
  serving path (`cli_serve.py:135`, default `uvicorn.run`) has no request-body
  limit either. Probe: a 32 MiB forged body grew the server process `ru_maxrss`
  by 288.2 MiB (≈9x) before the correct 403. Legitimate forms are far smaller
  (PLAN §9.4: value ≤ 255, pattern ≤ 400 chars), so a 1 MiB cap in the drain
  fixes it without touching token semantics.

## Checklist (every in-scope item ticked, with evidence)

### (a) Plan §9.4 read, code compared line by line

PLAN §9.4's CSRF bullet: *"per-session token required in the `X-CSRF-Token`
header (htmx `hx-headers`) or a form field on every non-GET; `Origin`, when
present, must match. GET handlers never mutate."* (plus §9.4's auth bullet's
`SameSite=Strict` session cookie). Every point maps onto the code:

- **"per-session token"** → `TOKEN_KEY = "csrf_token"` session key
  (`csrf.py:45`); `ensure_token` (`csrf.py:57-65`) issues
  `secrets.token_urlsafe(32)` (256 bits, 43 chars) once per session and never
  re-rolls; issued into the session by the Jinja2 context processor
  `context` (`csrf.py:68-75`) registered in `app.py:82-85`, so the first page
  render carries the token in `base.html`'s `<meta>`
  (`base.html:7-10`) and in a hidden `csrf_token` field injected on submit
  (`base.html:29-51`).
- **"X-CSRF-Token header (htmx hx-headers)"** → `_HEADER_NAME = b"x-csrf-token"`
  (`csrf.py:51`, ASGI header names are lower-cased) read by `_header`
  (`csrf.py:85-90`); htmx sends it via `htmx:configRequest`
  (`base.html:34-36`). Header match is the fast path: the body is never read
  (`csrf.py:175-177`).
- **"or a form field"** → `FIELD = "csrf_token"` (`csrf.py:43`), parsed from
  the urlencoded body by `_form_token` (`csrf.py:126-140`); any *other*
  content type fails closed (header required), a missing header is treated as
  urlencoded (a form without one) — both documented in the docstring.
- **"on every non-GET"** → `CsrfMiddleware.__call__` checks every method other
  than GET/HEAD and the exempt paths (`csrf.py:167-189`).
- **"Origin, when present, must match"** → implemented in `web/hosts.py:110`
  (403, `_ORIGIN_STATUS`, `hosts.py:31`), wired *outside* the CSRF middleware
  (`app.py:96`), so a cross-site Origin is refused before the token check.
  That module is the (b/3) review's scope (`organize_music-6tj.25`); its
  presence here makes the §9.4 CSRF bullet whole at the app level.
- **"GET handlers never mutate"** → every GET route is read-only:
  `routes_files.py:36-56` and `routes_rename_one.py:38-65` open only
  `open_reader` connections; `_healthz` (`app.py:108-153`) is a single
  `SELECT`; `/` and `/login` render or redirect. The middleware additionally
  never checks GET/HEAD (`csrf.py:171`).
- **Constant-time comparison** → `hmac.compare_digest` on UTF-8 encodings
  (`csrf.py:78-82`), with a non-leaking presence short-circuit; both tokens
  are fixed-length (43), so `compare_digest`'s length signal reveals nothing.
- **Session cookie** → `SessionMiddleware(..., same_site="strict",
  https_only=False, max_age=12*3600)` (`auth.py:188-194`), the §9.4 auth
  bullet, reviewed in `organize_music-6tj.13`.
- **Wiring/ordering** → `csrf.install` (`csrf.py:192-197`) runs before
  `auth.install` (`app.py:89-92`); `add_middleware` layers are outermost-last,
  so the token check runs *inside* the session middleware and reads
  `scope["session"]` (`csrf.py:151-162,174`). Proven live: the right-token
  probe answers 200 (a wrong ordering would 403 everything), and an
  unauthenticated POST fails closed with 403, not 500.

**Documented deviations (noted, not filed — see *Considered*):** the literal
plan says "every non-GET", but `/login` and `/logout` are exempt
(`csrf.py:54`) and HEAD is skipped (`csrf.py:171`).

### (b) Every unsafe-method route covered; documented answer code

Complete route inventory on main (grep of all method registrations in
`src/organize_music/web/`): GET `/` (`routes_files.py:59`), GET `/files`
(`:65`), GET `/files/{file_id}/rename` (`routes_rename_one.py:98`),
**POST** `/files/{file_id}/rename` (`:120`, stores a draft — no disk change),
**POST** `/batches/{batch_id}/confirm` (`:196`, the disk mutation), GET+
**POST** `/login` (`auth.py:122,131`, exempt), **POST** `/logout`
(`auth.py:171`, exempt), GET `/healthz` (`app.py:102`), `/static` mount
(`app.py:101`). The only unsafe routes that are not exempt are the two
mutation POSTs; they (like every other non-GET) go through the *global*
middleware, so no route can bypass the check.

Probe (`/tmp/csrf_probe.py`, run with `.venv/bin/python`; app built as in
`tests/web/test_csrf.py`, logged in, mutations enabled): **20/20 checks
passed**:

```
PASS  preview POST, no token -> 403 INVALID_INPUT  [got 403 {'code': 'INVALID_INPUT', 'message': 'CSRF token missing or wrong'}]
PASS  preview POST, wrong header token -> 403
PASS  preview POST, wrong form-field token -> 403 (beyond existing tests)
PASS  preview POST, valid header token -> 200
PASS  preview with valid token stored a draft (replay path works)  [batch_id=1]
PASS  confirm POST, no token -> 403 INVALID_INPUT
PASS  confirm POST, wrong form token -> 403
PASS  confirm POST, valid form token -> 200 (rename applied)
PASS  login POST, no token (exempt) reaches auth: 401 wrong password
PASS  logout POST, no token (exempt) -> 200
PASS  JSON body carrying the token (no header) -> 403 (fail closed)
PASS  JSON body + valid header token -> passes (route sees the body)  [422 = FastAPI form parsing, route reached]
PASS  unauthenticated POST, no token -> 403 (CSRF fails closed before 401)
PASS  another session presenting this session's token -> 403 (per-session)
PASS  HEAD (no token): CSRF check skipped, router answers 405 (a refusal, no mutation)
PASS  OPTIONS (no token, non-GET, non-exempt) -> 403 per plan "every non-GET"
PASS  403 renders the error page for HTML clients
PASS  the token never appears in log lines
PASS  refusals are logged (code, path, error id)
PASS  32MB forged body (no token) still answers 403  [maxrss delta 288.2 MiB -> ex1]
```

The 403 body is the documented `STATUS`/`MESSAGE`/`INVALID_INPUT`
(`csrf.py:46-49`, `_refuse` `csrf.py:143-148`), in both JSON envelope and
HTML presentations (PLAN §8 via `presentation.answer`), each refusal logged
once with an error id. The drain→replay path is proven real: a valid form
token makes the route re-read the body (draft stored; the confirm renames
the file on disk), and a valid header token leaves the body untouched
(fast path).

### (c) No bare except, nothing swallowed

`grep -n except src/organize_music/web/csrf.py` → **no matches**: the module
contains zero `try`/`except` blocks, so nothing can be swallowed. Its helpers
fail closed by construction instead: `_matches` returns False on absent
values (`csrf.py:78-82`); `_form_token` decodes with `errors="replace"`
(`:138`, cannot raise) and returns `None` on unparseable/other-typed bodies;
`_header` decodes latin-1 (`:89`, cannot raise); `_drain` stops on
`http.disconnect` (`:107`). The 20-probe run raised nothing (no 500, no
traceback; a raised middleware exception would have been answered 500 by the
PLAN §8 middleware, outermost).

### (d) Tests cover missing, wrong, and valid tokens

`tests/web/test_csrf.py` (8 tests, all passing):

- missing token → `test_post_without_token_is_403` (asserts 403, code
  `INVALID_INPUT`, and the exact `MESSAGE`);
- wrong token → `test_post_with_wrong_token_is_403` (forged header);
- valid token → `test_post_with_right_header_token_passes` (header, 200 +
  `/confirm`) and `test_post_with_right_form_field_token_passes` (form field,
  the replay path);
- plus: `test_get_never_needs_the_token`, `test_token_is_in_the_session_and_
  stable_across_pages` (same token across renders, ≥16 chars),
  `test_csrf_403_html_accept_renders_page` (HTML presentation),
  `test_ensure_token_creates_stores_and_stays_stable` (per-session, no
  re-roll).

`tests/web/test_rename_one.py` feeds the token in **every** POST
(`Env.token` `:142`; `preview`/`confirm` helpers `:159-166`), so the whole
rename flow (including the disk mutation) exercises the middleware.
`.venv/bin/pytest -q tests/web/test_csrf.py` → **8 passed in 0.73 s**.
One minor coverage gap, noted not filed: there is no explicit test for a
*wrong value in the form field* (the wrong-token test uses the header); the
probe covers it (403) and it shares the code path with the missing-token
case (`_matches` False → `_refuse`).

## Quality gate

`.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -q`
on `bd/organize_music-6tj.24` (branch created from `origin/main` `fa648dc`),
project venv (Python 3.13):

```
ruff check .          -> All checks passed!
ruff format --check . -> 189 files already formatted
pytest -q             -> 790 passed, 1 skipped, 5 warnings in 13.69s
```

The 1 skip is the known case-sensitive-filesystem test (meant for the Pi);
the 5 warnings are third-party deprecations — same as the sibling reviews
recorded. No `src/` file is touched by this review (its "Expected to modify"
is notes plus finding beads), so the file-limit check is unaffected
(`web/csrf.py` is 197 lines, within the 200-line new-file limit anyway).

## Finding (filed)

- **`organize_music-ex1`** (filed, P3 bug, `discovered-from:
  organize_music-6tj.24`): unbounded body buffering in the CSRF drain.
  Mechanism: `_drain` (`web/csrf.py:101-109`) appends every body message to a
  list, and `__call__` joins all of them (`web/csrf.py:184`) before the
  form-field comparison — with no size cap anywhere in the module. The
  serving path is `uvicorn.run` with default settings (`cli_serve.py:135`);
  the installed uvicorn config has **no** request-body limit (only
  `ws_max_size`, `limit_concurrency`, `limit_max_requests`,
  `h11_max_incomplete_event_size`), so the cap would otherwise come only from
  process memory. Probe (repro in the issue): logged-in client,
  `POST /files/1/rename`, 32 MiB urlencoded body, no token → 403 after
  4.9 s cold / 1.6 s warm, with `ru_maxrss` (max resident set size) up
  **288.2 MiB** for a 32 MiB body (the in-process stack keeps several
  copies: the client's, the ASGI messages', and the joined `bytes`); a
  single ≈1 GiB forged POST would transiently hold several GiB on the Pi
  before the 403. Non-safety: no data loss, no bypass (the answer is the
  correct fail-closed 403), LAN-bound service; impact is availability.
  Fix prescribed in the issue: a `MAX_BODY` cap (suggest 1 MiB — orders of
  magnitude above any legitimate form) checked cumulatively in the drain,
  refusing with the existing 403 path on overflow.

## Considered and not filed

- **`/login` and `/logout` exempt from the token check** (a deviation from
  the plan's literal "every non-GET"). Sounded out: the session cookie is
  `SameSite=Strict` (`auth.py:192`), so a forged *cross-site* request carries
  no session cookie at all; reading the installed Starlette
  `sessions.py` `send_wrapper`, a cleared/empty session only sets
  `Set-Cookie` when the request *had* a session cookie
  (`session.modified and session` / `not initial_session_was_empty`), so a
  cookie-less forged `/logout` cannot clear or replace the victim's cookie;
  a forged `/login` needs the password anyway (and hits the rate limiter).
  A *same-site* attacker is covered by the Host/Origin allowlist
  (`web/hosts.py`, 6tj.23/6tj.25). The code documents this reasoning at
  `csrf.py:52-54` and `178-182`; the tests pin the behavior. Not a defect.
- **An unauthenticated POST answers 403 (CSRF) rather than 401 (auth):** the
  middleware runs before the `require_login` dependency, so a forged request
  from a session without a token is refused by CSRF first. Fail-closed and
  correct; the plan (§11) lists "auth required" and "CSRF missing (403)" as
  separate cases without prescribing order. Noted for the record.
- **HEAD is skipped by the middleware, and FastAPI does not auto-register
  HEAD for GET routes** (the router answers 405 — a refusal, no mutation).
  Consistent with "GET handlers never mutate"; no action.
- **The token is stable for the session's 12 h life (no per-request
  rotation):** the standard session-CSRF model (cf. Django); the token is
  per-session (probe: another session presenting this session's token → 403),
  never logged (probe: 0 log lines contain it), and the page that carries it
  requires login. The plan does not require rotation.
- **`hmac.compare_digest` on two 43-char tokens** leaks length equality but
  nothing about content; token length is fixed by `token_urlsafe(32)`.
  Non-issue.
- **Redundant `scope["receive"] = _replay(...)` store** (`csrf.py:186`): the
  replay is also passed explicitly as the `receive` argument, so the store is
  belt-and-braces; harmless, and changing it would be the "rewriting the
  reviewed code" this review is forbidden from doing.
- **No explicit test for a wrong form-field token value** (see (d)): same
  `_matches`-False → `_refuse` path as the missing-token test, covered by the
  probe.

## Discrepancy (operational, noted not blocking)

The issue and its `model:opus-5.5` label expect this review by a stronger
model than the one that performed it (this run is **qwen3.8-27**,
`Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed`). The review is mechanical — a
line-by-line code/plan comparison, a 20-check live probe of every route and
edge (wrong tokens in both carriers, cross-session tokens, JSON fail-closed,
exempt routes, HEAD/OPTIONS, HTML/JSON presentation, log leakage, a 32 MiB
body), the guard-free `except` search, and the quality gate — so the model
choice does not change the technical verdict. The owner may decide whether
to have this paired review re-run by the labelled model; it does not block
the phase.
