# An `async def` hook run from synchronous code loses the tasks started on its loop

**Found:** 2026-11-30, by the outside voice on
`thoughts/plans/2026-11-30-span-format-cross-version-guarantee.md` and by
the review of its Phase 2 before implementation (codex and a
fresh-context reviewer; probes on Python 3.11.18 and 3.14.5 against a
stand-in bridge, no library code run). Checked against `master` at
`9654437` (`v4.0.0rc5`). Present before 4.0 for `/actions` and
`/methods`; that plan makes it reachable through `/mcp` on Flask and
documents it.

`HookRegistry._execute_hook_in_sync_context`
(`actingweb/interface/hooks.py:743-791`) runs an `async def` hook with
`asyncio.run`, on the calling thread when no loop is running (Flask) and
on a worker thread when one is (synchronous code called from a loop:
`interface/property_store.py:77`, `handlers/async_trust.py:102`).
`asyncio.run` cancels every task left on that loop when the hook returns.
The library starts three kinds of task there:

- **The subscription callbacks of a write**, without
  `with_sync_callbacks()`: `callback_sender.deliver` finds a running loop
  and schedules (`callback_sender.py:290-298`). `_task_done` logs nothing
  for a cancelled task (`:273`). The diff stays stored, so the subscriber
  catches up at its next callback or poll.
- **The application's async subscription data hooks during a sync**:
  `handlers/callbacks.py:136` (`loop.create_task(hook(*args))`), reached
  from `sync_subscription` (`interface/subscription_manager.py:1339`,
  `:2385`); `:94` returns silently on a cancelled task. At-most-once, so
  the hook's work is lost.
- **The peer notification of `store_permissions_async`**:
  `trust_permissions.py:411`. No in-library caller; reached when
  application code calls it.

## What a fix has to respect

A first design (the bridge sets a mark, `deliver` waits as for
`with_sync_callbacks`) was withdrawn:

- **On the worker-thread branch a waiting write freezes the caller's
  loop**, which sits in `future.result()` (`hooks.py:786`). A same-host
  subscriber served by that loop cannot answer, so each own-host send
  stalls the process until its read timeout. There the units have to be
  handed to the caller's loop (`run_coroutine_threadsafe`; it outlives
  the hook) and not waited for.
- **The request's delivery budget does not cross the bridge**:
  `_Deadline.for_request` stores the deadline in the hook Task's copy of
  the context (`callback_sender.py:136-150`), and the caller sees none
  afterwards. Start it before `asyncio.run`, or carry it back.
- **A boolean mark leaks**: it is inherited by `to_thread` and by the
  callback pool's copied contexts. The shape the review probed is the
  bridge wrapping the hook in a coroutine that records
  `asyncio.get_running_loop()` in a context variable inside the Task, and
  each site testing `running is that loop`; the caller's context is then
  untouched after a return or a raise.
- **On Flask with one worker**, an own-host callback waits out its
  timeout whoever sends it (`callback_sender.py:12-14`); true of a
  synchronous hook today.
- A test that the callback arrived must look inside the hook, on the
  line after the write with no `await` between: after a later `await`
  the scheduled task may deliver before the loop closes.

Not prototyped: draining the library's task sets before the temporary
loop closes, bounded by the budget. It needs no context variable and
covers all three sites, but the sends then happen when the hook ends,
not when the write returns.
