# Verification: rc5's stored heads pinned, and four small fixes, for 4.0.0rc6 (fourth run)

**Date:** 2026-12-01
**Plan:** thoughts/plans/2026-11-30-span-format-cross-version-guarantee.md
**Research:** thoughts/research/2026-11-30-span-format-cross-version-guarantee.md
**Branch:** release/4.0.0rc6-head-pins-and-small-fixes
**Commit:** 3504c71 plus the uncommitted iterations 1 to 18

Scope: the delta since the third run (iterations 15 to 18), scaled to that
delta. Phases 1 and 2 and iterations 1 to 14 were verified by the earlier
runs.

## Automated Check Results

- **Browser QA:** N/A. Only the text of the confirmation page's
  `redirect_host` changed, a value rendered with autoescape (Flask
  `render_template`, FastAPI `Jinja2Templates` with `select_autoescape`).
- **Second opinion:** a fresh-context Claude reviewer, the same reviewer as
  the third run, re-checked the fix. It found no Medium or High issue and
  two Lows (Issues 1 and 2). Its nit on the docstring line is fixed.
- ruff check: pass.
- ruff format --check: pass.
- pyright: 0 errors, 0 warnings.
- `tests/integration/verify_groups.py`: pass.
- `make test-all-parallel`, DynamoDB: 9,185 passed, 228 skipped, 2 xfailed.
- `make test-all-parallel`, PostgreSQL: 8,888 passed, 525 skipped, 2 xfailed.
- sphinx-build -W: the first run in the tier failed with 2 warnings, from a
  wrapped list item in `docs/guides/web-ui.rst:368`. After the item was put
  on one line, a clean build (`-E`) passed.
- Fast tier: 7,177 passed, 202 skipped.

## Phase Verification

### Iterations 15 to 18 - VERIFIED

**Changes verified:**
- `actingweb/oauth2_server/oauth2_server.py` `_shown_host`:
  - for a scheme other than `http`/`https` it returns
    `f"the application that opens {scheme}: links"`;
  - with no scheme it returns `""`;
  - the port is kept when `port is not None`.

  The scheme comes from `urlsplit`, so it can only be ASCII letters,
  digits, `+`, `-` and `.`, lowercased.
- `actingweb/oauth2_server/client_registry.py` `_unsafe_redirect_uri`
  refuses a well-formed `ws`, `wss`, `ftp` or `file` URI with
  `redirect_uris must not use the ws, wss, ftp or file scheme`. It does so
  after the well-formed check, so a malformed one keeps AC-39's text.
- The changelog, the migration guide, `docs/reference/routing-overview.rst`,
  `docs/guides/web-ui.rst`, OCR-9 and the plan's decision note say the same
  thing.

## Acceptance Criteria

| AC | Test | Asserts the behaviour? | Result |
| --- | --- | --- | --- |
| AC-44 | `tests/test_oauth2_token_endpoint_errors.py::test_the_confirmation_names_the_scheme_of_an_applications_uri`: `_shown_host(uri) == shown` for `claude://claude.ai/cb`, `web+claude://claude.ai/cb`, `com.example.app:/oauth`, `javascript:alert(1)` (red first), and an `HTTPS://Claude.ai/cb` guard | Yes | Pass |
| AC-45 | `tests/test_client_registration_trust.py::test_a_scheme_no_redirect_uses_is_refused` (5 URIs): 400, the text, nothing stored (red first) | Yes | Pass |
| AC-39, AC-40, AC-42, AC-43 | unchanged tests | Yes | Pass (the full tier above) |

Iteration 17 is pinned by
`tests/test_oauth2_token_endpoint_errors.py::test_the_confirmation_keeps_port_zero`,
which was seen failing first.

## Previous Verification

**Previous:** thoughts/verifications/2026-12-01-span-format-cross-version-guarantee.md
**Iterations since:** entries 15 to 18

| Issue then | Status now | Evidence |
| --- | --- | --- |
| 1. The page names a host for an application's own scheme (Medium) | Fixed | iteration 15, AC-44 |
| 2. An opaque URI shows an empty host | Fixed | iteration 15 (`com.example.app:/oauth` case) |
| 3. `file://localhost/cb` accepted while the parsers disagree | Fixed | iteration 16, AC-45 |
| 4. Port 0 dropped from the page | Fixed | iteration 17 |
| 5. A stored URI with a fragment still authorises | Accepted as-is | iteration 18 |
| 6. A client that caches its id does not register again | Accepted as-is | iteration 18 |

## Remaining Tasks

None.

## Issues Found

### 1. Browser-only schemes register and read as an application link
**Severity:** Low. Accepted.
**Description:** `javascript:alert(1)` and `data:text/html,x` register,
and the page reads "the application that opens javascript: links".
Browsers do not follow a 302 to these schemes, so no code is delivered and
nothing runs. Only the wording is off.
**Location:** `oauth2_server.py` `_shown_host`
**Recommendation:** none now. Refusing more schemes is a later choice.

### 2. A `urn:` URI reads as "the application that opens urn: links"
**Severity:** Low. Accepted. It is cosmetic, and out-of-band redirects
are not served.

## Spec Merge

- Already merged (`spec_merged: 2026-11-30`). OCR-9 in
  `thoughts/specs/oauth-client-registration.md` was updated by iterations
  15 and 16: the `ws`/`wss`/`ftp`/`file` refusal, and the confirmation
  page naming the scheme. `**Last changed:**` is 2026-12-01.

## Overall Assessment

The plan is clean under the owner's stop rule: no Medium or worse issue a
peer can reach remains. Every accepted `http`/`https` URI shows the host
the browser uses. For every other scheme the page names the scheme, not a
host it does not go to. Both backends, the type check and a clean docs
build pass. Two Low wording issues are accepted. The plan can be committed
and its PR opened.
