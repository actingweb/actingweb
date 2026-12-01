# Verification: rc5's stored heads pinned, and four small fixes, for 4.0.0rc6 (second run)

**Date:** 2026-11-30
**Plan:** thoughts/plans/2026-11-30-span-format-cross-version-guarantee.md
**Research:** thoughts/research/2026-11-30-span-format-cross-version-guarantee.md
**Branch:** release/4.0.0rc6-head-pins-and-small-fixes
**Commit:** 3504c71 plus the uncommitted iteration delta (iterations 1 to 9; `git diff HEAD`)

A whole-plan re-verification after the iterations that followed the first
run. Phases 1 and 2 were verified in the first run and are unchanged
except by the iterations; this run checks the iterations, re-checks the
ACs, and reviews the delta.

> **Not for pushing before the fix.** Issues 1 and 2 describe ways around
> the consent page's host display that are in a published release
> candidate. Per the owner's rule (security records stay local until the
> fix), this document is not pushed until they are fixed on this branch.

## Automated Check Results

The Full tier ran on this exact tree at the end of `/iterate_plan` (logs
in the session scratchpad); no tracked file changed after it (only
`__pycache__` from the 3.11 run), so it was not run a second time.

- **Browser QA:** N/A. No phase or iteration touches a page's template;
  what the consent page is given was checked by probe (Issues 1, 2).
- **Second opinion:** the outside-voice agent ran codex (pinned) and a
  fresh-context Claude (Opus 5.5) on the delta, with Node's WHATWG `URL` as
  the browser oracle; the built-in code review (`/code-review high`, the
  uncommitted delta, no `--fix`) and the built-in security review (the
  delta touches client registration). Security review: no finding at
  confidence 8 or above (33 URIs probed; its probe set did not include
  scheme-less URIs). Findings folded into Issues Found.
- `poetry run ruff check actingweb tests`: pass
- `poetry run ruff format --check actingweb tests`: pass
- `poetry run pyright actingweb tests`: pass (0 errors, 0 warnings)
- `poetry run python tests/integration/verify_groups.py`: pass
- `make test-all-parallel` (DynamoDB): pass, **9,138 passed, 228 skipped,
  2 xfailed** (parallel run, no failures)
- `make test-all-parallel` (PostgreSQL): pass, **8,841 passed, 525
  skipped, 2 xfailed** (parallel run, no failures)
- `sphinx-build -W --keep-going ...`: pass (exit 0, no warnings)
- The iterations' test files on Python 3.11 (`.venv311`): 102 passed
- Benchmarks: not run; the iterations touch no list storage and no
  attribute-layer code path.

## Phase Verification

### Phase 1 and Phase 2 - VERIFIED (first run), iterations VERIFIED with issues below

**Iteration changes verified:**
- `actingweb/oauth2_server/client_registry.py:57` `_unsafe_redirect_uri`,
  used at `:100` (registration) and `:348` (validation, before any match).
  Matches iterations 1 and 2.
- `actingweb/db/protocols.py` docstring, `docs/migration/v4.0.rst` (item 9
  and the custom-backend list), `docs/reference/database-backends.rst`, a
  CHANGED entry with **Breaking:**. Matches iteration 3.
- `actingweb/db/exceptions.py:61` `DbContention.__reduce__`. Iteration 4.
- `actingweb/email_sign_in.py:276`, `:316`: `..., challenge <masked>`, no
  actor slot. Iteration 5.
- `docs/reference/hooks-reference.rst` Flask list: the timeout limit, with
  the Python versions checked (`asyncio.runners` on 3.11 passes no timeout;
  3.14 passes `THREAD_JOIN_TIMEOUT` = 300). Iteration 7.
- `CHANGELOG.rst:32` the redirect URI entry with **Breaking:**. Iteration 8.
- Legitimate shapes still pass (outside voice, probed): `http://127.0.0.1:8765/cb`,
  `http://localhost/cb`, `http://[::1]:8080/cb`, `cursor://...`,
  `com.example.app:/oauth`, mixed-case schemes.

**Scope:** every change maps to an iterations entry. The plan body gained
AC-39 to AC-41, their rows and two decision annotations, as
`/iterate_plan` requires for behaviour changes; the narrative is in the
log. Not a finding.

## Acceptance Criteria

All rows of the first run stand (same tests, passed again in both backend
runs). The rows the iterations added or changed:

| AC | Test | Asserts the behaviour? | Result |
| --- | --- | --- | --- |
| AC-26 | `tests/test_attribute_fault_log_masks_row_name.py:196` - `assert f"challenge {challenge[:8]}..." in str(raised.value)`, `"for actor" not in ...` | Yes (red first) | Pass |
| AC-29 | `tests/test_callback_pending_drain.py:623` `test_the_pause_sleeps` - only `time.sleep` patched; `len(slept) == _PENDING_SWAP_TRIES - 1`, each in `[0.005, 0.024]` | Yes (a pin; green on the code) | Pass |
| AC-39 | `tests/test_client_registration_trust.py:396` `test_a_uri_a_browser_reads_otherwise_is_refused` (9 shapes) - 400 `invalid_client_metadata`, description ends with `redirect_uris must be well-formed URIs`, the URI's host not in the body, `_nothing_stored` | Yes (red first, 9 of 9) | Pass; the rule it pins is incomplete (Issue 1) |
| AC-40 | `tests/test_client_registration_redirect_uris.py:144` `test_a_stored_unsafe_uri_matches_nothing` (4 URIs × list, string) - `validate_redirect_uri(...) is False`, the safe list entry still `True` | Yes (red first, 7 of 8) | Pass |
| AC-41 | manual: the three texts read | n/a | Pass - `docs/migration/v4.0.rst` item 9 and the backend list, `docs/reference/database-backends.rst`, `actingweb/db/protocols.py` all require `strict` |
| (it. 4) | `tests/test_callback_pending_drain.py:641` `test_a_copied_contention_keeps_its_text` (copy, pickle) | Yes (red first) | Pass |

Every new case ran as `PASSED` in both backend logs (22 cases each, none
skipped).

## Previous Verification

**Previous:** thoughts/verifications/2026-11-30-span-format-cross-version-guarantee.md
**Iterations since:** entries 1 to 9 of the iterations log

| Issue then | Status now | Evidence |
| --- | --- | --- |
| 1. Userinfo refusal bypassed by shapes browsers repair (Medium) | Fixed for `http`/`https` URIs with a scheme; **incomplete**: scheme-less URIs pass (Issue 1 below) | `client_registry.py:76`; iteration 1; AC-39 |
| 2. Custom backends and `strict` (Medium) | Fixed: the contract requires it | iteration 3; AC-41 |
| 3. A Flask hook's timeout does not bound the request (Low) | Fixed (documented) | `docs/reference/hooks-reference.rst`; iteration 7 |
| 4. A `urlparse` error echoed the URI (Low) | Fixed | `client_registry.py:73` `except ValueError: return _WELL_FORMED`; AC-39 `nfkc`, `bad-ipv6` |
| 5. Stored lists not checked for userinfo (Low) | Fixed | `client_registry.py:348`; AC-40 |
| 6. `DbContention` doubles its message (Low) | Fixed for `DbContention`; the base class has the same defect (Issue 4 below) | `exceptions.py:61`; iteration 4 |
| 7. Masked challenge in the actor slot (Low) | Fixed | `email_sign_in.py:276`, `:316`; AC-26 |
| 8. Pending row of another bucket reported as contention (Low) | Accepted as-is | iteration 9 |
| 9. No **Breaking:** lead (Low) | Fixed | `CHANGELOG.rst:32`; iteration 8 |
| 10. Test gaps (Low) | Fixed (pause pinned; `[no loop]` kept as a guard) | `tests/test_callback_pending_drain.py:623`; iteration 6 |

## Remaining Tasks

- [ ] Fix Issues 1 and 2 through `/iterate_plan` before the branch is
  pushed; decide Issues 3 to 7.
- [ ] Commit the iterations (Full tier already green on this tree).
- [ ] The release PR `Pre-release v4.0.0rc6` and the consumer's suite on
  it (a `/release` step).

## Issues Found

### 1. A redirect URI without a scheme reaches another host with an empty consent host
**Severity:** Medium (peer-reachable through anonymous registration; the same class as the first run's Issue 1, which iteration 1 fixed only for URIs with an `http`/`https` scheme)
**Description:** `///evil.test/cb` and `///a@evil.test/cb` pass
`_unsafe_redirect_uri` (probed: `None`), and `_shown_host` gives `''`.
The redirect goes out as a `Location` header unchanged, and a browser
resolves it against the server's URL: `new URL("///a@evil.test/cb",
"https://as.example/...")` is host `evil.test`, user `a`. The same
authority repair applies to the other special schemes (`ws:/a@evil/cb`,
`ftp:a@evil/cb` pass), though a browser does not follow a `Location` to
those. Found by the fresh-context reviewer; reproduced here with Node.
**Location:** `actingweb/oauth2_server/client_registry.py:76` `if scheme in ("http", "https") and (`
**Recommendation:** refuse a URI with no scheme (RFC 6749 §3.1.2 requires
an absolute URI; this also refuses `""` and `/cb`), and apply the `://`
and host rule to every WHATWG special scheme (`http`, `https`, `ws`,
`wss`, `ftp`, `file`). Add `///evil.test/cb`, `///a@evil.test/cb` and
`ws:/a@evil/cb` to AC-39 and AC-40's parameters.

### 2. The consent page shows a host the browser rewrites
**Severity:** Medium (peer-reachable; predates 4.0: `_shown_host` has always shown `hostname` as parsed)
**Description:** `https://clаude.ai/cb` (Cyrillic а) shows `clаude.ai`
and goes to `xn--clude-5ve.ai`; `https://ⅽlaude.ai/cb` shows `ⅽlaude.ai`
and goes to `claude.ai`; `https://evil%2etest/cb` shows `evil%2etest` and
goes to `evil.test`. Unicode dots (U+3002, U+FF0E), soft hyphens and
numeric IPv4 forms (`2130706433`) behave alike (probed with Node). The
code goes where the client registered; what is wrong is the name the
user is asked to trust.
**Location:** `actingweb/oauth2_server/oauth2_server.py:36-37` `parsed = urlparse(redirect_uri)` / `host = parsed.hostname or ""`
**Recommendation:** for the special schemes, refuse a host that is not
ASCII `[a-z0-9.-]`, a dotted-quad IPv4 or a bracketed IPv6 address (no
`%`), at registration and validation alike; or show the IDNA ASCII form
on the consent page. Refusing is the smaller change and matches Issue 1.

### 3. `validate_redirect_uri` raises on a non-string
**Severity:** Low
**Description:** `_unsafe_redirect_uri(None)` raises `TypeError` (probed);
before, `None in registered` answered False. The HTTP authorize path
refuses a missing `redirect_uri` first (`oauth2_server.py:255`), but the
public `complete_client_authorization(actor, client_id, redirect_uri)`,
which an application's own route calls, now raises instead of answering
`invalid_request`.
**Location:** `actingweb/oauth2_server/client_registry.py:348` `if _unsafe_redirect_uri(redirect_uri) is not None:`
**Recommendation:** `if not isinstance(redirect_uri, str): return False` first.

### 4. `DbError` and `DbErrorAfterWrite` double their message on copy or pickle
**Severity:** Low (predates this plan; the first run's Issue 6 named only the subclass)
**Description:** `DbError.__init__` passes the full text to
`Exception.__init__`, so `cls(*args)` rebuilds with the text as `op`:
`database error during database error during x for actor a1`.
`DbContention.__reduce__` also drops `__notes__`.
**Location:** `actingweb/db/exceptions.py:20` `super().__init__(f"database error during {op}{actor_part}")`
**Recommendation:** move the stored `op`/`actor_id` and `__reduce__` into
`DbError`, returning `self.__dict__` as the third element.

### 5. A stored URI refused at validation is not logged
**Severity:** Low
**Description:** a client registered before 4.0 with a URI the rule now
refuses gets `Invalid redirect_uri`, the answer an unregistered URI gets;
the operator cannot tell which (the migration guide tells them to have
it register again).
**Location:** `actingweb/oauth2_server/client_registry.py:348-349`
**Recommendation:** a WARNING naming the client id and the fixed reason,
never the URI.

### 6. A URI no browser can open passes
**Severity:** Low
**Description:** `https://[::1%25eth0]/cb` (a zone id) and out-of-range or
non-numeric ports pass the rule; `new URL` throws on them. The client can
never complete; the docstring says the rule matches browsers.
**Location:** `actingweb/oauth2_server/client_registry.py:72`
**Recommendation:** refuse `%` in the host (Issue 2's host rule covers it)
and read `parsed.port` inside the existing `try`.

### 7. The contention entry says "raises at once as before"
**Severity:** Low
**Description:** before this plan the queue's conditional update folded a
fault into False (counted as a lost try, as the same entry says); it did
not raise at once.
**Location:** `CHANGELOG.rst:111` `a store fault raises at once as before, and a write that keeps losing`
**Recommendation:** "a store fault now raises at once".

**Accepted by the plan, not raised again:** the blocking pause on the
asynchronous path (the code review rated it important; the plan accepted
it in Evaluation Note 31 with the bound under 100 ms); `javascript:` and
`data:` redirect URIs (What We're NOT Doing, the scheme rule; a `Location`
header does not run them, and no page renders the redirect target as a
link).

## Spec Merge

- The delta was merged by the first run (`spec_merged: 2026-11-30`); the
  iterations' changes are in the specs (`oauth-client-registration.md`
  OCR-9, OCR-10; `store-faults.md` SFT-19, SFT-20; `mcp-server.md` "Not
  supported"; `subscriptions.md` Untested).
- Fixed here: OCR-9 claimed a refusal of every shape a browser reads
  differently from `urlparse`; an Untested line now records the open gap
  (Issues 1 and 2) without the URI forms.

## Overall Assessment

The iterations fixed what they set out to fix: the custom-backend
contract, the echoed parser error, stored unsafe URIs, the sign-in fault
text, the copied `DbContention`, the docs and the changelog lead, each
with a test that was red first or a manual AC. The Full tier is green on
both backends.

The plan is still not clean under the stop rule: the redirect URI rule
covers URIs with an `http`/`https` scheme, but a scheme-less `///host`
URI still sends the code to a host the consent page does not show
(Issue 1), and the page shows non-canonical hosts as the user would
misread them (Issue 2). Both are peer-reachable Mediums in code a
published release candidate has. One more `/iterate_plan` (require a
scheme, apply the authority rule to every special scheme, and an ASCII
host rule) should close both, together with Issues 3 and 6, which the same
change touches. Keep the branch local until then.
