# Verification: A bounded read of a list (re-run after iteration 1)

**Date:** 2026-12-02
**Feature:** thoughts/features/2026-12-02-bounded-list-read.md
**Plan:** thoughts/plans/2026-12-02-bounded-list-read.md
**Research:** thoughts/research/2026-12-02-bounded-list-read.md
**Branch:** release/4.1.0-bounded-list-read
**Commit:** 274a604

This re-run covers the delta since the first verification: iteration 1
(entries 1 to 5, commit 274a604). Everything else is as the first
verification found it.

## Automated Check Results

- **Browser QA:** N/A. Nothing in the delta reaches a browser.
- **End to end:** the delta's only change in behaviour is the error a
  capped bounded read raises. `TestBoundedListing` runs it on both
  backends.
- **Second opinion:** the outside voice, fresh-context reviewer only.
  Codex was not run on this pass, and no code or security review was
  repeated: the delta does not touch SQL, markers, permissions or input
  handling.
- **ruff check / ruff format / pyright / verify_groups:** clean.
- **Full tier, DynamoDB:** 9,578 passed.
- **Full tier, PostgreSQL:** 9,295 passed.
- **Docs build (`sphinx-build -W`):** clean.
- **Benchmark, DynamoDB:** `page(20)` on 10,000 items scans 21 rows, in
  1.18 ms (20 items: 1.24 ms).

## End-to-End Testing

| Entry point | Who meets it | Exercised by | Baseline | Result |
| --- | --- | --- | --- | --- |
| `all(limit=)` and `get(-x)` past the cap | application | `tests/test_versions_store.py::TestBoundedListing::test_past_the_cap_the_read_stays_bounded_and_keeps_the_marker`, both backends | answered short (first verification) | pass: raises, no `/h/` full read, marker kept |
| `page()` truncated | application | `tests/test_list_page.py::test_a_capped_page_is_marked_truncated` | n/a | pass |

## Previous Verification

**Previous:** thoughts/verifications/2026-12-02-bounded-list-read.md
**Iterations since:** entries 1 to 5

| Issue then | Status now | Evidence |
| --- | --- | --- |
| 1. A capped version read answered short | Fixed: it raises `VersionHeadsUnreadable` (AC-38). Its public surface is incomplete (Issue A) | `actingweb/versions.py`, `_newest_heads`; iterations entry 1 |
| 2. AC-28's page half was uncovered | Fixed. The test could be tighter (Issue C) | `tests/test_list_page.py`, `test_a_capped_page_is_marked_truncated`; entry 2 |
| 3. Wrong remedy text for a truncated page | Fixed | `page()` docstring; entry 3 |
| 4. Stale plan text | Fixed | entry 4 |
| 5. The benchmark did not count rows | Fixed: 21 rows, at most 22 asserted | entry 5 |

The reviewer checked the callers. The new error comes only from
`_newest_heads`, which only `all(limit=)` and `_resolve(-x)` call.
Upkeep, retention, take, rename and repair go through `_heads()` or
`_newest_heads_bounded`, so none of them raises it. `_sync_marker` still
returns without deleting when the read is capped.

## Acceptance Criteria

| AC | Test | Asserts the behaviour? | Result |
| --- | --- | --- | --- |
| AC-28 | `test_list_page.py::test_a_capped_page_is_marked_truncated`: `page.truncated is True and page.items == []` under the cap; `False` at the limit and at the end | Yes | Pass |
| AC-38 | `test_versions_store.py::TestBoundedListing::test_past_the_cap_the_read_stays_bounded_and_keeps_the_marker`: `pytest.raises(VersionHeadsUnreadable)` for `all(limit=1)` and `get(-1)`; no `/h/` read; newest id unchanged | Yes | Pass |

The first verification found the other ACs covered, and they are
unchanged.

## Remaining Tasks

- [ ] Issue A: finish the error's public surface.
- [ ] Issues B to D: wording and test tightening.

## Issues Found

### Issue A: The new error's public surface is incomplete
**Severity:** Medium (not peer-reachable)
**Description:** `VersionHeadsUnreadable` has three gaps:
- It is exported from `actingweb` but missing from `versions.__all__`.
- It is missing from the API reference's `:members:` list.
- The `get()` docstring does not mention it.

It is not a `LookupError`, so `get(-x)` callers that catch
`LookupError` would now see it escape.
**Location:**
- `actingweb/versions.py:61-71` (`__all__`)
- `docs/reference/interface-api.rst:27`
- `actingweb/versions.py:1524-1526` (the `get` docstring's Raises
  section)

**Recommendation:** add it in all three places and document it in
`get()`. Keep it outside `LookupError` on purpose: the version exists but
could not be reached, so it is not a miss. Say so in the docstring.

### Issue B: "About 1,000" holds only for small limits
**Severity:** Low
**Description:** how far a capped read gets grows with `limit`: about
1,000 rows for `limit=1`, about 17,000 for `limit=1000`.
**Location:** `actingweb/versions.py:1478`, the changelog and the guide.
**Recommendation:** say "at least about 1,000".

### Issue C: The truncated test lacks a control
**Severity:** Low
**Description:** the test never shows that the same three v1 blocks,
without the patched cap, give a full page with `truncated` false.
**Location:** `tests/test_list_page.py:547`
**Recommendation:** add that assertion before the patch.

### Issue D: No test that `get(-x)` past the history still raises `VersionNotFound`
**Severity:** Low
**Location:** `tests/test_versions_store.py`, `TestBoundedListing`.
**Recommendation:** add `get(-6)` on the five-version item and expect
`VersionNotFound`.

## Spec Merge

- `thoughts/specs/version-history.md`: VHS-19 was added by iteration 1,
  and it matches the code. Nothing further to merge.
- `thoughts/specs/property-lists.md`: PLS-37 names its test. Nothing
  further to merge.
- The plan already carries `spec_merged: 2026-12-02`.

## Overall Assessment

Iteration 1 closed all five findings from the first verification. The
behaviour change works and is internally safe: no maintenance path
raises the new error, and the marker is never deleted on a capped read.

One Medium remains: the new public exception is not yet everywhere a
consumer looks for it (`versions.__all__`, the API reference, the `get()`
docstring). It is mechanical to fix, and with the three Low items it fits
one more short iteration before the PR. No High issue is open.
