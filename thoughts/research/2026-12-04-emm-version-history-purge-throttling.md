# Research: an account delete that throttles on a version purge, triaged

**Date:** 2026-12-04
**Plan:** thoughts/plans/2026-11-26-version-history-and-restore.md (done)
**Source:** `thoughts/inbound/emm-version-history-purge-throttling.md`, filed
2026-12-04 by the Emm AI repository (`actingweb_mcp`, its version-history
plan, measurement D6): the 4.1 working tree as a path dependency, real
DynamoDB in us-east-1 and eu-central-1, on-demand tables created by the
library under an isolated prefix.
**Checked against:** this branch (`release/4.1.0-pre-release-review`) at
`0bc0855` plus the uncommitted iterations 20 to 22. By reading only: DynamoDB
Local does not throttle, and no run against real DynamoDB was made here.

**State:** the report is deleted; this note is the record. The owner chose
option (a) on 2026-12-04: the batch delete is paced in rc1. Applied the same
day as iteration 23 of the plan (AC-100, SFT-21), without smaller pages for
the hidden partitions: unprocessed keys are sent again, which does the same
work. The 20-second budget is this note's proposal, not an owner decision,
and nothing was run against real DynamoDB.

## What was reported

One actor, one document of 3,999,000 bytes with 20 versions (about 80 MB in
`{actor_id}$ver`). `remove_all()` of the document's history took 17 s and
succeeded. The actor delete right after it failed in both runs after 17 to
23 s: `Actor.delete` → `VersionStore.purge()` → `_purge_scope` →
`db.batch_delete(actor_id=partition, names=left)` → PynamoDB `PutError`
(`ThrottlingException` on `BatchWriteItem`) → `DbError`. The actor row
stayed, as documented.

## What the check changed

- **The throttle is not specific to the purge, or to 4.1.** Every
  unconditional bulk delete on DynamoDB goes through the same call, the
  body rows of large list items in `{actor_id}$aux` included (4.0). 4.1
  multiplies the volume: a history is up to `max_versions` copies.
- **No retry setting makes a large purge fit one request.** A delete is
  billed by the row's size. 80 MB is about 80,000 write units on one
  partition; at the per-partition limit (1,000 write units a second per
  physical partition, and a delete is billed by the deleted row's size;
  AWS documentation read 2026-12-04, https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/bp-partition-key-design.html and the
  `BatchWriteItem` reference, which also says unprocessed keys are to be
  retried with exponential backoff and that a new on-demand table sustains
  4,000 writes a second) that is over a minute of deletes however they
  are paced. The answer has two parts: each attempt should get as far as
  the store allows, and the delete must be resumable. The second exists.
- **The rows the purge found after `remove_all` are expected.** They are
  body rows no head names, younger than the 15-minute grace.

## Findings

### 1. `remove_all` left rows that the purge then deleted — expected

- **Checked.** `_remove_all` (`actingweb/versions.py`, `_rows_to_sweep`)
  deletes the heads and bodies of every head it lists, and a body row no
  head names only when its id is older than `ORPHAN_BODY_GRACE_SECONDS`
  (15 minutes; iteration 2 of the plan, AC-92: a younger one can be a take
  in flight). The traceback's line is the purge's leftover pass, which
  deletes every row under the partition whose marker is gone.
- **Result.** The leftover rows are orphan bodies inside the grace. Two
  paths write them, and a measurement that writes 80 MB quickly onto a
  fresh on-demand table makes both likely: a take that faulted after its
  bodies and before its head, and a trim whose head delete landed and
  whose body delete faulted (`_trim` logs it and the head is gone, so the
  next take does not see them). Which one it was is not known: the
  reporter did not list the rows.
- **Disposition.** Expected, and the guide says so ("Removal": body rows
  no head names go only once their id is 15 minutes old). Nothing to
  change. `actingweb-versions report` counts them as `orphan_bodies`.

### 2. A batch delete of large rows gives up on a throttle — confirmed by reading

- **Checked.** `DbProperty.batch_delete`
  (`actingweb/db/dynamodb/property.py`, "Unconditional bulk delete") uses
  PynamoDB's `batch_write()`: 25 deletes per `BatchWriteItem`. With
  350,000-byte body rows that is about 8,500 write units in one request
  against one partition. PynamoDB retries a throttled request
  `max_retry_attempts` times (`Meta.max_retry_attempts = 3`, `property.py`)
  and resends unprocessed items at most twice more, without a pause
  (`pynamodb/models.py`, `BatchWrite.commit`: "we should consider using
  exponential backoff here"). Then it raises `PutError`, which
  `batch_delete` turns into `DbError`.
- **Result.** True. A purge, `remove_all`, a trim's body delete and the
  clear or delete of a list with large items all fail this way once the
  partition's write capacity is used up, which the preceding 17 s
  `remove_all` had done here. What was deleted before the fault stays
  deleted, so a repeat makes progress.
- **Not verified.** How many repeats an 80 MB purge needs on real
  DynamoDB.

### 3. The account delete then needs a resume — as designed, with a cost

- **Checked.** `Actor.delete` purges the versions directly before the
  actor row goes; a fault raises `DbError` and the row stays under its
  deletion tombstone (`actingweb/actor.py`, the comment above the purge;
  `actingweb/deletion.py`, leases). `actingweb-deletions resume --apply`
  finishes a stalled one (`docs/guides/database-maintenance.rst`), and a
  repeated `DELETE` claims the lease and continues.
- **Result.** The fault contract holds: nothing is half-deleted without a
  record. What the report adds is that this path is the normal one for an
  account with a few large documents and a history, not a rare fault. The
  user's `DELETE` answers an error and someone has to repeat it.

## Options (owner)

- **(a) Pace the batch delete on DynamoDB, in rc1.** `batch_delete` sends
  its own `BatchWriteItem` pages and retries throttled requests and
  unprocessed keys with exponential backoff and jitter, inside a time
  budget; past the budget it raises `DbError` as today. Smaller pages for
  the hidden partitions (`$ver`, `$aux`), where rows are large. This
  changes one backend method and serves 4.0's large list items too. It
  does not make an 80 MB purge fit a 30-second request; it makes each
  attempt use the capacity there is, and makes a few megabytes succeed in
  one call. Needs a budget the owner agrees to (the callback delivery
  budget is the precedent) and tests with a faulting client, since
  DynamoDB Local does not throttle.
- **(b) Document in rc1, pace later.** The guide's cost section says a
  delete costs what the write cost, that removing a large history can
  throttle and raise `DbError`, and that an actor delete then stalls and
  is resumed; the maintenance guide gains the same under
  `actingweb-deletions resume`. The pacing is filed as a todo with this
  note as its start.
- **(c) Both:** (b)'s text in rc1 and (a) as its own plan before 4.1.0
  final.

Recommendation: (c). The text is true whatever is built and costs an hour.
The pacing is a backend change under every list and version delete, with a
budget to decide and no local way to see a throttle: it deserves a plan and
a real-DynamoDB check, not a late addition to an rc.

## Not checked

The reporter's script (`d6_measure.py`, offered on request). Whether a
resumed delete finishes on its own in the reporter's account-delete path.
The PostgreSQL side: a bulk delete there is one statement and has no
per-partition limit.

## The rerun on real DynamoDB (same day)

**Source:** `thoughts/inbound/emm-d6-rerun-batch-delete-pacing.md`, filed
2026-12-04 by the Emm AI repository after this note's request: the same
measurement against the uncommitted working tree (iteration 23), real
DynamoDB in eu-central-1, new on-demand tables, from a laptop. Triaged the
same day by reading; the report is deleted.

**Reported.** The actor delete that failed before now completes at the
first attempt in 87.95 s, with a 20-version history of about 80 MB to
purge. A document delete with 20 versions (the item, then `remove_all`)
took 88.77 s where it took 17.0 s, and `remove_all` still ended in
`DbError`; the listing showed no versions afterwards. The log held 21
`ThrottlingException`s, all on `UpdateItem`, none on `BatchWriteItem`;
seven were the list's advisory metadata touch.

**What the check adds.**

- **The `DbError` from `remove_all` is the pacing's own budget, almost
  certainly.** `_remove_all` makes one conditional write besides the bulk
  delete, a conditional `DeleteItem` of the marker; its only `UpdateItem`
  is inside `_upkeep`, which folds a fault. Keys returned unprocessed
  raise nothing, so they are in no log, which fits "none on
  `BatchWriteItem`". The arithmetic fits too: 260 body rows at about
  1,000 write units a second is roughly one row per round, and each round
  with progress pauses 0.05 to 0.1 s, so the 20 seconds of pauses are
  spent after about 270 rounds, with the last rows left. The actor delete
  had the same volume and got through just under it.
- **So the budget measures the wrong thing.** It counts every pause. A
  delete that is getting rows through on every round should not run out
  of it; only pauses with nothing getting through say the table is not
  answering.
- **Single writes are not paced, as reported.** A PynamoDB model's
  requests get botocore's standard mode with `1 + max_retry_attempts`
  attempts (four). The `UpdateItem` throttles are `set_if_value_equals`:
  the marker advance of a take, a pin, and the list's metadata touch. A
  take whose marker advance faults is stored and repaired later (logged);
  the list touch is advisory. None of the 21 lost data.
- **Nothing says which call gave up.** True: `DbError("property batch
  delete", actor_id)` carries no count.

**Options (owner).**

- **Budget:** (a) count only pauses of rounds in which no row got through,
  and start over when one does, so a delete that progresses runs as long
  as the store needs (about a second per megabyte) and fails only after 20
  seconds of standstill; (b) keep the total and raise it; (c) leave it.
  Recommended: (a). A call that fails at 88 s with a handful of rows left
  is worse than one that succeeds at 90 s.
- **Log:** a WARNING when the budget runs out, with the rows left and the
  seconds paused. Recommended, with either budget.
- **Single writes:** (a) leave them: the faults seen are the ones the
  library already folds or repairs; (b) raise `max_retry_attempts` on the
  properties table model, which lengthens every faulting request on that
  table, reads included; (c) pace conditional writes in the version path
  under a budget of their own, a larger change. Recommended: (a) for rc1.
- **A builder option for the budget:** the reporter does not need it for
  rc1.

**Decided (owner, 2026-12-05).** The budget counts only standstill, and
single writes to the version partition are paced as well; the warning is
added with them. Applied as iterations 24 and 25 (AC-101, AC-102, SFT-21,
SFT-22). The list's advisory metadata touch is outside the version
partition and stays as it was. No builder option for the budget.

## After the second opinion (2026-12-05)

A read-only review of the pacing (codex and a fresh-context reviewer)
changed it once more: iterations 27 to 29 of the plan. The lease is kept
from inside the pacing loop, a best-effort cleanup does not wait, and the
texts say what is paced (property rows and the version partition's single
writes) and what is not.

**Known and not done.**

- **Attribute rows are not paced.** `delete_attrs`, `delete_bucket` and an
  attribute list's body rows still raise on the first throttle the SDK
  surfaces, so an actor with large attribute lists can still need a
  repeated delete. No consumer has reported it.
- **A paced take that trickles for more than 15 minutes** can have its
  body rows removed by a `remove_all` or `rename` of the same key as
  orphans (`ORPHAN_BODY_GRACE_SECONDS`) before its head is written. It
  needs a table throttled for a quarter of an hour that still lets every
  write through eventually; not reproduced.
- **Other callers of a purge** (a create with a caller-supplied id, a
  sign-in's replacement, the operator command) hold no lease, so their
  cost is duration only.
- **Range reads in the hidden partitions are not paced** (found by the
  second rerun, below).

## The second rerun's first finding (2026-12-05)

By cross-session message from the Emm session, before its full report: on
new on-demand tables in eu-central-1 the first plain update of a 4 MB list
item (no versioning) failed about 13 s in with `DbError`. All 14 throttles
were in the actor's `{id}$aux` partition: 8 `PutItem` in `update_by_handle`
→ `_write_bodies`, 5 `PutItem` in the `append` before it, and one
`BatchWriteItem` in `_span_delete_bodies`. Single writes there were tried
once. Checked by reading: `_write_bodies` writes each body row with
`db.set` to the side partition, which `_paced_write` skipped. Iteration 30
paces them; the best-effort cleanup stays one try, by design. This is 4.0
behaviour that the first run did not show; a table's first minutes are
where it shows.

## The second rerun (2026-12-05), triaged

Reported by the Emm session as `inbound/emm-d6-rerun-2-pacing.md` (deleted
after this triage). The tree it ran against is the one through iteration
30, unedited during the run. Real DynamoDB, eu-central-1, new on-demand
tables, 4 MB documents (12 body rows), `max_versions=20`.

**What it measured** (the consumer's numbers, from a laptop, upper bounds):

| Measure | Before pacing | Rerun 1 | Rerun 2 |
|---|---|---|---|
| Plain 4 MB update | 9.7 s | 7.4 to 9.3 s | 4.8 to 8.0 s |
| Update at 20 versions | 13.0 s | about 8 s | 8.0 to 8.7 s |
| Delete of a document with 20 versions | 17 s | 88.8 s, `DbError` | 87.9 s, done |
| Actor delete, about 160 MB of versions | `DbError` | 88 s (80 MB) | 204 in 216 s, one attempt |
| Second `DELETE` at 20 s and at 136 s | | | 503 both times |
| Another actor's 2 KB write during the purge | | | 0.31 s median, as baseline |
| Another actor's 4 MB write during the purge | | | 4.9 s median, 39.6 s worst of 11 |

892 throttled or unprocessed answers, no failed request, no `THROTTLED`
line: no paced call stood still for its budget.

**Checked against the tree.**

- *"Two single writes whose innermost frame is a lambda may not be
  paced."* They are. `create_if_not_exists`, `delete_if_value_equals` and
  `set_if_value_equals` hand a lambda to `_paced_write`
  (`db/dynamodb/property.py`), so the lambda is the innermost frame of a
  paced call; `set` hands it a bound method, hence the two shapes in the
  report. No version or list-side path uses the one unwrapped single
  delete (`DbProperty.delete`).
- *"Range reads in `{id}$ver` are throttled and rely on the SDK."* True:
  `get_range` and the enumeration in `DbPropertyList.delete` turn a
  throttled `Query` the SDK gives up on into `DbError` at once. 18 were
  throttled here and all got through. The guide and the CHANGELOG said a
  removal raises only at a standstill; both now say that holds for the
  deletes and that a read raises at once. The owner keeps reads unpaced for rc1
  (below).
- *"The lease renewal holds."* Consistent with iteration 27: 503 at 136 s,
  past the first 120 s lease. `Retry-After` on that answer is not from the
  run (headers were not captured) but from
  `interface/integrations/_errors.py` and
  `tests/integration/test_deletion_resume_http.py::test_a_retry_under_the_lease_answers_retry_after`.
  The 5.9 s that second 503 took is unexplained: the report's own table
  shows no throttled read outside the purge. Not pursued.
- *"One actor's purge slows another's large writes."* Measured, and
  expected of a new table whose actors share a physical partition. It is
  also what iteration 30 costs: before it that write failed, now it waits.
  The budget is per body row, so the bound on one 4 MB write is 12 rows
  times 20 s of pauses, not 20 s.

**What the run does not show.** A table hot enough to exhaust a budget
(no `THROTTLED` line was produced, so that branch is covered by unit tests
only), attribute lists, and anything over 216 s.

**For the consumer, not this library:** a 216 s actor delete and an 88 s
document delete belong in a job; its own research note carries that, and
it would use a builder option for the budget, which iteration 32 adds.

## Decided (owner, 2026-12-05, after the second rerun)

- **Paced list side-partition writes stay as iteration 30 made them**: a
  budget per body row, the cost stated in the CHANGELOG.
- **Range reads stay unpaced for rc1.** A known gap, stated in the guide
  and the CHANGELOG; revisit if a consumer reports a failed read.
- **The budget is a builder option in rc1**:
  `with_throttle_pacing(budget_seconds=...)`, iteration 32.
