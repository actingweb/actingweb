# Spec: Version history

**Status:** partial (covers: behaviour added by plans/2026-11-26-version-history-and-restore.md)
**Reviewed:** 2026-12-01 by Greger Wedel (with the plan)
**Last changed:** 2026-12-21 by thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md
**ID prefix:** VHS

## Summary

An application keeps explicit snapshots of a property, an attribute or a
list element (filed under a key it passes), lists and reads them, and writes
one back with the item's own write. Nothing is versioned automatically.
Tests: `tests/test_versions_*.py`, `tests/integration/test_versions_*.py`.

## Configuration

- **VHS-1** — Versioning is off unless `with_versioning()` is called; off,
  nothing is stored and every version call but `purge` raises
  `VersioningNotConfigured`; versions written earlier are kept and listed
  when it is on again. [plan+test] `test_versions_config.py` (plans/2026-11-26-version-history-and-restore.md, AC-1 to AC-3, AC-51)

## Taking

- **VHS-2** — A version holds the passed JSON value, or the current value of
  a property or attribute read from the store, with an id above every stored
  one, a timestamp (the take's, or the one passed), metadata, its bytes and
  the SHA-256 of its canonical JSON text. [plan+test] `test_versions_store.py` (plans/2026-11-26-version-history-and-restore.md, AC-4, AC-5, AC-8, AC-9, AC-53, AC-82, AC-83)
- **VHS-3** — Keys, metadata and content are bounded; content a write would
  store as a delete (any falsy value for an attribute, `None` and `""` for
  a property) and a property's or an attribute's content that the item's
  row cannot hold are refused; an element's content is bounded by
  `max_bytes` alone, and `max_bytes` by 9,999 body rows of 350,000 bytes.
  [plan+test] (plans/2026-11-26-version-history-and-restore.md, AC-49, AC-50, AC-60, AC-68, AC-99; iterations 21, 22)
- **VHS-4** — Concurrent takes of one item are all stored under distinct
  ids; a version a take reports reads back. [plan+test] `test_versions_races.py` (plans/2026-11-26-version-history-and-restore.md, AC-91, AC-92; iterations 1, 2, 15)

## Retention

- **VHS-5** — With `max_versions=N`, app-wide or passed to the take, a take
  removes the unpinned versions older than the newest N, never the one it
  wrote; nothing else trims. A version is pinned at the take or with
  `pin`, and a pin that lands while a take trims keeps the version. A take
  trims when the versions it read before storing its own were at or over
  the limit; takes that overlap below the limit can leave more than N until
  the next take.
  [plan+test] (plans/2026-11-26-version-history-and-restore.md, AC-6, AC-7, AC-52, AC-72, AC-75, AC-84, AC-85, AC-93; plans/2026-12-07-4-1-0rc2-fixes.md, AC-6, AC-8: `test_versions_store.py::TestLimitedTake`, `test_versions_races.py::test_takes_overlapping_below_the_limit_are_trimmed_by_the_next_take`)
- **VHS-20** — A take under a version limit, with the item below it, makes
  the store calls of a take with no limit (on DynamoDB 3 `GetItem`, 2
  `PutItem`, 1 `Query`, 1 `UpdateItem`: one read is the floor); its one
  query returns every version id of the item. A take at the limit makes the
  calls rc1 made.
  [plan+test] `test_versions_store.py::TestCost::test_take_cost_under_a_configured_limit`, `::test_take_cost_at_the_limit` (plans/2026-12-07-4-1-0rc2-fixes.md, AC-5, AC-19), `test_versions_store.py::test_a_take_reads_the_floor_once` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-69)

## Invisibility

- **VHS-6** — Versions appear in no listing, HTTP answer, peer answer, diff
  or reverse lookup, fire no hook, and cost a read of current values
  nothing. [plan+test] `test_versions_invisibility.py`, `integration/test_versions_http.py` (plans/2026-11-26-version-history-and-restore.md, AC-10 to AC-16, AC-43)

## Reading

- **VHS-7** — `all()` is newest first without content; `get` takes an id or
  `-x`; iteration yields content; names and keys are listed with their
  newest version, a pending rename included. [plan+test] (plans/2026-11-26-version-history-and-restore.md, AC-17 to AC-22, AC-45, AC-69, AC-74)

- **VHS-15** — `all(limit=N, before=id)` returns at most N versions
  newest first (N from 1 to 1,000), older than `id` when given (also a
  removed one), reading about N heads; `all()` without arguments is
  unchanged. [plan+test] `tests/test_versions_store.py::TestBoundedListing` (plans/2026-12-02-bounded-list-read.md, AC-30 to AC-32, AC-35)
- **VHS-16** — `get(-x)` reads at most about `x` heads. [plan+test]
  `tests/test_versions_store.py::TestBoundedListing::test_get_minus_x_reads_x_heads` (plans/2026-12-02-bounded-list-read.md, AC-33)
- **VHS-17** — A limited listing from the newest repairs a lagging marker
  as an unlimited one does; one with `before` never writes. A capped read
  never deletes the marker. [plan+test]
  `::test_a_limited_listing_repairs_a_lagging_marker`,
  `::test_paging_past_the_end_keeps_the_marker`,
  `::test_past_the_cap_the_read_stays_bounded_and_keeps_the_marker` (plans/2026-12-02-bounded-list-read.md, AC-34)
- **VHS-18** — Malformed head rows are skipped by a limited listing and by
  `get(-x)`, which count valid heads. [plan+test]
  `::test_a_malformed_newest_head_is_skipped` (plans/2026-12-02-bounded-list-read.md, AC-36)

- **VHS-19** — A bounded read that meets a run of malformed head rows
  longer than it covers (about 1,000) raises `VersionHeadsUnreadable`
  instead of answering short, reads no further, and keeps the marker.
  [plan+test] `tests/test_versions_store.py::TestBoundedListing::test_past_the_cap_the_read_stays_bounded_and_keeps_the_marker`
  (plans/2026-12-02-bounded-list-read.md, AC-38; iterations entry 1)

## Writing back

- **VHS-8** — There is no restore call. The content read from a version,
  written with the item's normal write, makes the current value what it was
  at the take; that write fires its own hooks and diff. A take inside a
  property's put hook holds the value being replaced. [plan+test] (plans/2026-11-26-version-history-and-restore.md, AC-61, AC-76, AC-86)

## Removal

- **VHS-9** — Versions survive a normal delete; they go with `remove`,
  `remove_all`, `delete_with_versions`, `purge`, the bucket, the actor and
  an adoption clean. `remove_all` without a cut-off and `rename` leave body
  rows no head names for 15 minutes (a take in flight); with a cut-off,
  `remove_all` removes them by id; `purge` removes everything.
  [plan+test] `test_versions_removal.py` (plans/2026-11-26-version-history-and-restore.md, AC-33, AC-35 to AC-39, AC-56, AC-64, AC-71; iterations 2, 13), `test_versions_cutoff.py::TestRemoval::test_no_row_at_or_below_remains`, `::test_without_a_cutoff_the_grace_still_applies` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-2, AC-4)
- **VHS-21** — A purge's bulk deletes grow with the rows removed, not with
  the number of items: it reads its scope once, deletes head rows, then
  body rows (never in one bulk delete), then the item markers, in chunks of
  1,000 names. An interrupted purge keeps the marker of every item that
  still has rows and lists no version whose content is gone; a repeat
  finishes. A take racing its last sweep can still leave rows the next
  purge removes.
  [plan+test] `test_versions_removal.py::TestPurge` (plans/2026-12-07-4-1-0rc2-fixes.md, AC-1 to AC-4, AC-20; iterations 1, 6)
- **VHS-22** — `remove_all(up_to=cutoff)` removes every row of the item
  whose version id is at or below the cut-off, with or without a head,
  whatever its age, heads before bodies in separate calls; versions above
  stay; the marker goes when no head remains and otherwise names the newest
  one; a repeat at any delay finishes a stopped one; a pinned version at or
  below the cut-off goes too. [plan+test] `test_versions_cutoff.py::TestRemoval` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-1 to AC-7)
- **VHS-23** — A cut-off above the actor's floor, or one given when the
  actor has no floor, is refused; a cut-off is a value a mint returned.
  [plan+test] `test_versions_cutoff.py::TestRemoval::test_a_cutoff_above_the_floor_is_refused`, `::test_a_cutoff_with_no_floor_is_refused` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-81)
- **VHS-24** — A take that started after the mint returned and completes
  during the removal reads back whole. [plan+test] `test_versions_cutoff.py::TestRaces::test_a_take_started_after_the_mint_reads_back` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-8)
- **VHS-25** — Removal by prefix takes the same cut-off and applies it to
  every key the listing shows under the prefix. [plan+test] `test_versions_cutoff.py::TestPrefix::test_removal_by_prefix_up_to_a_cutoff` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-65)
- **VHS-10** — Replica buckets, library buckets and system actors are
  refused. [plan+test] (plans/2026-11-26-version-history-and-restore.md, AC-40)

## Cut-offs

- **VHS-26** — A cut-off minted for a key or a prefix is at or above every
  version stored there, and every take that starts after the mint returned
  gets an id above it, whatever its process clock, on a fleet where every
  process runs 4.2. [plan+test] `test_versions_cutoff.py::TestMint` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-10 to AC-12, AC-66, AC-67)
- **VHS-27** — A take reads the floor once; a floor read that faults or a
  floor row that cannot be parsed makes the take raise and store nothing.
  [plan+test] `test_versions_store.py::TestCost`, `::test_a_take_reads_the_floor_once`, `test_versions_cutoff.py::TestMint::test_an_unparseable_floor_stops_the_take`, `::test_a_take_whose_floor_read_faults_stores_nothing` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-69, AC-82)

## List elements

- **VHS-11** — An element's versions are filed under a key the application
  passes, per actor (property lists) or per bucket (attribute lists); they
  are unaffected by the list and survive its deletion; removal by key prefix
  removes exactly the matching histories. [plan+test] `test_versions_elements.py` (plans/2026-11-26-version-history-and-restore.md, AC-29, AC-32, AC-55, AC-70)
- **VHS-12** — `rename(new_key)` moves a history with its ids, timestamps,
  digests and pins; a new key with versions, also one gained while the
  rename records itself, is refused when the old key holds versions, and an
  old key that holds none returns 0 whatever the new key holds (a pending
  rename to another key is refused first); while a rename is pending, a take,
  `pin`, `unpin`, `remove`, `remove_all` and a cut-off removal under the old
  key are refused; a rename that cannot finish raises `DbContention` and a
  repeat finishes it. [plan+test] (plans/2026-11-26-version-history-and-restore.md, AC-63, AC-89, AC-94 to AC-96, AC-98; iterations 5, 6, 11 to 13, 20), `test_versions_cutoff.py::TestRemoval::test_a_pending_rename_refuses` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-9)

## Stored format and contention

- **VHS-13** — The marker, head and body rows 4.1.0 writes are pinned as
  literals in `tests/test_versions_codec.py`; a plan that changes one adds
  its literal and keeps these (PLS-D12). [plan+test] (plans/2026-11-26-version-history-and-restore.md, AC-88)
- **VHS-28** — The floor row is pinned as a literal beside the 4.1 rows; it
  is written by a mint only. [plan+test] `test_versions_codec.py::test_the_floor_row_literal`, `test_versions_command.py::test_the_floor_row_is_not_counted_and_is_purged` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-68)
- **VHS-29** — `VersionStore.report()` returns `items`, `versions`,
  `bytes`, `orphan_bodies` and `floor`: 1 when the actor has a floor row,
  else 0 (also after the actor's wipe). [plan+test] `test_versions_command.py::test_the_floor_row_is_not_counted_and_is_purged` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-68, AD-1; iteration 25)
- **VHS-14** — A conditional write that loses its compare is tried five
  times, with a pause of at most 25 ms; `pin`, `unpin` and the first write
  of a `rename` then raise `DbContention` and have changed nothing; marker
  upkeep logs a WARNING and is repaired by the next `all()` or take.
  [plan+test] (plans/2026-11-26-version-history-and-restore.md, AC-89, AC-90)

## Decisions in force

- **VHS-D1** — Versions live in the `{actor_id}$ver` partition of the
  properties table, for attributes too; a release that moves them migrates
  them. (plans/2026-11-26-version-history-and-restore.md)
- **VHS-D2** — An attribute version holds data only; written back, it has a
  TTL only if the application passes one. (plans/2026-11-26-version-history-and-restore.md)
- **VHS-D3** — A take and the write that follows it are two store calls;
  each kind has a conditional write (`update_by_handle`,
  `conditional_update_attr`, `replace_if_equal`). (plans/2026-11-26-version-history-and-restore.md)
- **VHS-D4** — Order is the order of the takes, not of their timestamps. (plans/2026-11-26-version-history-and-restore.md)
- **VHS-D5** — Versioning writes no store-layout marker: it adds rows and
  re-lays none. A process on 4.0.x does not know `$ver`: versioning is
  turned on only when every process runs 4.1. (plans/2026-11-26-version-history-and-restore.md)
- **VHS-D6** — A take racing an actor delete is not prevented: it can leave
  rows that `actingweb-versions purge` removes. (plans/2026-11-26-version-history-and-restore.md)
- **VHS-D7** — No automatic versioning and no wire surface. (plans/2026-11-26-version-history-and-restore.md)
- **VHS-D8** — Takes that overlap below the limit may leave more than N
  until the next take (owner, 2026-12-07). (plans/2026-12-07-4-1-0rc2-fixes.md)
- **VHS-D9** — A purge reads its whole scope before its first delete; one
  interrupted during that read has deleted nothing (owner, 2026-12-07). (plans/2026-12-07-4-1-0rc2-fixes.md)
- **VHS-D10** — One floor row per actor; a mint raises it and never lowers
  it; it stays until a purge of the whole actor or the account's wipe. (plans/2026-12-21-deferred-deletion-and-version-cutoff.md)
- **VHS-D11** — The safe sequence mints cut-offs only once every process
  runs 4.2: a 4.1 take reads no floor. A single deploy accepts that window
  (owner, 2026-12-21). (plans/2026-12-21-deferred-deletion-and-version-cutoff.md)
- **VHS-D12** — A take that minted its id before a cut-off was minted and
  writes its head after the removal can list a version without content
  (owner, 2026-12-21). A key renamed between a mint and the removal keeps
  its versions under the new key. Both are on the Untested list. (plans/2026-12-21-deferred-deletion-and-version-cutoff.md)

## Untested

- A take that lands during a purge's last sweep and leaves its version
  listed without its content (VHS-21; documented, not reproduced in a test;
  plans/2026-12-07-4-1-0rc2-fixes.md).
- A take host whose clock lags the sweeper's by more than the 15-minute
  grace mints ids that look old enough to sweep (second verification, note).
- Two takes that draw equal 64-bit random parts and mint one id (accepted,
  iteration 16).
- A take that minted its id before a cut-off was minted and writes its head
  after the removal, listing a version without content (VHS-D12; accepted,
  owner 2026-12-21; plans/2026-12-21-deferred-deletion-and-version-cutoff.md).
- A key renamed between a mint and the removal keeps its versions under the
  new key (VHS-D12; plans/2026-12-21-deferred-deletion-and-version-cutoff.md).
