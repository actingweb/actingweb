# Verification: rc5's stored heads pinned, and four small fixes, for 4.0.0rc6 (third run)

**Date:** 2026-12-01
**Plan:** thoughts/plans/2026-11-30-span-format-cross-version-guarantee.md
**Research:** thoughts/research/2026-11-30-span-format-cross-version-guarantee.md
**Branch:** release/4.0.0rc6-head-pins-and-small-fixes
**Commit:** 3504c71 plus the uncommitted iterations 1 to 14

Scope: the delta since the second run (iterations 10 to 14 of the
iterations log). Phases 1 and 2 were verified by the first run and are
unchanged; per the owner's rule the reviews were scaled to the delta.

## Automated Check Results

- **Browser QA:** N/A (no page changed since the second run; the consent
  page's text is reviewed below by reading `actingweb/templates/aw-oauth-confirm.html`).
- **Second opinion:** provider codex (`codex exec -s read-only`), then a
  fresh-context Claude reviewer, which compared about 100 URIs between
  Python's `urlparse` and Node's WHATWG `new URL()`. Its findings are
  Issues 1 to 6 below. I also compared 40 URIs by hand
  (`$TMPDIR/probe.py`). Every accepted `http`/`https` URI had the same host
  in both parsers, apart from the notation differences already accepted.
- ruff check: pass.
- ruff format --check: pass.
- pyright: 0 errors, 0 warnings.
- `tests/integration/verify_groups.py`: pass.
- `make test-all-parallel`, DynamoDB: 9,174 passed, 228 skipped, 2 xfailed.
- `make test-all-parallel`, PostgreSQL: 8,877 passed, 525 skipped, 2 xfailed.
- sphinx-build -W: build succeeded.

## Phase Verification

### Iterations 10 to 14 - ISSUES FOUND (below)

**Changes verified:**
- `actingweb/oauth2_server/client_registry.py:64` `_plain_host` and `:91`
  `_unsafe_redirect_uri` implement iteration 10. Each refusal is pinned by
  AC-39, and each legitimate shape by AC-42.
- `client_registry.py:380` `validate_redirect_uri` answers False for a
  non-string (iteration 11). It logs a refusal at WARNING with the client id
  and the fixed reason, never the URI (iteration 12).
- `actingweb/db/exceptions.py:35` `DbError.__reduce__` (iteration 13). The
  reviewer checked copy, deepcopy and pickle for every subclass in the tree.
- `CHANGELOG.rst` contention entry (iteration 14).

**Deviations from plan:** none beyond the iterations log.

## Acceptance Criteria

Only the rows changed or added since the second run. All other rows were
verified by the earlier runs and are unchanged.

| AC | Test | Asserts the behaviour? | Result |
| --- | --- | --- | --- |
| AC-39 | `tests/test_client_registration_trust.py::test_a_uri_a_browser_reads_otherwise_is_refused` (25 shapes): 400 `invalid_client_metadata`, nothing stored, the URI's secret not in the body | Yes | Pass |
| AC-40 | `tests/test_client_registration_redirect_uris.py::test_a_stored_unsafe_uri_matches_nothing` (6 URIs × list, string): `validate_redirect_uri(...) is False` | Yes | Pass |
| AC-42 | `tests/test_client_registration_trust.py::test_a_legitimate_redirect_uri_still_registers` (10 shapes): 201, stored as sent | Yes (a guard) | Pass |
| AC-43 | `tests/test_client_registration_redirect_uris.py::test_a_stored_uri_refused_at_validation_is_logged`: one WARNING with the client id and the reason, the URI absent | Yes | Pass |

## Previous Verification

**Previous:** thoughts/verifications/2026-11-30-span-format-cross-version-guarantee-2.md
**Iterations since:** entries 10 to 14

| Issue then | Status now | Evidence |
| --- | --- | --- |
| 1. A scheme-less URI reaches another host | Fixed | `client_registry.py:122` `if not scheme`; AC-39 `///a@evil.test/cb` |
| 2. The consent page shows a host the browser rewrites | Fixed for the special schemes; see Issue 1 here for the other schemes | `_plain_host`; AC-39 |
| 3. `validate_redirect_uri` raises on a non-string | Fixed | iteration 11, `test_a_non_string_redirect_uri_is_not_valid` |
| 4. `DbError` doubles its message on copy | Fixed | iteration 13, `test_every_store_fault_survives_a_copy` |
| 5. No log for a stored URI refused at validation | Fixed | iteration 12, AC-43 |
| 6. A URI no browser can open passes | Fixed | iteration 10 (ports, zone ids) |
| 7. "as before" in the contention entry | Fixed | iteration 14 |

## Remaining Tasks

- [ ] Issues 1 to 4 below (`/iterate_plan`).

## Issues Found

### 1. The consent page names a host for a scheme whose handler is not that host
**Severity:** Medium. It is reachable by a peer through anonymous
registration, and the behaviour predates 4.0.
**Description:** For a scheme other than the special ones, the host part
is not where the code goes. The code goes to whatever handles the scheme.
`claude://claude.ai/cb` and `web+claude://claude.ai/cb` are accepted, and
the page reads "It will receive access at claude.ai". Any site the user
once allowed through `navigator.registerProtocolHandler` can handle
`web+claude:`.
**Location:** `actingweb/oauth2_server/oauth2_server.py:31` `_shown_host`:
`host = parsed.hostname or ""`. The docstring at `client_registry.py:108`
reads "Other schemes (an application's own, ``urn:``) are not checked
beyond that."
**Recommendation:** for a scheme other than `http`/`https`, the page names
the scheme, not a host.

### 2. An opaque URI shows an empty host
**Severity:** Low
**Description:** For `com.example.app:/oauth2redirect`, the page reads "It
will receive access at ."
**Location:** `oauth2_server.py:42`
**Recommendation:** Issue 1's fix covers it.

### 3. `file://localhost/cb` is accepted while the parsers disagree
**Severity:** Low. Browsers do not navigate from https to `file:`.
**Description:** Python reads the host `localhost`; WHATWG reads an empty
host. `ws`, `wss`, `ftp` and `file` are never OAuth redirect targets.
**Location:** `client_registry.py:60` `_SPECIAL_SCHEMES`
**Recommendation:** refuse those four schemes.

### 4. The shown port can differ from the one used
**Severity:** Low
**Description:** For `https://example.com:0/` the page drops port 0, which
is falsy.
**Location:** `oauth2_server.py:42` `if host and port`
**Recommendation:** use `port is not None`.

### 5. A stored URI with a fragment still authorises
**Severity:** Low. Accepted: this is the plan's decision (iteration 2,
"stored fragments stay"). A fragment does not change where the code goes.

### 6. A client that caches its id does not register again on its own
**Severity:** Low. Accepted. The migration guide already says that such a
URI matches nothing and the client registers again. The WARNING names the
client, so an operator can tell it to.

## Spec Merge

- Already merged (`spec_merged: 2026-11-30`). The specs match iterations 10
  to 14 (OCR-9, OCR-10, SFT-19, SFT-20). Issue 1's fix will change OCR-9's
  consent-page statement.

## Overall Assessment

Iterations 10 to 14 do what they say. Both backends and the docs are green,
and two independent parser comparisons found no accepted `http`/`https`
URI whose host a browser reads differently. One peer-reachable Medium
remains: for an application's own scheme, the consent page names a host
that does not receive the code. Under the stop rule the plan is not clean
yet. Issues 1 to 4 go to `/iterate_plan`, and 5 and 6 are accepted.
