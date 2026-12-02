# Verification: Version history (third run, after iterations 11 to 16)

**Date:** 2026-12-01
**Feature:** thoughts/features/2026-11-26-version-history-and-restore.md
**Plan:** thoughts/plans/2026-11-26-version-history-and-restore.md
**Branch:** release/4.1.0-version-history
**Commit:** 85ebe13

## Automated Check Results

- **Browser QA:** N/A (no UI).
- **Second opinion:** none new. The delta since the second run
  (`8538521..85ebe13`) is the six fixes that run asked for, each with a
  regression test seen failing first; scaled to the delta (owner rule),
  reviewed here against each finding rather than by a third outside pass.
- `ruff check`, `ruff format --check`, `pyright`: pass (0 errors, 0 warnings).
- `verify_groups.py`: pass. `sphinx-build -E -W`: pass.
- `make test-all-parallel`, DynamoDB: **9419 passed**, 237 skipped, 2 xfailed.
- `make test-all-parallel`, PostgreSQL: **9127 passed**, 529 skipped, 2 xfailed.

## Previous Verification

**Previous:** thoughts/verifications/2026-12-01-version-history-and-restore-2.md
**Iterations since:** entries 11 to 16

| Issue then | Status now | Evidence |
| --- | --- | --- |
| A Withdrawal tried once | Fixed | `versions.py` `_withdraw_record` loop; `test_a_withdrawal_that_loses_a_compare_tries_again` (red: the old key stayed blocked) |
| B pin/unpin/remove during a rename | Fixed | `ElementVersions.remove`, `_set_pin`; `test_pin_unpin_and_remove_under_a_pending_rename_are_refused` (AC-96) |
| C Sweep order; stalled repeat | Fixed | `_rows_to_sweep` heads first; `_copy_to` already-copied; `DbContention` when unfinished; `test_a_repeated_rename_after_a_sweep_fault_finishes` |
| D None-delete of a slot name | Fixed | `property.py` `__setattr__`; `test_deleting_a_property_named_like_a_store_slot_keeps_the_store` |
| E Collision comment | Fixed (comment; accepted) | `versions.py` `_take` |
| F Holder-replacement create fault | Accepted (Low, owner-only) | iterations log entry 16 |
| G Lost head-create answer | Fixed | `_take` re-read; `test_a_head_create_whose_answer_was_lost_is_not_taken_twice` |
| H Metaclass names | Fixed | `_cacheable` over the class MRO; `test_names_on_the_metaclass_are_cached` |

## Acceptance Criteria

All 77 traced criteria (AC-1 to AC-96, struck ones aside) have their tests,
which passed on both backends. AC-91 to AC-96 were seen failing first.

## Remaining Tasks

- (none)

## Issues Found

None open at Medium or above. Accepted Lows: F (above), and the two
Untested notes carried into `thoughts/specs/version-history.md` (clock skew
past the sweep grace; two equal 64-bit random parts). By the owner's stop
rule (no peer-reachable Medium+; version calls are reachable from
application code only, per the first run's security review) the
implementation is clean.

## Spec Merge

- `thoughts/specs/version-history.md` — created (partial): VHS-1 to VHS-14,
  VHS-D1 to VHS-D7, two Untested notes.
- `thoughts/specs/properties.md` — created (partial): PRP-1 to PRP-3,
  PRP-D1, PRP-D2.
- `thoughts/specs/property-lists.md` — merged: PLS-29 added, PLS-D13 added.
- `thoughts/specs/actor-creation.md` — merged: ACR-6 (with iteration 4's
  change), ACR-7 added.
- `thoughts/specs/startup-readiness.md` — merged: SRD-6 added.
- `thoughts/specs/operator-commands.md` — merged: OPC-9 modified (the
  `--versioning` gate), OPC-13, OPC-14 added.
- `thoughts/specs/README.md` — two rows added.

## Overall Assessment

The implementation delivers the plan and its iterations: explicit versions
of every kind, invisible to every ordinary path, safe under the concurrent
takes, removals, trims, pins and renames the reviews raised, removed with
the actor and the bucket, with an operator command, a guide and a migration
guide that state the cost for deployments that do not opt in. The release
is a minor (4.1.0). Ready for the PR; the branch is to be rebased on the
`v4.0.0` tag once it exists.
