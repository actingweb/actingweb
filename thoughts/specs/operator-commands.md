# Spec: Operator commands

**Status:** partial (covers: behaviour changed since 2026-11-19)
**Reviewed:** 2026-11-19 by Greger Wedel (with the plan)
**Last changed:** 2026-12-21 by thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md
**ID prefix:** OPC

## Summary

The console commands an operator runs against an application's store
(`actingweb-property-lookup`, `actingweb-unique-creators`,
`actingweb-mark-actors-vouched`, `actingweb-check-ready`,
`actingweb-verify-property-lists` and the others in `pyproject.toml`).
This partial spec covers what the 2026-11-19 plan changed.

## Common

- **OPC-1** — When any operator command starts, it prints the store it will
  read before its first read. [plan+test] `tests/test_operator_command_store.py::test_every_command_prints_the_store_first` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-9)
- **OPC-2** — When a command would write on DynamoDB with `AWS_DB_PREFIX`
  unset or empty, it refuses with exit status 2. [plan+test]
  `tests/test_operator_command_store.py::test_writing_without_a_prefix_is_refused` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-10)

## Reverse lookup

- **OPC-3** — When `report` is given `--properties`, its verdict and fix
  line are about those names and it says where the set came from.
  [plan+test] `tests/test_property_lookup_command.py::test_report_verdict_follows_the_passed_names` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-1)
- **OPC-4** — When `backfill` runs on PostgreSQL, its summary counts the
  rows of the names it covered and those of live actors. [plan+test]
  `tests/test_property_lookup_command.py::TestBackfill::test_the_summary_counts_what_it_read` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-53)
- **OPC-5** — When a backfill collision leaves a name unmarked, the output
  names each colliding actor, the holder of the lookup row, and the two
  ways out. [plan+test] `tests/test_property_lookup_command.py::TestBackfill::test_a_collision_names_the_actors_and_the_ways_out` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-54)
- **OPC-17** — `actingweb-property-lookup backfill` and `report` skip an
  account whose creator is parked. [plan] (plans/2026-12-21-deferred-deletion-and-version-cutoff.md)

## Vouching

- **OPC-6** — When the marking runs, system actors are never marked; a dry
  run shows the marker and, on request, the addresses; `--ids-file` limits
  it. [plan+test] `tests/test_mark_actors_vouched.py` (`test_system_actors_are_never_marked`, `test_dry_run_prints_marker_and_hides_addresses`, `test_ids_file_limits_the_run`) (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-2 to AC-4)
- **OPC-7** — When the marking runs without `--apply`, it writes nothing,
  like every other writing command, and its summary says it was a dry run.
  [plan+test] `tests/test_mark_actors_vouched.py::TestApplyFlag`, `::test_a_dry_run_says_so_in_its_summary` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-55; iterations 7, 16)

## Email as creator

- **OPC-8** — When the sweep passes an unvouched actor, it counts it and
  says the marking comes first. [plan+test] `tests/integration/test_email_as_creator_sweep.py::test_sweep_counts_unvouched` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-5)

## Readiness

- **OPC-9** — When `actingweb-check-ready` runs, it reports each start-up
  gate as ready, ready at first start, or REFUSED with its fix line, writes
  nothing, and exits 0, 1 or 2; only a missing table reads as empty (a
  denied permission is unreadable, exit 2), and reverse lookup is "ready at
  first start" when no actor has a property row, the start's own test.
  It reports a "properties" gate (the PostgreSQL name index) with or
  without `--versioning`, which it prints as an assumption only
  (iterations 17). (plans/2026-11-26-version-history-and-restore.md, AC-66)
  [plan+test] `tests/test_check_ready_command.py` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-11; iterations 5, 6)

## List verification

- **OPC-10** — When `actingweb-verify-property-lists` runs with `--spans`
  or `--sweep-spans`, side rows named for a list with no meta row are
  reported and kept; a list holding newer-format data is reported on a line
  of its own (`NEWER FORMAT`), neither repaired nor swept, and the exit
  status is 3 when nothing else is wrong. [plan+test] `tests/test_verify_property_lists.py` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-27, AC-45)


## Creator uniqueness

- **OPC-11** — `actingweb-unique-creators record --actor ID [--previous
  ADDR] [--apply]` records one actor's current creator without a scan. On
  DynamoDB it writes the missing record (or moves a stale one), conditioned
  on the actor row as read; with `--previous`, after the record step
  succeeded, it releases that address's record when it names this actor. On
  PostgreSQL it only checks (`verified`; `@` values compared
  case-insensitively, provider ids exactly), and `--previous` answers
  `not-kept`. It refuses capitals, reserved values and a system creator on
  another actor, answers `not-enforced` before `enable`, and a dry run writes
  nothing. Record step: `recorded`, `written`, `verified`, `exempt`,
  `would-write` (exit 0); `missing`, `held-by`, `not-enforced`, `changed`,
  `refused` (exit 1). Previous step: `released`, `absent`, `not-kept`,
  `would-release` (exit 0); `not-this-actor`, `changed` (exit 1); `skipped`
  when the record step failed or before `enable` (exit 1); for an actor
  whose creator is now exempt the record step answers `exempt` and
  `--previous` is still released (iterations entry 6); an unusable `--previous` is refused before any
  record is read or written (exit 1). A store fault exits 2. [plan+test]
  `tests/integration/test_unique_creators_record.py`,
  `tests/test_unique_creators_command.py` (`test_record_*`),
  `tests/integration/test_unique_creators_record.py::test_previous_is_released_for_an_exempt_creator` (plans/2026-11-21-trust-request-answer-secret.md, AC-23 to AC-31, AC-37 to AC-40)
- **OPC-12** — `enable`, an empty store's first start, `resolve` and
  `report`'s unrecorded list never record a reserved `#…` creator. On
  DynamoDB actors sharing one form no duplicate group, and `report` lists
  one as `reserved creator` (informational); on PostgreSQL, which has no
  records, `resolve` groups them like any other value. [plan+test]
  `tests/integration/test_unique_creators_record.py::test_enable_never_records_a_reserved_creator`,
  `::test_resolve_never_records_a_reserved_creator` (plans/2026-11-21-trust-request-answer-secret.md, iterations entries 4 and 5)
- **OPC-16** — `actingweb-unique-creators report` labels a parked creator
  as closed and waiting for its finish. [plan+test]
  `tests/integration/test_unique_creators_record.py::test_report_labels_a_closed_account` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md; no AC)

## Versions

- **OPC-13** — `actingweb-versions report [--actor ID]` and `purge (--actor
  ID | --ids-file F) [--live] [--apply]`: a dry run writes nothing; each id
  is printed as live or gone; a live actor is purged only with `--live`; an
  id as the orphan report prints it (`{id}$ver`) names its actor.
  `actingweb-deletions resume` purges the versions of an unfinished deletion
  before marking it finished. `report` prints the floor row apart from the
  version rows; `purge` of an actor removes it. [plan+test] `tests/test_versions_command.py`,
  `tests/test_versions_removal.py` (plans/2026-11-26-version-history-and-restore.md, AC-65, AC-38; iteration 10), `tests/test_versions_command.py::test_the_floor_row_is_not_counted_and_is_purged` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-68)
- **OPC-14** — `actingweb-verify-orphans` treats `{id}$ver` as its actor's
  partition; the reverse lookup's empty-store test ignores `$ver`
  partitions. [plan+test] `tests/test_verify_orphans.py`, `tests/test_versions_config.py` (plans/2026-11-26-version-history-and-restore.md, AC-58, AC-1)

## Deletions

- **OPC-15** — `actingweb-deletions report` lists a begun deferred
  deletion as `waiting` with `begun_at` and exits 0 for it, or 1 when it is
  older than `--max-wait`; `resume --apply` wipes a deferred deletion only
  when its id is named, and says no hooks ran; `clear` refuses a parked
  account or a deferred marker. [plan+test] `tests/test_deletions_command.py::TestWaiting` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-54, AC-55, AC-84, AC-90)

## Decisions in force

- **OPC-D1** — A backfill collision leaves the name unmarked; the start stays
  refused until an operator removes the duplicates or accepts them with
  `mark-complete --force`. (plans/2026-11-19-emm-4-0-adoption-findings.md)
- **OPC-D2** — An operator command never treats a missing table or the
  default prefix as an empty store. (plans/2026-11-19-emm-4-0-adoption-findings.md)
- **OPC-D3** — A command cannot see what an application sets in its
  builder; each such setting has a flag, and the command prints what it
  assumed. (plans/2026-11-19-emm-4-0-adoption-findings.md)
- **OPC-D4** — `record` neither lowercases a stored creator, nor writes
  before `enable`, nor searches for orphans; `resolve`, `enable` and `report`
  do those. It is never run beside `disable` (its write is not conditioned on
  the backfill-complete item). (plans/2026-11-21-trust-request-answer-secret.md, owner 2026-11-21)

## Untested

- OPC-9's "writes nothing" rests on a test that patches every probe and on
  the manual run of 2026-11-19.
- OPC-17 — no test asserts that `backfill` and `report` skip a parked
  account (plans/2026-12-21-deferred-deletion-and-version-cutoff.md).
