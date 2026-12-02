# Verification: Version history (second run, after iterations 1 to 10)

**Date:** 2026-12-01
**Feature:** thoughts/features/2026-11-26-version-history-and-restore.md
**Plan:** thoughts/plans/2026-11-26-version-history-and-restore.md
**Branch:** release/4.1.0-version-history
**Commit:** 8538521

## Automated Check Results

- **Browser QA:** N/A (no UI).
- **Second opinion:** outside-voice on the delta `3f64da5..8538521`
  (codex `exec -s read-only` outside the sandbox, and a fresh-context
  Claude reviewer). The code review and security review of the first run
  are not repeated (scaled to the delta: one commit of fixes).
- `ruff check`, `ruff format --check` (669 files), `pyright`: pass.
- `verify_groups.py`: pass.
- `make test-all-parallel`, DynamoDB: **9413 passed**, 237 skipped, 2 xfailed.
- `make test-all-parallel`, PostgreSQL: **9121 passed**, 529 skipped, 2 xfailed.
- `sphinx-build -E -W`: pass.

## Previous Verification

**Previous:** thoughts/verifications/2026-12-01-version-history-and-restore.md
**Iterations since:** entries 1 to 10 of the iterations log

| Issue then | Status now | Evidence |
| --- | --- | --- |
| 1 Same id for two takes | Fixed | `versions.py` `next_id_above`, head `create_if_not_exists`; `test_versions_races.py::TestIds` |
| 2 Sweeps delete in-flight bodies | Fixed within one key; see new Issue C for the delete order | `_rows_to_sweep`, `ORPHAN_BODY_GRACE_SECONDS`; `TestInFlightBodies` |
| 3 Trim against pin | Fixed within one key; see new Issue B for a rename | `_trim` `delete_if_value_equals`; `TestTrimAndPin` |
| 4 Create purge race | Fixed (purge after the row) | `actor.py`; `TestCreateRace` |
| 5 Rename target race | Fixed; withdrawal fragile (new Issue A) | `rename` `fresh` re-check; `TestRenameRaces` |
| 6 remove_all during rename | Fixed | `ElementVersions.remove_all` |
| 7 Costs | Fixed | `docs/migration/v4.1.rst`, `CHANGELOG.rst` |
| 8 Hook example | Fixed | `docs/guides/version-history.rst` |
| 9 Cache after conditional write | Fixed | `property.py` `_after_conditional`; `TestSmallerFindings` |
| 10 Cache/method names | Fixed except the None-delete path (new Issue D) | `property.py` `_cacheable` |
| 11 ids-file | Fixed | `maintenance/versions.py` `_ids`; `test_versions_command.py` |
| 12 Hygiene | Fixed | changelog CHANGED section, harness hints, `remove()` of an unparseable head |
| 13 AC-12 test | Fixed (asserts 200 and the value) | `tests/integration/test_versions_http.py` |

## Acceptance Criteria

All 76 traced criteria (AC-1 to AC-95, struck ones aside) have their tests,
which passed on both backends; AC-91 to AC-95 were added by the iterations
and were seen failing before their fixes.

## Remaining Tasks

- [ ] Iterate on Issues A to D and G, H (cheap), and correct the collision
  comment (Issue E).

## Issues Found

### A. `_withdraw_record` tries once; the log's advice can merge histories
**Severity:** Medium
**Location:** `actingweb/versions.py` `_withdraw_record` (`if not done:`)
**Recommendation:** retry within the contention budget; the warning must not
advise repeating the rename onto a key with versions of its own.

### B. `pin`, `unpin` and `remove` under a key being renamed are lost
**Severity:** Medium
**Location:** `versions.py` `_set_pin`, `remove` (no pending-rename check)
**Recommendation:** refuse with `VersionRenamePending`, as `take` and
`remove_all` do.

### C. Sweeps delete bodies before heads; a repeated rename can stall
**Severity:** Medium
**Location:** `versions.py` `_remove_all`, `_remove_copied`
(`batch_delete(..., names=sorted(doomed))`), `_copy_to` (`"wait"`)
**Recommendation:** heads first, then bodies; a version already copied to
the target counts as copied; a rename that ends with versions still waiting
raises instead of returning a count.

### D. A None-delete of a property named like a store slot breaks the store
**Severity:** Low
**Location:** `actingweb/property.py` `__setattr__` (`if k in self.__dict__: self.__delattr__(k)`)
**Recommendation:** guard with `_cacheable(k)`.

### E. The take's collision retry can overwrite the winner's bodies
**Severity:** Low (needs two equal 64-bit random parts)
**Location:** `versions.py` `_take`
**Recommendation:** correct the comment; accept.

### F. A create-time purge fault on the holder-replacement path keeps the row
**Severity:** Low
**Location:** `actingweb/actor.py` (the strict try; the row is removed only
when `replace_holder is None`)
**Recommendation:** accept, as for a failed tombstone clear on that path:
the next sign-in cleans it; documented here.

### G. A lost acknowledgement of the head create leaves an extra version
**Severity:** Low
**Location:** `versions.py` `_take`
**Recommendation:** on `False`, re-read the head; equal bytes mean stored.

### H. `_cacheable` sees the metaclass
**Severity:** Low
**Location:** `property.py` `_cacheable` (`hasattr(cls, name)`)
**Recommendation:** `inspect.getattr_static`.

Notes (unverified): a take host whose clock lags the sweeper's by more than
the grace mints ids that look old enough to sweep (Issue 2 under skew);
`_actor_id("$ver")` is an empty id.

## Spec Merge

Not merged: Medium issues are open and will be iterated on before the PR.

## Overall Assessment

The first run's High issues are closed and tested. What remains is confined
to calls that run during a pending element rename and to the sweep order,
all owner-only paths (no peer reaches version calls). They are cheap and
lose data, so they are fixed before the PR rather than accepted.
