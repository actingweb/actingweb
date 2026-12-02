# Verification: A bounded read of a list

**Date:** 2026-12-02
**Feature:** thoughts/features/2026-12-02-bounded-list-read.md
**Plan:** thoughts/plans/2026-12-02-bounded-list-read.md
**Research:** thoughts/research/2026-12-02-bounded-list-read.md
**Branch:** release/4.1.0-bounded-list-read
**Commit:** 90960ca

Whole-plan verification. The Prerequisite (AC-20, AC-29) was verified on
#194 (`thoughts/verifications/2026-12-02-version-history-and-restore-4.md`)
and merged as f5f8e09. This run covers Phases 1 and 2 (1376379, 90960ca).

## Automated Check Results

- **Browser QA:** N/A. No phase reaches a browser. Checked against the
  list: no page, template, sign-in flow, redirect, form or bundle changed.
  `page()` is a library call with no HTTP route.
- **End to end:** the public calls (`page()`, `all(limit=, before=)`,
  `get(-x)`, the start-up refusal) run against real DynamoDB Local and
  PostgreSQL in the integration tests cited below. Benchmarks ran alone on
  both backends.
- **Second opinion:** codex (`codex exec -s read-only`) and a fresh-context
  Claude reviewer through the outside-voice agent. Three passes: Phase 1,
  Phase 2, and the post-review fixes with a security and concurrency
  brief. Findings are below. The built-in code review and security review
  skills were not run as separate passes; the third outside-voice pass
  carried the security brief (SQL, markers, bucket isolation, the view
  gate) and found nothing new there.
- `ruff check actingweb tests`: pass.
- `ruff format --check`: pass (673 files).
- `pyright actingweb tests`: 0 errors, 0 warnings.
- `tests/integration/verify_groups.py`: pass. New groups `range_page` and
  `list_page` are documented.
- `make test-all-parallel`, DynamoDB: 9,577 passed, 257 skipped, 2 xfailed.
- `make test-all-parallel`, PostgreSQL: 9,294 passed, 540 skipped,
  2 xfailed.
- `sphinx-build -W`: pass.

Both runs were on the tree committed as 90960ca. The only later change is
the plan's Implementation Summary.

- Benchmark (`-m benchmark`, alone): `page(20)` on 10,000 items against 20
  items:

  | Backend | 10,000 items | 20 items | `to_list()` on 10,000 |
  | --- | --- | --- | --- |
  | DynamoDB | 1.23 ms | 1.16 ms | 150 ms |
  | PostgreSQL | 0.50 ms | 0.59 ms | 22 ms |

## End-to-End Testing

| Entry point | Who meets it | Exercised by | Baseline | Result |
| --- | --- | --- | --- | --- |
| `ListProperty.page` / `ListAttribute.page` | application | `tests/integration/test_list_page_backends.py::test_newest_before_after_on_both_backends` on both backends | n/a (new) | pass |
| `page()` scanned rows | application / operator cost | `test_a_page_of_a_long_list_scans_n_plus_two_rows` (DynamoDB, `counts.scanned ≤ 7` on 300 items); PostgreSQL plans in `test_db_range_page.py::test_the_page_plans_are_bounded_index_scans_on_postgresql` | n/a | pass |
| `actor.property_lists.<n>.page` and the authenticated view | application, peer | `tests/test_authenticated_views.py::test_page_needs_read_and_reads_nothing_when_denied` | other list reads (same gate) | pass |
| `versions.*.all(limit=, before=)`, `get(-x)` | application | `tests/test_versions_store.py::TestBoundedListing` on both backends | `all()` unchanged (AC-32, #194's tests) | pass, same as baseline without `limit` |
| Start-up with a custom backend lacking the reads | operator upgrading | `tests/test_attribute_list_seams.py::TestCheckReady` | 4.0 backends without the methods: refused (behaviour change, documented) | pass |
| Upgrade: existing lists | application | unchanged format; `page()` reads existing v2 lists in every test; v1 / old layout refused with the remedy (AC-15, AC-17) | n/a | pass |

## Phase Verification

### Phase 1: A paged range read on every store, and a bounded version listing - VERIFIED

**Changes verified:**
- `actingweb/db/protocols.py`: `get_range_page` and `get_attr_range_page`,
  and `PROPERTY_LIST_PRIMITIVES`.
- DynamoDB and PostgreSQL implementations of both reads. The SQL is
  module constants with bound parameters; non-list attribute pages use
  `RANGE_PAGE_SQL_ANY`.
- `actingweb/interface/app.py`: the start-up check for the property reads.
- `actingweb/versions.py`: `_newest_heads_bounded`, `all(limit, before)`,
  `_resolve(-x)` and `_sync_marker`.
- `migration_guide.guide_section(release=)`.

**Tests verified:** `test_db_range_page.py` (order, resume, >1 MB page,
scanned rows, bucket collision, continuation, PostgreSQL plans, non-list
pages), `TestBoundedListing`, the fault contract, the signature tests.

**Deviations from plan:** listed in the plan's Phase 1 notes. All are
acceptable. One plan note is now stale: "Fixed: past the cap it reads
every head". Phase 2 replaced that with a bounded, capped answer (Issue 1).

### Phase 2: `page()` with markers, through the wrappers, and its docs - ISSUES FOUND

**Changes verified:**
- `actingweb/list_core.py`: `page`, `_page_heads`, the marker codec,
  `ListPage` and `ListMarkerError`.
- Both adapters.
- `attribute_list._not_v2_error`.
- Exports, both wrappers, the docs and the changelog.

**Tests verified:** `tests/test_list_page.py` (106 passed, 4 skipped:
property-only cases on the attribute run), the core pin and parity tests,
the fault tests, and the backend tests.

**Failure Scenarios:**
- Browser-supplied marker: `test_a_malformed_marker_is_refused_before_any_read`
  (17 cases: size, nesting, alphabet, keys, types, rank, digest).
- Browser-supplied limit: `test_limit_and_both_markers_are_refused`.
- Long v1 sibling run: `test_a_run_of_foreign_rows_longer_than_the_page`.
- Reissued newest item: AC-5 and AC-23 tests, plus
  `test_an_unchanged_marked_item_is_not_repeated`.
- Empty poll: AC-24 test.
- `compact()` between pages: AC-19 test.
- Fault mid-page: `TestPageFault`.

**Deviations from plan:** listed in the plan's Phase 2 notes. One gap:
AC-28's page-level test was never written (Issue 2).

## Acceptance Criteria

| AC | Test | Asserts the behaviour? | Result |
| --- | --- | --- | --- |
| AC-1 | `test_list_page.py::test_newest_page_is_the_last_n_in_order`: `_ids(page) == [6, 7, 8, 9]` | Yes | Pass |
| AC-2 | `::test_a_page_carries_older_and_newer_markers`: `page.older.startswith("m1.")`, empty page `older is None` | Yes | Pass |
| AC-3 | `::test_before_returns_the_preceding_items_without_overlap`: `seen == list(range(10))` | Yes | Pass |
| AC-4 | `::test_has_older_at_the_start_and_at_n_and_n_plus_one`, `::test_has_newer_on_a_full_after_page`, `::test_uncomputed_flags_are_none` | Yes | Pass |
| AC-5 | `::test_after_returns_the_following_items_oldest_first`, `::test_after_returns_an_append_at_a_reissued_rank` (asserts the rank is reissued, then `[99]`), `::test_an_unchanged_marked_item_is_not_repeated` | Yes | Pass |
| AC-6 | `test_list_core.py::test_page_pins_on_the_core`: `sum(page_limits) <= 7`, no `get_range`; backend scanned and plan tests | Yes | Pass |
| AC-7 | `test_list_page.py` under `list_class`; `test_attribute_list_primitives.py::test_attr_range_page` | Yes | Pass |
| AC-8 | `::test_an_empty_or_missing_list_pages_empty_and_creates_nothing`: `store == {}` | Yes | Pass |
| AC-9 | `::test_paging_from_a_deleted_marked_item` | Yes | Pass |
| AC-10 | `::test_a_marker_string_works_on_a_new_instance`, `::test_the_golden_marker` (`_encode(fields) == page.older`) | Yes | Pass |
| AC-11 | `::test_a_marker_for_another_list_actor_or_bucket_is_refused` (`reason == "foreign"`, `limits == []`), `::test_a_marker_for_the_other_list_kind_is_refused`, `::test_a_malformed_marker_is_refused_before_any_read`, `::test_the_refusal_holds_no_marker_text`, `::test_an_edited_rank_is_a_position` | Yes | Pass |
| AC-12 | `::test_an_insert_into_a_read_range_is_not_returned`, both directions | Yes | Pass |
| AC-13 | `::test_a_spanned_item_is_returned_whole` | Yes | Pass |
| AC-14 | `::test_a_body_free_page_reads_no_body_row` (`_read_span` raises if called) | Yes | Pass |
| AC-15 | `::test_a_v1_list_is_refused_naming_migrate` | Yes | Pass |
| AC-16 | `test_authenticated_views.py::test_page_needs_read_and_reads_nothing_when_denied`: `page.assert_not_called()` | Yes | Pass |
| AC-17 | `test_attribute_list.py::test_an_old_layout_list_refuses_a_page_naming_convert`: match `convert\(\)`, rows unchanged | Yes | Pass |
| AC-18 | `::test_an_updated_marked_item_returns_on_after` | Yes | Pass |
| AC-19 | `::test_compact_between_pages_is_not_detected` (precondition `after_ranks != before_ranks`) | Yes | Pass |
| AC-20 | Verified on #194. The table cell names `test_a_build_waiting_on_an_older_transaction_is_named`, which does not exist (#194 folded it into the INVALID message) | Yes (on #194) | Pass; stale cell (Issue 4) |
| AC-21 | `test_attribute_list_seams.py::test_a_backend_without_the_list_primitives_is_refused_by_name`, `::test_a_property_backend_without_the_page_read_is_refused` | Yes | Pass |
| AC-23 | `::test_an_identical_reappend_is_not_returned` | Yes | Pass |
| AC-24 | `::test_an_empty_after_page_keeps_the_position`: `empty.newer == page.newer` | Yes | Pass |
| AC-25 | `::test_limit_and_both_markers_are_refused` (7 limits, both markers, `limits == []`) | Yes | Pass |
| AC-26 | `test_db_fault_contract.py` range-page tests; `test_property_list_fault_reads.py::TestPageFault` | Yes | Pass |
| AC-27 | `test_db_range_page.py::test_rows_of_another_bucket_never_fill_or_appear`; `test_list_page_backends.py::test_an_attribute_page_skips_a_colliding_bucket` | Yes | Pass |
| AC-28 | Backend half: `test_db_range_page.py::test_a_colliding_bucket_run_returns_a_continuation`. Page half: `test_a_capped_page_is_marked_truncated` does not exist; `truncated is True` is asserted nowhere | Partly | **Uncovered** (Issue 2) |
| AC-29 | Verified on #194 | Yes | Pass |
| AC-30 | `test_versions_store.py::test_a_limited_listing_is_the_newest_n`, `::test_a_limited_listing_reads_n_heads` (`counts.scanned <= 5` on 60 versions) | Yes | Pass |
| AC-31 | `::test_before_pages_older_versions`, `::test_before_a_removed_version` | Yes | Pass |
| AC-32 | #194's listing tests, unchanged | Yes | Pass |
| AC-33 | `::test_get_minus_x_reads_x_heads` (no `/h/` full read, `limits[:1] == [2]`) | Yes | Pass |
| AC-34 | `::test_a_limited_listing_repairs_a_lagging_marker`, `::test_paging_past_the_end_keeps_the_marker` (`writes == []`) | Yes | Pass |
| AC-35 | `::test_bad_limit_or_before_is_refused` (6 cases, no read) | Yes | Pass |
| AC-36 | `::test_a_malformed_newest_head_is_skipped` | Yes | Pass |
| AC-37 | `test_versions_races.py::TestDuringARename::test_a_limited_listing_matches_the_unlimited_one`, `::test_pinned_versions_are_listed`, `::test_before_from_another_history` | Yes | Pass |

**Security properties demonstrated** (addendum):
- **Marker binding.** `test_a_marker_for_another_list_actor_or_bucket_is_refused`
  asserts `caught.value.reason == "foreign"` and `limits == []`.
- **Refusal before any read.** `test_a_malformed_marker_is_refused_before_any_read`
  asserts `limits == []`.
- **No marker text in the error.** `test_the_refusal_holds_no_marker_text`
  asserts `marker not in repr(...)`.
- **Bucket isolation.** `test_rows_of_another_bucket_never_fill_or_appear`
  asserts `[n for n, _ in rows] == own`.

## Success Measures

| Measure | Target | Observable? | Evidence | Status |
| --- | --- | --- | --- | --- |
| The consumer ships comments on document sharing | Comments live, built on the bounded read | Post-ship | The consumer's release | Post-ship (baseline: not shipped) |
| Rows read for a 20-item page | About 20 on a 10,000-item list, both databases | Partly | DynamoDB: scanned rows ≤ `limit + 2` (`test_a_page_of_a_long_list_scans_n_plus_two_rows`, 300 items). PostgreSQL: a bounded index scan with LIMIT in the plan test. The 10,000-item benchmark times the read but does not count rows | Met by test; not counted in the benchmark (Issue 5) |
| Page latency against list length | Within about 1.5× on 10,000 items vs 20 | Yes | `TestListPagePerformance::test_page_of_a_long_list` asserts it | Met (1.06× DynamoDB, 0.85× PostgreSQL) |
| Document sharing adoption | Grows | Not from the library | The consumer's numbers | Post-ship |

**User experience walk-through:**
- **Main path** (open a thread, show older, poll newer, edit by handle):
  each step exists. The recipe in "Reading a page" walks it.
- **Empty or missing list:** ends as described (AC-8).
- **Foreign or malformed marker:** `ListMarkerError`, mapped to 400 in the
  recipe.
- **`compact()` between pages:** a documented limit (AC-19).

## Remaining Tasks

- [ ] Issue 2: add the page-level `truncated` test.
- [ ] Issue 1: decide the capped version answer (owner's call).
- [ ] Issue 4: correct the stale AC-20 traceability cell and the stale
  Phase 1 note.
- [x] `thoughts/todo/bounded-list-read.md` deleted with its `INDEX.md` row
  (this run).

## Issues Found

### Issue 1: A capped version read answers short again for `get(-x)` and `all(limit)`
**Severity:** Medium (not peer-reachable: only the application writes
`$ver` rows)
**Description:** The Phase 2 fix kept the read bounded. Its capped flag
reaches only `_sync_marker`. After about 1,000 malformed newest heads,
`get(-1)` raises `VersionNotFound` while valid heads exist, and
`all(limit)` returns a short page, which its contract reads as the end.
There is a log line. Two choices: bounded and possibly short, or
complete and unbounded. Neither the plan nor an AC picks one.
**Location:** `actingweb/versions.py:1051`
"return self._newest_heads_bounded(db, partition, count, before)[0]";
`:1152-1154`.
**Recommendation:** raise a distinct error (or set a flag on the listing)
when capped, rather than answering as if at the end. Pin the choice in an
AC.

### Issue 2: AC-28's page half is uncovered
**Severity:** Medium
**Description:** No test asserts `ListPage.truncated is True`. The
traceability row names `test_list_page.py::test_a_capped_page_is_marked_truncated`,
which does not exist. Removing the `truncated` return value would break
nothing.
**Location:** `actingweb/list_core.py` `_page_heads` (the return after the
pass loop).
**Recommendation:** add the test: more than 16 v1 sibling blocks, or a
patched `_PAGE_MAX_PASSES`, asserting `truncated is True` and that a full
page has it false.

### Issue 3: A truncated empty page cannot continue, and the remedy text is wrong
**Severity:** Low
**Description:** With no entries after the pass cap, `older` is `None` and
`newer` echoes the marker passed in. The docstring tells the reader to run
`compact()`/`verify()`, but neither removes another list's v1 rows.
**Location:** `actingweb/list_core.py:3986-3988`.
**Recommendation:** correct the text: the remedy is migrating or deleting
the `{name}-#…` v1 lists. A continuation marker needs a rank, which a
foreign row lacks, so accept the limit.

### Issue 4: Stale plan text
**Severity:** Low
**Description:** The AC-20 traceability cell names
`test_a_build_waiting_on_an_older_transaction_is_named`, folded away on
#194. The Phase 1 note says the cap "reads every head", which Phase 2
replaced.
**Recommendation:** correct both in the plan.

### Issue 5: The benchmark does not count rows
**Severity:** Low
**Description:** The feature asked the benchmark to count rows read. It
times the read; the counts come from integration tests on 300 items
(DynamoDB) and from PostgreSQL plans.
**Recommendation:** accept, or add `counts.scanned` to the DynamoDB
benchmark run.

### Accepted without code (outside voice, Low or documented)
- The bounded version reader ignores a custom backend's continuation. The
  built-in backends return `None`, and the protocol says so.
- A page racing `compact()` can repeat or skip items. This is documented
  (AC-19, the DECISION in the Spec Delta).
- The DynamoDB attribute scan can overshoot its cap by one page
  (≤ `limit + 1` rows).
- A limited listing's marker repair races a take, as the unlimited one
  does, and converges.
- `get(-x)` scales with `x`, which is not a regression.

## Spec Merge

- `thoughts/specs/property-lists.md`: merged. 8 added (PLS-30 to PLS-37),
  2 decisions (PLS-D14, PLS-D15).
- `thoughts/specs/startup-readiness.md`: merged. 2 added (SRD-7, SRD-8).
  SRD-6 was already merged by #194's iteration 17.
- `thoughts/specs/version-history.md`: merged. 4 added (VHS-15 to VHS-18).
  The capped-answer behaviour (Issue 1) is listed under Untested.

## Overall Assessment

The plan is implemented and green on both backends. A page of a 10,000-item
list costs the same as one of 20 items, on both databases. That delivers
the feature's outcome: a consumer can show the latest comments and page
back without reading the whole list. The marker's security properties are
pinned by tests that assert them.

Two Medium findings remain, and neither is reachable by a peer:
- AC-28's page-level `truncated` has no test.
- A capped version read answers short where it should say it was capped.

Both are small. The owner's rule is to fix plan findings inside the plan,
so they belong in an `/iterate_plan` pass before the PR. The Low items
need only text corrections.
