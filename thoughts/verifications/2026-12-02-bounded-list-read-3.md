# Verification: A bounded read of a list (re-run after iteration 2)

**Date:** 2026-12-02
**Feature:** thoughts/features/2026-12-02-bounded-list-read.md
**Plan:** thoughts/plans/2026-12-02-bounded-list-read.md
**Research:** thoughts/research/2026-12-02-bounded-list-read.md
**Branch:** release/4.1.0-bounded-list-read
**Commit:** 015d48f

This re-run covers the delta since the second verification: iteration 2
(entries 6 to 8). Everything else is as the earlier verifications found
it.

## Automated Check Results

- **Browser QA:** N/A. Nothing in the delta reaches a browser.
- **End to end:** unchanged from the second verification. The delta
  changes no behaviour.
- **Second opinion:** not run on this pass. The delta is an export, a
  docstring, documentation wording and two test assertions, and it
  changes no behaviour. This follows the rule that reviews scale to the
  delta.
- **ruff check / ruff format / pyright / verify_groups:** clean.
- **Full tier, DynamoDB:** 9,579 passed.
- **Full tier, PostgreSQL:** 9,296 passed.
- **Docs build (`sphinx-build -W`):** clean.

## Previous Verification

**Previous:** thoughts/verifications/2026-12-02-bounded-list-read-2.md
**Iterations since:** entries 6 to 8

| Issue then | Status now | Evidence |
| --- | --- | --- |
| A. The new error's public surface was incomplete | Fixed | `versions.__all__`, `docs/reference/interface-api.rst`, the `get()` docstring; entry 6 |
| B. "About 1,000" | Fixed: "at least about 1,000" | entry 7 |
| C. The truncated test had no control | Fixed: the same blocks under the real cap give 3 items, not truncated | entry 8 |
| D. No test that `-x` past the history is `VersionNotFound` | Fixed: `test_minus_x_past_the_history_is_still_not_found` | entry 8 |

## Remaining Tasks

None.

## Issues Found

None.

## Spec Merge

No spec change. The delta changes no behaviour, so VHS-19 and PLS-37
stand as merged.

## Overall Assessment

Every finding from the three verifications is fixed. No issue is open at
any severity. The plan is verified and ready for its PR.
