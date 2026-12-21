# Spec: Actor creation

**Status:** partial (covers: behaviour changed since 2026-11-19)
**Reviewed:** 2026-11-19 by Greger Wedel (with the plan)
**Last changed:** 2026-12-21 by thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md
**ID prefix:** ACR

## Summary

How actors come to exist (the factory `POST /`, sign-in, peers creating
trustees) and what is recorded about them. This partial spec covers the
factory default, vouching and adoption.

## Factory

- **ACR-1** — When a provider builder was called and the application did
  not call `with_open_factory`, `POST /` answers 403; otherwise it creates
  an actor. The default sign-in page offers the provider buttons, and the
  email form when the factory is open or the default provider (the one a
  form POST redirects through) is enabled: with a provider the form signs
  in. [plan+test] `tests/test_factory_open_switch.py::TestClosedByDefaultWithAProvider`, `::TestSignInPageValues`; browser walks 2026-11-20 (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-18, AC-19, AC-47; iterations 1, 17)
- **ACR-2** — When a peer's factory refuses a trustee creation, the caller
  logs a WARNING. [plan+test] `tests/test_actor_peer_creation.py::test_a_closed_factory_is_warned` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-46)
- **ACR-6** — When an actor is created with a caller-supplied id, version
  rows an earlier actor of that id left are removed after its row is
  written and before the create returns; a fault rolls the create back; a
  create that finds the id taken removes nothing. [plan+test]
  `tests/test_versions_removal.py::TestCreate`, `tests/test_versions_races.py::TestCreateRace` (plans/2026-11-26-version-history-and-restore.md, AC-73; iteration 4)
- **ACR-8** — `Actor.create` and `ActorInterface.create` return the creator
  as it is stored (a value with `@` lowercased, any other non-empty value as
  passed, an empty one the default creator), and the `actor_created` hook
  sees the same, with `unique_creator` on and off. `POST /` normalised
  before creating and is unchanged. [plan+test]
  `tests/test_create_returns_stored_creator.py`, `tests/integration/test_create_returns_stored_creator_unique.py` (plans/2026-12-07-4-1-0rc2-fixes.md, AC-14 to AC-17)
- **ACR-9** — A creator of the parked form is refused from every
  caller-facing write, as other reserved values are. [plan+test]
  `tests/test_closed_account_lookups.py::test_the_parked_value_is_refused_before_any_read`, `tests/integration/test_closed_account_release.py::test_no_lookup_by_the_parked_value` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-41)

## Vouching

- **ACR-3** — When `is_vouched()` is called, it answers for the actor's
  current creator and raises when the marker could not be read. [plan+test]
  `tests/test_is_vouched_public.py` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-20)

## Adoption

- **ACR-4** — When a sign-in cleans or replaces an actor, one
  `ACTOR_ADOPTED:` line records it, with no address. [plan+test]
  `tests/test_adoption_log_line.py` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-12)
- **ACR-7** — When a sign-in cleans an actor in place, its versions are
  removed; its properties stay as before. [plan+test]
  `tests/test_versions_removal.py::test_an_adoption_clean_purges_versions` (plans/2026-11-26-version-history-and-restore.md, AC-71)

## Faults

- **ACR-5** — When the store faults under `get_by_id` or `get_by_creator`,
  `DbError` is raised. [plan+test] `tests/test_db_fault_callers.py::TestActorInterfaceLookups` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-7)

## Decisions in force

- **ACR-D1** — A marker being present does not mean vouched; `is_vouched()`
  is the test. A marker with no bound address is vouched for any creator
  (written before the address was recorded). (plans/2026-11-19-emm-4-0-adoption-findings.md)
- **ACR-D2** — Basic auth compares the username with the stored creator
  exactly; it does not normalise it (owner, 2026-12-07). (plans/2026-12-07-4-1-0rc2-fixes.md)

## Untested

- None known.
