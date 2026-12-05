# DynamoDB throttle pacing: what 4.1 leaves unpaced

**Provenance:** left open by
[`../plans/2026-11-26-version-history-and-restore.md`](../plans/2026-11-26-version-history-and-restore.md)
(iterations 23 to 33) and its verification
[`../verifications/2026-12-05-version-history-and-restore-5.md`](../verifications/2026-12-05-version-history-and-restore-5.md).
Measurements and reasoning:
[`../research/2026-12-04-emm-version-history-purge-throttling.md`](../research/2026-12-04-emm-version-history-purge-throttling.md).
Owner, 2026-12-05: range reads stay unpaced for 4.1.0rc1; revisit if a
consumer reports a failed read.

4.1 paces, on DynamoDB, the bulk delete of property rows and single writes
to `{actor_id}$ver` and `{actor_id}$aux`. Not paced, each raising `DbError`
on a throttle the SDK gives up on:

- **Range reads in the hidden partitions** (`get_range`, `get_prefix`, the
  enumeration in `DbPropertyList.delete`). A consumer's run on real
  DynamoDB saw 18 throttled `Query` calls inside a purge and a
  `remove_all`; all cleared on the SDK's retries. A failure would stop a
  removal part-way; a repeat continues. If paced: retry inside the read's
  `try`, restart with a cleared result, honour `impatient()`, report
  progress, and check first that a throttled Query's PynamoDB exception
  carries `cause_response_code`.
- **Attribute rows** (`db/dynamodb/attribute.py`: `delete_attrs`,
  `delete_bucket`, an attribute list's body rows). An actor with large
  attribute lists can need a repeated delete. Not reported by anyone.
- **Single writes to the actor's own partition** (list heads, the list
  metadata touch). Seven throttles there in the consumer's first rerun,
  none in the second.

Also open:

- **A paced take that trickles for more than 15 minutes** can lose its body
  rows to a `remove_all` or `rename` of the same key
  (`ORPHAN_BODY_GRACE_SECONDS`) before its head is written. Not reproduced.
- **No unit test drives the real lease keeper** (`deletion_finish._lease_keeper`)
  through a paced delete to a lost lease; the path ran for real in the
  consumer's 216 s actor delete (503 for a second `DELETE` at 136 s).
- **The give-up branches** (`THROTTLED`) have never fired on real DynamoDB:
  no run stood still for the budget.
