# Spec: Subscriptions

**Status:** partial (covers: behaviour changed since 2026-11-17)
**Reviewed:** 2026-11-17 by Greger Wedel (with the plan)
**Last changed:** 2026-11-30 by thoughts/plans/2026-11-30-span-format-cross-version-guarantee.md (iterations 1 to 7)
**ID prefix:** SUB

## Summary

A subscriber holds a replica of what a publisher grants it, filled by a
baseline, diffs and permission callbacks. This partial spec covers the
fetch a permission callback makes when a grant widens, and two lines of the
subscriber's poll and pending queue.

## Permission callbacks

- **SUB-1** — When a peer grants a property, the subscriber fetches it and
  applies the baseline's rule for the answer: text that is not JSON is
  stored as text when the publisher itself answered with it, an empty body
  or `{}` leaves no value (plain or list), and a non-2xx or redirected
  answer, or one that is not the publisher's, stores nothing. [plan+test]
  `tests/test_permission_callback_fetch.py` (all four tests),
  `tests/integration/test_permission_callback_text.py::test_grant_of_a_text_property` (plans/2026-11-17-3-16-pre-rc1-fixes.md, AC-11, AC-12, AC-17)

## Subscriber

- **SUB-2** — When a poll applies none of the diffs it fetched, it fetches
  the baseline and logs why: INFO when all were already applied, WARNING
  with counts when any was queued behind a gap, refused or triggered a
  resync. [plan+test] `tests/test_sync_processed_none_log_line.py` (both tests) (plans/2026-11-30-span-format-cross-version-guarantee.md, AC-27, AC-28)
- **SUB-3** — When a write to the callback pending queue keeps losing to
  concurrent deliveries (five tries, a pause of at most 25 ms between
  them), the callback answers 503, the publisher keeps the diff, and the
  log line is a WARNING naming contention (`DbContention`), for the
  queueing and the prune alike; a store fault in that write is a database
  fault at once, after one try. [plan+test]
  `tests/test_callback_pending_drain.py::test_a_lost_swap_is_retried_after_a_pause`, `::test_a_swap_that_keeps_losing_is_logged_as_contention`, `::test_a_store_fault_in_the_swap_is_still_a_database_fault`, `::test_a_contended_prune_is_logged_as_contention`, `::test_contention_reaches_the_delivery_as_contention`, `tests/test_db_fault_http.py::test_pending_queue_contention_answers_503` (plans/2026-11-30-span-format-cross-version-guarantee.md, AC-29 to AC-31, AC-35)

## Not supported

- A granted text value that parses as JSON (`[1,2]`, `42`, `true`) is
  stored as what it parses to, on this path and in the baseline
  (`thoughts/todo/subscription-subscriber-fault-hardening.md`).

## Decisions in force

- **SUB-D1** — The gap-timeout warning stays WARNING: compared with 3.15.1
  on 2026-11-30, 4.0 logged it only after a delivery was lost, in the runs
  made. (plans/2026-11-30-span-format-cross-version-guarantee.md)

## Untested

- None of the above. (SUB-3's pause is pinned by
  `tests/test_callback_pending_drain.py::test_the_pause_sleeps`, iteration 6.)
