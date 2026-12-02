# Spec: Properties

**Status:** partial (covers: conditional writes, added by plans/2026-11-26-version-history-and-restore.md)
**Reviewed:** 2026-12-01 by Greger Wedel (with the plan)
**Last changed:** 2026-12-01 by thoughts/plans/2026-11-26-version-history-and-restore.md
**ID prefix:** PRP

## Summary

An actor's plain properties, through `actor.properties`. This partial spec
covers the conditional writes (4.1).

## Conditional writes

- **PRP-1** — `replace_if_equal`, `set_if_absent` and `delete_if_equal`
  write only when the property holds the expected stored string, or does
  not exist, and say whether they wrote; a write that happened runs the put
  hook (not the delete) and registers the plain write's diff; a lost one
  registers none. They work with versioning not configured. [plan+test]
  `tests/test_property_conditional_writes.py` (plans/2026-11-26-version-history-and-restore.md, AC-77 to AC-80, AC-87)
- **PRP-2** — A reverse-lookup indexed name, a `list:` name, a name with a
  control character, a value that would delete and a non-string
  `expected` are refused; `set_if_absent` on a list's name raises
  `ListNameTakenError`. [plan+test] (plans/2026-11-26-version-history-and-restore.md, AC-81)
- **PRP-3** — After a conditional write the store object returns the stored
  string; after a lost one it reads the store again. [test]
  `tests/test_versions_races.py::test_a_conditional_write_of_an_object_caches_the_stored_string` (plans/2026-11-26-version-history-and-restore.md, iteration 9)

## Decisions in force

- **PRP-D1** — The views handed to peers and clients have no conditional
  write. (plans/2026-11-26-version-history-and-restore.md)
- **PRP-D2** — Plain and conditional writes share one value encoding. (plans/2026-11-26-version-history-and-restore.md)

## Untested

- (none)
