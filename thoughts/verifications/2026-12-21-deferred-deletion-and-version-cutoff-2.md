# Verification: Deferred deletion and version cut-off (re-run after iteration 1)

**Date:** 2026-12-21
**Feature:** thoughts/features/2026-12-20-deferred-deletion-and-version-cutoff.md
**Plan:** thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md
**Research:** thoughts/research/2026-12-20-deferred-deletion-and-version-cutoff.md
**Branch:** release/4.2.0-deferred-deletion
**Commit:** 430e266, plus the batch-2 changes committed with this document
(iterations log entries 23 to 27: the demo template, stylesheet and worker,
the changelog and the migration guide, an assertion on `report()`'s floor
key, and the sweep tests' xdist group)

Scope: this re-run covers the iteration commits since the first
verification (`09345ad..430e266`) and batch 2. The phases were verified in
`thoughts/verifications/2026-12-21-deferred-deletion-and-version-cutoff.md`.
Nothing in them changed except where an iterations log entry says so, so
this document does not walk them again.

## Automated Check Results

- **Browser QA:** Ran. The browser-qa agent used gstack browse (headless
  Chromium) on the demo at `http://localhost:5055`, in local QA mode with
  `DEMO_DEFERRED_DELETION=true` and a fresh `AWS_DB_PREFIX`. The page was
  not modified this time: no fetch patch and no hand-set headers.
  - The delete button sent `DELETE /<id>/www` and got 204. The page then
    showed "Account deleted" and went to `/`.
  - The old `/www` answered 404 once the account was wiped.
  - The same creator signed up again with 201 and got none of the old data.
  - The console showed no errors apart from the expected 404.
  - Two Low findings. B-1 is fixed (entry 23). B-2 is accepted (below).
  - Both QA accounts were deleted. The demo log shows both finishes, and
    `actingweb-deletions report` printed "No unfinished deletions."
- **End to end:** see the table. Emm's suite ran against 430e266 with the
  setting off, in that consumer's own session, on both backends; its
  baseline was 4.1.0 on the same tree.
- **Second opinion:** the outside voice (codex and a Claude fresh-context
  reviewer) ran on the round-1 delta and made 10 findings. All were folded
  into the round (entries 16 to 21; finding 9 was declined, AD-22). A
  re-check of the fixes said each closes its finding and found nothing new
  above Low. It made one Low suggestion, the traceback: entry 22.
- **Code review** (built-in, high, `09345ad..HEAD`, no fix): no important
  findings.
- **Security review** (`09345ad..HEAD`, `actingweb/` and `examples/`): no
  high-confidence vulnerabilities. Ten candidates were dropped, each scored
  1 or 2. Among them: the skipped redirect, CSRF on the www delete, the
  method override, the `create(delete=True)` release, the adoption skip,
  the MCP race winner, and the re-raised 500.
- `ruff check actingweb tests`: pass.
- `ruff format --check actingweb tests`: pass (694 files).
- `pyright actingweb tests`: 0 errors, 0 warnings.
- Fast tier on the batch-2 tree: 7975 passed, 210 skipped, 2 xfailed.
- Full tier on the tree of entry 21. Entry 22 then added only `exc_info=True`
  to one log call.

  | Check | Result |
  | --- | --- |
  | `verify_groups.py` | exit 0 |
  | DynamoDB `make test-all-parallel` | 10017 passed, 260 skipped, 2 xfailed |
  | PostgreSQL `make test-all-parallel` | 9660 passed, 617 skipped, 2 xfailed |
  | Docs build | succeeded |

  Full tier on the batch-2 tree (the commit of this document):
  `verify_groups.py` exit 0; PostgreSQL 9660 passed, 617 skipped; docs
  succeeded; DynamoDB first 1 failed, 10016 passed. The failure was
  `test_deletion_claims.py::TestSnapshotsAndFaults::test_one_account_that_raises_does_not_stop_the_sweep[unique-on]`:
  the sweep returned `[]` because a sweep test on another worker completed
  its stalls first, through the one shared bucket. The sweep tests now
  share the `stalled_sweep` group (entry 27). The file then passed 3 times
  in a row with `-n 4 --dist loadgroup`, and the DynamoDB rerun passed:
  10017 passed, 260 skipped, 2 xfailed. Two short runs of
  `test_versions_command.py` overlapped the first DynamoDB run, against
  the project's one-run rule. They used their own prefix and no server,
  and the failure above is not in their files.

## End-to-End Testing

| Entry point | Who meets it | Exercised by | Baseline | Result |
| --- | --- | --- | --- | --- |
| The web UI's delete button (`DELETE /<id>/www`) | user, browser | browser walk on the demo, unmodified page, Basic-auth QA mode | first verification: 401 without a workaround (Issue 13) | pass: 204, then "Account deleted", then `/` |
| `DELETE /<id>/www` without a session, OAuth configured | user with an expired session | `tests/test_web_ui_basic_challenge.py::test_a_web_ui_delete_without_a_session_is_401_not_a_redirect` (Flask and FastAPI apps in process) | 430e266 before entry 20: 302 on both | pass: 401, and 204 with credentials |
| Deferred finish in the application's worker | application | the demo's `actor_deletion_begun` thread, two real deletions | first run: finished about 10 s after the begin | pass: both finished; entry 24 shortens the wait |
| `ActingWebApp.complete_stalled_deletions()` | application, on a schedule | `tests/test_deletion_claims.py::TestCompleteStalled`, `TestSnapshotsAndFaults` (real DynamoDB Local / PostgreSQL) | none (new call) | pass |
| `actingweb-deletions report` | operator | run against the demo's prefix after the walk | n/a | "No unfinished deletions.", exit 0 |
| An unchanged consumer upgrading, setting off | another application | Emm's suite on 430e266: PostgreSQL 10,109 passed, 3 failed, 15 skipped; DynamoDB lane 143 passed, 1 failed | Emm's suite on 4.1.0, same tree: 10,113 and 144 passed | differences: 2 tests compare `VersionStore.report()`'s whole dict and see the new `floor: 0` key (intended, Phase 1; now announced, entry 25); 2 tests are the consumer's pin guard, which fails whenever the path dependency is on (harness) |

## Acceptance Criteria

Only the criteria iteration 1 added or changed. The others are in the
first verification and still pass in the runs above.

| AC | Test | Asserts the behaviour? | Result |
| --- | --- | --- | --- |
| AC-108 to AC-110 | `tests/test_deletion_claims.py` `TestClaimReleased`, `TestClaimRenewed` | Yes: `lease_remaining(...) == 0` after the fault or race; under the patched clock, the lease is past its first expiry when renewed | Pass |
| AC-111 | `tests/test_deletion_claims.py::TestRepeat` | Yes: the row is parked again | Pass |
| AC-112 | `tests/test_deletion_claims.py::TestClients` | Yes: no client is left after the finish (guard; Issue 8 not reproduced, AD-21) | Pass |
| AC-113, AC-114 | `tests/test_deletion_claims.py::TestCompleteStalled` | Yes: the begun hook ran again; `begin_complete` is set; a young or claimed stall is untouched | Pass |
| AC-115 | `tests/test_oauth2_adoption.py::TestIterationOneFindings::test_a_successor_closed_after_its_listing_is_not_signed_into` | Yes: the sign-in does not land on the parked id | Pass |
| AC-116 | `tests/test_deletion_in_progress_answers.py::TestMcpBridge::test_a_race_winner_closed_after_the_check_is_not_handed_out`, `tests/test_parked_creator.py::TestCreateWithDelete` | Yes: `None` is handed out; the parked row survives `create(delete=True)` | Pass |
| AC-117 | `tests/test_root_delete_refusal.py` (3 tests, including `test_a_hook_fault_is_answered_when_the_marker_read_faults_too`) | Yes: the status code | Pass |
| AC-118 | `tests/test_root_delete_refusal.py` (2 tests), `tests/test_web_ui_basic_challenge.py::test_a_web_ui_delete_without_a_session_is_401_not_a_redirect` | Yes: 204 and a wiped account; 403 cross-site; 401, never 302 | Pass; also walked in the browser |
| AC-119 | `tests/test_deletion_claims.py::TestSnapshotsAndFaults` (2 tests) | Yes: the finished marker is unchanged and no begun hook ran; a stale copy takes no claim | Pass (red on 430e266 without entry 16) |
| AC-120 | `tests/test_deletion_claims.py::TestSnapshotsAndFaults` (2 tests) | Yes: `lease_remaining(...) == 0` | Pass (red without entry 17) |
| AC-121 | `tests/test_deletion_claims.py::TestSnapshotsAndFaults::test_one_account_that_raises_does_not_stop_the_sweep` | Yes: the other id is in the returned list | Pass (red without entry 18) |

## Success Measures

Unchanged from the first verification. Iteration 1 adds one way to observe
a stopped begin, the sweep's return value and its WARNING per skipped
account. The "every deletion finishes" measure is now observable from the
application as well as from the operator's report.

**User experience walk-through:**
- **Main path:** walked in the browser on the unmodified page. Each step is
  present.
- **Edge path, a stopped begin:** now ends where the feature said it would:
  the application's scheduled `complete_stalled_deletions()` completes it.
  Before, only the operator or code could.

## Previous Verification

**Previous:** thoughts/verifications/2026-12-21-deferred-deletion-and-version-cutoff.md
**Iterations since:** entries 1 to 25 of the iterations log

| Issue then | Status now | Evidence |
| --- | --- | --- |
| 1. A begin stopped after the park could only be completed from code or by the operator (Medium) | Fixed | entries 1, 16, 18; `ActingWebApp.complete_stalled_deletions`; AC-113, AC-114, AC-119, AC-121 |
| 2. A begin that lost the marker race kept its claim (Medium) | Fixed | entry 2; AC-108 |
| 3. A fault right after the claim left it held (Medium) | Fixed | entries 3, 17; AC-109, AC-120 |
| 4. Neither begin nor `before_wipe` renewed the claim (Medium) | Fixed | entry 4; AC-110 |
| 5. A sign-in racing the park could land on the closed account (Low) | Fixed | entry 6; AC-115 |
| 6. `create(delete=True)` could wipe a closed account (Low) | Fixed | entry 8; AC-116 |
| 7. `GONE` with no `finished_at` (Low) | Fixed (docs) | entry 12 |
| 8. A client registered during begin (Low) | Not reproduced, guard kept | entry 15, AD-21; AC-112 |
| 9. A repeated begin did not park again (Low) | Fixed | entries 5, 16; AC-111 |
| 10. `actor_deleted_complete` could run twice (Low) | Accepted and documented as at least once | entry 13, AD-20 |
| 11. Root `DELETE` answered "could not be started" after the account closed (Low) | Fixed | entries 9, 19; AC-117 |
| 12. A late head after a cut-off removal (Low) | Accepted per AC-2; documented: a repeat removes it | entry 14, AD-19 |
| 13. The web UI's delete button failed in Basic mode (older than the branch) | Fixed | entries 10, 11, 20; AC-118; browser walk |

## Remaining Tasks

- [ ] The branch's PR (stage 4 of the run).
- [ ] `thoughts/todo/deletion-cleanup-across-processes.md` stays open. Its
      deletion-record half is delivered; the cross-process cleanup half is not.

## Issues Found

### B-1. "Add Property" broke onto two lines at 375 px
**Severity:** Low (cosmetic, demo only)
**Description:** The first button row of the www root page had no
`btn-row` class, so the label wrapped inside its button.
**Location:** `examples/demo/templates/aw-actor-www-root.html:75`
**Recommendation:** Fixed in batch 2 (entry 23).

### B-2. A wiped account's `/www` answers an empty 404
**Severity:** Low (cosmetic)
**Description:** The page is blank, with no link home. This is the
library's 404 for any unknown actor and predates this branch. Accepted
without a fix: it is not a deletion behaviour, and the delete flow itself
lands on `/`.
**Location:** the www route's unknown-actor answer.
**Recommendation:** none for this plan.

### R-1. The sweep's WARNING for a stall whose row is gone repeats on every run
**Severity:** Low (operator log noise)
**Description:** Raised by the outside voice's re-check. It repeats until
someone runs `finish_deletion` or `resume`, which is the point of the
WARNING. Accepted (AD-22).
**Location:** `actingweb/deletion_finish.py`, `complete_stalled_begins`.

No finding at Medium or above is open.

## Spec Merge

Merged in this run, with the delta as amended by iteration 1. Three
behaviours the iterations log changed that the delta did not state were
also added: VHS-29 (`report()`'s `floor` key, now asserted), ADL-2 (a
repeated begin parks again, AC-111) and ADL-13 (a hook fault is still the
answer when the marker read faults). The specs:
- `thoughts/specs/version-history.md`
- `thoughts/specs/account-deletion.md` (new, partial)
- `thoughts/specs/operator-commands.md`
- `thoughts/specs/actor-creation.md`
- `thoughts/specs/store-faults.md`

## Overall Assessment

Iteration 1 closes every Medium the first verification found. It also
closes the gaps the outside voice found in round 1 itself:
- the sweep acting on a stale marker;
- a stale copy taking a claim;
- fault paths that kept a claim;
- a www delete redirected to sign-in.

Each fix has a test that failed before it. Code review, security review
and the outside voice's re-check found nothing more above Low. The
unmodified demo page deletes an account end to end, and an application
can now complete a stopped begin on a schedule.

An unchanged consumer upgrading to this branch sees one difference: the
new `floor` key in `VersionStore.report()`. It is intended and is now
announced in the changelog and the migration guide. The plan is clean by
the run's stop rule and ready for its PR.
