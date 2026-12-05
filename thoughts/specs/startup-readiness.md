# Spec: Start-up readiness

**Status:** partial (covers: behaviour changed since 2026-11-19)
**Reviewed:** 2026-11-19 by Greger Wedel (with the plan)
**Last changed:** 2026-12-02 by thoughts/plans/2026-12-02-bounded-list-read.md
**ID prefix:** SRD

## Summary

`ActingWebApp.check_ready()` (called by `integrate_*`) decides whether an
application may serve on its store. This partial spec covers creator
uniqueness at the first start, the store-layout marker and the handling of
faults.

## Creator uniqueness

- **SRD-1** — When the store has no user actors, the application enables
  enforcement itself (on DynamoDB only with an explicit prefix); with user
  actors and no enforcement it refuses. [plan+test]
  `tests/integration/test_unique_creator_empty_store.py`, `tests/test_unique_creator_default.py` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-13 to AC-15, AC-48, AC-50)
- **SRD-2** — When one of the library's system actors (its fixed id with its
  own creator) is created on first use before an empty store is enabled (a
  trust type registered at import), it is written without a creator record
  (DynamoDB) or before the unique index exists (PostgreSQL), and the enable
  covers it; any other actor with a system creator is refused as before.
  [plan+test] `tests/integration/test_unique_creator_empty_store.py::test_a_trust_type_registered_before_the_start_on_a_fresh_store`, `::test_only_the_system_actors_own_ids_skip_the_record` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-13; iterations 2, 15)
- **SRD-3** — When two first starts enable an empty DynamoDB store at once,
  the marker is written once. A start that finds it never removes it, runs
  the same late pass over what was created meanwhile, and refuses (naming
  `enable --apply`) if that fails; a start whose own late pass fails removes
  only its own marker. [plan+test] `tests/integration/test_unique_creator_empty_store.py::test_a_failing_enable_never_removes_another_starts_marker`, `::test_a_fault_after_the_marker_removes_it`, `::test_a_start_that_finds_the_marker_records_what_was_created_meanwhile` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-50; iterations 4, 14, 20)

## Store layout

- **SRD-5** — When the store-layout marker (`READINESS_STORE`, bucket
  `_readiness`, name `store_layout`) names a layout above the running
  release's, start-up refuses with `StoreLayoutNewer`; absent or at the
  release's layout, it starts; a marker that cannot be read fails closed.
  [plan+test] `tests/test_store_layout_check.py::test_a_newer_layout_refuses_start`, `::test_no_marker_or_current_layout_starts`, `::test_an_unreadable_marker_fails_closed`, `tests/test_check_ready_command.py::test_the_store_layout_gate` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-51)

## Versioning

- **SRD-6** — On PostgreSQL, with versioning on or off, `check_ready()`
  refuses a store whose `properties` name index `ix_properties_name_c` is
  missing, INVALID (a build that failed or is still running), or not a
  b-tree on `properties` keyed `(id, name COLLATE "C")` without a predicate
  (storage options and INCLUDE columns accepted); the message names a fix
  that works when the revision is already recorded. With `PropertySchemaNotReady` (a
  `StoreNotReady`; `VersioningNotReady` was removed before 4.1.0, review of 2026-12-02), naming `alembic upgrade
  head`; on DynamoDB nothing is read. (iterations 17) [plan+test] `tests/integration/test_versions_pg_index.py`, `tests/test_versions_config.py` (plans/2026-11-26-version-history-and-restore.md, AC-66)

## Custom backends

- **SRD-7** — `check_ready()` refuses a property or attribute backend that
  lacks `get_range_page` / `get_attr_range_page` (or that cannot be
  resolved), naming the method. [plan+test]
  `tests/test_attribute_list_seams.py::test_a_property_backend_without_the_page_read_is_refused`,
  `::test_a_backend_without_the_list_primitives_is_refused_by_name` (plans/2026-12-02-bounded-list-read.md, AC-21)
- **SRD-8** — `actingweb-check-ready` reports one "properties" gate for the
  index, with or without `--versioning`. [plan+test]
  `tests/test_check_ready_command.py::test_the_properties_gate` (plans/2026-12-02-bounded-list-read.md, AC-29;
  landed on #194)

## Faults

- **SRD-4** — When a check faults, it is tried three times; a refusal for a
  fault has `unavailable` true. [plan+test] `tests/test_startup_check_retry.py` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-16, AC-17)

## Decisions in force

- **SRD-D1** — A start is still refused when the store does not answer after
  the retries; `unavailable` is not permission to serve. (plans/2026-11-19-emm-4-0-adoption-findings.md)
- **SRD-D2** — While an empty store enables itself, no older process may
  create actors in it; the second scan catches one that does. A start on a
  store that already enforces has no such rule. (plans/2026-11-19-emm-4-0-adoption-findings.md)
- **SRD-D3** — A release that re-lays stored rows (re-keyed attributes, a
  list format a previous release cannot read) sets the marker in its
  operator step before its first new-layout write; 4.0.0's layout is 1. (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md)

## Untested

- A start killed between writing the marker and finishing its late pass
  leaves "complete" unchecked (accepted 2026-11-20).
- A system actor saved after the enable's late pass has no creator record;
  `report` lists it as unrecorded (accepted 2026-11-20).
