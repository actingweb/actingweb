# Verification: Version history — the 4.1.0rc1 triage iterations (rename, the size ceiling, DynamoDB throttle pacing)

**Date:** 2026-12-05
**Feature:** thoughts/features/2026-11-26-version-history-and-restore.md
**Plan:** thoughts/plans/2026-11-26-version-history-and-restore.md
**Research:** thoughts/research/2026-12-04-emm-version-history-feedback.md, thoughts/research/2026-12-04-emm-version-history-purge-throttling.md
**Branch:** release/4.1.0-pre-release-review
**Commit:** 0bc0855 plus the uncommitted working tree (the owner asked for no commit)

Scope: a delta verification of iterations entries 20 to 33 (AC-98 to
AC-106), the changes that came out of triaging a consumer's evaluation of
the 4.1.0 draft and its three measurements on real DynamoDB. The rest of the
plan stands on `2026-12-01-version-history-and-restore-3.md` and
`2026-12-02-version-history-and-restore-4.md`; together the three cover the
plan.

## Automated Check Results

All on the tree as verified, one run at a time, unsandboxed.

- **Browser QA:** N/A. No entry touches a page, template, sign-in flow or
  redirect; checked against the files of entries 20 to 33 (`versions.py`,
  `config.py`, `pacing.py`, `db/dynamodb/property.py`, `list_core.py`,
  `deletion_finish.py`, `interface/app.py` builder, docs).
- **End to end:** the consumer's second run on real DynamoDB exercised
  entries 23 to 30 through its own application (table below). Entries 32
  and 33 came after it and have unit tests only.
- **Second opinion:** outside voice twice, each codex (`exec -s read-only`)
  and a fresh-context reviewer: on entries 23 to 26 (3 High, acted on in
  entries 27 to 29) and on entries 27 to 31 (no High; acted on in entry
  33). Not repeated for entries 32 and 33: a validated process-wide number
  and the fixes the second review itself proposed. Code and security
  reviews not run: the delta adds no route, input handling or
  peer-reachable path.
- `ruff check actingweb tests`: pass.
- `ruff format --check actingweb tests`: pass, 675 files.
- `pyright actingweb tests`: 0 errors, 0 warnings.
- `tests/integration/verify_groups.py`: pass.
- `make test-all-parallel`, **DynamoDB**: 9,648 passed, 258 skipped, 2
  xfailed (parallel run, no failure to re-run).
- `make test-all-parallel`, **PostgreSQL**: 9,302 passed, 604 skipped, 2
  xfailed (parallel run, no failure to re-run).
- `sphinx-build -W`: exit 0 (locally with `.claude/**` and other
  non-doc trees excluded; CI builds the plain tree).
- **Benchmarks** (`tests/performance -m benchmark`, alone, DynamoDB Local):
  28 passed; `test_list_property_append_remove` 18.7 ms mean,
  `test_list_property_spanned_to_list` 32.8 ms, `test_actor_delete_performance`
  4.1 ms. Run because entries 28, 30 and 33 touch list storage paths; not
  compared with an earlier run.

## End-to-End Testing

| Entry point | Who meets it | Exercised by | Baseline | Result |
| --- | --- | --- | --- | --- |
| `versions.remove_all()` on a large history (DynamoDB) | application | consumer's run 2: a document with 20 versions of 4 MB | run 1 on the tree of entry 23: `DbError` at 88.8 s | done in 87.9 s, 0 versions after |
| `DELETE /<id>` of an actor with about 160 MB of versions | user, over HTTP | consumer's run 2, its FastAPI app in process | before pacing: `DbError` | 204 in 216 s, one attempt |
| A second `DELETE /<id>` during the first | user | same run, at 20 s and at 136 s | n/a | 503 both times: the lease was renewed past its first 120 s. `Retry-After` not captured by the run; `tests/integration/test_deletion_resume_http.py::test_a_retry_under_the_lease_answers_retry_after` asserts it |
| Write of a 4 MB list item on a new on-demand table | application | consumer's run 2 | the tree before entry 30: `DbError` about 13 s in | 4.8 to 8.0 s; 39.6 s worst case for another actor during a purge |
| A take at `max_versions` | application | consumer's run 2 | run 1: about 8 s | 8.0 to 8.7 s |
| `with_throttle_pacing()` | deployment | unit tests only (AC-106) | n/a | not run for real: added after the run |
| `ElementVersions.rename`, `with_versioning(max_bytes=)` | application | unit tests on both backends (AC-98, AC-99); probed by hand on both backends during the triage | 4.1 draft: `VersionKeyExists` / silent acceptance | pass |
| PostgreSQL | application | Full tier | unchanged by design | pass; no pacing code runs there |

Not exercised anywhere for real: a table hot enough to exhaust a budget
(no `THROTTLED` line was produced), attribute lists, and anything after
entry 31.

## Phase Verification

### Iterations 20 to 22 (rename, `max_bytes` ceiling, guide) - VERIFIED

- `actingweb/versions.py` `ElementVersions.rename`: a source without
  versions returns 0 before the target is looked at, and finishes a pending
  rename's upkeep. Matches entry 20.
- `actingweb/config.py` `VERSION_MAX_BYTES_CEILING = 9_999 * 350_000`,
  refused at configure time; `split_parts` overflow is `VersionTooLarge`.
- Guide: the burst pattern is the session-id one (the first draft, a digest
  of the value about to be written, took every second edit and was replaced
  before this verification).

### Iterations 23 to 33 (DynamoDB throttle pacing) - ISSUES FOUND (no High)

- `actingweb/db/dynamodb/property.py` `_paced_batch_delete`: pages of 25,
  throttles and unprocessed keys resent, pause doubling to 2 s and halving
  on progress, standstill budget from `pacing.throttle_budget()`, WARNING
  `THROTTLED` with rows left, `PutError` → `DbError`. An impatient caller
  or a budget of 0 gets PynamoDB's `batch_write`, the 4.0 code path.
- `_paced_write`: `$ver` and `$aux` only; wraps `set`,
  `create_if_not_exists`, `set_if_value_equals`, `delete_if_value_equals`.
- `actingweb/pacing.py`: new module outside `actingweb.db`, as
  `tests/test_list_core.py::TestStructure` requires of what `list_core`
  imports.
- `deletion_finish.finish_deletion`: `Actor.delete` runs inside
  `pacing.progress_hook(keep_lease)`.
- `list_core._span_delete_bodies` and `_best_effort`: impatient.
- `interface/app.py` `with_throttle_pacing`: validates, sets the process
  budget.

**Deviations:** entry 26 (`purge(between=)`, 50-row slices) was replaced by
entry 27 and leaves no code. Entry 30 was made without the owner's choice
and confirmed by the owner afterwards (2026-12-05).

**Mistakes made and undone during the iterations**, for the record: an edit
of `specs/store-faults.md` removed SFT-16 to SFT-18 and the existing SFT-20
(restored from `HEAD`, entry 29); a rewrite of the backend file dropped
`_page_bounds` and the module note (restored the same hour, caught by ruff
and by reading the diff's removed lines); the pacing module first lived in
`actingweb/db/` and broke the working tree's import for a few minutes
during a consumer run.

## Acceptance Criteria

| AC | Test | Asserts the behaviour? | Result |
| --- | --- | --- | --- |
| AC-98 | `tests/test_versions_elements.py:312`, `:319` - `assert [x.content for x in _v(actor).list_element("b")] == ["b"]` after a rename that returned 0 | Yes | Pass, both backends |
| AC-99 | `tests/test_versions_config.py:87` - `pytest.raises(ValueError)` above the ceiling, accepted at it | Yes | Pass |
| AC-100 | `tests/test_dynamodb_batch_delete_pacing.py:70`, `:91`, `:126`, `:150`, `:481`, `:520`, `:688` - `assert _left(db, side) == []` after throttles; `assert len(_left(db, side)) == 30` for a non-throttle fault | Yes | Pass (DynamoDB; skipped on PostgreSQL) |
| AC-101 | `:169` `assert sum(pauses) > 0.3` with a 0.3 s budget and steady progress; `:205` `assert "30 rows left" in line` | Yes | Pass |
| AC-102 | `:271` (four writes × `$ver`, `$aux`), `:287` `assert pauses == []` elsewhere, `:302`, `:318`, `:331`, `:351` | Yes | Pass |
| AC-103 | `:386` `assert len(reports) == len(calls) + len(pauses)`; `:411` `pytest.raises(DeletionInProgress)`; `:702`; `tests/test_versions_removal.py:481` (the finisher's hook is its keeper, and is reset) | Yes, with the keeper replaced by a recorder (issue 1) | Pass |
| AC-104 | `:430`, `:458`, `:652` `assert _left(db, side) == []` with `pauses == []`; `:723` `assert seen == [False]` | Yes | Pass |
| AC-105 | `:547` `assert items[0] == "a" * 800_000` after every body row was throttled twice | Yes | Pass |
| AC-106 | `:584`, `:597` (six refused values), `:607` `assert short <= 2.0 < long <= 8.0`, `:630` `assert calls == [1] and pauses == []` | Yes | Pass |

The throttle is simulated at PynamoDB's table connection in every one of
these: DynamoDB Local never throttles. The consumer's run is the only
evidence from a store that does.

## Success Measures

The feature's measures are unchanged by this delta and were assessed in
verification 3. One observation mechanism was added: the `THROTTLED`
WARNING (`db/dynamodb/property.py`, both paced calls), asserted by
`:205` and `:302`. It has not fired outside a test.

## Previous Verification

**Previous:** thoughts/verifications/2026-12-02-version-history-and-restore-4.md
**Iterations since:** entries 18 to 33

| Issue then | Status now | Evidence |
| --- | --- | --- |
| 1. The fix line does nothing when the revision is recorded | Fixed | iterations entry 18 |
| 2. The definition is compared as rendered text | Fixed | iterations entry 18 |
| 3. The `SET`s outlive the build | Fixed | iterations entry 19 |
| 4. `statement_timeout = 0` has no test | Fixed | iterations entry 19 |
| 5. Offline scripts and concurrent migrators | Fixed (documented) | iterations entry 19 |

Entries 18 and 19 were committed with PR #194 and are not re-read here.

## Remaining Tasks

- [ ] Commit, when the owner asks (nothing of entries 20 to 33 is committed).
- [ ] The unpaced paths and the two untested branches:
  `thoughts/todo/dynamodb-throttle-pacing-gaps.md`.

## Issues Found

### 1. No test drives the real lease keeper through a paced delete
**Severity:** Low
**Description:** `TestADeletionKeepsItsLeaseInsideABulkDelete` replaces
`_lease_keeper` with a recorder; the pacing tests use their own hooks. That
a real renewal happens by the clock inside a delete, and that a lost lease
releases nothing of another finisher's, is shown only by the consumer's
216 s delete and by reading `deletion.release_lease`.
**Location:** `tests/test_versions_removal.py:481`.
**Recommendation:** one test with a patched clock; filed in the todo.

### 2. Range reads are not paced
**Severity:** Low (accepted by the owner for rc1, 2026-12-05)
**Description:** a throttled `Query` the SDK gives up on raises `DbError`
at once inside a removal. 18 were throttled in the consumer's run; all
cleared. The guide and the CHANGELOG say so.
**Location:** `db/dynamodb/property.py` `get_range`, `get_prefix`,
`DbPropertyList.delete`.
**Recommendation:** as the todo describes, on a consumer's report.

### 3. One large list write can wait minutes
**Severity:** Low (accepted by the owner, 2026-12-05)
**Description:** the budget is per body row: a 4 MB item is 12 rows, each
with its own budget. Measured worst case 39.6 s. Stated in the CHANGELOG
and the migration guide; `with_throttle_pacing` lowers it.

### 4. Entries 32 and 33 have no outside review and no real-store run
**Severity:** Low
**Description:** the builder, the return of the impatient delete to
PynamoDB's batch write, and progress reports from range reads (one
context-variable read per row on every range read, hook or not) were
written after both reviews and after the consumer's run. The Full tier and
the benchmarks ran on them.
**Recommendation:** the PR's review and the consumer's suite on
`4.1.0rc1` cover it; nothing before the commit.

## Spec Merge

- The plan carries `spec_merged: 2026-12-01`; the iterations edited the
  living specs directly, each statement citing its entries. Checked against
  the code:
  - `thoughts/specs/version-history.md`: VHS-3 and VHS-12 modified (entries
    20 to 22); VHS-20 added in entry 26 and removed with it in entry 27.
  - `thoughts/specs/store-faults.md`: SFT-21 to SFT-24 added (entries 23 to
    33); SFT-16 to SFT-18 and SFT-20 as at `HEAD`.
- Todos: `versions-export-import.md` amended (entry 20's triage);
  `dynamodb-throttle-pacing-gaps.md` filed with its `INDEX.md` row. The
  inbox is empty: all three consumer reports were triaged and deleted.

## Overall Assessment

The delta does what its entries say, with the Full tier green on both
backends and every new criterion pinned by a test that asserts its result.
The pacing went through four redesign steps in two days (slices, then a
progress hook; one try, then PynamoDB's own resend), each forced by a
review or a measurement, and the record of mistakes above belongs to the
same story: this is the part of 4.1 with the least settled design. What
supports it is that a real store was put through it twice and the second
time nothing failed across 892 throttled answers, including a 216 s actor
delete that kept its lease.

What to hold in mind at the commit and the PR: entries 32 and 33 are newer
than every review and every real run; the give-up path has never fired
outside a unit test; and three kinds of DynamoDB call stay unpaced by
decision. No High or Medium issue is open.
