# Spec: Property lists (and attribute lists)

**Status:** partial (covers: behaviour changed since 2026-11-19)
**Reviewed:** 2026-11-19 by Greger Wedel (with the plan)
**Last changed:** 2026-12-02 by thoughts/plans/2026-12-02-bounded-list-read.md
**ID prefix:** PLS

## Summary

Ordered lists stored per actor (property lists) and per bucket (attribute
lists), with the same storage-layer interface. This partial spec covers
faults, the stored-format rule, the item ceiling, the property hook on the
list routes and a spanned item's head fields.

## Faults

- **PLS-1** — When the store faults under `exists()`, `list_all()` or
  `list_all_with_rows()`, on either store, `DbError` is raised. Any other
  exception propagates unchanged. [plan+test]
  `tests/test_db_fault_callers.py::TestListStoreLookups`, `tests/test_list_prefix_with_rows.py`, `tests/test_attribute_list_store.py` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-8, AC-21, AC-44; plans/2026-11-23-emm-4-0-rc2-production-observations.md, AC-14)
- **PLS-2** — When a write is stored and a later step faults, the exception
  is `DbErrorAfterWrite` (503 `stored_not_notified`, no `Retry-After`): the
  value is stored, its diff is not registered. [plan+test] `tests/test_db_error_after_write.py` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-22)

- **PLS-6** — When an attribute write is given a value `json` cannot
  encode, it raises `UnserialisableValue` (a `ValueError`, not a `DbError`)
  before the store is called, and nothing is written. [plan+test]
  `tests/test_unserialisable_value.py` (plans/2026-11-19-emm-4-0-adoption-findings.iterations.md, entry 22; AC-56)

## HTTP

- **PLS-7** — When `/properties/<list>/items` adds or updates an item, the
  `put` hook runs with the item and `[name, str(n)]` and its value is
  stored; a `None` or a raise answers 400 and nothing is stored. [plan+test]
  `tests/integration/test_property_item_paths.py::test_items_add_runs_the_put_hook_and_stores_its_value`, `::test_a_refused_items_add_stores_nothing`, `::test_items_update_runs_the_put_hook`, `::test_a_raising_put_hook_refuses` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-1 to AC-3, AC-39)
- **PLS-8** — When `/properties/<list>/items` deletes an item, the caller
  needs a `delete` grant, and the `delete` hook runs with the item and
  `[name, str(n)]`; a `None` answers 403 and the item is kept. [plan+test]
  `tests/integration/test_property_item_paths.py::test_items_delete_runs_the_delete_hook`, `tests/integration/test_wire_grants.py::test_a_write_only_peer_cannot_delete_through_items` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-4, AC-36)
- **PLS-9** — When `/properties/<list>/items` is read, the `get` hook runs
  with all items and its value is the response; a `None` or a non-list
  answers 404. [plan+test]
  `tests/integration/test_property_item_paths.py::test_items_get_runs_the_get_hook`, `::test_a_refused_items_get_returns_no_item` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-34, AC-35)
- **PLS-10** — When a bulk POST carries `items`, each entry's hook runs
  before anything is written; one refusal answers 403 with nothing of that
  list's batch applied. [plan+test]
  `tests/test_bulk_list_update_handles.py::test_each_entry_runs_its_hook_before_any_write`, `::test_one_refused_entry_applies_nothing`, `tests/integration/test_wire_grants.py::test_a_granted_peer_bulk_items_is_refused_by_the_hook` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-31, AC-32)
- **PLS-11** — When a bulk POST carries `items`, the whole-list `post` hook
  is asked once, before anything is written, with the list as the batch
  will leave it and `[name]`; its refusal answers 403 with nothing of that
  list's batch applied and no diff. [plan+test]
  `tests/test_bulk_list_update_handles.py::TestBulkPostHookRunsBeforeTheWrite`, `tests/test_list_diff_publishers.py::TestBulk::test_a_hook_rejected_batch_writes_and_announces_nothing`, `tests/test_grant_edges.py::test_a_bulk_items_update_a_hook_refuses_is_403_before_the_write` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-53; iteration 1)
- **PLS-12** — When a bulk `items` update deletes one index twice, the
  answer is 400 with nothing written and no hook asked. [plan+test]
  `tests/test_bulk_list_update_handles.py::TestABatchMayNotDeleteAnIndexTwice` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-55; iteration 3)
- **PLS-13** — When a bulk `items` update on a v2 list both updates and
  deletes one index, the update is kept and the delete is reported, not
  applied, also for an unchanged value. [plan+test]
  `tests/test_bulk_list_update_handles.py::TestAnUnchangedUpdateWinsOverItsDelete::test_the_item_stays` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-56; iteration 4)
- **PLS-14** — The bulk `post` hook's list is projected from the batch's own
  snapshot; a whole-list check in it is not atomic against other writers.
  [plan+test]
  `tests/test_bulk_list_update_handles.py::TestThePostHookSeesTheWriteSnapshot::test_a_concurrent_append_is_not_in_the_projection` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-57; iteration 5)
- **PLS-15** — When a list's metadata is written (the metadata PUT, or a
  `_type: list` POST, JSON or form, that creates a list or changes an
  existing one with a description or explanation), the `put` hook runs with
  the fields sent and `[name, "metadata"]`, before any `post` hook of a
  create; its answer is what is stored, a key it leaves out (or answers
  `None`) is unchanged, and `None`, a raise or a non-dict answers 400 with
  nothing changed or created. [plan+test]
  `tests/integration/test_property_item_paths.py::test_metadata_put_runs_the_put_hook`, `::test_a_metadata_hook_leaving_a_key_out_keeps_it`, `::test_a_refused_metadata_put_changes_nothing`, `::test_list_type_post_to_an_existing_list_runs_the_metadata_hook`, `::test_a_new_lists_metadata_runs_the_metadata_hook`, `::test_a_metadata_hook_answering_none_for_a_field_keeps_it` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-8, AC-9, AC-33, AC-59; iterations 7, 10, 20)
- **PLS-16** — When a hooked delete removes a spanned item, only that item's
  body is read. [plan+test]
  `tests/test_property_list_spans.py::test_a_hooked_delete_reads_one_body` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-38)

## Hooks

- **PLS-17** — When a property hook declares a keyword-only
  `property_name`, it is given the name the request addresses (`"*"` for
  the whole collection) on every route; `path` keeps its pre-4.0 shape for
  every hook. [plan+test] `tests/test_property_hook_property_name.py`,
  `tests/test_bulk_list_update_handles.py::TestWildcardHookIsToldTheName::test_a_plain_value_post_names_the_property` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-54; iterations 2, 8, 18, 22, 24)
- **PLS-18** — When a request addresses the whole collection, a `"*"` hook
  runs once. [plan+test]
  `tests/test_property_hook_property_name.py::test_the_whole_collection_is_named_star` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, iteration 13)

## History

- **PLS-29** — A list element's versions are filed under a key the
  application passes, per actor (property lists) or per bucket (attribute
  lists); they are unaffected by the list and survive its deletion;
  `rename` moves a history to a new key (see `version-history.md`, VHS-11,
  VHS-12). [plan+test] `tests/test_versions_elements.py` (plans/2026-11-26-version-history-and-restore.md, AC-29, AC-32, AC-55, AC-61, AC-63, AC-70)

## Stored format

- **PLS-3** — When an envelope's `need` names something the process does not
  implement, the item cannot be read, written, moved or repaired by it
  (`ListItemNewerFormatError`, 409 over HTTP, and a per-list marker in the
  properties listing), and nothing of it is removed except by deleting or
  clearing the whole list. When a list's meta `format` is not 1 or 2, the
  list is refused by every operation, `delete()` and `clear()` included;
  an unparsable meta row is damage, not a newer layout, and does not stop
  an attribute list's `delete()`. [plan+test] `tests/test_property_list_newer_format.py`, `tests/test_list_newer_format_http.py`, `tests/test_property_list_span_codec.py::TestNeed` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-25 to AC-27, AC-43; iterations 3, 9, 10)
- **PLS-4** — When a list is swept, cleared or deleted, side rows with an
  unrecognised name are left. [plan+test] `tests/test_property_list_newer_format.py::test_unrecognised_side_row_names_survive_sweep_clear_and_delete` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-28)
- **PLS-19** — When a list matches a head-field declaration and a dict item
  spans, the declared scalar fields the item has are stored in the head's
  `span.head` as UTF-8; fields that would pass the bound or the span
  threshold are cut in declaration order and named in `span.head.cut`.
  [plan+test] `tests/test_list_head_fields.py::test_each_write_path_stores_the_declared_fields`, `::test_fields_over_the_bound_are_cut_in_declaration_order`, `::test_a_head_never_exceeds_the_span_threshold`, `::test_items_that_get_no_head`, `::test_non_ascii_fields_count_utf8_bytes`, `::test_the_bound_is_bytes_not_characters`, `tests/test_property_list_span_codec.py::test_a_head_with_fields_is_stored_unescaped` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-17, AC-21, AC-22, AC-52)
- **PLS-20** — When a body-free read meets a spanned item, it returns the
  item's head fields on its handle and `UNRESOLVED` in its slot; a declared
  name the head does not cover reads as none. [plan+test]
  `tests/test_property_list_spans.py::test_a_body_free_read_returns_fields_and_reads_no_body_row`, `tests/test_list_head_fields.py::test_a_head_missing_a_declared_field_reads_as_none`, `::test_an_absent_field_is_absent_not_unknown`, `::test_a_narrowed_declaration_filters`, `::test_a_reader_without_a_declaration_gets_all_stored_fields` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-17, AC-24)
- **PLS-21** — A span without `head`, or with a malformed one, reads,
  updates and deletes as before. [plan+test]
  `tests/test_property_list_span_codec.py::test_an_rc4_span_reads_updates_and_deletes`, `::test_a_malformed_head_parses_as_no_head` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-23, AC-45)
- **PLS-22** — Head fields do not prove the body exists. [plan+test]
  `tests/test_list_head_fields.py::test_fields_do_not_prove_the_body` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-46)
- **PLS-23** — A head-field declaration names a list exactly or by a prefix
  ending in `*`; the exact name wins, then the longest prefix; at most 32
  scalar fields, 1,024 encoded bytes by default and 4,096 at most.
  [plan+test] `tests/test_list_head_field_declarations.py::test_precedence`, `::test_refused_declarations`, `::test_a_second_call_replaces` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-25)
- **PLS-24** — Handles built from a pre-fetched dump carry the same head
  fields; they are for reading and `item_at()`. [plan+test]
  `tests/test_list_head_fields.py::test_rows_read_matches_the_range_read`, `::test_a_stale_rows_handle_fails_its_write_cleanly` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-26)
- **PLS-25** — `refresh_head_fields(handle)` rewrites a spanned item's head
  from its stored value without writing a body. [plan+test]
  `tests/test_list_head_fields.py::test_refresh_writes_the_head_only`, `::test_refresh_under_a_concurrent_change` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-47)

- **PLS-28** — When a head row carries head fields as 4.0.0rc5 wrote them,
  it is read, updated and deleted with the same fields, absent names and
  cut names (an item whose fields were all cut has an empty field set, not
  "no head fields"), and a declared list still writes that head byte for
  byte. [plan+test]
  `tests/test_property_list_span_codec.py::test_an_rc5_head_with_fields_parses_as_written`, `::test_an_rc5_cut_head_parses_as_written`, `::test_wrap_with_head_fields_is_the_rc5_literal`, `::test_an_rc5_span_with_head_fields_reads_updates_and_deletes`, `tests/test_list_head_fields.py::test_a_declared_list_stores_the_rc5_head` (plans/2026-11-30-span-format-cross-version-guarantee.md, AC-1 to AC-5, AC-25)

## Reads

- **PLS-30** — `page(limit)` on a v2 list returns at most `limit` items
  ending with the newest, in list order, with an `older` marker when
  non-empty, a `newer` marker always, and `has_older`. [plan+test]
  `tests/test_list_page.py::test_newest_page_is_the_last_n_in_order`,
  `::test_a_page_carries_older_and_newer_markers` (plans/2026-12-02-bounded-list-read.md, AC-1, AC-2, AC-4)
- **PLS-31** — `page(limit, before=m)` returns the items preceding the
  marked item; `page(limit, after=m)` those following it, oldest first,
  including an item at a reissued rank whose bytes differ and the marked
  item again when it was updated in place. An empty newer page returns
  the marker it was given. [plan+test] `tests/test_list_page.py::test_before_returns_the_preceding_items_without_overlap`,
  `::test_after_returns_an_append_at_a_reissued_rank`,
  `::test_an_updated_marked_item_returns_on_after`,
  `::test_an_empty_after_page_keeps_the_position` (plans/2026-12-02-bounded-list-read.md, AC-3, AC-5, AC-18, AC-24)
- **PLS-32** — A page is paged range reads asking for at most `limit + 2`
  own rows (plus one pass per foreign sibling block), the meta read and the
  body reads of spanned items; always strongly consistent, on both
  backends and both list kinds. [plan+test] `tests/test_list_core.py::test_page_pins_on_the_core`,
  `tests/integration/test_list_page_backends.py` (plans/2026-12-02-bounded-list-read.md, AC-6, AC-7)
- **PLS-33** — A foreign or malformed marker raises `ListMarkerError` with
  a fixed message, and a `limit` outside 1 to 1,000 or both markers raise
  `ValueError`, before any read. [plan+test] `tests/test_list_page.py::test_a_malformed_marker_is_refused_before_any_read`,
  `::test_a_marker_for_another_list_actor_or_bucket_is_refused`,
  `::test_limit_and_both_markers_are_refused` (plans/2026-12-02-bounded-list-read.md, AC-11, AC-25)
- **PLS-34** — A page on a v1 list raises the v2-only error naming
  `migrate_to_v2()`; on an old-layout attribute list, one naming
  `convert()`. [plan+test] `tests/test_list_page.py::test_a_v1_list_is_refused_naming_migrate`,
  `tests/test_attribute_list.py::test_an_old_layout_list_refuses_a_page_naming_convert` (plans/2026-12-02-bounded-list-read.md, AC-15, AC-17)
- **PLS-35** — With `resolve=False`, spanned items are `UNRESOLVED` with
  head fields, and no body is read. [plan+test] `tests/test_list_page.py::test_a_body_free_page_reads_no_body_row` (plans/2026-12-02-bounded-list-read.md, AC-14)
- **PLS-36** — A store fault during a page raises `DbError` with no partial
  page. [plan+test] `tests/test_property_list_fault_reads.py::TestPageFault` (plans/2026-12-02-bounded-list-read.md, AC-26)
- **PLS-37** — A page stopped early by a pass or scan cap has `truncated`
  true. Its markers come from the entries returned, or from the chosen
  positions when every chosen spanned item vanished during the read.
  [plan] (plans/2026-12-02-bounded-list-read.md, AC-28; the page-level test is missing: verification
  2026-12-02, Issue 2)

## Limits

- **PLS-5** — When no ceiling is configured on a backend with a row cap, the
  ceiling is 2 MiB. [plan+test] `tests/test_list_item_limits.py::TestBackendDefaults::test_default_ceiling_is_2_mib_with_a_row_cap` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-29)
- **PLS-26** — The operator commands read, verify and repair an item over
  their own ceiling. [plan+test]
  `tests/test_verify_property_lists.py::test_an_item_over_the_commands_ceiling_is_verified`, `::test_an_item_over_the_commands_ceiling_survives_repair` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-30)

## Operator

- **PLS-27** — `verify()` and the operator command count spanned items with
  and without head fields. [plan+test]
  `tests/test_verify_property_lists.py::test_head_field_counts_are_reported` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-48)

## Decisions in force

- **PLS-D1** — Every stored shape a 4.0.0 release candidate writes is read
  by 4.0.0 final without an operator step. The span shapes of rc1 to rc4
  (one shape: the span code did not change between them) and of rc5 are
  pinned as literals. [plan+test] the tests of PLS-28 (plans/2026-11-19-emm-4-0-adoption-findings.md;
  modified by plans/2026-11-30-span-format-cross-version-guarantee.md, AC-1 to AC-5, AC-25)
- **PLS-D2** — A later 4.x that changes how an item is stored names the
  change in `need`; one that changes a list's layout raises its `format`.
  Neither reuses a field 4.0.0 ignores for something a writer must
  maintain. A member of the envelope's `span` object is not such a field:
  every 4.0 process rebuilds `span` on a body write and drops members it
  does not know. (plans/2026-11-19-emm-4-0-adoption-findings.md;
  plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md)
- **PLS-D3** — A later side-row kind is named `list:{name}-$<kind>-...`, so
  that it is reaped with the actor and reported when its list is gone. (plans/2026-11-19-emm-4-0-adoption-findings.md)
- **PLS-D4** — A list whose layout a later version wrote is refused by
  `delete()` and `clear()` too (owner, 2026-11-20: keep the refusal);
  deleting an actor and revoking a trust remove rows directly and are not
  affected. (plans/2026-11-19-emm-4-0-adoption-findings.md)
- **PLS-D5** — The property name is opt-in through the hook's signature,
  never added to `path`: the hooks reference promises `path` as it was
  before 4.0. (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, iteration 2)
- **PLS-D6** — Head fields live inside `span`; a process that does not know
  them, or has no declaration for the list, drops them on a value write and
  never carries stale ones. No `need`. (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md)
- **PLS-D7** — Head fields are hints: never in the item's slot, on the wire
  or in a diff, never used for identity or authorisation. (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md)
- **PLS-D8** — Every HTTP route that reads a list's items, and every HTTP
  and web UI route that writes a list's items or metadata, asks the
  application's property hook (the plan's table "The routes, enumerated").
  Creating a list asks its `post` hook; the bulk route's whole-list `post`
  hook is asked before anything is written; reading a list's description
  and explanation asks no hook; the web UI's pages show the owner what is
  stored. (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md; iteration 1)
- **PLS-D9** — `GET /items` matches indices by value. They are reliable when
  the `get` hook keeps the items' order and either only drops items or only
  changes them in place: the same count keeps storage indices by position,
  a different count matches in order by equality, and an item that is made
  up or equal to more than one stored item gets `null`. A hook that both
  drops and changes items, reorders, or hides one and adds another can be
  given another item's index, and should give items an id field.
  [test] `tests/integration/test_property_item_paths.py::test_an_order_keeping_get_hook_keeps_each_items_index`, `::test_a_get_hook_that_hides_an_item_keeps_storage_indices`, `tests/test_grant_edges.py::test_items_indices_never_name_a_hidden_equal_row` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-60; iterations 17, 23, 25)
- **PLS-D10** — The key-prefix design the stored-format rules were checked
  against is in `thoughts/todo/prop-list-key-prefix-scheme.md`. (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-16)

- **PLS-D11** — A rollback from 4.0.0 to a release candidate is not
  promised or tested (owner, 2026-11-30). From 4.0.0 on, PLS-D2 holds in
  both directions. (plans/2026-11-30-span-format-cross-version-guarantee.md)
- **PLS-D12** — A stored-format pin is a literal row taken from the tag
  that wrote it, in the codec tests. A plan that changes a stored shape
  adds the new literal and keeps the old ones. (plans/2026-11-30-span-format-cross-version-guarantee.md)
- **PLS-D13** — List storage is unchanged by element history: nothing is
  written to an envelope, and the key is the application's (PLS-D2 is not
  engaged). (plans/2026-11-26-version-history-and-restore.md)

- **PLS-D14** — A marker is a position, not an item identity. It is
  unsigned, carries an unkeyed digest of the marked item (as confidential
  as the item), and is not invalidated by `compact()`, `clear()` or a
  re-created list. Ranks and handles stay "never persist or transmit";
  only markers cross requests. ({P})
- **PLS-D15** — The authenticated view checks `read` per list for a page,
  as for every other list read. [plan+test]
  `tests/test_authenticated_views.py::test_page_needs_read_and_reads_nothing_when_denied` ({P}, AC-16)

## Untested

- PLS-5: no item over 2 MiB is refused under the default ceiling in a test;
  only the value is pinned.
- A property list with an unparsable meta row is still refused by
  `delete()` (as before 4.0).
- PLS-37: `truncated` true on a page (verification 2026-12-02, Issue 2).
