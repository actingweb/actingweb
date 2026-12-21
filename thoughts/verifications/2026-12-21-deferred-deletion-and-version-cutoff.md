# Verification: Deletions an application can finish after the answer

**Date:** 2026-12-21
**Feature:** thoughts/features/2026-12-20-deferred-deletion-and-version-cutoff.md
**Plan:** thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md
**Research:** thoughts/research/2026-12-20-deferred-deletion-and-version-cutoff.md
**Branch:** release/4.2.0-deferred-deletion
**Commit:** 09345ad

First run: the plan had no earlier verification. It covers the whole plan
(all three phases).

## Automated Check Results

- **Browser QA:** ran with gstack browse (headless Chromium), against the
  demo in local QA mode with `DEMO_DEFERRED_DELETION=true` on
  `localhost:5055`. One high finding, F-001. It is older than this branch
  and appears only in Basic-auth QA mode (Issue 13). F-002 and F-003 are
  low (below).
- **End to end:** the demo's delete, sign-up again and background finish
  ran for real, and so did `actingweb-deletions report --max-wait 60` on
  the demo's store. HTTP `DELETE` with the setting on and off runs on a
  real FastAPI server in `tests/integration/test_deferred_deletion_http.py`.
  The sign-in after begin runs over the wire app in
  `tests/integration/test_closed_account_sign_in.py`. Table in
  End-to-End Testing.
- **Second opinion:** the outside-voice agent ran codex (`codex review
  --base master`: "No definite, actionable regressions"), then a
  fresh-context Claude read, which found 8 issues (1 Medium, 7 Low) and 4
  it did not verify. The built-in code review (high effort, no `--fix`)
  found 7, all marked "important". The built-in security review found no
  high-confidence vulnerability; it dropped 11 candidates at confidence 3
  or below.
- `ruff check actingweb tests`: pass.
- `ruff format --check actingweb tests`: pass.
- `pyright actingweb tests`: 0 errors, 0 warnings.
- `python tests/integration/verify_groups.py`: pass (47 groups), after the
  `deferred` group was documented in Phase 2.
- `make test-all-parallel` (DynamoDB) on 09345ad: 9971 passed, 260
  skipped, 2 xfailed.
- `make test-all-parallel` (PostgreSQL) on 09345ad: 9614 passed, 617
  skipped, 2 xfailed.
- `sphinx-build -W ...`: build succeeded.
- Fast tier on 09345ad: 7929 passed, 210 skipped.
- Benchmarks: not run. Phase 2 touches the DynamoDB attribute delete loops
  (one `report_progress()` call per row, no batching), not list storage.
- The consumer's suite against the branch: not run yet. Owner rule
  2026-11-06 wants it before the PR (Remaining Tasks).

## End-to-End Testing

| Entry point | Who meets it | Exercised by | Baseline | Result |
| --- | --- | --- | --- | --- |
| Web UI delete button (`/<id>/www`), setting on | user | browser walk on the demo | 4.1: wipes in the request | 204; the button says "Account deleted"; redirect to `/`. In QA mode the button only works with explicit Basic headers (F-001, older than this branch) |
| `POST /` again with the same email after the delete | user | browser walk | 4.1: 403 until the wipe ends | 201 with a new id, 22 s after the delete |
| The demo's background finisher (`actor_deletion_begun` → `finish_deletion`) | the application | demo log: "Deferred deletion of … finished" for both accounts | n/a | pass; the old id answers 404 within about 30 s |
| HTTP `DELETE /<id>` with the setting on | user, client | `tests/integration/test_deferred_deletion_http.py` (FastAPI server on port 5755) | 4.1 wipe | pass: 204, closed, the data is kept; the repeat is 403 |
| HTTP `DELETE /<id>` with the setting off, refusing hook | user | `tests/test_root_delete_refusal.py` (handler, Basic auth) | 4.1: 204 and wipe | 403, nothing written; with no hook, same as baseline |
| OAuth sign-in after begin | user | `tests/integration/test_closed_account_sign_in.py` (wire_oauth app) | 4.1: wipe and create | new account; the old one waits with its data kept |
| `actingweb-deletions report --max-wait 60` | operator | real run on the demo store (`demoqa421636`) | 4.1 report | "No unfinished deletions.", exit 0 |
| `actingweb-deletions resume/clear` on deferred deletions | operator | `tests/test_deletions_command.py::TestWaiting` (calls `main()` on real rows, both backends) | 4.1 resume wipes everything | skipped unless named; `clear` refused |
| Start-up of a fresh DynamoDB store | operator | demo start: one WARNING "Created DynamoDB table demoqa421636_attributes without TTL …" | 4.1: silent | pass (AC-107 seen for real) |
| Start-up with the setting on and no begun hook | operator | `tests/test_deletion_begin.py::TestApp::test_no_begun_hook_logs_one_warning`; the demo (hook registered) logged none | n/a | pass |
| Version cut-off mint and removal | the application | Phase 1 tests (`tests/test_versions_cutoff.py`, both backends) | 4.1 `remove_all` | pass; without `up_to`, same as baseline (existing tests unchanged) |
| Upgrade without opting in | every application | the existing suite unchanged and green on both backends; the demo with the setting off is unchanged | 4.1 | same as baseline, apart from the documented behaviour changes (a take's floor read, the new hook asked when registered) |

## Phase Verification

### Phase 1: Version cut-off - VERIFIED

Verified when it was committed (f46d6aa), with its own outside-voice pass
(AD-3 to AD-5). This run's code review raised one more Phase 1 point
(Issue 12): a removal up to a cut-off can leave the head of a take that
started before the mint without its content. That take is AD-5's
documented limit; the guide does not yet name this effect.

### Phase 2: Deferred deletion - ISSUES FOUND

**Changes verified:**
- Begin and finish: `actingweb/deletion_finish.py` (`begin` at 279,
  `finish_by_id`, `_complete_begin`, `_park`, the deferred branch of the
  one-call finisher), matching the plan's step order (docstring at
  280-307).
- The park: `actingweb/actor.py:1535` `_park_creator` (`secrets.token_hex`
  value; the passphrase rotated; the creator record released with a
  condition on this id).
- The refusals: `auth.py:154`, `base_handler.py:253`, `trust.py:491,1313`,
  `callbacks.py:180,434`, `mcp.py:2613,2637`, `oauth2_server.py:1177,1265`,
  `oauth2_callback.py:579`, `oauth2_spa.py:1737,2085`,
  `oauth2_endpoints.py:1528`, `oauth_email.py:546`.
- The lookups: `db/dynamodb/property_lookup.py:209,261` and
  `db/postgresql/property_lookup.py:123`.
- The operator commands, the record (`deletion.py` `read_record`), the
  hooks, the app calls, root `DELETE`, the attribute loops, the demo and
  the docs: as the plan lists them, with the deviations under AD-6 to
  AD-16.

**Tests verified:** every Phase 2 Traceability row names a test that
exists under that name (checked with an AST walk of the files), and each
passed in both full runs. Red evidence per AD-14: the HEAD file where the
test came first; mutations where the code came first.

**Deviations from plan:** AD-6 to AD-16, all recorded. AD-15 says the
deferred HTTP tests run on FastAPI only, while the plan named Flask as
well. The browser walk then exercised the Flask demo's `DELETE` and its
204. That leaves the Flask refusal body (403 `deletion_refused`) shown
only through the shared `_errors.py` answer. Acceptable.

**Failure scenarios:** each has its test or documentation, except:
- "Begin - `actor_deletion_begun` raises … a repeated begin calls the hook
  again". True for `begin_deletion` from code. Not reachable through the
  paths the docs name once the account is parked (Issue 1).
- "Begin - two begins race - the second meets the first's lease". The
  second can also find the first already complete, and then keeps its
  claim (Issue 2).

### Phase 3: The consumer session's three attribute items - VERIFIED

**Changes verified:**
- `actingweb/attribute.py` `conditional_update_attr(..., clear_ttl=False)`,
  passed to the backend only when set, with a signature check like the one
  for `strict`.
- `actingweb/db/dynamodb/_ensure.py`: one WARNING after a create of the
  `Attribute` model's table (`_is_attributes_table`).
- `docs/sdk/attributes-buckets.rst` and `CHANGELOG.rst`.

**Tests verified:** `TestClearTtl` (both backends; reads after the old
deadline with `time.time` patched) and `TestTtlWarning` (5 tests). The
warning was also seen for real at the demo's start.

**Consumer message:** the triage table in Phase 3 still holds after the
implementation: `clear_ttl` is on the wrapper, the warning fires at
creation, and `get_bucket` is unchanged. The consumer's session was told
the final call shapes by message on 2026-12-21.

## Acceptance Criteria

All 107 rows: the test exists as the Traceability table names it, and it
passed in both full runs on 09345ad (DynamoDB 9971, PostgreSQL 9614). The
rows with an observable result that a removed behaviour would not change
were the ones checked by mutation (AD-14). Representative assertions:

| AC | Test | Asserts the behaviour? | Result |
| --- | --- | --- | --- |
| AC-15, AC-17 | `tests/test_deletion_begin.py::TestBegin::test_begin_marks_parks_and_wipes_nothing` - parked creator; the property still reads by id | Yes | Pass |
| AC-16 | `tests/test_deletion_begin.py::TestBegin::test_the_accounts_mcp_and_spa_tokens_are_revoked` - `assert not manager.validate_access_token(mcp)`; `assert not sessions.validate_access_token(spa)` | Yes (red with the sweep removed) | Pass |
| AC-23, AC-56 | `tests/integration/test_deferred_deletion_http.py::test_delete_begins_and_wipes_nothing` - `status_code == 204`, `is_parked(row["creator"])`, the repeat `== 403` | Yes | Pass |
| AC-34 | `tests/test_closed_account_auth.py::TestSignInAfterBegin::test_a_password_sign_in_does_not_reach_it` - `auth.response["code"] == 403` | Yes (red without the park) | Pass |
| AC-35 | `...::test_an_email_code_does_not_reach_it` - `webobj.response.status_code == 401`, no `access_token` | Yes (red without the park) | Pass |
| AC-37 | `tests/integration/test_closed_account_release.py::test_the_factory_creates_a_new_account_after_begin` - second create `201`, `new_id != old_id` | Yes (red without the release) | Pass |
| AC-57 | `tests/integration/test_closed_account_sign_in.py::test_a_half_begun_deletion_is_completed_by_the_sign_in` - new id, old one waiting with its data | Yes (red on HEAD `oauth2.py`: 503) | Pass |
| AC-104 | `...::test_a_park_that_faults_in_the_sign_in_creates_nothing` - one row for the email, not parked | Yes | Pass |
| AC-54/55/84/90 | `tests/test_deletions_command.py::TestWaiting` - exit codes and output | Yes (red on the HEAD command: 7 failed) | Pass |
| AC-106 | `tests/test_conditional_update_attr.py::TestClearTtl::test_the_wrapper_clears_a_ttl` - the row reads 3 days after a 60 s TTL | Yes (red: `TypeError`) | Pass |
| AC-107 | `tests/test_ensure_table.py::TestTtlWarning::test_creating_the_attributes_table_warns_about_ttl` - `len(warnings) == 1` | Yes (red on the count) | Pass |

AC-19's text ("a repeat completes each step left") is asserted for a
repeated `begin()` / `begin_deletion` from code. The docs promise more
than that (Issue 1).

## Success Measures

| Measure | Target | Observable? | Evidence | Status |
| --- | --- | --- | --- | --- |
| Time to answer an account `DELETE` in the consumer's production | under 30 s | Yes, post-ship | the consumer's request logs; begin does no wipe (`deletion_finish.py` `begin`) | Post-ship (baseline: 4.1 wipes in the request; a large account outlasts the gateway) |
| Version rows left after the worker's removal or deletion | none | Yes | `actingweb-versions report`, `actingweb-verify-orphans` | Post-ship (baseline: unknown) |
| Sign-up with an email right after its deletion | succeeds, no 503 | Yes | demo: 201 at +22 s; AC-37 | Post-ship in the consumer (locally met) |
| Undocumented library calls in the consumer's deletion path | none | Yes, after adoption | grep of the consumer's tree | Post-ship (baseline: `read_tombstone`, private modules) |
| Gaps the consumer's later phases find | none after the final | Yes | `thoughts/inbound/` | Post-ship |

**User experience walk-through:**
- **Main path** (delete → closed at once → email free → wiped later):
  every step is there. In the demo with OAuth, F-001 does not apply (not
  walked here).
- **Edge: the worker cannot be started** (the begun hook raises): the docs
  say a repeated begin, a finish or a sign-in completes it. Only
  `begin_deletion` from code, or the operator naming the id, can (Issue 1).
- **Edge: the user retries `DELETE`**: 403, which the docs describe as
  "the deletion began". Matches.

## Remaining Tasks

- [ ] Fix Issues 1 to 6, 8, 9 and 11 through `/iterate_plan`, and correct
  the docs for Issues 7, 10 and 12.
- [ ] Run the consumer's suite against the branch before the PR (owner
  rule 2026-11-06).
- [ ] F-001 (older than this branch): file as a todo.
- [ ] `thoughts/todo/deletion-cleanup-across-processes.md`: the plan does
  not claim to close it. Its deletion-record half now exists
  (`DeletionRecord`); the hand-off from `actor_deleted` to
  `actor_deleted_complete` does not. It stays open, and its row should be
  updated when the plan closes.

## Issues Found

### 1. A begin stopped after the park can only be completed from code or by the operator
**Severity:** Medium (a user reaches it: their `DELETE` answers 204 and their data is never wiped)
**Description:** The documentation says "A begin cut off after step 3
leaves the deletion **stalled**: a repeated begin, a finish or a sign-in
with the address completes it". Once the park has landed, none of these
reach the account:
- a repeated HTTP `DELETE` answers 403 (`base_handler.py:253`);
- a sign-in never finds a parked row (`actor.py:962,1025`);
- no worker was queued, because the begun hook raised or the sweep
  faulted (`deletion_finish.py:371-377` logs it and returns, so the answer
  is 204);
- `resume` skips the deletion as one the application's worker finishes.
**Location:** `actingweb/deletion_finish.py:371`, `docs/reference/actor-deletion.rst` ("Begin")
**Recommendation:** give the application a way to complete stalled
begins: a call that finds deferred deletions whose begin is incomplete and
whose claim is not live, and runs `begin` on each, so the begun hook fires
again. The worker or a scheduled job calls it. Make `report`'s line for a
stalled deferred deletion name it. Correct the docs. Code review (auth.py
finding) and outside voice finding 1.

### 2. A begin that loses the marker race to a complete begin keeps its claim
**Severity:** Medium (a double click on delete; the worker's finish then gets `DeletionInProgress` for 120 s)
**Description:** `_complete_begin` returns early on `begin_complete`
without releasing the claim it just took.
**Location:** `actingweb/deletion_finish.py:610` (`if data.get("begin_complete"): return data`)
**Recommendation:** release the claim before the early return. Code review.

### 3. A fault in the write right after the claim leaves the claim held
**Severity:** Medium (a retry answers 503 until the lease lapses; the docstring says "nothing is changed")
**Description:** In `begin`, `claim_lease` is followed by `_update`,
`_leased_marker_for_parked` or the reset `_update`, all outside the `try`
that releases the claim. The same holds in `finish_by_id`'s claim path.
**Location:** `actingweb/deletion_finish.py:319-358`, `:450`
**Recommendation:** release on any exception after the claim. Code review.

### 4. Begin never renews its claim, and nothing renews it around `before_wipe`
**Severity:** Medium (a slow `actor_deleted` or begun hook, or a large sweep, lets a second finisher in)
**Description:** `_complete_begin` runs `actor_deleted`, the park, the
sweep (`keep=None`) and `actor_deletion_begun` without a renewal. The
finisher renews after its hook and during its sweep for this reason.
`before_wipe` is called with no renewal after it.
**Location:** `actingweb/deletion_finish.py:607` and `:476`
**Recommendation:** renew after each hook and pass the lease keeper to the
sweep. Renew and check after `before_wipe`, and document that it should
return within the lease (120 s). Code review; outside voice 4.

### 5. A sign-in racing the park can land on the closed account
**Severity:** Low (the user's own account; the data paths still refuse it, and the token-only paths answer until the finish)
**Location:** `actingweb/oauth2.py:3044` (`successor = actor_module.Actor(actor_id=picks[0], config=config)  # closed: checked`, with no check after it)
**Recommendation:** test `is_parked(successor.creator)` and answer as a
lookup that found nothing, or as a store fault. Audit the other
`# closed: checked` sites for the same gap. Outside voice 5.

### 6. `Actor.create(delete=True)` can wipe a closed account without its finish
**Severity:** Low (application code only)
**Location:** `actingweb/actor.py:1174`
**Recommendation:** skip a parked victim, and release its stale record
instead. Code review; outside voice (not verified there).

### 7. The record says `GONE` with no `finished_at` for an expired marker or an unknown id
**Severity:** Low (application code; the docs read that as "a finish is owed")
**Location:** `actingweb/deletion.py` `read_record`; `docs/reference/actor-deletion.rst`, the state table
**Recommendation:** correct the docs. `finished_at is None` with `GONE`
means the finish is owed, the marker has expired, or the id never
existed. Code review; outside voice 7.

### 8. A client registered while begin runs is not removed by the finish
**Severity:** Low (an OAuth2 registration racing a `DELETE`)
**Location:** `actingweb/deletion_finish.py:334,467-471`
**Recommendation:** in `finish_by_id`, merge a fresh non-strict read of
the client ids before the second sweep. Outside voice 3.

### 9. A repeated begin trusts `begin_complete` and does not park again
**Severity:** Low (needs a row un-parked by hand or by a 4.1 rename)
**Location:** `actingweb/deletion_finish.py:317`
**Recommendation:** return early only when the row is also parked. The
plan's text says to park again whatever the marker says. Outside voice 8.

### 10. `actor_deleted_complete` can run twice after a `mark_finished` fault
**Severity:** Low (application code)
**Location:** `actingweb/deletion.py:609-614`; `actingweb/deletion_finish.py:428-441`
**Recommendation:** document "at least once on that fault", as 4.0's
table does for its own case, or record the announcement. Outside voice 2.

### 11. Root `DELETE` answers "could not be started" for any unexpected exception, even after the account closed
**Severity:** Low (only an unexpected library exception gets there)
**Location:** `actingweb/handlers/root.py` (`except Exception` → `deletion_hook_failed_answer()`)
**Recommendation:** read the marker in that branch. When the deletion has
begun, answer a generic 500 rather than the "could not be started" text.
Outside voice 6.

### 12. A removal up to a cut-off can leave a head without content for a take that started before the mint
**Severity:** Low (AD-5's documented limit; this effect is not named)
**Location:** `actingweb/versions.py:1979-1989`
**Recommendation:** name it in the guide's "Removing up to a cut-off"
limits: repeating the removal removes the late head. Code review.

### 13. (Older than this branch) The web UI's delete button fails in Basic-auth QA mode
**Severity:** Low for this plan. The browser rated it high, but it only
happens in local QA mode, and the root's Bearer challenge is unchanged on
this branch (`git diff master..HEAD -- actingweb/auth.py
actingweb/handlers/root.py` adds no `WWW-Authenticate`).
**Description:** the browser keeps Basic credentials only for paths under
`/<id>/`. `DELETE /<id>` answers 401 with `WWW-Authenticate: Bearer`, so
it never retries with Basic.
**Recommendation:** file a todo (library: a challenge that matches how
the web UI authenticates). Browser F-001.

Unverified items the outside voice raised, recorded and not filed:
- During the second deploy, a setting-off process's `DELETE` racing a
  begin answers 503, and its retry 403.
- A begin that loses its create to a lease-less writer.
- A session minted after the bump by a sign-in that read the marker
  before begin.
Each needs a race across two processes. The first ends in a refusal, and
the others are covered by the finish's second sweep.

## Spec Merge

Not merged in this run. No High is open, but four Medium issues change
how begin behaves (Issue 1 adds a call). The delta merges in the
verification that follows those fixes, so the spec is not merged twice.

## Overall Assessment

The plan is implemented as written, with recorded decisions. All 107
criteria have a test that would fail without the behaviour. Both backends
are green, and the docs build. The security review found no
vulnerability, and every refusal path holds against a closed account. The
main path works end to end in the demo: the account closes at once, the
email signs up again, and the worker wipes it in the background.

What needs attention before the PR is how begin holds up under faults and
races. Issue 1 is a real gap that a user can reach. A queue fault, or a
sweep fault after the park, leaves a closed account that nothing finishes
on its own, while the user was told 204. Issues 2 to 4 are claim-handling
faults in the same function. Under the owner's stop rule these four
Mediums must be fixed. The Lows are cheap and are fixed or documented in
the same round. After that, the consumer's suite runs against the branch.
