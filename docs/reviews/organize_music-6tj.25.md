# Review: Host allowlist and Origin check (organize_music-6tj.25)

Paired review of `organize_music-6tj.23` (catalogue P2-10-R): the change sits
on main as `src/organize_music/web/hosts.py` (133 lines) with
`tests/web/test_hosts.py` (434 lines). The module answers disallowed `Host`
(400) and cross-site `Origin` (403) requests, per PLAN §9.4. This bead is the
(b/3) split of `organize_music-6tj.15`, which stalled twice; its (a/3) and
(c/3) siblings are `organize_music-6tj.24` (CSRF code) and
`organize_music-6tj.26` (repo rules).

Reviewer: Hermes unattended run, **model qwen3.8-27** (`Youssofal/Qwen3.8-27B-
MTPLX-Optimized-Speed`); the issue is labelled `model:opus-5.5` — see
*Discrepancy* below.

## Verdict

**Approve.** No safety findings: an unknown `Host` and a cross-site or
malformed `Origin` answer the documented 400 / 403, **never 500** (26-case
probe), the module's only `except` is an explicit `except ValueError` that
*rejects* (returns `False`), nothing is swallowed, and a foreign host can
never pass the allowlist. One **non-safety (functional)** finding filed:

- **`organize_music-6tj.27`** (P2 bug, `discovered-from: organize_music-6tj.25`):
  `allowed_hosts()` builds the allowlist from `config.bind_host` /
  `config.extra_hosts` **as-is**, while `_strip_port()` always lower-cases and
  bracket-strips the *request*-side `Host`. A configured entry that is not in
  canonical lower-case form (a mixed-case name, or the conventional bracketed
  IPv6 literal `[::1]`) is therefore a **dead entry** that matches no request.
  Functional, not a bypass. (Re-confirms the earlier `organize_music-2bn`
  finding, which is absent from the shared remote — see the bead's history note.)

## Checklist (every in-scope item ticked, with evidence)

### (a) PLAN §9.4 read, code compared line by line

PLAN §9.4's two relevant bullets:
- *\"Host header allowlist (`bind_host`, `localhost`, configured names)
  against DNS rebinding.\"*
- *\"CSRF: … `Origin`, when present, must match. GET handlers never mutate.\"*
  (the `Origin` half is implemented here; the token half is 6tj.24's scope.)

Every point maps onto the code:

- **allowlist = bind_host + localhost + configured names** → `allowed_hosts`
  (`hosts.py:36-38`) returns `frozenset({config.bind_host, *_LOOPBACK,
  *config.extra_hosts})` with `_LOOPBACK = ("localhost", "127.0.0.1")`
  (`hosts.py:29`). The code **adds `127.0.0.1`** as an always-allowed loopback
  beyond the plan's literal "localhost"; that is consistent, because
  `127.0.0.1` is PLAN §9.4's default `bind_host`, so the default allowlist is
  unchanged and the IPv4 loopback name is accepted whether or not it is the
  configured bind. Not a deviation worth filing.
- **"Host header (the name, without its port)"** → `_strip_port`
  (`hosts.py:49-64`) lower-cases, strips surrounding whitespace, drops a
  `host:port` suffix, strips brackets/port on a bracketed IPv6 literal
  (`[::1]:8765 -> ::1`), and treats an unbracketed multi-colon value as a bare
  IPv6 name. The `Host` header *may* carry a port, so this strip is required
  for the name to compare against the allowlist at all (the allowlist holds
  names, never `name:port`).
- **unknown Host → 400** → `HostsMiddleware.__call__`
  (`hosts.py:109-114`): `host is None or host not in self._hosts` answers
  `_HOST_STATUS = 400` (`hosts.py:30`) "unknown host" via
  `presentation.answer`. Missing `Host` (no header) also 400.
- **"Origin, when present, must match"** → `_origin_allowed`
  (`hosts.py:67-94`): the Origin must `urlsplit`-parse; scheme must be
  `http` (plain HTTP on the LAN); the host must be in the allowlist; a
  path/query/fragment makes it not-equal the bound origin (refused); the
  bound port must match exactly, **except** a port-less Origin is acceptable
  only when the server is on default port 80 (`hosts.py:92-94`). Applied only
  on non-GET/HEAD (`hosts.py:115-121`); a failing Origin answers
  `_ORIGIN_STATUS = 403` (`hosts.py:31`) "cross-site request".
- **"GET handlers never mutate"** → the Origin rule is gated on
  `scope["method"] not in ("GET", "HEAD")` (`hosts.py:115`); GET/HEAD carry
  only the Host rule.
- **PLAN §8 presentation** → both refusals go through `presentation.answer`
  (`hosts.py:112,119`), so the client gets the JSON envelope or the error
  page per its `Accept`.
- **wiring/order** → `install_hosts` (`hosts.py:125-133`) is called by
  `create_app` after `auth.install` and before `install_handlers`;
  `add_middleware` layers are outermost-last, so the allowlist runs before
  the session and the CSRF check, while the PLAN §8 error middleware stays
  outermost (a raised middleware exception would surface as a 500 there — the
  probe shows it never does).

**One deviation is a real defect** (filed, see *Finding*): the allowlist uses
the *configured* names un-normalized while the *request* side is normalized,
so a non-canonical configured entry is unreachable.

### (b) Probed edge inputs; each answers 400/403/200, never 500

Probe `/tmp/hosts_probe.py` (run with `.venv/bin/python`; drives raw ASGI
scopes exactly as `tests/web/test_hosts.py::_status`), 26 cases against the
default app (`bind_host 127.0.0.1`, port 8765):

```
Host missing                                       400   OK
Host 127.0.0.1 (default bind)                       200   OK
Host 127.0.0.1:8765 (with port)                     200   OK
Host LOCALHOST (uppercase)                          200   OK
Host localhost (lowercase)                          200   OK
Host evil.example (unknown)                          400   OK
Host evil.example:8765 (unknown w/ port)            400   OK
Host EVIL.EXAMPLE (unknown upper)                   400   OK
Host '  127.0.0.1  ' (surrounding spaces)           200   OK
Host [::1] (bracketed IPv6, not in list)           400   OK
Host ::1 (bare IPv6, not in list)                  400   OK
POST no Origin                                     200   OK
POST Origin http://127.0.0.1:8765 (match)          200   OK
POST Origin http://127.0.0.1 (no port, bind!=80)   403   OK
POST Origin http://127.0.0.1:9999 (wrong port)     403   OK
POST Origin http://127.0.0.1:notaport (non-numeric)403   OK
POST Origin http://127.0.0.1:99999999999 (out of rg)403  OK
POST Origin http://127.0.0.1:-1 (negative)         403   OK
POST Origin http://127.0.0.1:8765/ (trailing slash)403  OK
POST Origin http://127.0.0.1:8765?x=1 (query)      403   OK
POST Origin http://127.0.0.1:8765#f (fragment)     403   OK
POST Origin https://127.0.0.1:8765 (wrong scheme)  403   OK
POST Origin null (sandboxed)                        403   OK
POST Origin http://evil.example:8765 (evil host)   403   OK
POST Origin HTTP://127.0.0.1:8765 (uppercase scheme)200  see below
GET with foreign Origin                             200   OK
```

**No case answers 500; no unhandled exception.** The non-numeric
(`:notaport`) and out-of-range (`:99999999999`) Origin ports are the
`organize_music-9g4` behaviour: reading `urlsplit(...).port` raises
`ValueError`, which `_origin_allowed` catches (`hosts.py:75-83`) and refuses
with the documented 403 rather than a 500.

**Observation (not a defect, not filed):** the uppercase-scheme Origin
`HTTP://127.0.0.1:8765` is **accepted** (200). `urllib.parse.urlsplit`
normalizes the scheme to lower-case per RFC 3986 (schemes are case-insensitive),
so `parts.scheme == "http"` holds; the host and port are *still* validated, so
`HTTP://evil.example:8765` is refused (403). This is benign leniency toward a
malformed-but-harmless value, not a bypass and not a 500. Browsers always send
lower-case `http://` in Origin, so it does not change the security posture.

### (c) No bare except, nothing swallowed

`grep -n except src/organize_music/web/hosts.py` → **one match**
(`hosts.py:82`): `except ValueError: return False` inside `_origin_allowed`.
It is an explicit (not bare) handler, and it *rejects* the malformed Origin
(returns `False` → 403) rather than swallowing. No `except:`, no
`except Exception`, no `except: pass`, no `pass`-after-`except`. The 26-case
probe raised nothing (no 500, no traceback). **Clean.**
(The `except BaseException` / `except Exception` hits elsewhere in `web/` are in
the disk-change modules — `rename_confirm.py`, `routes_files.py`, `drafts.py`,
`presentation.py` — which are out of scope for this review; `hosts.py` touches
no disk.)

### (d) Tests cover each probed case

`tests/web/test_hosts.py` (all passing) covers the majority of the probed cases:

- missing `Host` → `test_missing_host_rejected_400`;
- unknown / allowed hosts (incl. uppercase `LOCALHOST`, `127.0.0.1:8765`) →
  `test_unknown_host_rejected_400`, `test_allowed_hosts_pass`;
- foreign Origin (wrong host/scheme/port/path/`null`) →
  `test_post_with_foreign_origin_403`;
- matching Origin (loopback, localhost, extra host) →
  `test_post_with_matching_origin_passes`;
- port rule (no port / default 80) → `test_origin_port_rule`;
- non-numeric and out-of-range Origin port →
  `test_post_with_malformed_origin_port_403`,
  `test_post_with_out_of_range_origin_port_403` (the 9g4 fix);
- GET/HEAD semantics → `test_get_without_origin_passes`,
  `test_head_is_treated_like_get`, `test_post_without_origin_passes`;
- HTML vs JSON presentation → `test_unknown_host_html_accept_renders_page`;
- full app (real middleware order + error middleware) →
  `test_create_app_installs_hosts`, `test_create_app_extra_hosts`,
  `test_create_app_malformed_origin_is_403`.

**Coverage gaps (noted, not filed — the code behaves correctly, they are just
unpinned):** unknown host *with a port*; uppercase *unknown* host; surrounding
whitespace in Host; bracketed/bare IPv6 *Host*; a negative Origin port; Origin
query/fragment. None is a defect (the probe shows correct 400/403 for each);
they are candidates for a future test-strengthening bead if the owner wants the
robustness pinned. The one **defect** found (the normalization finding) is
**not** covered by any existing test — it is named in `organize_music-6tj.27`.

## Quality gate

`.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -q`
on `bd/organize_music-6tj.25` (created from `origin/main` `e742adf`), project
venv (Python 3.13):

```
ruff check .          -> All checks passed!
ruff format --check . -> 191 files already formatted
pytest -q             -> 793 passed, 1 skipped, 5 warnings in 12.99s
```

The 1 skip is the known case-sensitive-filesystem test (meant for the Pi); the
5 warnings are third-party deprecations — same as the sibling reviews recorded.
No `src/` file is touched
by this review (its "Expected to modify" is notes plus finding beads); the file
limit is unaffected (`web/hosts.py` is 133 lines, `test_hosts.py` is a test file
outside the `src/**/*.py` glob).

## Finding (filed)

- **`organize_music-6tj.27`** (filed, P2 bug, `discovered-from:
  organize_music-6tj.25`): `allowed_hosts()` (`hosts.py:36-38`) uses
  `config.bind_host` and `config.extra_hosts` un-normalized, while
  `_strip_port` (`hosts.py:49-64`) always lower-cases and bracket-strips the
  request-side `Host`. The comparison at `hosts.py:110`
  (`host not in self._hosts`) is therefore between two *different* canonical
  forms whenever the configured value is not already canonical. Probe evidence
  (in the bead): `extra_hosts=["Music.Example.LAN"]` rejects **both**
  `Host: music.example.lan` and `Host: Music.Example.Lan` (400);
  `extra_hosts=["[::1]"]` rejects both `Host: [::1]` and `Host: ::1` (400);
  `bind_host="Pi-Five.LAN"` rejects both forms (400). Functional (not a
  bypass: a foreign host still cannot pass), and it only bites on
  owner-configured non-canonical names — the default (`127.0.0.1`, `localhost`)
  is unaffected. The bead prescribes the fix (normalize each configured name
  with the same rules as the request side) and names two failing tests.
  History: this re-confirms the earlier `organize_music-2bn` finding, which is
  absent from the shared remote (deleted there; the local sandbox copy was
  synced to match).

## Considered and not filed

- **Uppercase-scheme Origin (`HTTP://`) accepted (200):** `urlsplit` lower-cases
  the scheme (RFC 3986 case-insensitivity); host and port are still validated,
  so `HTTP://evil.example:8765` is refused (403). Benign leniency, not a bypass
  or a 500; browsers send lower-case. Noted, not filed.
- **`127.0.0.1` added to the always-allowed loopback** beyond the plan's literal
  "localhost": consistent with the default `bind_host` being `127.0.0.1`; the
  default allowlist is unchanged. Not a deviation worth filing.
- **Port-less Origin accepted only on default port 80** (`hosts.py:92-94`):
  matches the plan's exact-port semantics; pinned by `test_origin_port_rule`.
- **Minor test-coverage gaps** (unknown host w/ port, uppercase unknown host,
  whitespace, bracketed/bare IPv6 Host, negative Origin port, Origin
  query/fragment): all behave correctly in the probe; unpinned but not
  defective. Candidates for a future test-strengthening bead.

## Discrepancy (operational, noted not blocking)

The issue and its `model:opus-5.5` label expect this review by a stronger model
than the one that performed it (this run is **qwen3.8-27**,
`Youssofal/Qwen3.8-27B-MTPLX-Optimized-Speed`). The review is mechanical — a
line-by-line code/plan comparison, a 26-case live probe of every Host/Origin
edge (unknown/allowed/uppercase/bracketed Host; wrong scheme/port/path/query/
fragment, non-numeric, out-of-range, negative, `null`, `null`-origin, uppercase
scheme), the explicit-`except` search, and the quality gate — so the model
choice does not change the technical verdict. The owner may decide whether to
have this paired review re-run by the labelled model; it does not block the
phase.
