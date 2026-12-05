# Research: the consumer's evaluation of the 4.1.0 draft for version history, triaged

**Date:** 2026-12-04
**Plan:** thoughts/plans/2026-11-26-version-history-and-restore.md (done; verified 2026-12-02)
**Source:** `thoughts/inbound/emm-version-history-feedback.md`, filed
2026-12-03 by the Emm AI repository (`actingweb_mcp`, `main` at `b6826aee`,
on 4.0.0), out of the research for Emm's version-history beta
(`actingweb_mcp/thoughts/research/2026-12-03-version-history.md`). Finding 8
was added the same day from Emm's implementation.
**Checked against:** this branch (`release/4.1.0-pre-release-review`) at
`0bc0855`, and `../actingweb_mcp` on its branch `version-history` at
`075c6da7` (not the `main` commit the report names; the files it cites are
there). Probes ran on DynamoDB Local and PostgreSQL on 2026-12-04 from a
scratch test that was not kept.

**State:** the report is deleted; this note is the record. The owner
decided on 2026-12-04: finding 8 is fixed in rc1; finding 4 is a guide
pattern, with no library call; finding 2's ceiling is enforced at configure
time and documented. All of "For 4.1.0rc1" below was applied the same day
as iterations 20 to 22 of the plan
(`thoughts/plans/2026-11-26-version-history-and-restore.iterations.md`),
uncommitted on this branch. `todo/versions-export-import.md` gained the
DB-layer case (finding 7).

## What the check changed

- **Finding 8 is a defect against the guide's own advice**, not only an
  ordering nicety. The guide says "repeat the rename on a retry"
  (`docs/guides/version-history.rst:444-446`); a repeat after a rename that
  finished raises `VersionKeyExists` on both backends.
- **Finding 3's count is exact.** An element take at `max_versions=20` with
  one version to trim is 9 DynamoDB calls, measured. The guide's "a take of
  passed content skips the value read" holds for a property (1 point read)
  and not for an element (2: the pending-rename check reads the marker).
- **Finding 2's ceiling is not a practical one.** The parts cap is
  9,999 × 350,000 bytes, about 3.5 GB; content over it raises
  `ValueError`, not `VersionTooLarge`. The row count is right: 12 body
  rows for a 4,000,000-byte document, 13 at 4,200,000. Both sizes work on
  both backends.
- **Finding 6 is partly wrong.** The library can already list every actor
  with versions: `actingweb-versions report` without `--actor` (one scan of
  the properties table, an operator credential). The limit that remains is
  that the application's serving role has no such listing.
- **Finding 5's `remove(id)` works, and has the lag the sweep already
  has.** The marker is resynced, but through `_upkeep`, which logs a store
  fault and returns. A restored item whose marker still says "deleted"
  would lose its history to the sweep.
- **Finding 4 is served by a pattern, with a limit.** Neither proposed
  shape can be atomic with the element's write. A skip keyed on the run
  (session) of the newest version coalesces a burst with what ships; a skip
  keyed on what the last take recorded does not, because a head cannot be
  updated after a skipped take.
- **Findings 1 and 7 are true as written.**

## Findings

### 1. The 400 KB sentence does not hold for list elements — confirmed

- **Checked.** `_check_row_fits` (`actingweb/versions.py:1767-1785`) is
  called only from `ItemVersions.take` (`:1726`). `ElementVersions.take`
  (`:1816-1851`) goes straight to `_take`, which checks `max_bytes` only
  (`_check_size`, `:1203-1211`). A 4,200,000-byte element take and its
  `get` round-trip on DynamoDB Local and on PostgreSQL.
- **Result.** True. The guide's sentence (`version-history.rst:79-81`)
  sits in the property and attribute section and says "the item's own
  row", which is accurate there; the "List elements" section says nothing
  about size, and `ElementVersions.take`'s docstring says `VersionTooLarge`
  "as `ItemVersions.take`", which is wrong for the row check. The class
  docstring of `VersionTooLarge` (`:164`) has the same gap.
- **Disposition.** rc1, text only: the row check applies to a property and
  an attribute (a version that could not be written back is refused); an
  element version is bounded by `max_bytes` alone. Guide ("List elements"
  and the sentence at 79-81) and the two docstrings.

### 2. `max_bytes` has no stated upper bound or cost — confirmed; owner decision

- **Checked.** `configure_versioning` requires an int of at least 1
  (`actingweb/config.py:179-181`); the default is 2 MiB (`:100`).
  `split_parts` refuses more than `MAX_PARTS = 9999` parts with
  `ValueError` (`actingweb/property_list_span.py:172,511-512`); at
  `BODY_PART_BYTES = 350_000` (`versions.py:95`) that is about 3.5 GB.
  Measured on DynamoDB Local, a 4,200,000-byte element take with
  `max_versions=20` and one version to trim: 15 `PutItem` (13 body rows,
  the marker's create, the head), 3 `GetItem`, 2 `Query`, 1 `UpdateItem`,
  1 `DeleteItem`. Emm sets `with_versioning(max_versions=..., max_bytes=...)`
  in `emm:application.py:600`.
- **Result.**
  - A `max_bytes` of about 4.2 MB is supported. Nothing but memory and the
    request's time bounds it below 3.5 GB.
  - The report's 12 body rows are right for a 4,000,000-byte document
    (350,000 bytes a row); the probe's 4,200,000 bytes took 13.
  - The body rows are written one `PutItem` at a time, each about 342
    write units, all to the one partition `{id}$ver`. DynamoDB's limit for
    one physical partition is 1,000 write units per second (AWS, "Best
    practices for designing and using partition keys", read 2026-12-04:
    https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/bp-partition-key-design.html); a 4.2 MB take is about 4,100
    units, so under sustained writing it is paced or throttled over
    several seconds. Not measured: DynamoDB Local does not throttle. A
    spanned list item of the same size pays the same on `{id}$aux`, which
    Emm's documents already do.
  - Reading it back is a range read of the body rows: 5 `Query` pages at
    DynamoDB's 1 MB per page.
  - A value over the parts cap raises `ValueError` from `split_parts`
    where the contract says `VersionTooLarge`. Reaching it needs a
    `max_bytes` above 3.5 GB.
- **Options.** (a) Document: the guide's cost section gets a worked
  multi-megabyte take, and the configuration reference says `max_bytes`
  has no upper bound other than 9,999 body rows. (b) Also refuse a
  `max_bytes` over `BODY_PART_BYTES * MAX_PARTS` at configure time
  (`ValueError`, as `list_item_max_bytes` is checked,
  `property_list_span.py:144`), so the `ValueError` at the take cannot
  happen. (b) is five lines and one test; recommended.

### 3. An element take pays a read the cost section leaves out — confirmed

- **Checked.** Measured with `count_dynamodb_operations` on DynamoDB
  Local. An element take, first through a store: 3 `GetItem`, 2
  `PutItem`, 1 `Query`, 1 `UpdateItem`. A later one: 2 `GetItem`, 2
  `PutItem`, 1 `Query`, 1 `UpdateItem`. With `max_versions=20` and 21
  versions: 3 `GetItem`, 2 `PutItem`, 2 `Query`, 1 `UpdateItem`, 1
  `DeleteItem` (9 calls). A property take of passed content through the
  same store: 1 `GetItem`, 2 `PutItem`, 1 `Query`, 1 `UpdateItem` (2
  `Query` with `max_versions=20`).
  `tests/test_versions_store.py::TestCost::test_take_cost_per_kind` pins
  the property and attribute counts and has no element case.
- **Result.** True, and Emm's "about 9" is exact. The extra read is
  `ElementVersions._refuse_pending_rename` (`versions.py:1877-1878`).
- **Disposition.** rc1: the cost section says an element take reads the
  marker once more (the pending-rename check) and so costs what a take of
  the current value costs; `test_take_cost_per_kind` gains the element
  counts so the sentence is pinned.

### 4. Coalescing a burst — real; a guide pattern serves it; owner decision

- **Checked.** A version's head is created, never overwritten
  (`versions.py:1273-1283`); only a pin changes it. Ids sort in take order
  (VHS-D4) and a trim counts versions (VHS-5). A take and the element's
  write are two store calls (VHS-D3). `all(limit=1)` is one page read and
  one marker read.
- **Result.**
  - A conditional take inside the library would do the same read of the
    newest head before deciding, and could not be atomic with the
    element's write. It saves the application a few lines and no store
    call.
  - Replacing the newest version in place breaks what the stored format
    relies on (a head is immutable apart from its pin; a reader holding an
    id gets the content it listed) and changes VHS-13's pinned rows. It is
    a design, not a patch.
  - A pattern works with what ships: the take carries the run in its
    metadata (`{"session": s, "by": writer}`), and an edit skips its take
    when `all(limit=1)` shows a newest version of the same run. Probed on
    DynamoDB Local: four edits of one session leave one version holding the
    value before the burst; another session's edit takes its own and ends
    the run; a write that did not land loses nothing. Two calls for a
    skipped take against six or more for a taken one.
  - Its limit: it holds only while every writer of the element takes
    through the check. A writer that takes no version inside a run is
    covered by no version, unless the element itself carries a last-writer
    stamp that the check also compares.
  - The first pattern tried here did not coalesce and is not in the guide:
    recording the digest of the value about to be written, and skipping
    while the element still holds it, takes every second edit, since the
    recorded digest cannot follow a skipped take. That gap is what the
    report's two shapes were aimed at, so option (b) has more behind it
    than "a few lines saved": it would let the newest head follow the run.
- **Options.** (a) The guide shows the pattern next to the digest-skip
  example. Recommended for rc1. (b) A `take(..., unless=...)` in a later
  minor, if the pattern is shown to be written wrongly by callers; nothing
  measured asks for it. (c) Replace-in-place: declined unless a consumer
  shows a need the pattern cannot meet.

### 5. Leaving the "deleted" state is not described — confirmed, with a lag to state

- **Checked.** `remove(id)` deletes the version and calls `_upkeep`
  (`versions.py:1552-1583`). Probed on both backends: after removing the
  version marked `{"deleted": True}`, `list_elements(prefix)` shows the
  previous version's metadata as newest. `_upkeep` (`:1410-1419`) logs a
  `DbError` and returns, and `ElementVersions.remove` is refused under a
  pending rename.
- **Result.** True. Either way out works: remove the mark, or take again
  (a take advances the marker and repairs a lagging one). A `remove` whose
  marker write faulted leaves the listing saying "deleted", and the
  guide's sweep would then `remove_all()` the history of a restored item
  after the period. `all()` repairs it, as the guide already says for the
  take before the delete.
- **Disposition.** rc1, guide ("Keeping deleted items for a period"): on
  restore, write the item back and either remove the marked version or
  take again; after a `remove`, call `all()`, for the same reason as after
  the take. The sweep can also check that the item is absent before it
  removes a history, which costs it one read per candidate.

### 6. The age sweep needs a way to find actors — partly wrong

- **Checked.** `actingweb/maintenance/versions.py:43-64`
  (`version_actor_ids`) lists every actor id with a `$ver` partition from
  one scan of the properties table; `actingweb-versions report` without
  `--actor` prints them (`docs/guides/database-maintenance.rst:157-159`).
  The DynamoDB properties table has no TTL attribute
  (`actingweb/db/dynamodb/property.py`: none declared). The 2026-11-27
  triage (finding 6) recorded the same limit for an actor that never
  returns, and the owner chose no retention-by-age call.
- **Result.** The limit is real for a job that runs with the serving role
  and walks actors on activity. It is not true that nothing lists the
  actors: the operator command does, at the price of a table scan and an
  operator credential. It lists actors with versions, not actors with
  deleted items; the sweep still reads each one's listing.
- **Disposition.** rc1, guide, two sentences: the sweep visits the actors
  the application gives it, so an account that never returns keeps its
  deleted content until a job visits it or the account is deleted; an
  operator job can take its actor ids from `actingweb-versions report`.
  No library change. A TTL attribute stays out: a version's lifetime is a
  count, not an age (plan line 102, owner).

### 7. A DB-layer re-create leaves stale `$ver` rows — confirmed

- **Checked.** Only a create with a caller-supplied id clears `{id}$ver`
  (VHS-9; guide "Storage", `version-history.rst:486-489`).
  `emm:scripts/ops/restore_actor.py` reads the actor's own partition and
  `{id}$aux` (`fetch_table`, `:469-477`) and never names `$ver`; its apply
  writes rows in place and creates no actor through the library.
- **Result.** True. Version rows of the wiped actor stay and sit under the
  keys of whatever the copy wrote. With keys that are item ids kept across
  the copy, the histories are the same items' histories from a later
  time than the restore point, which is confusing more than wrong; with
  reused keys they are another item's.
- **Disposition.** rc1, guide ("Storage"), one sentence: a tool that
  replaces an actor's rows in the store, without a create, clears or
  copies `{actor_id}$ver` itself (`actingweb-versions purge --actor`).
  `todo/versions-export-import.md` gains the case.

### 8. `rename()` refuses an empty source when the target has versions — confirmed, a defect

- **Checked.** In the record loop of `ElementVersions.rename`
  (`versions.py:1932-1938`) the target's heads are read, and
  `VersionKeyExists` raised, before the source's heads are looked at; the
  empty-source `return 0` sits behind it and only on the no-marker
  branch. Probed on both backends: `a.take(); a.rename("b")` returns 1;
  the same call again raises `VersionKeyExists`; a rename of a key that
  never had versions onto `b` raises it too; an empty source onto an empty
  target returns 0. No test covers a repeat after a finished rename
  (`tests/test_versions_elements.py:304-310` is AC-63, both keys holding
  versions; iterations 5 and 13 of the plan cover a take on the target and
  a repeat after a fault, and give no reason for the order).
  `emm:repositories/version_repository.py:186-199` works around it by
  reading the source on `VersionKeyExists`.
- **Result.** True, and it contradicts the guide: "repeat the rename on a
  retry" (`version-history.rst:444-446`). A request that renamed and then
  failed later is retried, and the retry's rename raises. Nothing is lost
  (the history is under the new key), but the caller sees an error for a
  move that is done.
- **Fix.** When the target has versions, read the source; with no heads
  there is nothing to move: return 0. A source with heads still raises
  `VersionKeyExists` (AC-63 unchanged), and the re-check after a fresh
  record (AC-95) is untouched. A take on the source that has written its
  bodies and not yet its head is treated as today's empty source is: it
  stays under the old key, listed.
- **Disposition.** rc1, as an iteration of the version-history plan: the
  failing test first (`rename` twice; a never-versioned key onto a used
  one; a marker without heads onto a used one), the reorder, VHS-12's
  delta ("a new key with versions is refused when the old key holds
  any"), the guide's rename paragraph, and the ADDED entry's wording if it
  needs it. 4.1 is unreleased, so no FIXED entry.

## The report's other lines

- **`page()` on property lists and conditional property writes for Emm.**
  Emm's own adoption work; nothing to verify here.
- **Single-partition throughput of `{id}$ver`.** Not measured; finding 2
  gives the arithmetic for a multi-megabyte take. The 2026-11-27 triage
  (finding 9) left the same note unverified and promised no threshold.
- **The PostgreSQL index's write cost on Emm's workload.** Not checked.

## For 4.1.0rc1

Applied as iterations 20 to 22 of
`plans/2026-11-26-version-history-and-restore.md`, on this branch:

| Finding | Change | Kind |
|---|---|---|
| 1 | Row check named per kind: guide, two docstrings | text |
| 2 | Worked multi-megabyte cost; the `max_bytes` ceiling enforced at configure time | text + code |
| 3 | Element take cost in the guide; `test_take_cost_per_kind` pins it | text + test |
| 4 | The burst pattern beside the digest-skip example | text |
| 5 | Leaving "deleted": remove or take again, then `all()` | text |
| 6 | The sweep's reach; `actingweb-versions report` for actor ids | text |
| 7 | A DB-layer copy clears `{id}$ver` itself | text |
| 8 | `rename` returns 0 for an empty source; test, VHS-12 delta | code |

`docs/` and `CHANGELOG.rst` name no consumer.

## Todos

- `todo/versions-export-import.md`: extended with the DB-layer re-create
  (finding 7). No new file, no new `INDEX.md` row.
