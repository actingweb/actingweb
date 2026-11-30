# After a gap resync: "processed 0 (likely duplicates)" misdescribes re-queued diffs, and a contended pending row answers as a store fault

**Filed:** 2026-11-22, from a consumer's production report on 4.0.0rc2
(`thoughts/research/2026-11-22-emm-4-0-rc2-production-observations.md`):
on a local stage with two same-host actors the subscriber logged `Gap
timeout exceeded` and `Fetched 7 diffs but processed 0` while both sides
ended in step.

**Compared with 3.15.1 on 2026-11-30: not a 4.0 regression.** One
FastAPI app, two actors, a subscription, bursts of property writes from
several client threads, DynamoDB Local, one run at a time. 3.15.1 logs
both lines at 12 writes from 6 threads, where 4.0.0rc5 is clean; rc5 logs
them at 30 writes from 12 threads. Every run ended with the subscriber
holding everything. The log lines were reproduced under load, not the
consumer's own event. Not run: the heavier load on 3.15.1, and 4.0's
asynchronous paths (`callback_processor.py:1069`,
`interface/subscription_manager.py:2778`).

What the comparison established:

- The gap "timeout" is checked only when a later out-of-order callback
  arrives, against the oldest pending entry (`_check_gap_timeout`,
  `callback_processor.py:727`). It needs an entry stranded for over five
  seconds, then one more callback; no delivery has to be five seconds
  late.
- On 4.0 the warning followed callbacks that really were not delivered:
  twelve concurrent writers hold all ten handler threads
  (`interface/integrations/fastapi_integration.py:623`), each waiting for
  an own-host callback that needs another, and the sends hit the
  10-second read timeout (`callback_sender.py:48`, `:189`). The resync
  put the sides back in step. **The gap warning is right at WARNING.**
- On 3.15.1 the lines came without a lost delivery (inferred from its
  log: two writes shared a sequence number). 4.0's claim, `head_queued`
  guard and drain close that.

## What is left

- **"Fetched N diffs but processed 0 (likely duplicates)"**
  (`interface/subscription_manager.py:1740`, `:2778`, WARNING). After a
  gap resync the stored sequence is 0, so fetched diffs above sequence 1
  are re-queued, not duplicates. The line should say which happened
  (re-queued after a resync, or already applied) and an already-applied
  fetch is INFO. By reading only, it also fires on an application's own
  sync after callbacks delivered everything.
- **A contended pending row answers 503 as a store fault.**
  `_swap_pending` gives up after five lost compare-and-swaps with no
  pause between them (`callback_processor.py:642-660`,
  `_PENDING_SWAP_TRIES`) and raises `DbError("callback pending queue")`,
  which is logged as "Database fault answered 503" at ERROR
  (`interface/integrations/_errors.py:253`). It is contention on one row,
  not a fault; the publisher keeps the diff and the resync recovers it.
  Seen only at twelve concurrent writers. A short backoff, and a line
  that says contention, would fit.
- **Own-host callbacks can exhaust the handler pool** under concurrent
  writes to one publisher (the mechanism above). Recorded, not sized:
  whether `serialize_own_host_callbacks` or the delivery budget should
  bound it is a design question.
