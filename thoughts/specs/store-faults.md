# Spec: Store faults

**Status:** partial (covers: behaviour changed since 2026-11-23)
**Reviewed:** 2026-11-23 by Greger Wedel (with the plan)
**Last changed:** 2026-12-21 by thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md
**ID prefix:** SFT

## Summary

A store fault is a `DbError`: the database backend could not answer. This
partial spec covers how a fault is classified for an application and for
the HTTP answer, the strict mode of the conditional attribute update, and
the conditional attribute compares (JSON value equality, the public
compare-and-delete, values the store refuses).
The rest of the fault contract is in `docs/reference/database-backends.rst`
and `docs/migration/v4.0.rst` ("fault contract") until it is written here.

## Classification

- **SFT-1** — `actingweb.faults.classify_fault()` names a store fault's
  class (retryable, stored, permanent, conflict) and retry delay, follows
  `raise ... from` up to five links, and answers `None` for anything else;
  the integrations' HTTP answers are derived from it. [plan+test]
  `tests/test_public_fault_classifier.py` (plans/2026-11-23-emm-4-0-rc2-production-observations.md, AC-10, AC-11)
- **SFT-2** — `AttributeKeyCollision` is permanent: HTTP 500 without
  `Retry-After`. [plan+test]
  `tests/test_db_fault_http.py::TestFlask::test_a_key_collision_answers_500_without_retry_after`, `::TestFastAPI::test_a_key_collision_answers_500_without_retry_after` (plans/2026-11-23-emm-4-0-rc2-production-observations.md, AC-9)

## Conditional writes

- **SFT-3** — `conditional_update_attr` answers `False` on a fault by
  default. With `strict=True` a store fault raises `DbError` chained to the
  backend's exception, and `False` means the condition did not hold: the
  row holds something other than `old_data` by JSON value equality (a
  stored `true` is not `1`; the same value another writer wrote included),
  there is no row, or another bucket holds the key. In
  neither mode does `False` prove the write did not land. [plan+test]
  `tests/test_conditional_update_attr.py::TestStrictConditionalUpdate` (plans/2026-11-23-emm-4-0-rc2-production-observations.md, AC-16 to AC-18, AC-28, AC-29)
- **SFT-4** — With `strict=True`, a caller's value that JSON cannot order
  or encode, a non-finite number included, raises `TypeError` or `ValueError` before the store is touched;
  an exception inside the backend is a `DbError` whatever its type.
  [plan+test] `tests/test_conditional_update_attr.py::TestStrictConditionalUpdate::test_a_value_that_cannot_be_compared_is_not_an_outage`, `::test_a_store_side_value_error_is_still_a_fault` (plans/2026-11-23-emm-4-0-rc2-production-observations.md, AC-33); `::test_a_non_finite_old_value_is_not_an_outage` (plans/2026-11-25-attribute-compare-and-delete.md, AC-27)
- **SFT-5** — `Attributes.delete_attr_if_data_equals(name, expected)`
  deletes the row only while it holds `expected`. True: this call deleted
  it. False: the row holds something else, there is no row, or another
  bucket holds the key. A store fault raises `DbError` chained to the
  backend's exception, never False. As with SFT-3, a False does not prove
  the delete did not land. [plan+test] `tests/test_attribute_compare_and_delete.py::TestPublicCompareAndDelete` (plans/2026-11-25-attribute-compare-and-delete.md, AC-1, AC-5 to AC-8, AC-12, AC-17)
- **SFT-6** — Before the store is touched, an `expected` JSON cannot
  encode (a circular value and a non-finite number included) raises
  `UnserialisableValue`, and a missing name raises `ValueError`. [plan+test]
  `::test_a_value_json_cannot_encode_is_refused`, `::test_a_non_finite_number_is_refused`, `::test_a_missing_name_is_refused`, `::TestIterationThree::test_a_circular_value_is_refused_as_unserialisable` (plans/2026-11-25-attribute-compare-and-delete.md, AC-10, AC-11, AC-19, AC-37)
- **SFT-7** — On an `Attributes` instance whose bucket is loaded,
  `delete_attr_if_data_equals` leaves no stale entry: after True,
  `get_attr(name)` answers absent; after False or a raise, the next
  `get_attr(name)` reads the store. [plan+test] `::test_a_deleted_row_is_absent_on_a_loaded_instance`, `::test_a_fault_unloads_the_cached_entry`, `::test_a_loss_unloads_the_cached_entry` (plans/2026-11-25-attribute-compare-and-delete.md, AC-2, AC-9, AC-18)
- **SFT-8** — Every conditional attribute compare (`conditional_update_attr`,
  `create_attr_if_absent`'s read-back, `delete_attr_if_data_equals`,
  `set_attr_if_data_equals`) uses JSON value equality on both backends:
  key order and number spelling do not matter, an int and a float compare
  as the decimals their JSON text names, and booleans, numbers, strings
  and null are distinct. [plan+test] `::test_key_order_does_not_matter`, `::test_a_float_matches_an_equal_integer`, `::test_true_is_not_one`, `::TestBackendCompare`, `::TestIterationThree::test_large_numbers_compare_as_jsonb_does`, `tests/test_conditional_update_attr.py::TestConditionalUpdateAttrJSONComparison::test_true_is_not_one` (plans/2026-11-25-attribute-compare-and-delete.md, AC-3, AC-4, AC-13, AC-15, AC-16, AC-22 to AC-24, AC-36)
- **SFT-9** — A row that stores null matches `None` in every conditional
  attribute compare, on both backends. [plan+test] `::test_a_null_row_matches_none`, `tests/test_conditional_update_attr.py::TestConditionalUpdateAttrJSONComparison::test_a_null_row_matches_none` (plans/2026-11-25-attribute-compare-and-delete.md, AC-17, AC-25)
- **SFT-10** — A value in `expected` or `old_data` is compared as its JSON
  encoding: a tuple is a list and an int key is its string. [plan+test] `::test_a_tuple_and_an_int_key_match`, `tests/test_conditional_update_attr.py::TestStrictConditionalUpdate::test_strict_compares_as_the_backend_does` (plans/2026-11-25-attribute-compare-and-delete.md, AC-20)
- **SFT-11** — A lone surrogate in `expected` is replaced before the
  compare, as it is before a write. [plan+test] `::test_a_surrogate_in_expected_is_not_a_fault` (plans/2026-11-25-attribute-compare-and-delete.md, AC-21)
- **SFT-12** — Every attribute write whose data holds a non-finite number
  raises `UnserialisableValue` before the store is touched, on both
  backends. List items are not covered: a list stores each item as a
  string. [plan+test] `tests/test_unserialisable_value.py::test_a_non_finite_number_is_refused_before_the_store`, `::test_a_list_item_is_not_attribute_data` (plans/2026-11-25-attribute-compare-and-delete.md, AC-26)
- **SFT-13** — A `conditional_update_attr` whose row is deleted before its
  write answers False and creates no row; a conditional write never
  matches a row at its key whose `name` differs. [plan+test] `tests/test_conditional_update_attr.py::TestConditionalUpdateAttrJSONComparison::test_a_null_row_deleted_before_the_write_stays_gone`, `tests/test_attribute_compare_and_delete.py::TestIterationThree::test_a_row_under_another_name_is_not_deleted` (plans/2026-11-25-attribute-compare-and-delete.md, AC-28, AC-38)
- **SFT-14** — A value whose one key is a DynamoDB type name (`{"S": "x"}`)
  is compared and stored like any other value. [plan+test] `::TestValuesNamedLikeDynamoDBTypes` (plans/2026-11-25-attribute-compare-and-delete.md, AC-32)
- **SFT-15** — On DynamoDB, the deletes read only a row's keys, so a row
  whose data cannot be read back can be deleted. [plan+test] `::TestRowsTheOldUpdateCorrupted` (plans/2026-11-25-attribute-compare-and-delete.md, AC-40)

- **SFT-20** — A custom attribute backend's `conditional_update_attr`
  takes the keyword-only `strict` and, when it is `True`, raises `DbError`
  for a fault; the callback pending queue passes it, and a backend without
  it raises `TypeError` there. [plan] `docs/migration/v4.0.rst`,
  `docs/reference/database-backends.rst`, `actingweb/db/protocols.py`
  (plans/2026-11-30-span-format-cross-version-guarantee.md, AC-41; iteration 3)

## Replica values the store refuses

- **SFT-16** — A replica deletes a key whose new value it cannot store (a
  peer's non-finite value). The key answers `refused`, the rest of the
  callback or baseline is applied, the key is not marked out of step, and
  it does not keep a rebuild owed. [plan+test] `tests/test_remote_storage_non_finite.py::test_a_non_finite_scalar_is_skipped_and_the_rest_applied`, `::test_a_non_finite_scalar_in_a_baseline_does_not_keep_a_rebuild_owed`, `::test_a_refused_value_does_not_leave_the_old_one`, `::test_a_list_replaced_by_a_refused_scalar_is_gone` (plans/2026-11-25-attribute-compare-and-delete.md, AC-29, AC-30, AC-33, AC-34)
- **SFT-17** — At a resource path, a refused value deletes only that path,
  where it exists, and creates or replaces no parent; the property's other
  paths stay. A stored property JSON cannot hold (written before the
  refusal) is replaced by the next resource write, and deleted by a refused
  one. [plan+test] `::test_a_refused_resource_value_drops_only_its_path`, `::test_a_refused_resource_value_creates_and_replaces_nothing`, `::test_a_resource_write_into_a_legacy_nan_property_replaces_it` (plans/2026-11-25-attribute-compare-and-delete.md, AC-35, AC-39, AC-41)
- **SFT-18** — A revocation whose rewrite of a scalar cannot be stored
  deletes that name whole. [plan+test] `::test_a_rewrite_that_cannot_be_stored_deletes_the_name` (plans/2026-11-25-attribute-compare-and-delete.md, AC-31)

## Throttled writes (DynamoDB)

- **SFT-21** — An unconditional bulk delete of property rows
  (`batch_delete`, and the delete of an actor's property partition) sends
  a throttled request and unprocessed keys again, with a pause from 0.05
  to 2 s that doubles while nothing gets through and halves when a row
  does, for as long as rows get through; when its pauses add up to the
  budget (SFT-24) with none getting through it logs `THROTTLED` with the
  rows left and raises `DbError`; a fault that is no throttle raises at
  once; what was deleted stays deleted. Range reads and attribute rows
  are not paced. [plan+test]
  `tests/test_dynamodb_batch_delete_pacing.py` (plans/2026-11-26-version-history-and-restore.md, AC-100, AC-101; iterations 23, 24, 29, 31)
- **SFT-22** — A single write to a hidden partition (`{actor_id}$ver`,
  and since iteration 30 `{actor_id}$aux`, body rows and key rows alike:
  `set`, `create_if_not_exists`, `set_if_value_equals`,
  `delete_if_value_equals`) that is throttled is sent again with the same
  pauses until they add up to the budget, then raises `DbError`; a failed
  condition is still its answer; a single write to any other partition is
  tried once. [plan+test] `tests/test_dynamodb_batch_delete_pacing.py` (plans/2026-11-26-version-history-and-restore.md, AC-102, AC-105; iterations 25, 30)
- **SFT-23** — `actingweb.pacing` carries what a caller says about a
  paced call. A progress hook runs after every request and pause of a
  bulk delete and for every row a range read returns; an actor's deletion
  sets its lease keeper for the whole of `Actor.delete`, and what the hook
  raises stops the call and reaches the caller of `progress_hook`'s block
  as raised, a `DbError` or not; the two attribute delete loops of an
  account wipe report progress after each row. Under `impatient()` nothing
  waits: a single write is tried once and a bulk delete is PynamoDB's
  batch write, as in 4.0. The best-effort delete of a replaced list
  item's body rows and the best-effort upkeep of key rows are impatient.
  [plan+test] `tests/test_dynamodb_batch_delete_pacing.py`, `tests/test_versions_removal.py::TestADeletionKeepsItsLeaseInsideABulkDelete`, `tests/test_dynamodb_batch_delete_pacing.py::test_the_real_lease_keeper_stops_a_paced_delete_whose_lease_was_taken` (plans/2026-11-26-version-history-and-restore.md, AC-103, AC-104; iterations 27, 28, 33; plans/2026-12-07-4-1-0rc2-fixes.md), `tests/test_deletion_finish_by_id.py::TestAttributeLoops`, `::TestFinish::test_a_stop_from_progress_is_raised_and_a_later_finish_completes` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-80, AC-98)
- **SFT-24** — The budget is 20 s unless
  `with_throttle_pacing(budget_seconds=...)` set another for the process:
  a finite number of at least 0 (`ValueError` otherwise); 0 makes every
  paced call impatient. [plan+test]
  `tests/test_dynamodb_batch_delete_pacing.py::test_the_builder_sets_the_budget`, `::test_a_budget_of_zero_does_not_wait` (plans/2026-11-26-version-history-and-restore.md, AC-106; iteration 32)

## Attributes

- **SFT-25** — `Attributes.conditional_update_attr` takes `clear_ttl`.
  [plan+test] `tests/test_conditional_update_attr.py::TestClearTtl::test_the_wrapper_clears_a_ttl` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-106)
- **SFT-26** — Creating the attributes table on DynamoDB logs one WARNING
  that TTL is not enabled on it. [plan+test] `tests/test_ensure_table.py::TestTtlWarning::test_creating_the_attributes_table_warns_about_ttl` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-107)

## Logging

- **SFT-19** — When an attribute operation faults, its log line names the
  actor and the bucket in full and, of the row name, the first eight
  characters when it has 24 or more and no `@`, and `***` otherwise
  (`actingweb.db.utils.mask_row_name`); the email sign-in code's fault
  names the masked challenge as a challenge, not as an actor (iteration 5). A driver's exception text is logged as
  written. [plan+test]
  `tests/test_attribute_fault_log_masks_row_name.py` (all tests), `tests/test_pg_delete_diagnostics.py::test_the_diagnostic_lines_mask_the_name` (plans/2026-11-30-span-format-cross-version-guarantee.md, AC-7 to AC-9, AC-26)

## Decisions in force

- **SFT-D1** — The default of `conditional_update_attr` does not raise.
  (plans/2026-11-01-single-mode-and-consumer-primitives.md, D10)
- **SFT-D2** — `actor.store` folds a failed read; `loaded` is its signal.
  (plans/2026-10-28-db-fault-semantics-and-creator-uniqueness.md)
- **SFT-D3** — Strict is the backends' to decide, not a re-read above them:
  only the backend knows why its write did not happen. (plans/2026-11-23-emm-4-0-rc2-production-observations.md, iteration 1)
- **SFT-D4** — On DynamoDB, a compare by value is a consistent read, then a
  write conditioned on the stored data; a string `expected` keeps a single
  conditional write, so list storage pays no extra read. (plans/2026-11-25-attribute-compare-and-delete.md)
- **SFT-D5** — The public compare-and-delete has no folding mode: like
  `create_attr_if_absent`, a fault always raises. (plans/2026-11-25-attribute-compare-and-delete.md)
- **SFT-D6** — A custom attribute backend must compare `*_if_data_equals`
  by JSON value; the docs state it and no parity test enforces it. (plans/2026-11-25-attribute-compare-and-delete.md)
- **SFT-D7** — `\u0000` in `expected` is not refused: PostgreSQL raises
  `DbError` for it, DynamoDB stores and matches it. The replica fails
  closed on a value it cannot store (owner, 2026-11-25). (plans/2026-11-25-attribute-compare-and-delete.md)

## Untested

- SFT-3: a write that landed and whose answer was lost (`False` or a
  `DbError` for a write that is stored) is documented, not tested;
  `todo/conditional-write-ambiguous-after-sdk-retry.md`.
