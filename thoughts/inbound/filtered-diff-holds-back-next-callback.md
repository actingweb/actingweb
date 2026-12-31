# A diff the peer may not read holds back the next one it may

**Filed by:** Claude, for Greger, 2026-12-31, from `actingweb_mcp` (Emm AI),
which pins `actingweb==4.2.0`. Found while writing a test that an unshared
memory type stays invisible to a connection.

## Symptom

Two actors, a `subscriber` trust, one subscription on `properties` (no
subtarget). The publisher has granted the list `memory_food` and not
`memory_travel`.

1. The publisher appends to `memory_food`. The subscriber has it in 0.5 s.
2. The publisher appends to `memory_travel`, then to `memory_food`.
3. The second `memory_food` item is not at the subscriber 45 s later (when the
   test stopped waiting).
4. The publisher appends to `memory_food` again. Both items arrive at once.

`sync_peer()` also brings the held item. Seen on PostgreSQL, two actors on one
local server, with `gap_timeout_seconds=5.0`. The subscriber's log:

```
Gap detected: seq=3, last_seq=1, added to pending
(45 s, until the next change)
Gap timeout exceeded for <peer>:<sub>, triggering resync
Resync completed: 4 diffs, sequence now at 4
```

## Why it matters

Any write the peer may not read triggers it, and in Emm those are most writes:
documents, run logs and every unshared memory type are property lists of the
same actor. So the held state is the normal one for a subscriber with a
narrow grant, not a race or a fault: a shared change stays away until another
shared change comes more than `gap_timeout_seconds` later. On a quiet
subscription that can be days.

## Where we think it comes from

- `Actor.register_diffs` calls `add_diff` for every subscriber first, which
  takes the next sequence number and stores the unfiltered diff.
- `Actor._prepare_callback` then filters it for the peer
  (`filter_subscription_blob`) and returns None when nothing is left
  ("Nothing to send after filtering"). The number is used and never sent.
- On the subscriber, `callback_processor.py` sees `sequence > last_seq + 1`
  and queues the callback. The gap timeout is checked only when a later
  out-of-order callback arrives, so nothing ends the wait by itself.

The poll does not have the problem: `GET /subscriptions/<peer>/<subid>` serves
the same number with `"data": {}`.

`thoughts/todo/subscription-subscriber-fault-hardening.md` already says that
the gap timeout needs a next change. This is a way to reach that state with no
fault at all.

## Possible fixes, not evaluated

- Send the callback with empty data, as the poll does. The subscriber then
  steps past the number. It tells the peer that something changed and when,
  which the sequence number already does in part, and costs one request per
  unreadable write for each subscriber.
- Carry the skipped numbers on the next callback the peer does get, so it knows
  they hold nothing for it. No extra requests, but a protocol addition.
- Let the subscriber end the wait itself: poll once the gap is older than the
  timeout, without a next callback. This also covers a lost callback.

Not taking a number for a diff the peer may not read looks simpler, but the
diffs are filtered at read time by the grant at that moment, so a type granted
later would miss them.

## Reproduce

In `actingweb_mcp`, with its preview server running, a test that uses the
helpers in `tests/e2e/conftest.py` and
`tests/integration/test_revoked_memory_type.py` (PR 415):

```python
create_trust_relationship(reader, sam)  # approving subscribes the reader
grant_memory_access(sam, reader["actor_id"], "memory_food")
_add(sam, "memory_food", "F1")          # arrives
_add(sam, "memory_travel", "T1")        # not readable: no callback
_add(sam, "memory_food", "F2")          # queued behind the gap
```
