---
status: done
verified: thoughts/verifications/2026-12-02-bounded-list-read-3.md
spec_merged: 2026-12-02
iterations: thoughts/plans/2026-12-02-bounded-list-read.iterations.md
approved: 2026-12-02 by Greger Wedel (owner)
---

# Implementation Plan: A bounded read of a list

**Date:** 2026-12-02
**Feature:** thoughts/features/2026-12-02-bounded-list-read.md
**Research:** thoughts/research/2026-12-02-bounded-list-read.md
**Branch:** release/4.1.0-bounded-list-read, rebased on
`release/4.1.0-version-history` (PR #194), which is rebased on master
(2026-12-02). A readiness commit lands on #194 first (Prerequisite
below); #194 merges; this branch then retargets master.

## Overview

An application reads a v2 list a page at a time: the newest N items, the N
items older than a marker, or the items newer than one. Each page costs about
N rows on both databases, for property lists and attribute lists alike. The
consumer's comments on shared documents (application-private attribute
lists) are the first user. Headline measure: a 20-item page of a
10,000-item list scans about 20 rows on DynamoDB, and on PostgreSQL is an
index scan with a `Limit` and no sort. The same read bounds version
history's listing ("the newest ten versions"). #194's byte-order index
becomes a requirement for every PostgreSQL deployment, in a commit on #194
before it merges. Release: 4.1.0, a minor, together with #194.

## Decisions Made

- **Scope: lean, plus requiring #194's PostgreSQL index** (owner, 2026-12-02).
- **Combined with version history (#194)** (owner, 2026-12-02): one
  byte-order index (#194's revision `b8c9d0e1f2a3`, `ix_properties_name_c`),
  one readiness rule, one gate in `actingweb-check-ready`, and one new
  storage read that both features use.
- **The readiness rework lands on #194 before it merges** (owner,
  2026-12-02, after evaluation; outside voice finding 3). Master never
  documents an exception name or a promise ("upgrades with no step") that
  4.1 then reverses, so a slip of this plan leaves nothing to undo. The
  Prerequisite section lists that commit; it is recorded in #194's
  iterations log (`/iterate_plan` on
  `thoughts/plans/2026-11-26-version-history-and-restore.md`). This plan's
  two phases cover only the new reads, `page()`, the bounded version
  listing and the two backend methods.
- **Marker: the rank plus a digest of the marked item's stored bytes,
  unsigned, bound to the list** (research Decision 1, option B; owner).
  - "Older" excludes the marked rank.
  - "Newer" reads the marked rank inclusively and drops that row only when
    its digest matches, so a reissued rank (delete the newest, then append)
    is returned.
  - Unsigned: an edited rank moves only within the caller's own list.
- **The digest stays unkeyed, and its limits are documented** (owner, after
  evaluation):
  - A marker is as confidential as the item it marks.
  - An identical item appended right after the newest was deleted is missed
    by a "newer" read. Items with an id or a timestamp are not affected.
- **`compact()` between pages is documented, not detected** (owner, after
  evaluation, with a corrected premise). Applications and peers with
  `write` can run `compact()` (`list_core.py:629`, `authenticated_views.py:500`),
  not only operators. The guide lists every path that compacts, and tells an
  application to drop the markers it holds and reload the newest page after
  one.
- **Permission is per list** (Decision 2). Through the authenticated view, a
  caller with `read` on the list gets the whole page, and one without it is
  refused before any read.
- **v1 lists and the old attribute layout are refused** (Decision 3), as
  `items_with_handles` is, each with its own remedy: `migrate_to_v2()` for a
  v1 property list, `convert()` (or any write) for an old-layout attribute
  list. Deprecating v1 is not decided here.
- **The PostgreSQL index is #194's `ix_properties_name_c`, on every row**
  (Decision 4; the owner chose the whole table after evaluation, which is
  #194's shape). Scalar updates touch only `value`, so they stay
  HOT-eligible; the index is about the size of the primary key; and no
  query has to repeat a partial-index predicate. This plan adds no
  migration.
- **The index is always required on PostgreSQL** (owner, 2026-12-02:
  choice A, "always"). #194 required it only with versioning on; this plan
  makes start-up refuse without it in every PostgreSQL deployment. List
  pages are not opt-in, and an unmigrated database would otherwise make them
  silently unbounded. `VersioningStoreNotReady` (unreleased, unused by the
  consumer) becomes `PropertySchemaNotReady(StoreNotReady)`, and is no
  longer a `VersioningNotReady`: the index is not a versioning matter any
  more. #194's guide promise "upgrades with no step" becomes one step on
  PostgreSQL: `alembic upgrade head`. Delivered by the Prerequisite.
- **A sibling storage read; `get_last_in_range` and `get_last_attr_in_range`
  are untouched** (owner, after evaluation, revising Decision 5). The append
  path and the fakes that inject a stale last rank stay as they are.
- **Two new database backend methods, checked at start-up** (owner's
  choice B2, confirmed 2026-12-02). `get_range_page` and
  `get_attr_range_page` join the database backend protocol
  (`db/protocols.py`): the Python contract a database backend implements,
  not the ActingWeb HTTP protocol and not the application API. The built-in
  DynamoDB and PostgreSQL backends get them here; a self-written backend
  without them is refused at start-up with the method named.
  `ATTRIBUTE_LIST_PRIMITIVES` gains the attribute read, and a new
  `PROPERTY_LIST_PRIMITIVES` holds only the property read, so an existing
  backend is refused only for what 4.1 adds; the property tuple also covers
  version history, which reads through the same method. #194's "No new
  protocol method" becomes "two new database backend methods" in Phase 1,
  when the methods exist. `actingweb-check-ready` does not check them: it
  builds the built-in backends, so only `check_ready()` can (AC-21).
- **Version history's listing is bounded** (owner, 2026-12-02: choice C).
  `all(limit=None, before=None)` keeps returning every version when called
  as today. With `limit` (1 to 1,000), it returns up to `limit` versions,
  newest first, reading heads backward through `get_range_page` and
  reading on past malformed or foreign rows until it has `limit` valid
  heads or the history ends (a pass cap of 16, as for list pages).
  `before` is a version id: ids are fixed width, follow take order, are
  never reissued (`next_id_above`) and survive a rename, so the id is a
  stable cursor with none of a list marker's limits. A page with fewer
  than `limit` versions is the end. `get(-x)` counts valid heads, as
  `all()` lists them (today `_head_ids` also counts rows that fail to
  parse), and reads at most `x` of them, in passes of up to 1,000. A
  listing with `before` never repairs the marker; one from the newest
  does, through a bounded read of the newest valid head (`_sync_marker`
  stops reading every id).
- **Always strongly consistent** (Decision 6).
- **Two phases, one PR, a commit per phase** (owner, 2026-12-02), after a
  prerequisite commit on #194.

## What We're NOT Doing

- **An HTTP route with paging**: the consumer needs the Python API only.
- **A signed cursor or a keyed digest**: the owner chose unsigned and an unkeyed digest, with its limits documented.
- **Paging by index (`start=`)**: an index is a count of everything before it.
- **Detecting `compact()`, `clear()` or a re-created list** (option C): that would need stored state, which a 4.0.0 process beside 4.1 does not maintain. Documented instead.
- **Paging v1 lists or the old attribute layout**: refused with each layout's remedy.
- **A per-item permission filter**: no per-item model exists; the documented check is per list.
- **A partial properties index**: every generic property range query would have to repeat its predicate (owner chose the whole table, as #194 built it).
- **Paging version history's item listings** (`properties(prefix)`, `list_elements(prefix)` and the like): they list items, not versions, and no consumer has asked; `get_range_page` makes them additive later.
- **Reworking #194 beyond the readiness rule, its exception and its guide text**: its API takes `limit`/`before` as new keywords with defaults, so nothing else changes shape.
- **Changing `get_last_in_range` / `get_last_attr_in_range`**: they are on every append (owner).
- **A marker for an arbitrary item (`marker_for(handle)`)**: the page ends cover opening a thread, scrolling back and polling. It is additive later if a deep link needs it.
- **A cheaper first `append_once`**: a separate, position-free scan (research, "What this does not deliver").
- **An exact count, pushed updates, a batch read of span bodies**: as the feature document says. Comments do not span.

## What Already Exists

- `db/{dynamodb,postgresql}/{property,attribute}.py`: `get_last_in_range` / `get_last_attr_in_range` are the call-shape models for the new read (backward, `COLLATE "C"`, a loop past rows of another bucket). The new read is a sibling, so they are **models, not reused**.
- #194's `migrations/versions/b8c9d0e1f2a3_properties_name_c_index.py`, `db/postgresql/schema.py` (`ix_properties_name_c`), `db/postgresql/property.py` `name_index_problems()`, `interface/app.py` `_check_versioning_ready` and `VersioningStoreNotReady`, `maintenance/check_ready.py` (`gate("version history", …)`), `tests/integration/test_versions_pg_index.py`: **reused**, and reworked by the Prerequisite on #194: the migration gains `statement_timeout`/`lock_timeout` = 0, the check runs always and compares the definition, the exception and the gate are renamed. This plan's phases change none of them.
- `tests/integration/test_attribute_list_migration.py:218-247`: the `EXPLAIN` test, **copied** for the page queries.
- `actingweb/versions.py` `_History.all()`, `_heads()`, `_resolve()`, `_head_ids()`: **extended** with a bounded path through `get_range_page`; the unbounded path stays for `all()` without arguments and for the limit trimming in `take()`.
- `list_core.py` `_v2_is_rank`, `_V2_RANK_MAX_LEN`, the rank sort, `_resolve_pairs`, `_handle_and_slot`, `_not_v2_error`: **reused unchanged**.
- `property_list_span.value_digest`: the web UI's digest. **Reused** in the marker.
- `interface/property_store.py:416-507`, `interface/authenticated_views.py:350-422`: read pass-throughs, **one line each**.
- `migration_guide.py` `guide_section`: **extended** to name a 4.1 section.
- Harness: `tests/_attribute_parity.py` (`list_class`), `tests/test_authenticated_views.py` (surface tests, `_PROXY_READS`), `tests/test_list_core.py` (`_FROZEN_SURFACE`, `_MOVED`, `MemoryListStorage`, `test_absolute_pins_on_the_core`), `tests/_read_counters.py`, `tests/test_db_protocols.py:187-216`, `tests/test_db_fault_contract.py`, `tests/test_property_list_fault_reads.py`, `tests/test_attribute_list_seams.py:147`.

## Acceptance Criteria

- **AC-1** (main path, step 1) — When an application asks for the newest N
  items of a v2 list, it gets at most N items, in list order, ending with
  the newest.
- **AC-2** (main path, step 1) — A page carries an `older` marker (for its
  first item, passed to `before=`) when it is non-empty, and always a
  `newer` marker (passed to `after=`). (Reworded in plan: usability
  evaluation.)
- **AC-3** (main path, step 2) — `page(n, before=m)` returns the at most N
  items that precede the marked item in list order, none of them from the
  page `m` came from.
- **AC-4** (main path, step 2) — A newest or older page says whether
  anything precedes it (`has_older`); a newer page says whether more follow
  (`has_newer`). A flag the read did not compute is `None`. (Extended in
  plan.)
- **AC-5** (main path, step 3) — `page(n, after=m)` returns at most N items
  that follow the marked item in list order, oldest first. That includes an
  item appended at the marked item's reissued rank after that item was
  deleted, when its bytes differ.
- **AC-6** (main path, step 4) — A page is one range read of at most N + 2
  own rows (the page, the marked row on an inclusive bound, one to set the
  flag), plus one extra range read per foreign sibling list met, plus the
  meta point read (and, on an attribute list without its cleanup marker, the
  old-layout meta read), plus one body read per spanned item when
  `resolve=True`. Rows of a colliding attribute bucket are scanned at most
  a fixed number of times per read before the read returns a continuation
  (AC-28). On DynamoDB the own-row bound is counted as `ScannedCount`.
  On PostgreSQL the plan is an index scan with a `Limit` and no `Sort`. This
  holds whatever the list's length.
- **AC-7** (main path) — AC-1 to AC-6 hold for attribute lists through the
  same method.
- **AC-8** (edge: empty or missing list) — The newest page of an empty or
  missing list is empty, has `has_older` false and a `newer` marker for the
  list's start, and creates nothing.
- **AC-9** (edge: marked item deleted) — Paging older or newer from a marker
  whose item has since been deleted continues from its position, with no
  error and no skipped or repeated item.
- **AC-10** (edge: marker from an earlier request) — A marker string issued
  by one list instance gives the same page on another, and a fixed marker
  string decodes to the same position in every process.
- **AC-11** (edge: foreign or malformed marker) — A marker issued for another
  actor, list, list kind or bucket, or one that is not a well-formed marker,
  is refused with `ListMarkerError` before any read. The message is fixed and
  holds no marker text. A rank edited within the same list is a position,
  not an error.
- **AC-12** (edge: insert behind the marker) — An item inserted into a range
  that has already been read does not appear on later pages in that
  direction. Every original item is still read exactly once. (Records a
  limit.)
- **AC-13** (edge: spanned item) — A spanned item on a page is returned
  whole.
- **AC-14** (edge: body-free page) — With `resolve=False`, a spanned item
  comes back as `UNRESOLVED` with its head fields on its handle, and no body
  row is read.
- **AC-15** (edge: v1 list) — On a v1 property list, `page()` raises the
  v2-only error naming `migrate_to_v2()`.
- **AC-16** (edge: authenticated store) — Through the authenticated view, a
  caller without `read` on the list is refused before any storage read, and
  a caller with it gets the page the owner gets.
- **AC-17** (added in plan: Decision 3) — On an attribute list in the old
  layout, `page()` raises an error naming `convert()`. (Remedy corrected in
  evaluation.)
- **AC-18** (added in plan: Decision 1) — When the marked item was updated in
  place after the marker was issued, a newer page returns it again.
- **AC-19** (added in plan: Decision 1) — After a `compact()` that moved
  ranks between pages, a marker is accepted and pages by the old rank's
  position. A test pins this documented limit.
- **AC-20** (added in plan: owner's choice A; reworded on the rebase and in
  evaluation; delivered by the Prerequisite) — On PostgreSQL, start-up
  refuses with `PropertySchemaNotReady` when `ix_properties_name_c` is
  missing, INVALID (a failed build or one still running), or defined other
  than `(id, name COLLATE "C")`, with versioning on or off. The message
  names `alembic upgrade head`, the revision, "if it is still running, wait
  for it" and the 4.1 guide section.
- **AC-21** (added in plan: owner's choice B2) — Start-up refuses a custom
  property or attribute backend that lacks the paged range read, naming the
  method.
- ~~**AC-22**~~ — dropped: `get_last_*` are untouched (owner, after
  evaluation).
- **AC-23** (added in evaluation: usability) — An identical item appended
  right after the marked newest item was deleted is not returned by a newer
  page. A test pins this documented limit.
- **AC-24** (added in evaluation: usability) — A newer page with nothing new
  is empty and its `newer` marker is the one passed in, so a poll loop keeps
  its position.
- **AC-25** (added in evaluation: security) — A `limit` that is not an
  integer from 1 to 1,000, or both `before` and `after` given, raises
  `ValueError` before any read.
- **AC-26** (added in evaluation: tests) — A store fault during a page (the
  range read, a later pass, a body read) raises `DbError` and returns no
  partial page. Any other exception propagates unchanged.
- **AC-27** (added in evaluation: security) — Rows of another attribute
  bucket under a colliding composite key never appear in a page and do not
  count toward its limit.
- **AC-28** (added in evaluation: outside voice) — When the pass cap or a
  backend read's scan cap stops a page early, `ListPage.truncated` is true;
  a page read to its limit or to the list's end has it false.
- **AC-29** (added in evaluation: outside voice; reworded on the rebase and
  in evaluation; delivered by the Prerequisite) — `actingweb-check-ready`
  reports one "properties" gate, with or without `--versioning`, that fails
  as `check_ready()` does on the index (AC-20). It replaces #194's "version
  history" gate. Backend methods are `check_ready()`'s alone (AC-21).
- **AC-30** (added on the rebase: owner's choice C; reworded in evaluation)
  — `all(limit=N)` on a version history returns the N newest versions,
  newest first, and reads about N head rows (no more than N plus the
  malformed rows among them), never every head.
- **AC-31** (added on the rebase) — `all(limit=N, before=id)` returns the N
  versions older than `id`, newest first, also when the version `id` has
  since been removed.
- **AC-32** (added on the rebase) — `all()` with no arguments returns every
  version, as before. (#194's existing tests.)
- **AC-33** (added on the rebase) — `get(-x)` reads at most `x` heads.
- **AC-34** (added on the rebase; reworded in evaluation) — A limited
  `all()` without `before` repairs a marker that lags the newest head, as
  the unlimited one does, without reading every head. With `before` it
  never touches the marker, also past the end of the history.
- **AC-35** (added on the rebase) — A `limit` that is not an integer from 1 to
  1,000, or a malformed `before`, raises `ValueError` before any read.
- **AC-36** (added in evaluation: tests) — A malformed row among the newest
  heads is skipped: `all(limit=1)` returns the newest valid version, and
  `get(-1)` resolves to it.
- **AC-37** (added in evaluation: tests) — During a pending rename, a limited
  `all()` returns what the unlimited one returns, cut to `limit`. Pinned
  versions are listed like any other. A `before` id from another item's
  history pages from that position in this one (ids are positions in
  take order); documented.
- **AC-38** (added in iteration 1: verification 2026-12-02, Issue 1) — When
  a bounded version read (`all(limit=)`, `get(-x)`) meets a run of malformed
  head rows longer than it covers, it raises `VersionHeadsUnreadable`
  rather than answer short, reads no further, and the marker is kept.

## Traceability

| AC | Phase | Test | Status |
| --- | --- | --- | --- |
| AC-1 | 2 | `tests/test_list_page.py::test_newest_page_is_the_last_n_in_order` | Passing |
| AC-2 | 2 | `tests/test_list_page.py::test_a_page_carries_older_and_newer_markers` | Passing |
| AC-3 | 2 | `tests/test_list_page.py::test_before_returns_the_preceding_items_without_overlap` | Passing |
| AC-4 | 2 | `tests/test_list_page.py::test_has_older_at_the_start_and_at_n_and_n_plus_one`, `::test_has_newer_on_a_full_after_page`, `::test_uncomputed_flags_are_none` | Passing |
| AC-5 | 2 | `tests/test_list_page.py::test_after_returns_the_following_items_oldest_first`, `::test_after_returns_an_append_at_a_reissued_rank` (asserts the rank is reissued), `::test_an_unchanged_marked_item_is_not_repeated` | Passing |
| AC-6 | 1, 2 | `tests/integration/test_db_range_page.py::test_scanned_rows_are_bounded_on_dynamodb`, `::test_the_page_plans_are_bounded_index_scans_on_postgresql`; `tests/test_list_core.py::test_page_pins_on_the_core`; `tests/integration/test_list_page_backends.py::test_a_page_of_a_long_list_scans_n_plus_two_rows` | Passing |
| AC-7 | 1, 2 | `tests/test_list_page.py` under `list_class`; `tests/integration/test_attribute_list_primitives.py::test_attr_range_page` (double and backend) | Passing |
| AC-8 | 2 | `tests/test_list_page.py::test_an_empty_or_missing_list_pages_empty_and_creates_nothing` | Passing |
| AC-9 | 2 | `tests/test_list_page.py::test_paging_from_a_deleted_marked_item` | Passing |
| AC-10 | 2 | `tests/test_list_page.py::test_a_marker_string_works_on_a_new_instance`, `::test_the_golden_marker` | Passing |
| AC-11 | 2 | `tests/test_list_page.py::test_a_marker_for_another_list_actor_or_bucket_is_refused`, `::test_a_marker_for_the_other_list_kind_is_refused` (`property_only`, explicit classes), `::test_a_malformed_marker_is_refused_before_any_read` (parametrised), `::test_the_refusal_holds_no_marker_text` | Passing |
| AC-12 | 2 | `tests/test_list_page.py::test_an_insert_into_a_read_range_is_not_returned` (both directions) | Passing |
| AC-13 | 2 | `tests/test_list_page.py::test_a_spanned_item_is_returned_whole` | Passing |
| AC-14 | 2 | `tests/test_list_page.py::test_a_body_free_page_reads_no_body_row` (`RecordingDb`) | Passing |
| AC-15 | 2 | `tests/test_list_page.py::test_a_v1_list_is_refused_naming_migrate` (`property_only`) | Passing |
| AC-16 | 2 | `tests/test_authenticated_views.py::test_page_needs_read_and_reads_nothing_when_denied`; surface and `_PROXY_READS` tests | Passing |
| AC-17 | 2 | `tests/test_attribute_list.py::test_an_old_layout_list_refuses_a_page_naming_convert` | Passing |
| AC-18 | 2 | `tests/test_list_page.py::test_an_updated_marked_item_returns_on_after` | Passing |
| AC-19 | 2 | `tests/test_list_page.py::test_compact_between_pages_is_not_detected` (precondition: ranks moved) | Passing |
| AC-20 | Prerequisite (#194) | `tests/integration/test_versions_pg_index.py`: `::test_start_without_versioning_ignores_the_index` inverted to `::test_start_without_versioning_is_refused_without_the_index`; `::test_start_is_refused_without_the_index` and `::test_an_invalid_index_is_refused` with `PropertySchemaNotReady` (`:132` no longer asserts `VersioningNotReady`); `::test_an_index_with_another_definition_is_refused`; (#194 folded "a build waiting on an older transaction" into the INVALID message; `::test_an_invalid_index_is_refused` covers it) | Passing (#194) |
| AC-21 | 1 | `tests/test_attribute_list_seams.py::test_a_backend_without_the_list_primitives_is_refused_by_name` (extended); `::test_a_property_backend_without_the_page_read_is_refused` | Passing |
| AC-23 | 2 | `tests/test_list_page.py::test_an_identical_reappend_is_not_returned` | Passing |
| AC-24 | 2 | `tests/test_list_page.py::test_an_empty_after_page_keeps_the_position` | Passing |
| AC-25 | 2 | `tests/test_list_page.py::test_limit_and_both_markers_are_refused` (parametrised: 0, 1001, `True`, `2.0`) | Passing |
| AC-26 | 1, 2 | `tests/test_db_fault_contract.py` (the two new reads); `tests/test_property_list_fault_reads.py::test_page_raises`, `::test_a_fault_on_a_later_pass_or_a_body_read` | Passing |
| AC-27 | 1, 2 | `tests/integration/test_db_range_page.py::test_rows_of_another_bucket_never_fill_or_appear`; `tests/integration/test_list_page_backends.py::test_an_attribute_page_skips_a_colliding_bucket` | Passing |
| AC-28 | 2 | `tests/test_list_page.py::test_a_capped_page_is_marked_truncated`; `tests/integration/test_db_range_page.py::test_a_colliding_bucket_run_returns_a_continuation` | Passing |
| AC-29 | Prerequisite (#194) | `tests/test_check_ready_command.py::test_the_properties_gate`; `tests/integration/test_versions_pg_index.py::test_check_ready_reports_the_index_gate` (`:170-174` inverted: the gate is reported with `--versioning` off) | Passing (#194) |
| AC-30 | 1 | `tests/test_versions_store.py::test_a_limited_listing_is_the_newest_n`; `tests/test_versions_store.py::TestCost::test_a_limited_listing_reads_n_heads` (`count_dynamodb_operations`, rows scanned ≤ N on a 60-version history (`counts.scanned`)) | Passing |
| AC-31 | 1 | `tests/test_versions_store.py::test_before_pages_older_versions`, `::test_before_a_removed_version` | Passing |
| AC-32 | 1 | #194's `tests/test_versions_store.py` listing tests, unchanged | Passing |
| AC-33 | 1 | `tests/test_versions_store.py::test_get_minus_x_reads_x_heads` (patches the backend class: `get_range` gets no call with a head prefix, `get_range_page` gets `limit=x`; the pattern of `test_a_limited_take_reads_no_body_row`, `:1320-1332`) | Passing |
| AC-34 | 1 | `tests/test_versions_store.py::test_a_limited_listing_repairs_a_lagging_marker` (asserts no unbounded head read, as AC-33), `::test_paging_past_the_end_keeps_the_marker` | Passing |
| AC-35 | 1 | `tests/test_versions_store.py::test_bad_limit_or_before_is_refused` (parametrised) | Passing |
| AC-36 | 1 | `tests/test_versions_store.py::test_a_malformed_newest_head_is_skipped` (`limit=1` and `get(-1)`) | Passing |
| AC-37 | 1 | `tests/test_versions_races.py::TestDuringARename::test_a_limited_listing_matches_the_unlimited_one`; `tests/test_versions_store.py::test_pinned_versions_are_listed`, `::test_before_from_another_history` | Passing |
| AC-38 | iteration 1 | `tests/test_versions_store.py::TestBoundedListing::test_past_the_cap_the_read_stays_bounded_and_keeps_the_marker` | Passing |

## Spec Delta

### `thoughts/specs/property-lists.md`

- **ADDED** (Reads) — `page(limit)` on a v2 list returns at most `limit`
  items ending with the newest, in list order, with an `older` marker when
  non-empty, a `newer` marker always, and `has_older`. (AC-1, AC-2, AC-4)
- **ADDED** (Reads) — `page(limit, before=m)` returns the items preceding the
  marked item. `page(limit, after=m)` returns those following it, oldest
  first, including an item at a reissued rank whose bytes differ, and the
  marked item again when it was updated in place. An empty newer page
  returns the marker it was given. (AC-3, AC-5, AC-18, AC-24)
- **ADDED** (Reads) — A page is one range read of at most `limit + 2` own
  rows, plus one per foreign sibling, the meta read(s) and the body reads of
  spanned items. It is always strongly consistent, on both backends and both
  list kinds. (AC-6, AC-7)
- **ADDED** (Reads) — A foreign or malformed marker raises `ListMarkerError`
  with a fixed message, and an out-of-range `limit` raises `ValueError`,
  both before any read. (AC-11, AC-25)
- **ADDED** (Reads) — A page on a v1 list raises the v2-only error naming
  `migrate_to_v2()`; on an old-layout attribute list, one naming
  `convert()`. (AC-15, AC-17)
- **ADDED** (Reads) — With `resolve=False`, spanned items are `UNRESOLVED`
  with head fields, and no body is read. (AC-14)
- **ADDED** (Faults) — A store fault during a page raises `DbError` with no
  partial page. (AC-26)
- **ADDED** (Reads) — A page stopped early by a pass or scan cap has
  `truncated` true; markers are taken from the entries returned. (AC-28)
- **DECISION** — A marker is a position, not an item identity. It is
  unsigned, carries an unkeyed digest of the marked item (as confidential as
  the item), and is not invalidated by `compact()`, `clear()` or a re-created
  list. Ranks and handles stay "never persist or transmit"; only markers
  cross requests.
- **DECISION** — The authenticated view checks `read` per list for a page,
  as for every other list read.

### `thoughts/specs/startup-readiness.md`

- **MODIFIED SRD-6** (lands with the Prerequisite; merged by #194's
  iteration, not by this plan) — "With versioning on, `check_ready()` refuses a
  PostgreSQL store lacking the `properties` name index (missing or INVALID),
  with `VersioningStoreNotReady` (a `VersioningNotReady`); with it off
  nothing is read." → "On PostgreSQL, `check_ready()` refuses a store whose
  `properties` name index is missing, INVALID (failed or still running) or
  defined otherwise, with
  `PropertySchemaNotReady`, whether versioning is on or off." (AC-20)
- **ADDED** — `check_ready()` refuses a property or attribute backend that
  lacks `get_range_page` / `get_attr_range_page`, naming the method. (AC-21)
- **ADDED** (lands with the Prerequisite) — `actingweb-check-ready` reports
  one "properties" gate for the index, with or without `--versioning`.
  (AC-29)

### `thoughts/specs/version-history.md`

- **ADDED** — `all(limit=N, before=id)` returns at most N versions newest
  first, older than `id` when given (also a removed one), reading at most N
  heads; `all()` without arguments is unchanged. (AC-30 to AC-32)
- **ADDED** — `get(-x)` reads at most `x` heads. (AC-33)
- **ADDED** — A limited listing from the newest repairs a lagging marker as
  an unlimited one does; one with `before` never touches it. (AC-34)
- **ADDED** — Malformed head rows are skipped by a limited listing and by
  `get(-x)`, which counts valid heads. (AC-36)

## Prerequisite: the readiness commit on #194

One commit on `release/4.1.0-version-history`, recorded in #194's
iterations log, before #194 merges. AC-20 and AC-29.

### Changes

- `actingweb/db/postgresql/migrations/versions/b8c9d0e1f2a3_properties_name_c_index.py`:
  inside `autocommit_block()`, `SET statement_timeout = 0` and `SET
  lock_timeout = 0` before the drop and the build, so a role or database
  default (common on managed PostgreSQL) cannot cancel the build and leave
  an INVALID index on every re-run. The docstring drops "requires it only
  with versioning on".
- `actingweb/db/postgresql/schema.py`: the index comment, likewise.
- `actingweb/db/postgresql/property.py` `name_index_problems()`: also
  compares `pg_get_indexdef()` with `(id, name COLLATE "C")` and reports
  an index with that name but another definition. An INVALID index gets
  one message for a failed build and a running one: "if `alembic upgrade
  head` is still running, wait for it; otherwise run it again". A
  `CREATE INDEX CONCURRENTLY` that waits for older transactions holds no
  lock on the index, so a lock check cannot tell the two apart.
- `actingweb/interface/app.py`:
  - `_check_versioning_ready` becomes `_check_property_store_ready` and runs
    whether versioning is on or off.
  - `VersioningStoreNotReady(StoreNotReady, VersioningNotReady)` becomes
    `PropertySchemaNotReady(StoreNotReady)`, exported from
    `actingweb/interface/__init__.py` (import and `__all__`, beside
    `AttributeSchemaNotReady`) and listed in the `StoreNotReady` docstring.
  - The `check_ready()` docstring (`app.py:1930-1935`) states the rule for
    every PostgreSQL deployment.
- `actingweb/maintenance/check_ready.py`: `_versioning_problems` and the
  "version history" gate become a "properties" gate, always reported. The
  module docstring (`:22-23`), the assumptions line (`:255`) and the
  `--versioning` help (`:387-389`) say the flag no longer selects a gate.
- Docs: `docs/migration/v4.1.rst` ("Start here" `:13-21`: PostgreSQL
  deployments run `alembic upgrade head` to completion before deploying 4.1,
  and start-up is refused until the build finishes; "Turning versioning on"
  `:35-40` drops its own index step and the `VersioningNotReady` wording),
  `docs/reference/database-backends.rst:531-536`,
  `docs/guides/postgresql-migration.rst:128-133`,
  `docs/guides/version-history.rst:36-38`, `CHANGELOG.rst:56-58` (a
  **Behavior change:** under `CHANGED`).
- `thoughts/specs/startup-readiness.md` SRD-6 and #194's plan, through its
  iterations log.

### New Tests (written first)

- `tests/integration/test_versions_pg_index.py`: the inversions and new
  tests in the AC-20 and AC-29 rows; the module docstring (`:2`, "only
  with versioning on"); a build cancelled by a role's `statement_timeout`
  before the fix, completed after it.
- `tests/test_versions_config.py:74-77` (the probe skipped with versioning
  off) inverted; `:166` patches `_check_property_store_ready`.
- `tests/test_check_ready_command.py::test_the_properties_gate`.

### Failure Scenarios

- **A role with `statement_timeout`**: the build was cancelled on every re-run. Handled by the `SET`s; covered by the role test.
- **Autoscaled 4.1 instances during a long build**: all refuse until it finishes. The guide says so and to migrate first; the message says to wait.
- **An index created by hand under the same name**: refused, naming its definition.

### Verification

- [ ] #194's `b8c9d0e1f2a3` on a populated local PostgreSQL with a role `statement_timeout`, then `downgrade -1` and `upgrade head` again
- [ ] The full tier, then push to #194 (CI is its Full tier per the open-PR rule)

### Implementation Status: Complete

Landed on #194 as 204f658 and 642a93f (merged f5f8e09), recorded in its
iterations log entries 17-19 and verified in
`thoughts/verifications/2026-12-02-version-history-and-restore-4.md`. That
verification's fixes went further than this section: the index is checked
by its catalog shape, and each refusal names a fix that works at head.

---

## Phase 1: A paged range read on every store, and a bounded version listing

### Changes

- `actingweb/db/protocols.py`:
  - `DbPropertyProtocol.get_range_page(actor_id, lower, upper, *, limit,
    reverse=False, exclusive_start=None) -> tuple[list[tuple[str, str]],
    str | None]`: rows and a continuation, which the property reads always
    return as `None`; one shape for both reads (evaluation). It
    returns rows named in `[lower, upper]`, past `exclusive_start` in the
    read direction, in byte order (descending when `reverse`), at most
    `limit`, always strongly consistent. `lower > upper` or `limit < 1`
    returns `[]`. Faults raise `DbError`.
  - `DbAttributeProtocol.get_attr_range_page(actor_id, bucket, lower, upper,
    *, limit, reverse=False, exclusive_start=None)`: the same shape, for the
    bucket's own rows. Rows of another bucket are dropped before they count
    toward `limit` (AC-27).
  - `ATTRIBUTE_LIST_PRIMITIVES` gains `get_attr_range_page`, and
    `PROPERTY_LIST_PRIMITIVES = ("get_range_page",)` is new.
- `actingweb/db/dynamodb/property.py`: `Property.query(actor_id,
  range_key_condition=between, scan_index_forward=not reverse, limit=limit,
  page_size=limit, last_evaluated_key=…, consistent_read=True)`.
  `exclusive_start` becomes the `ExclusiveStartKey`.
- `actingweb/db/dynamodb/attribute.py`: the same over `bucket_name`, with
  `page_size=limit`, the `item.bucket` filter, an explicit stop at `limit`
  own rows, and a scan cap (`10 × limit` rows): past it the read returns
  what it has plus the last name scanned as a continuation, which the core
  counts against its pass cap. The protocol returns `(rows, continuation)`;
  the property reads always return a `None` continuation. An
  `exclusive_start` outside `[lower, upper]` is a contract violation the
  core never makes; both backends return `[]` for it (tested).
- `actingweb/db/postgresql/property.py` and `attribute.py`: `WHERE id = %s
  [AND bucket = %s AND starts_with(name, 'list:')] AND name COLLATE "C" >= %s
  AND name COLLATE "C" <= %s [AND name COLLATE "C" {>|<} %s] ORDER BY name
  COLLATE "C" {ASC|DESC} LIMIT %s`. The SQL lives in module constants that
  the `EXPLAIN` test imports.
- No migration and no schema change: the Prerequisite made #194's index
  required.
- `actingweb/interface/app.py` `_check_property_store_ready` (from the
  Prerequisite) also checks `PROPERTY_LIST_PRIMITIVES` on every database.
  The shared primitives refusal (`app.py:2252-2256`) says the backend
  lacks the methods lists "are stored and read through" (AC-21).
- `actingweb/versions.py`:
  - One bounded head reader: reads heads backward through `get_range_page`
    from the newest or from `exclusive_start` = the head name of `before`,
    skipping malformed rows, until it has the count asked for or the range
    ends (pass cap 16).
  - `_History.all(limit=None, before=None)` uses it and returns newest
    first; without arguments it is unchanged.
  - `_resolve(-x)` uses it for `x` heads (in passes of up to 1,000).
  - `_sync_marker` reads the newest valid head through it instead of every
    id; `_trim` and the rename paths keep their full reads.
  - The marker repair runs only for a listing without `before` (AC-34).
  - The protocol docstring (`versions.py:25`) adds `get_range_page`; the
    `__iter__` docstring says it stays a full listing.
- Docs:
  - `docs/migration/v4.1.rst`: "No new protocol method" (`:88`) becomes "two
    new database backend methods", with their signature and semantics and
    that `check_ready()` refuses a backend without them.
  - `docs/guides/version-history.rst`: `all(limit=, before=)` with a paging
    example, the take-order note for `timestamp=`, and `before` from
    another history.
  - `CHANGELOG.rst` `Unreleased`, in this phase's commit: `ADDED`
    `all(limit=, before=)` (#194's entry extended); `CHANGED`, **Behavior
    change:** a custom database backend without the two methods is refused
    at start-up.
- `actingweb/migration_guide.py`: `guide_section(title, release="4.0")`
  names a section of `docs/migration/v4.1.rst` when `release="4.1"`.
  `tests/test_migration_guide.py` checks both guides.
- #194's `docs/migration/v4.1.rst` and its `docs/migration/index.rst` row
  exist; the refusals name its sections.
- Test doubles gain the new read and record it:
  - `MemoryListStorage` (`tests/test_list_core.py:41`, tallied in `calls`)
  - `FakePropertyDb` (`tests/test_property_list_integrity.py:34`)
  - `RecordingDb` (`tests/test_property_list_spans.py:44`)
  - `MemoryDbAttribute` (`tests/mcp_token_double.py:125`)
  - `PropertyBackedAttributeDb` (`tests/_attribute_parity.py:39`)
  - `FaultingReadDb` (`tests/test_property_list_fault_reads.py:37`)
  - the doubles in `tests/test_property_list_append_once.py`,
    `tests/test_v1_maintenance_scoped_reads.py` and
    `tests/test_v2_consistent_read.py`, or a recorded reason each is never
    reached by `check_ready()` or a page (every `def get_range` in `tests/`)
- `tests/_read_counters.py`: `count_dynamodb_operations` also records
  `counts["Query.ScannedCount"]`. Operation counts are unchanged.

### New Tests (written first)

- `tests/integration/test_db_range_page.py` (`xdist_group`; one
  module-scoped 5,000-row fixture):
  - `::test_page_is_ordered_limited_and_resumes` — both backends, both
    directions, `exclusive_start`, `lower > upper`, `limit ≤ 0`, a >1 MB page.
  - `::test_scanned_rows_are_bounded_on_dynamodb` — AC-6: `Query ≥ 1` and
    `1 ≤ ScannedCount ≤ 20` for `limit=20`, counted after the seed.
  - `::test_the_page_plans_are_bounded_index_scans_on_postgresql` — AC-6:
    the module constants are prepared with a parameterised `LIMIT` under
    `force_generic_plan`, for properties and attributes, ascending and
    descending. Many actors are seeded with about 20 scalar rows each plus
    one actor with 5,000 list rows, then `ANALYZE` runs. The test asserts an
    Index Scan or Index Scan Backward on the index, a `Limit`, and no
    `Sort`.
  - `::test_rows_of_another_bucket_never_fill_or_appear` — AC-27.
- `tests/integration/test_attribute_list_primitives.py::test_attr_range_page` — the double against the backend.
- `tests/integration/test_versions_pg_index.py::test_each_version_read_shape_uses_the_index` — a "head page" entry in `_QUERIES` (descending, `<` cursor, `LIMIT`) taken from the module constants.
- `tests/test_versions_store.py` and `tests/test_versions_races.py` — AC-30 to AC-37 (listed in Traceability).
- `tests/test_attribute_list_seams.py` — AC-21, the existing refusal test extended, plus the property one.
- `tests/test_db_protocols.py` — signature entries for both reads, and the reverse check (every `*_LIST_PRIMITIVES` entry is listed).
- `tests/test_db_fault_contract.py` — both reads raise `DbError` on a fault (AC-26).
- Existing `get_last_in_range` tests run unchanged.

### Failure Scenarios

- **DynamoDB page read**: the iterator crosses pages and issues extra Queries. Handled by `limit=` with `page_size=`; covered by the `ScannedCount` test.
- **DynamoDB attribute read**: a colliding bucket fills the page. Handled by the filter before counting; covered by AC-27.
- **PostgreSQL generic plan**: it picks the primary key and a sort. Covered by the generic-plan `EXPLAIN` test on realistic data.
- **A listing paged while a take or a removal runs**: a removed version's id still pages from its position (AC-31). A new version's id is above every version stored when it was taken; if the newest was removed and a host's clock is behind, it can sort below an id already passed and appear on an older page. Documented.
- **Malformed head rows**: a page of raw rows holds fewer valid heads; the reader reads on (AC-36).
- **A 1,000-head page over 1 MB** (heads carry up to 4 KB inline): `get_range_page` loops over `LastEvaluatedKey`; covered by its >1 MB protocol test.
- **A custom backend**: it lacks the read. A start-up refusal names the method (AC-21).

### Verification

- [ ] The full tier (Phase 1's tests are integration tests the fast tier skips), on both backends
- [ ] `poetry run python tests/integration/verify_groups.py`

### Implementation Status: Complete

**Notes (2026-12-02):**
- `count_dynamodb_operations` returns an `OperationCounts` whose `scanned`
  attribute sums the Queries' `ScannedCount`; kept out of the mapping so the
  exact-dict cost asserts (`TestCost::test_take_cost_per_kind`) are unchanged.
- Test doubles: only `MemoryDbAttribute` (`tests/mcp_token_double.py`) and
  `PropertyBackedAttributeDb` needed the paged read (the start-up check and
  the AC-7 contract test reach them). The other doubles the plan listed are
  reached by no Phase 1 path; the fast tier is green without them, so they
  gain the method in Phase 2 only where `page()` reaches them. Shared helper:
  `tests/_range_page.py`.
- `guide_section(title, release=...)`: 4.0 pointers keep their wording
  byte-for-byte; 4.1 pointers say "the 4.1 migration guide". The guide test
  checks each quoted title against its release's guide, and no module
  spells a guide URL or path itself.
- The bounded head reader skips malformed heads and keeps reading, at most
  `HEAD_PAGE_PASSES` (16) extra page reads past the needed ones, then logs.
- Outside voice on the Phase 1 commit (codex and a fresh-context reviewer),
  dispositions, fixed in the Phase 2 commit:
  - Medium: past the pass cap `_newest_heads` answered short, so `get(-1)`
    could miss and `_sync_marker` could delete a marker that still had
    heads. Fixed first by reading every head past the cap (superseded in
    Phase 2: unbounded; then iteration 1: `VersionHeadsUnreadable`);
    regression test `TestBoundedListing::test_a_run_of_malformed_heads_past_the_cap_hides_nothing`
    (fails without the fallback).
  - Medium: the start-up check passed when the property backend could not
    be resolved. Fixed: an unresolvable backend lacks every method and is
    refused (`test_a_property_backend_without_the_page_read_is_refused`).
  - Unverified, fixed: the PostgreSQL non-list attribute page edited the
    SQL text; it is now its own constant (`RANGE_PAGE_SQL_ANY`), covered by
    `test_db_range_page.py::test_attr_page_of_non_list_names`.
  - Low, accepted: malformed newest heads are skipped by the bounded reads
    (AC-36) while `_trim`/`rename` count matching ids; a DynamoDB attribute
    page capped exactly on the range's last row returns a continuation
    that reads empty (the contract allows it); `before=` takes an id from
    another history (AC-37, documented).

---

## Phase 2: `page()` with markers, through the wrappers, and its docs

### Changes

- `actingweb/list_core.py`:
  - `ListStorage.get_range_page(lower, upper, *, limit, reverse=False,
    exclusive_start=None)` and `ListStorage.marker_scope -> str`. The
    property adapter gives `"property"` plus the actor id; the attribute
    adapter gives `"attribute"` plus the actor id plus the bucket. They are
    JSON-encoded, so `a:b`/`c` cannot collide with `a`/`b:c`.
  - `ListCore.page(limit, *, before=None, after=None, resolve=True) ->
    ListPage`:
    - It validates `limit` (an `int`, not a `bool`, 1-1,000) and the marker
      before any read (AC-25, AC-11).
    - `if not self._is_v2(): raise self._not_v2_error("page")` (AC-15,
      AC-17).
    - **Newest**: backward from the item range's upper bound.
    - **Older**: backward from the marker's rank, excluding the row there.
    - **Newer**: forward from the marker's rank, inclusive, dropping that
      row only when its digest matches.
    - It asks for `limit + 2` rows.
    - It resumes with `exclusive_start` = the last name seen. On a foreign
      row (`list:{name}-#…` whose suffix is not a rank: a v1 sibling), it
      jumps past that sibling's whole name block with one recomputed bound.
      Passes are capped at 16; past the cap, or on a backend continuation
      past it, it returns the page so far with `truncated=True` (never
      loops).
    - It sorts into list order. `resolve=True` resolves bodies with
      `_resolve_pairs`; `resolve=False` builds slots with
      `_handle_and_slot`. Markers come from the entries left after
      resolution, so an item deleted between its head and body read is
      neither returned nor marked; the page can be short, and the guide says
      so.
    - A fault raises `DbError` with no partial page (AC-26).
    - It reads the meta row through the existing path, so a missing list
      pages empty and creates nothing (AC-8), and a same-named scalar raises
      `ListNameTakenError` as other reads do.
  - `ListPage`, a frozen dataclass:
    - `entries: tuple[tuple[ListItemHandle, Any], ...]` (the
      `items_with_handles` shape), plus an `items` property;
    - `older: str | None` (pass to `before=`);
    - `newer: str` (pass to `after=`; on an empty newer page, the marker
      passed in; on an empty list, a start-of-list marker);
    - `has_older: bool | None`, `has_newer: bool | None`;
    - `truncated: bool` (AC-28).
  - **Marker wire format**: `"m1." + base64url(json)`, at most 600 ASCII
    characters, with exactly the keys `{"s", "r", "d"}`, all strings:
    - `s`: the first 16 bytes of SHA-256 over the JSON of `[marker_scope,
      list name]`, in hex;
    - `r`: the rank, or `""` for the start of the list;
    - `d`: `value_digest(raw)`, or `""` for the start of the list.

    Decoding checks the length and prefix first. Then it checks the rank
    with `_v2_is_rank` and `_V2_RANK_MAX_LEN`, and then `s`. A
    `ValueError`, `UnicodeDecodeError` or `RecursionError` becomes
    `ListMarkerError(ValueError)`, with `reason` set to `"malformed"` or
    `"foreign"` and fixed text: "marker is malformed" / "marker was issued
    for another list; read page(limit) again".
  - The `ListItemHandle` docstring says markers are the form that crosses
    requests; ranks and handles do not.
- `actingweb/attribute_list.py`: `_not_v2_error` on the old layout names
  `convert()` (or any write) as the remedy.
- `actingweb/property_list.py` `__all__`, `actingweb/__init__.py`:
  `ListPage`, `ListMarkerError`. `tests/test_list_core.py` `_MOVED` and the
  lazy-export test gain both.
- `actingweb/interface/property_store.py`: the `NotifyingListProperty.page`
  pass-through.
- `actingweb/interface/authenticated_views.py`: the
  `_PermissionEnforcingListView.page` pass-through; `page` joins
  `_PROXY_READS`.
- Docs:
  - `docs/guides/property-lists.rst`:
    - A "Reading a page" section covers:
      - the three calls and which marker goes where;
      - newest-last, and "newest" meaning storage order;
      - what a marker is and is not (a position; as confidential as the
        item; never a rank or a handle);
      - the identical re-append and the updated marked item (dedupe by your
        own id);
      - every path that moves or resets ranks (`compact()` by the
        application, a peer with `write`, `--repair`; `clear()`;
        `delete()` and re-create; a replica baseline rebuild), and
        dropping markers after one;
      - consistency;
      - cost (the AC-6 terms, and read capacity following the bytes of the
        heads).
    - A worked attribute-list recipe: open a thread, show older until
      `has_older` is false, a poll loop that keeps `newer` across empty
      pages (a newer page shows appends only; edits and deletes of items
      already shown need the visible window re-read), `ListMarkerError` mapped to 400, and a page handle used to edit
      or delete.
    - "Common Operations" gains `page()`, and `slice()`'s "efficient range
      load" is corrected.
  - `docs/sdk/developer-api.rst:76-80`, `docs/sdk/authenticated-views.rst:184-187`,
    `docs/sdk/attributes-buckets.rst` (with a pointer to the recipe), the
    primitive count at `attributes-buckets.rst:318`, and
    `docs/contributing/architecture.rst:461-475`.
  - `docs/migration/v4.1.rst`: `page()` on lists.
  - `CHANGELOG.rst` `Unreleased`:
    - `ADDED`: page reads.

- `tests/performance/test_backend_performance.py`: a 10,000-item fixture,
  and `page(20)` beside `to_list()`.

### New Tests (written first)

- `tests/test_list_page.py`, under `list_class` (AC-7):
  - every test named in Traceability for AC-1 to AC-5, AC-8 to AC-15,
    AC-18, AC-19 and AC-23 to AC-25;
  - `::test_a_run_of_foreign_rows_longer_than_the_page` — a 50-item v1
    `foo-#bar`, `limit=5`, all three directions; it terminates, and the
    rows read stay within the AC-6 bound;
  - `::test_ranks_at_the_range_edges`;
  - `::test_the_golden_marker` — a literal `m1.…` string encodes and
    decodes to exactly that.
- `tests/test_list_core.py::test_page_pins_on_the_core` — `get_range == 0`
  and `get_prefix == 0`; `get_range_page ≥ 1` with the requested limits
  summing to ≤ `limit + 2` when there are no foreign rows. `page` joins
  `_FROZEN_SURFACE` and the call-parity `_OPS`.
- `tests/integration/test_list_page_backends.py` (`xdist_group`):
  - `::test_a_page_of_a_long_list_scans_n_plus_two_rows`
  - `::test_newest_before_after_on_both_backends`
  - `::test_an_attribute_page_skips_a_colliding_bucket`
- `tests/test_authenticated_views.py::test_page_needs_read_and_reads_nothing_when_denied` (AC-16).
- `tests/test_attribute_list.py::test_an_old_layout_list_refuses_a_page_naming_convert` (AC-17).
- `tests/test_property_list_fault_reads.py::test_page_raises`, `::test_a_fault_on_a_later_pass_or_a_body_read` (AC-26).

### Failure Scenarios

- **A browser-supplied marker**: oversized, deeply nested or foreign. Refused before any read with a fixed message (AC-11); covered by the parametrised test.
- **A browser-supplied `limit`**: asks for the whole list. Refused above 1,000 (AC-25).
- **A long v1 sibling inside the range**: unbounded passes. Prevented by the jump and the pass cap; covered by the foreign-run test.
- **Newest item deleted and re-appended**: a newer poll misses or repeats. A differing item is returned (AC-5); an identical one is a documented miss (AC-23); the marked item is not repeated (`::test_an_unchanged_marked_item_is_not_repeated`).
- **An empty poll**: the app loses its position. `newer` echoes the input (AC-24).
- **`compact()` between pages**: silent repeats or skips. Documented and pinned (AC-19).
- **A fault mid-page**: a partial page. `DbError`, nothing returned (AC-26).

### Verification

- [ ] The fast tier, verbatim, then the full tier before the PR (both backends, `verify_groups.py`, docs build)
- [ ] The benchmark alone, `-m benchmark`, on both backends: a page of 20 on 10,000 items within about 1.5× of a page on 20 items

### Implementation Status: Complete

**Notes (2026-12-02):**
- `page()` asks for `limit + 1` rows on a newest or older page and
  `limit + 2` on a newer page (the marked row may be dropped); the pin test
  asserts the sum is at most `limit + 2`.
- A foreign (v1 sibling) row is skipped with one recomputed bound: backward
  below `{prefix}{base}-`, forward past `{prefix}{base}-\U0010ffff`.
- An empty older page returns the marker passed in as its `newer`; a newest
  or older page leaves `has_newer` `None`, a newer page `has_older` `None`.
- The fault tests (AC-26) and the AC-16/AC-17 tests were written after
  `page()`; they were seen passing, not red (the fault path and the
  wrappers' delegation exist by construction). `test_list_page.py` was red
  on a stub first (101 failures on `NotImplementedError`).
- Test doubles gaining the paged read: `FakePropertyDb` (recording
  `page_limits`), `FaultingReadDb`, `TalliedPropertyDb`,
  `MemoryListStorage`. The other doubles the plan listed are reached by no
  path; the unit suite is green without them.
- New xdist group `list_page` (documented).
- Benchmark (`-m benchmark`, alone): `page(20)` on 10,000 items vs on 20
  items: DynamoDB 1.23 ms vs 1.16 ms, PostgreSQL 0.50 ms vs 0.59 ms;
  `to_list()` on 10,000 items 150 ms and 22 ms.
- Outside voice on the Phase 2 diff (codex and a fresh-context reviewer),
  dispositions:
  - High (codex), fixed: the Phase 1 follow-up fell back to reading every
    head past the pass cap, an unbounded read again. Now pages after the
    first read at least `HEAD_PAGE_GROW` (64) rows, so the cap covers about
    1,000 bad rows; past it the listing answers short (logged) and
    `_sync_marker` never deletes on a capped answer.
    `test_past_the_cap_the_read_stays_bounded_and_keeps_the_marker`.
  - Medium, fixed: a page whose chosen spanned items were all deleted
    between head and body read came back with `has_older` true and no
    marker. Its markers now name the chosen positions.
    `test_an_empty_page_of_deleted_spanned_items_keeps_its_markers`.
  - Medium, fixed: a non-rank row with no `-` made the backward jump land
    above the row itself, stalling to the pass cap. It is now stepped past
    alone. `test_a_stray_row_without_a_dash_does_not_stall_a_page`.
  - Medium, documented: more than 16 foreign name blocks in one page's way
    return `truncated` with no entries; the `page()` docstring names
    `compact()`/`verify()` (pre-4.0 `{name}-#…` lists only).
  - Medium, fixed: the docstring promised that any item deleted during the
    read is left out; only a spanned item deleted between head and body
    read is.
  - Low, fixed: the marker decoder now refuses characters outside the
    base64url alphabet (`"m1.AAAA*AAAA"` in the malformed set).

---

## Evaluation Notes

**Outside voice:** codex (`codex exec -s read-only`) and a fresh-context Claude reviewer

| # | From | Finding (`file:line` quoted) | Disposition |
| --- | --- | --- | --- |
| 1 | Security | `property_list_span.py:167-169` "return hashlib.sha256(value_str…" — an unkeyed digest lets a marker holder confirm guesses | User decided: document only |
| 2 | Security | `dynamodb/attribute.py:653-654` "if item.bucket != bucket: continue" — the only bucket separation | Folded: AC-27, filter before counting |
| 3 | Security | plan "checked for shape, rank alphabet and length" — no size cap before decoding; `RecursionError` escapes | Folded: 600-character cap, exact keys, errors mapped |
| 4 | Security | `list_core.py:1461-1470` bounds — crafted rank stays in range | Folded: guarantees stated, edge tests |
| 5 | Security | plan "a digest of key_scope…" — binding forgeable | Folded: documented as a mistake guard, truncated to 16 bytes |
| 6 | Security, Usability | plan "`limit < 1`, raise `ValueError`" — no upper bound | Folded: AC-25 |
| 7 | Security | plan "Failures raise `ListMarkerError`" — message content | Folded: fixed text, test |
| 8 | Scalability, Tests, Architecture | plan "It loops on the read while foreign rows…" — no continuation, no bound | Folded: `exclusive_start`, jump past a sibling, pass cap, test |
| 9 | Scalability, Architecture | plan:95 "reads at most N + 2 own rows" — meta reads, missing-list scalar check, span bodies uncounted | Folded: AC-6 and AC-8 reworded |
| 10 | Scalability, Architecture, Tests | `dynamodb/property.py:802` "attributes_to_get=["name"]"; `attribute.py:708` "page_size=10" — rebuilding `get_last_*` regresses appends and blinds fakes | User decided: leave untouched (sibling read) |
| 11 | Scalability | PynamoDB `limit` vs `page_size` | Folded: both passed |
| 12 | Scalability, Architecture, Tests | `test_attribute_list_migration.py:207` literal `LIMIT 1` — generic plan, data mix, index-name-only assertion | Folded: generic plan with realistic seed; Index Scan + Limit, no Sort; SQL from constants |
| 13 | Scalability, Architecture | `schema.py:233-242` partial precedent vs a full index | User decided: whole table |
| 14 | Scalability | `postgresql/attribute.py:66-67` "INVALID (a concurrent build that failed part-way)" — a running build reported as failed | Folded: "still being built", `statement_timeout = 0`, migrate-first guidance |
| 15 | Scalability | `dynamodb/property.py:98` `MAX_ROW_BYTES` — capacity follows bytes | Folded: cost paragraph |
| 16 | Architecture, Usability | `list_core.py:705-708` `_require_v2` names no remedy; attribute remedy is `convert()` | Folded: `_not_v2_error("page")`, attribute override, AC-17 |
| 17 | Architecture, Tests | `attribute_list.py:124-125` `key_scope` is the actor only — the binding can't see the bucket | Folded: `ListStorage.marker_scope` |
| 18 | Architecture, Tests | `tests/test_actor_deletion_tombstone.py:517` "assert counts.total() == 1" — changing the counter breaks callers | Folded: separate `Query.ScannedCount` key |
| 19 | Architecture, Usability | `app.py:69` `AttributeSchemaNotReady` attribute-specific; no 4.1 guide route (`migration_guide.py:10`) | Folded: `PropertySchemaNotReady`, `guide_section(release=)` |
| 20 | Architecture | migration precedent downgrade is not concurrent | Folded |
| 21 | Architecture, Tests | `tests/test_db_protocols.py:188-200`, `_MOVED`, `Faulty` | Folded |
| 22 | Usability | plan "Every non-empty page carries a marker" — an empty poll loses its position | Folded: `newer` always set, AC-24 |
| 23 | Usability | `list_core.py:629`, `authenticated_views.py:500` — `compact()` is not operator-only | User decided: keep B, document every path |
| 24 | Usability | `property_list_span.py:167-169` — an identical re-append is missed | User decided: document; AC-23 pins it |
| 25 | Usability | `list_core.py:3820-3822` pairs elsewhere; `first_/last_marker` ambiguous | Folded: `entries`, `older` / `newer` |
| 26 | Usability | plan docs bullets — no recipe for the first consumer, no operator order | Folded: recipe; v4.1 guide outline |
| 27 | Usability | no marker for an arbitrary item | Rejected for this round: NOT doing, with reason |
| 28 | Tests | `_read_counters.py:14-15` — a counter that records nothing passes `≤` | Folded: `1 ≤ ScannedCount`, `Query ≥ 1` |
| 29 | Tests | AC-6 unprovable on doubles | Folded: `test_page_pins_on_the_core` |
| 30 | Tests | AC-10 within one process only | Folded: golden marker |
| 31 | Tests | AC-12 / AC-19 ill-defined; `list_core.py:4766` compact may move nothing | Folded: concrete tests, ranks-moved precondition |
| 32 | Tests | AC-5 passes without a reissue | Folded: precondition, counter-case |
| 33 | Tests | PLS-1 fault contract | Folded: AC-26 |
| 34 | Tests | malformed markers, edges, limits | Folded: parametrised tests |
| 35 | Tests | `more_after` untested | Folded: AC-4 extended |
| 36 | Tests | `test_attribute_list_seams.py:147` duplicates AC-21's planned file | Folded: extend the existing test |
| 37 | Tests | staleness fakes (`test_property_list_integrity.py:588-592`) | Resolved by item 10 |
| 38 | Tests | `xdist_group` for migration tests | Folded |
| 39 | Outside voice | `maintenance/check_ready.py:333-337` `gate("attribute lists", schema)` — the pre-deploy command misses the new gate | Folded: AC-29 |
| 40 | Outside voice | plan Phase 1 "The fast tier" vs `--ignore=tests/integration` | Folded: full tier for Phase 1 |
| 41 | Outside voice | plan "`pg_stat_progress_create_index`" — invisible across roles | Folded: `pg_locks`, second-role test |
| 42 | Outside voice | `dynamodb/attribute.py:653-654` — a colliding bucket run unbounded within one read | Folded: scan cap, continuation, AC-6 wording, AC-28 |
| 43 | Outside voice | plan "`page_size=max(limit, 10)`" vs the N + 2 bound | Folded: `page_size=limit` |
| 44 | Outside voice | `remote_storage.py:258-287` `clear()` then `extend()` reissues ranks | Folded: guide lists every rank-resetting path |
| 45 | Outside voice | AC-18 vs the poll recipe — edits and deletes never surface | Folded: recipe says appends only |
| 46 | Outside voice (codex) | plan "past the cap it returns the page read so far" — looks like a normal page | Folded: `truncated`, AC-28 |
| 47 | Outside voice (codex) | `list_core.py:1580-1583` "except _ItemGone: continue" — markers from dropped heads | Folded: markers after resolution, short page documented |
| 48 | Outside voice (codex) | `app.py:2165-2175` — B2 refuses backends that never page | Rejected: owner's choice B2 stands |
| 49 | Outside voice (codex) | ship attribute paging only, defer the properties index and `after=` | Rejected: the owner chose the index for this round; live updates stay in unless expensive, and research found them the same cost |
| 50 | Rebase onto #194 | `b8c9d0e1f2a3_properties_name_c_index.py` "ix_properties_name_c on (id, name COLLATE "C")" — the same index this plan was going to add | Folded: reuse; this plan's migration, schema change and problem check removed |
| 51 | Rebase onto #194 | `app.py` `_check_versioning_ready` "run only with versioning on" vs choice A | User decided: always required; renamed check and exception; SRD-6 modified |
| 52 | Rebase onto #194 | `docs/migration/v4.1.rst` "No new protocol method" vs B2 | User decided: two new database backend methods; guide reworded |
| 53 | Rebase onto #194 | `maintenance/check_ready.py` `gate("version history", versioning)` beside a planned "property lists" gate | Folded: one "properties" gate |
| 54 | Rebase onto #194 | `versions.py` `_heads()` reads every head; `_resolve(-x)` reads every id | User decided: bounded listing included (AC-30 to AC-35) |
| 55 | Outside voice (codex + fresh-context) | `b8c9d0e1f2a3_properties_name_c_index.py:52-54` only DROP/CREATE CONCURRENTLY; row 14's `statement_timeout = 0` lost in the rebase | Folded: Prerequisite sets `statement_timeout`/`lock_timeout` to 0; role test |
| 56 | Outside voice | plan "found by its lock on the index (`pg_locks`)" — a waiting CIC holds no index lock | Folded: one message for INVALID and running; no lock detection |
| 57 | Outside voice | `docs/migration/v4.1.rst:14` "upgrades with no step", `app.py:85` `VersioningStoreNotReady` on master before this plan | User decided: readiness rework as a Prerequisite commit on #194 |
| 58 | Outside voice (codex) | `db/postgresql/property.py:27-35` checks only `indisvalid` by name | Folded: `pg_get_indexdef()` compared |
| 59 | Outside voice | doubles in `test_property_list_append_once.py`, `test_v1_maintenance_scoped_reads.py`, `test_v2_consistent_read.py` define `get_range` | Folded into Phase 1's doubles |
| 60 | Outside voice | Phase 1 behaviour change with its changelog only in Phase 2 | Folded: each phase's commit carries its entries |
| 61 | Architecture | `test_versions_pg_index.py:153-174`, `test_versions_config.py:74-77,166` assert the old rule | Folded into the Prerequisite's tests |
| 62 | Architecture | `app.py:85` `(StoreNotReady, VersioningNotReady)`; `v4.1.rst:38` | Folded: the parent is dropped, stated in the decision |
| 63 | Architecture | `app.py:1930-1935`, `check_ready.py:22-23,255,387` | Folded into the Prerequisite |
| 64 | Architecture | `check_ready.py:317-321` builds the built-in backends | Folded: AC-29 limited to the index |
| 65 | Architecture | `app.py:2252-2256` "stored through" | Folded: "stored and read through" |
| 66 | Architecture | `actingweb/interface/__init__.py:17-22,57-62` | Folded: export named |
| 67 | Architecture | plan "`alembic upgrade head` then `downgrade -1`"; "Scope: … the PostgreSQL properties index"; split eval table; `-> list[...]` vs `(rows, continuation)` | Folded: step moved to the Prerequisite, wording fixed, table joined, one return shape |
| 68 | Tests | `versions.py:1045,1051` skip malformed heads; `:1089-1092` `-x` indexes all ids | Folded: read-until-N reader, `-x` counts valid heads, AC-36 |
| 69 | Tests | `versions.py:1281` `_sync_marker` reads every id | Folded: bounded newest-head read |
| 70 | Tests | `tests/integration/test_versions_backends.py` does not exist; no recording db for versions | Folded: `TestCost` in `test_versions_store.py`; class-patch pattern from `:1320-1332` |
| 71 | Tests | `versions.py:1390-1394` deletes the marker on an empty newest | Folded: no repair with `before`; test past the end |
| 72 | Tests | `next_id_above` `versions.py:345`; `timestamp=` | Folded: take order, clock-skew note |
| 73 | Tests | `TestDuringARename` `test_versions_races.py:315`; pins; foreign `before` | Folded: AC-37 |
| 74 | Tests | `test_versions_pg_index.py:181-192` `_QUERIES` | Folded: head-page entry |

**Unverified notes:**
- Rank length and gaps in a marker hint at a list's edit history (Security): mentioned in the guide.
- A deployment whose default collation is already C would duplicate the primary key with the new index (Scalability): not handled.
- Consumers' own fake backends may be refused at start-up by the B2 check (outside voice, unchecked); the v4.1 guide's custom-backend section covers it.
- Expired attribute rows read differently by backend (codex): no list writer sets a TTL (`dynamodb/attribute.py:625-626`).

## Implementation Summary

**Completed:** 2026-12-02
**All phases:** Complete (Prerequisite on #194, Phases 1 and 2 here)
**Test status:** All passing: Full tier on both backends (DynamoDB 9,577
passed, PostgreSQL 9,294 passed), docs build, `verify_groups.py`; the page
benchmark alone on both backends.

### Deviations from Plan
- Only the test doubles a path reaches gained the paged reads (Phase 1 and
  Phase 2 notes).
- AC-30's cost test uses a 60-version history, not 200.
- `count_dynamodb_operations` reports scanned rows as `counts.scanned`.
- The bounded version reader grows its pages after the first and answers
  short past the pass cap (outside voice, Phase 2).
- `page()` markers on an empty page of deleted spanned items name the
  chosen positions; a stray non-rank row is stepped past alone.

### Learnings
- A cap that falls back to a full read is not a bound; a capped answer
  must be flagged so no repair writes on it.
- An empty page still needs a marker whenever rows were read, or a client
  cannot continue.


## Autonomous Decisions

- **AD-1 — `VersionHeadsUnreadable` is not a `LookupError`.** The version
  may exist but could not be reached, so it is not a miss; callers that
  catch `LookupError` for `get(-x)` see it. Where: `actingweb/versions.py`
  (`get()` docstring), iterations entry 6.
- **AD-2 — The third verification ran no outside voice.** Its delta was an
  export, a docstring, doc wording and two test assertions, with no
  behaviour change. Where: `thoughts/verifications/2026-12-02-bounded-list-read-3.md`.
