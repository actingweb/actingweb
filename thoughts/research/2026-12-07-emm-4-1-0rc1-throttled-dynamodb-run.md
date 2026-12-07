# Research: 4.1.0rc1 on real, throttling DynamoDB, a consumer's run triaged

**Date:** 2026-12-07
**Plan:** thoughts/plans/2026-11-26-version-history-and-restore.md (done)
**Source:** `thoughts/inbound/emm-4-1-0rc1-throttled-dynamodb-run.md`, filed
2026-12-07 by the Emm AI repository (`actingweb_mcp` at `c715003d`), at this
repository's request of the same day (the owner's instruction). The run:
2026-12-07 06:30 to 06:45 UTC, AWS `eu-central-1`, the released
`actingweb==4.1.0rc1` wheel from TestPyPI, on-demand tables created by the
library under a scratch prefix and deleted afterwards.
**Checked against:** `master` at `53728fb` (the rc1 tag), by reading only.
DynamoDB Local does not throttle, and no run against real DynamoDB was made
here.

**State:** the report is deleted; this note is the record. It is the first
run on real DynamoDB since rc1 was tagged. Earlier runs
(`2026-12-04-emm-version-history-purge-throttling.md`) used the working
tree.

## What was measured

Nothing raised: no `DbError`, no `THROTTLED` result, no 503. Every account
`DELETE` answered 204 at the first attempt. 536 throttled or unprocessed
answers in all.

| Step | Wall time | Throttled or unprocessed (operation, partition) |
| --- | --- | --- |
| A: 20 updates of a document of about 4 MB, a version taken each | 7.8 to 18.6 s each | `PutItem` `A$aux` 78, `PutItem` `A$ver` 71, `BatchWriteItem` `A$aux` 1 |
| A: `remove_all()` of the 20 versions | 89.0 s | `BatchWriteItem` `A$ver` 69 and 2 unprocessed, `Query` `A$ver` 5, `DeleteItem` `A$ver` 3 |
| A: account `DELETE` (history already empty) | 3.9 s | none |
| B: 20 updates of a document of about 4 MB | 9.5 to 37.8 s each | `PutItem` `B$ver` 84, `PutItem` `B$aux` 78, `UpdateItem` `B` 68; 6 warnings |
| B: account `DELETE` with the full `$ver` partition | 90.8 s | `BatchWriteItem` `B$ver` 73, `Query` `B$ver` 4 |
| C: 500 list elements, one take each, in a loop | 150.6 s (median 298 ms, p95 325 ms, max 420 ms) | none |
| C: account `DELETE` (500 small histories) | 69.1 s | none |

Requests behind them:

- C's takes: 1,002 `Query`, 1,001 `GetItem`, 1,000 `PutItem`, 500
  `UpdateItem`.
- C's purge: 1,000 `BatchWriteItem`, 530 `Query`.
- B's purge: 87 `BatchWriteItem`, 112 `Query`.

A first run, whose deletes failed on the harness's own mistake (finding 4),
gave the same picture: `remove_all` 87.8 s, the takes 153 s, a purge of
B's `$ver` in 91.9 s with 82 throttled `BatchWriteItem` and 6 throttled
`Query`.

Not covered: an account larger than one Lambda invocation can delete (the
160 MB account of 2026-12-05 took 216 s in one `DELETE`), and load from a
second account at the same time.

## Findings

### 1. The pacing of rc1 holds on real DynamoDB — confirmed, nothing to file

Every throttle on a paced path (`BatchWriteItem`, and `PutItem` in `$ver`
and `$aux`) was absorbed. The give-up branch (`THROTTLED`) still has never
fired on real DynamoDB.

The report classes 3 of A's 71 throttled `PutItem` in `$ver` as "unpaced
lambda in `_take`". The tree has no unpaced write into `$ver`: `set`,
`create_if_not_exists`, `delete_if_value_equals` and `set_if_value_equals`
of `actingweb/db/dynamodb/property.py` all go through `_paced_write`, and
the lambdas there are its arguments. Those three were most likely paced;
not established from the report alone.

### 2. The list metadata touch is where throttles on an unpaced path show — known, now with numbers

68 throttled `UpdateItem` on the actor's own partition, during B's 4 MB
updates: 66 from `update_by_handle` > `_replace_metadata` >
`set_if_value_equals`, 2 from `_probed_write` > `set_if_value_equals` (the
head write). Six became the warning "advisory metadata touch hit a backend
fault after the item write committed" (`actingweb/list_core.py`,
in `_v2_touch_metadata`): the item write had landed, `count_hint` and
`updated_at` were not moved.

- **Checked.** `_paced_write` paces only partitions ending `$ver` or
  `$aux`; a write to `{actor_id}` is tried once on top of the SDK's
  retries. The warning text and the call chain are as reported.
- **Result.** Known as "single writes to the actor's own partition" in
  `thoughts/todo/dynamodb-throttle-pacing-gaps.md` (seven throttles in the
  run of 2026-12-05). This run has 68 and the first visible consequence.
  Nothing failed: the touch is advisory. The two head-write throttles
  cleared on the SDK's retries; one that did not would have raised
  `DbError` from `update_by_handle`.
- **Why B and not A.** Not established. Both did the same 20 updates.

The 9 throttled `Query` in `$ver` (5 in `remove_all`, 4 in the purge) are
the todo's "range reads" item; all cleared on the SDK's retries, as on
2026-12-05 (18 then).

### 3. A purge of many small histories costs two batch writes and a range read per item — new

500 elements with one version each took 69 s to purge with no throttle:
1,000 `BatchWriteItem` and 530 `Query`.

- **Checked.** `VersionStore._purge_scope` (`actingweb/versions.py`) loops
  over the markers and, for each, reads the item's rows (one `Query`),
  deletes them (one `batch_delete`) and deletes the marker (a second
  `batch_delete` of one name). Nothing is shared between items.
- **Result.** Confirmed. About 138 ms an item; at that rate an account
  with more than about 850 small histories does not finish its purge in a
  120-second request, and 200 do not finish behind a 29-second gateway.
  The delete is resumable, so the cost is repeated calls, not lost data.
  Filed: `thoughts/todo/versions-purge-per-item-cost.md`.

### 4. `create` returns the creator as passed; Basic auth accepts only the stored spelling — new

The first run's actors had a creator with capital letters and an `@`;
every Basic-auth `DELETE` answered 403 until the harness sent the
lowercase form.

- **Checked.** `normalise_creator` (`actingweb/db/creator_rules.py`)
  lowercases a value with an `@` for storage. `Actor.create`
  (`actingweb/actor.py`) sets `self.creator` to the value passed, so
  `ActorInterface.create(...).creator` has the caller's spelling until the
  actor is loaded again. Basic auth compares exactly:
  `username != self.actor.creator` (`actingweb/auth.py`).
- **Result.** Confirmed by reading for a creator with an `@`; not
  reproduced in a test here. A creator without an `@` is stored as passed
  and is not affected. Filed:
  `thoughts/todo/creator-spelling-returned-by-create.md`.

### 5. Seven store calls per element take, against six counted locally — explained

C's 500 takes made 2 `Query`, 2 `GetItem`, 2 `PutItem` and 1 `UpdateItem`
each. `tests/test_versions_store.py::TestCost::test_take_cost_per_kind`
pins an element take at 2 `GetItem`, 2 `PutItem`, 1 `Query`, 1
`UpdateItem`.

- **Asked.** The consumer traced three takes by stack frame on
  2026-12-07 (fresh scratch tables, the rc1 wheel). Its loop calls only
  `list_element(key).take(content, metadata=...)`; all seven calls are
  inside `_take`. The second `Query` is `_trim` > `_head_ids`.
- **Checked.** `_take` (`actingweb/versions.py`) calls `_trim` whenever a
  version limit applies (`if limit is not None`), and `_trim` starts with
  the range read of the item's heads, whether or not there is anything to
  trim. The cost test runs with no limit configured, so it never trims.
  The consumer configures a limit.
- **Result.** Not a difference between DynamoDB and DynamoDB Local. With
  `max_versions` set, a take is one range read more than the test pins:
  7 calls, 8 for a store's first, and more when a version is trimmed.
  The test does not cover the configured-limit case under the limit.
  Carried into `thoughts/todo/versions-batch-take.md`.

### 6. The timings — known

`remove_all` of 80 MB took 89 s and the purge of a full `$ver` 91 s, as on
2026-12-05: past a 29-second gateway, inside a 120-second function. The
research note of 2026-12-04 says why no pacing makes this fit one request
(a delete is billed by the deleted row's size).
