# DynamoDB throttle pacing: what 4.1 leaves unpaced

**Provenance:** left open by
[`../plans/2026-11-26-version-history-and-restore.md`](../plans/2026-11-26-version-history-and-restore.md)
(iterations 23 to 33) and its verification
[`../verifications/2026-12-05-version-history-and-restore-5.md`](../verifications/2026-12-05-version-history-and-restore-5.md).
Measurements and reasoning:
[`../research/2026-12-04-emm-version-history-purge-throttling.md`](../research/2026-12-04-emm-version-history-purge-throttling.md).
Owner, 2026-12-05: range reads stay unpaced for 4.1.0rc1; revisit if a
consumer reports a failed read. A consumer's run of the released rc1 on real
DynamoDB on 2026-12-07
([`../research/2026-12-07-emm-4-1-0rc1-throttled-dynamodb-run.md`](../research/2026-12-07-emm-4-1-0rc1-throttled-dynamodb-run.md))
failed nowhere; its numbers are in the items below.

4.1 paces, on DynamoDB, the bulk delete of property rows and single writes
to `{actor_id}$ver` and `{actor_id}$aux`. Not paced, each raising `DbError`
on a throttle the SDK gives up on:

- **Range reads in the hidden partitions** (`get_range`, `get_prefix`, the
  enumeration in `DbPropertyList.delete`). A consumer's run on real
  DynamoDB saw 18 throttled `Query` calls inside a purge and a
  `remove_all`, and 9 in the run of rc1 on 2026-12-07; all cleared on
  the SDK's retries. A failure would stop a
  removal part-way; a repeat continues. If paced: retry inside the read's
  `try`, restart with a cleared result, honour `impatient()`, report
  progress, and check first that a throttled Query's PynamoDB exception
  carries `cause_response_code`.
- **Attribute rows** (`db/dynamodb/attribute.py`: `delete_attrs`,
  `delete_bucket`, an attribute list's body rows). An actor with large
  attribute lists can need a repeated delete. Not reported by anyone.
  The same loops delete one row a call (`dynamodb-known-next.md`, item
  1); batching and pacing them is one change.
- **Single writes to the actor's own partition** (list heads, the list
  metadata touch). Seven throttles there in the consumer's first rerun,
  none in the second, and 68 in the run of rc1 on 2026-12-07, during 20
  updates of a 4 MB list item: 66 on the metadata touch, 2 on the head
  write. Six of the 66 outlasted the SDK's retries and were logged
  ("advisory metadata touch hit a backend fault after the item write
  committed"): the item was written, `updated_at` and `count_hint` were
  not moved. A head write that outlasts the retries raises `DbError`
  from the mutator; that has not happened in any run. This is the
  unpaced path with the most throttles and the only one with a visible
  consequence so far.
  Owner, 2026-12-07: the head write stays as it is. The metadata touch
  was to be paced in 4.1.0rc2; the review of
  [`../plans/2026-12-07-4-1-0rc2-fixes.md`](../plans/2026-12-07-4-1-0rc2-fixes.md)
  took it out the same day, and the owner agreed. A staged run on real
  DynamoDB was asked for, then cancelled (owner, 2026-12-07): its throttle
  times would measure the harness's own load. What a missed touch costs
  is known from the code: an `update_by_handle` touch moves only
  `updated_at` (`actingweb/list_core.py`, its docstring), which the next
  mutation of the list moves; a missed `count_hint` is repaired by the
  next rank-counting mutation or `compact()` (the warning's text, in
  `_v2_touch_metadata`). Decide on the count of that warning in the
  consumer's production logs on rc2, which it reports when 4.1.0 comes
  up. An interim count on 2026-12-08
  ([`../research/2026-12-08-emm-advisory-metadata-touch-count-in-production.md`](../research/2026-12-08-emm-advisory-metadata-touch-count-in-production.md)):
  none of either "advisory metadata touch" warning in 1,051 write
  requests on rc1 and 209 on rc2 (ten hours, mostly overnight), and none
  since 2026-11-20. No throttling was seen, so the fault path was not
  exercised. The recount after a full working day on rc2, 2026-12-09
  ([`../research/2026-12-09-emm-advisory-metadata-touch-full-day-recount.md`](../research/2026-12-09-emm-advisory-metadata-touch-full-day-recount.md)):
  still none, from the rc2 deploy of 2026-12-07 21:13 UTC to 2026-12-09
  09:39, over 1,070 write requests and at most 488 touches (the
  `UpdateItem` calls on the properties table, all of them compare-and-swap
  writes), and no throttle on any table. At this consumer's load the touch
  is not throttled; what a throttled touch does is known only from the
  staged run and the code. Owner, 2026-12-09: the touch stays unpaced
  in 4.1.0; a consumer's report of the warning in production reopens it. What the review
  found, for whoever builds it:
  - 66 of the 68 throttled touches came from `update_by_handle`, whose
    touch moves only `updated_at`.
  - `update_where` and `remove_where` touch once per matched item, and
    the property handlers append in loops: a wait per touch multiplies.
    A wait shared per public call must not reach the head write, which
    sits in the same call.
  - `_paced_write` keys on the partition suffix, so the touch needs an
    opt-in from `_v2_touch_metadata` (a context in `actingweb.pacing`).
    The row-recreation put is inside the same block.
  - Attribute-backed lists share the touch and their backend has no
    pacing at all.
  - A paced attempt after one that landed with its answer lost fails its
    condition, and the compare-and-swap loop then adds `count_delta`
    again. Recognising the call's own bytes at the next read fixes that
    for advisory writes; `_replace_metadata` returns only a bool today,
    and there is no read after the last attempt.
  - DynamoDB Local does not throttle: only fakes can test it before a
    tag.

Also open:

- **A paced take that trickles for more than 15 minutes** can lose its body
  rows to a `remove_all` or `rename` of the same key
  (`ORPHAN_BODY_GRACE_SECONDS`) before its head is written. Not reproduced.
- **The give-up branches** (`THROTTLED`) have never fired on real DynamoDB:
  no run stood still for the budget, the run of rc1 on 2026-12-07
  included.
