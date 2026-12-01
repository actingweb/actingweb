---
status: done
approved: 2026-11-30 by Greger Wedel
verified: thoughts/verifications/2026-12-01-span-format-cross-version-guarantee-2.md
spec_merged: 2026-11-30
iterations: thoughts/plans/2026-11-30-span-format-cross-version-guarantee.iterations.md
---

# Implementation Plan: rc5's stored heads pinned, and four small fixes, for 4.0.0rc6

**Date:** 2026-11-30
**Research:** thoughts/research/2026-11-30-span-format-cross-version-guarantee.md
**Branch:** master (work on `release/4.0.0rc6-head-pins-and-small-fixes`)

## Overview

A consumer stores large list items with head fields in 4.0.0rc5's format
and asked what guards that the final reads them. This plan pins the rows
rc5 writes as literals in the codec tests, so a change to the head shape
before the final (or in a later 4.x) fails a test here, and says in the
spec and the guide what is promised. It also closes three small todos the
owner took into 4.0.0: a token in a fault's log line, two redirect URI
shapes registration should refuse, and an `async def` MCP hook that the
synchronous handler answers with its coroutine instead of running it.
A comparison with 3.15.1 (2026-11-30) showed the subscriber's gap-timeout
lines are not a 4.0 regression; two log lines it found misleading are
corrected here (owner, 2026-11-30). Two of the four fixes change what
runs on the MCP and callback paths (Phase 1 Part C and Phase 2), so the
plan ships as 4.0.0rc6 before the final (owner, 2026-11-30).

## Decisions Made

- **Literals in the codec tests only** (owner, 2026-11-30): rows on the
  real backends, the cross-version CI job and the digest mode are out. The
  reasons are under "What We're NOT Doing".
- **A rollback from the final to a release candidate is not promised**
  (owner, 2026-11-30). The spec says so; nothing tests it.
- **The literals are taken from the `v4.0.0rc5` tag, not written by hand.**
  A script run on the tag's code prints the head and body rows; they are
  pasted under a comment that records the script and what it pinned.
  `master` is that tag today, which is why this is cheap now.
- **Fault log lines mask the row name** with one helper,
  `mask_row_name` in `actingweb/db/utils.py`, which `single_use._mask`
  calls too. It shows the first eight characters of a name of 24
  characters or more and `***` for anything shorter: every token and code
  the library names a row by is at least 32 random characters, while a
  short name can be most of an address (the pending-adoption row is named
  by the creator). A name containing `@` is `***` at any length. The
  database layer does not know which buckets hold tokens, so every fault
  line that names an attribute row is masked. The
  actor id and the bucket are in the line in full; a list row is then
  found by actor, bucket and request id.
- **Registration refuses; validation stops matching by substring.**
  `redirect_uris` absent or `null` is the empty list, as today. Any other
  value that is not a list (or tuple) of strings is refused, and so is a
  URI containing `#`, with 400 `invalid_client_metadata`, the answer the
  userinfo refusal gives in the release candidates. The two texts are
  fixed and echo nothing the client sent: `redirect_uris must be a list of
  strings` and `redirect_uris must not carry a fragment`. What is stored
  is the checked list. At validation a stored list matches by membership,
  a stored string by equality unless it carries a user name or password
  (a string was never checked for one), and anything else matches
  nothing. Stored URIs with a fragment are left alone.
  [Updated 2026-11-30, iterations 1 and 2] Also refused, with the fixed
  text `redirect_uris must be well-formed URIs`: a URI with whitespace or a
  control character, a backslash, an `http`/`https` URI without `://`
  after the scheme or without a host, and one `urlparse` cannot read (a
  browser reaches a host `urlparse` does not see in such a URI, and the
  parser's error quoted it). At validation a requested URI registration
  would refuse (other than for a fragment) matches nothing, whatever is
  stored.
  [Updated 2026-11-30, iterations 10 and 12] The rule is that the host a
  browser sends the code to is the one `urlparse` reports, which the
  confirmation page names: a URI must have a scheme, and for a special
  scheme (`http`, `https`, `ws`, `wss`, `ftp`, `file`) `://`, a plain ASCII
  host (or a dotted-quad IPv4, or a bracketed IPv6 without a zone) and a
  numeric port. A stored URI refused at validation logs a WARNING naming
  the client.
  [Updated 2026-12-01, iterations 15 and 16] Only `http` and `https` name
  a host on the confirmation page; any other scheme is named as "the
  application that opens <scheme>: links", because its host part is not
  where the code goes. `ws`, `wss`, `ftp` and `file` are refused.
- **The synchronous MCP handler runs an `async def` hook through the
  bridge the library already has** (owner, 2026-11-30, replacing the
  refusal agreed earlier the same day). `HookRegistry._execute_hook_in_sync_context`
  (`actingweb/interface/hooks.py:743`) runs an async hook with
  `asyncio.run`, the `/actions` and `/methods` handlers use it, and
  `docs/reference/hooks-reference.rst:1028` tells authors async hooks run
  on Flask that way. `/mcp` was the one route that skipped it. With the
  bridge the same hook behaves the same on every route, and no new error
  or log text is added.
- **The bridge lets the hook's own errors through; what it loses is
  documented, not fixed here** (owner, 2026-11-30, after the review of
  this phase before implementation). The bridge's `except RuntimeError`
  is narrowed to the running-loop probe: today it also catches a
  `RuntimeError` the hook raised on the worker-thread branch and replaces
  it with "asyncio.run() cannot be called from a running event loop". A
  cancellation of the hook inside its own loop leaves the bridge as an
  ordinary exception, so every caller's `except Exception` answers it. A
  fix that made a write inside the bridge wait for its callbacks was
  planned and withdrawn: on the worker-thread branch it would freeze the
  caller's loop while a same-host subscriber needs that loop to answer,
  it covered one of three places where the library starts tasks on the
  hook's loop, and the request's delivery budget does not cross the
  bridge. So an `async def` hook run from synchronous code still loses
  the tasks the library starts for it on that loop (the subscription
  callbacks of its writes without `with_sync_callbacks`, the
  application's async subscription data hooks during a sync, the peer
  notification of `store_permissions_async`), on `/mcp` as on `/actions`
  today. The hooks reference and the changelog say so;
  `thoughts/todo/async-hooks-in-sync-context-lose-loop-tasks.md` holds
  the design notes.
- **A custom backend's `conditional_update_attr` takes `strict`**
  [added 2026-11-30, iteration 3]: the pending queue passes it, so the
  custom-backend contract requires it (a release-candidate change, with a
  **Breaking:** lead), rather than the queue falling back to a call that
  folds a fault into False.
- **4.0.0rc6, then the final** (owner, 2026-11-30, replacing "straight
  to the final"). The release PR for rc6 carries this plan; the consumer
  runs it before the final is tagged.
- **Two subscriber log lines say what happened** (owner, 2026-11-30,
  from the gap-timeout comparison recorded in
  `thoughts/todo/subscriber-gap-timeout-logged-while-in-step.md`). A poll
  that applies none of the diffs it fetched counts why: all already
  applied is INFO; any queued behind a gap, refused or triggering a
  resync stays WARNING with the counts. The baseline fetch that follows
  is unchanged. A pending-queue write that keeps losing its
  compare-and-swap pauses briefly between tries (at most 25 ms each,
  under 100 ms in all, no longer than the store calls that already block
  there), and when it still loses it is reported as contention at
  WARNING, not as a database fault at ERROR, by the queueing and by the
  prune alike. The swap's conditional write is made strict, so a store
  fault raises as a fault and only a failed condition counts as a lost
  try. The request still answers 503 as it does today: the publisher
  keeps the diff. The baseline fetch after an all-duplicate poll stays:
  the poll cannot tell from duplicates alone that the replica is whole,
  and removing a fetch is not a log fix.

## What We're NOT Doing

- Golden rows inserted into DynamoDB and PostgreSQL - inserting through
  the library pins nothing the codec literals do not, and property lists
  store the head's text verbatim on both backends.
- A literal for the DynamoDB attribute backend's escaped head - the
  escaped form is produced, compared and decoded by PynamoDB's
  `JSONAttribute` (`actingweb/db/dynamodb/attribute.py:80`); the codec
  gets the head's text as written (`actingweb/attribute_list.py:91`).
  There is no second shape of ours to pin. (The 2026-11-30 research
  note proposed this literal; this is the correction.)
- The cross-version CI job - between two tags with the same storage code
  it compares the code with itself; a plan that changes the stored format
  carries its own check, and the consumer keeps its script as its gate.
- A digest mode for `actingweb-verify-property-lists` - `--spans` before
  and after an upgrade already reads every body against its head's digest.
- Awaiting what a hook that is not `async def` returns (a callable that
  hands back a coroutine, an async generator) - neither handler does
  (`actingweb/handlers/async_mcp.py:226-227`), nor does the bridge; it
  stays as it is on both.
- A warning at `tools/list` for async hooks on Flask - they now run.
- Keeping alive the tasks started on an async hook's temporary loop,
  the library's own included (callbacks of its writes, subscription data
  hooks, a permission change's peer notification) - withdrawn after the
  pre-implementation review; documented and filed (see the decision).
- Flask under gevent or eventlet - `asyncio.run` on a green thread was
  not checked; the bridge is used there today on `/actions`.
- Refusing an empty, missing or `null` `redirect_uris`, a scheme rule,
  loopback matching, and the other connector conformance items - separate decisions in
  `thoughts/todo/mcp-oauth-connector-conformance-followups.md`.
- Masking row names in exception text (`{e}`) - neither driver's text
  was seen to carry the name (not checked against the drivers' sources).
  The library's own `AttributeKeyCollision` does
  (`actingweb/db/exceptions.py:104`), on writes only, and no bucket pair
  was found that collides on a token name. A known limit.
- The `Gap timeout exceeded` warning itself - the comparison found it
  right at WARNING: on 4.0 it followed callbacks that were not delivered.
- Own-host callbacks exhausting the handler pool under concurrent writes
  to one publisher - the cause behind those lines; it needs a design and
  stays in the todo.
- More tries, or a different answer than 503, for a contended pending
  row - the publisher's retry and the resync already recover it.

## What Already Exists

- `tests/test_property_list_span_codec.py::test_an_rc4_span_reads_updates_and_deletes`
  and `::test_wrap_without_a_head_is_the_rc4_literal` - the rc4 pins; the
  new tests copy their shape (literal rows, `FakePropertyDb`).
- `tests/test_property_list_span_codec.py::TestSpanHead` - round-trips of
  `span.head`; kept, not replaced.
- `actingweb/single_use.py:194` `_mask` - the masking rule; moved, reused.
- `actingweb/oauth2_server/client_registry.py:117-122` - the userinfo
  refusal; the new refusals sit beside it and raise the same `ValueError`,
  which `handlers/oauth2_endpoints.py:241` already maps to 400
  `invalid_client_metadata`.
- `actingweb/interface/hooks.py:743-791` `_execute_hook_in_sync_context` -
  the bridge; reused, with two corrections (Phase 2). It keeps the
  caller's context variables, so the MCP runtime context reaches the
  hook.
- `docs/reference/hooks-reference.rst:1028, 1134-1137` - already says
  async hooks run on Flask through `asyncio.run()`; true for MCP after
  Phase 2, which adds the limits.
- `docs/guides/mcp-applications.rst:597` - tells a reader that an
  `async def` resource hook on Flask answers the coroutine's `repr`;
  corrected by Phase 2.
- `tests/test_mcp_tool_failure_results.py:109-150` `_call` and `_app` -
  build a synchronous `MCPHandler` with hooks, an actor and the MCP
  context; `:197-199` sends the async tool to the async handler only.
  Reused and extended.
- `tests/test_client_registration_trust.py:53-126` - the `env` fixture and
  `_nothing_stored`, which check the client rows and the trust rows for
  real; the registration refusals are tested there.
- `tests/_adoption_helpers.py:147` `seam_fault` and
  `tests/test_db_fault_contract.py:122` - fault injection below the
  backend's own log line, with no server (PostgreSQL by patching
  `get_connection`); used by the log tests.

## Acceptance Criteria

- **AC-1** (main path) — When the head row rc5 writes for a spanned item
  with declared fields is parsed, it gives the fields, the absent names
  and the cut names rc5 stored.
- **AC-2** (main path) — When the same span is encoded, the head is byte
  for byte the rc5 row.
- **AC-3** (main path) — When a list holds rows as rc5 wrote them (a head
  with fields and its body rows), a body-free read returns the head fields
  and the cut names on the handle, and a full read returns the item.
- **AC-4** (edge: change after upgrade) — When that item is updated and
  then deleted, the new value reads back and no body row of the rc5
  generation is left.
- **AC-5** (edge: every field cut) — When the rc5 head of an item whose
  declared fields were all cut for size is read from such rows, the handle
  carries an empty set of fields (not "no head fields") and names the cut
  fields.
- **AC-6** — The migration guide says that 4.0.0 reads every stored shape
  a 4.0.0 release candidate wrote without an operator step, and that going
  back from 4.0.0 to a release candidate is not supported.
- **AC-7** — When a conditional update, a conditional delete or a
  non-strict read of an attribute faults on DynamoDB, the log line carries
  the actor id and the bucket, and of the row name at most its first
  eight characters.
- **AC-8** — The same on PostgreSQL.
- **AC-9** (edge: short name) — When the row name is shorter than 24
  characters, or contains `@`, the line carries `***` and no part of the
  name.
- **AC-10** — When a client registers a redirect URI containing `#`
  (a bare trailing `#` included), the registration answers 400
  `invalid_client_metadata` with `redirect_uris must not carry a
  fragment` and stores no client and no trust row.
- **AC-11** — When a client registers `redirect_uris` that is neither
  absent, `null`, nor a list of strings, the registration answers 400
  `invalid_client_metadata` with `redirect_uris must be a list of
  strings` and stores no client and no trust row.
- **AC-12** (edge: stored before the fix) — When a stored client's
  `redirect_uris` is a string, a redirect URI is valid only when it equals
  that string and the string carries no user name or password; when it is
  neither a list nor a string, no redirect URI is valid and nothing is
  raised.
- **AC-13** (edge: unchanged) — When a client registers a list of URIs
  without fragments, over HTTP or through
  `OAuth2ClientManager.create_client`, registration and validation answer
  as before; absent and `null` register as the empty list.
- ~~**AC-14**~~ — dropped: the refusal of an `async def` tool was replaced
  by running it (owner, 2026-11-30); see AC-20.
- ~~**AC-15**~~ — dropped: as AC-14, for prompts; see AC-21.
- ~~**AC-16**~~ — dropped: as AC-14, for resources; see AC-22.
- ~~**AC-17**~~ — dropped: there is no refusal to log.
- ~~**AC-18**~~ — dropped: a returned awaitable stays as it is on both
  handlers ("What We're NOT Doing").
- **AC-19** (edge: unchanged) — When the hook is synchronous, the
  synchronous handler answers as before; the asynchronous handler awaits
  an `async def` hook as before.
- **AC-20** (added in plan: the bridge) — When `tools/call` reaches an
  `async def` tool through the synchronous handler, the tool runs to
  completion and the answer is the one a synchronous tool returning the
  same value gets.
- **AC-21** (added in plan: the bridge) — The same for an `async def`
  prompt hook (`prompts/get`).
- **AC-22** (added in plan: the bridge) — The same for an `async def`
  resource hook (`resources/read`).
- ~~**AC-23** (added in plan: edge, the tool raises) — When that
  `async def` tool raises, the answer is the tool-failure result a
  synchronous tool raising the same exception gets, with one ERROR line.~~
  Corrected in implementation: ... with one log line, at the level the
  synchronous tool's line has (a conflict or a deletion in progress is a
  WARNING on both, as the existing AC-8 test of the tool-failure plan
  asserts).
- **AC-24** (added in plan: edge, context) — When that `async def` tool
  reads the MCP runtime context, it gets the request's context.
- **AC-25** (added in plan: the write path) — When a spanned item is
  written to a list with a head-field declaration, the head row stored is
  byte for byte the one rc5 stores for the same item and generation.
- **AC-26** (added in plan: the sign-in code) — When consuming an email
  sign-in code faults, no log line carries the challenge id in full.
- ~~**AC-32**~~ — dropped: the callback wait inside the bridge was
  withdrawn after the pre-implementation review (owner, 2026-11-30); see
  AC-38.
- ~~**AC-33**~~ — dropped: as AC-32.
- ~~**AC-36**~~ — dropped: as AC-32; `deliver` is not changed.
- **AC-34** (added in plan: the hook's own error) — When a bridged
  `async def` hook raises `RuntimeError`, the caller gets that exception
  with its text, with a loop running in the caller or not, and no
  "never awaited" warning is raised.
- **AC-37** (added in plan: the hook is cancelled) — When a bridged
  `async def` hook is cancelled inside its own loop, the caller gets an
  ordinary exception naming the hook, on both branches; through the
  synchronous MCP handler that is the tool-failure result.
- **AC-38** (added in plan: the stated limit) — The hooks reference and
  the changelog say that an `async def` hook run from synchronous code
  loses the tasks started on its loop when it returns, name the
  subscription callbacks of its writes, and name `with_sync_callbacks()`
  as what makes those wait.
- ~~**AC-39** (added in iteration 1) — When a client registers a redirect
  URI with whitespace or a control character, a backslash, an `http` or
  `https` URI without `://` right after the scheme or without a host, or
  one `urlparse` cannot read, the registration answers 400
  `invalid_client_metadata` with `redirect_uris must be well-formed URIs`,
  echoes none of the URI, and stores nothing.~~ Widened in iteration 10:
  ... a URI without a scheme, whitespace or a control character, a
  backslash, a special-scheme URI (`http`, `https`, `ws`, `wss`, `ftp`,
  `file`) without `://` right after the scheme or without a host, a host
  that is not ASCII labels, a dotted-quad IPv4 or a bracketed IPv6 without
  a zone, a port that is not a number up to 65535, or one `urlparse` cannot
  read ... (the rest as before).
- **AC-40** (added in iteration 2) — When a stored client's
  `redirect_uris` holds, in a list or as a string, a URI registration now
  refuses for a user name, a password or one of AC-39's shapes, that URI
  authorises nothing; the other URIs in the list still do.
- **AC-42** (added in iteration 10) — When a client registers a loopback
  URI (`127.0.0.1`, `localhost`, `[::1]` with a port), an ASCII or
  punycode host, or a private-use or `urn:` URI, the registration accepts
  it unchanged.
- **AC-43** (added in iteration 12) — When an authorization names a
  registered redirect URI the rule refuses, one WARNING names the client
  and the fixed reason and not the URI; a URI that is not registered logs
  nothing above DEBUG.
- **AC-44** (added in iteration 15) — When a confirmation page is shown
  for a redirect URI whose scheme is neither `http` nor `https`, it names
  "the application that opens <scheme>: links", never the host written
  after the scheme.
- **AC-45** (added in iteration 16) — When a client registers a
  well-formed `ws`, `wss`, `ftp` or `file` URI, the registration answers
  400 `invalid_client_metadata` with `redirect_uris must not use the ws,
  wss, ftp or file scheme` and stores nothing.
- **AC-41** (added in iteration 3) — The migration guide's custom-backend
  contract, the database backends reference and `actingweb.db.protocols`
  say a custom backend's `conditional_update_attr` must take `strict`.
- **AC-27** (added in plan: the poll's line) — When a poll fetches diffs
  and every one was already applied, the line that announces the baseline
  fetch is INFO and says all were already applied, and the baseline is
  fetched as before.
- **AC-28** (added in plan: the poll's line) — When a poll fetches diffs,
  applies none, and at least one was queued behind a gap, refused or
  triggered a resync, the line is WARNING and gives the count of each.
- **AC-29** (added in plan: contention) — When a pending-queue write
  loses its compare-and-swap and a later try wins, the callback is queued
  and nothing is logged above DEBUG.
- **AC-30** (added in plan: contention) — When a pending-queue write
  loses every try while queueing a callback, the request answers 503 as
  before, and the one log line is a WARNING that names contention on the
  callback pending queue, not "Database fault".
- **AC-31** (added in plan: edge, a real fault) — When the pending-queue
  write faults in the store, in its read, its create or its conditional
  update, the answer and the ERROR line are as before, after one try and
  no pause.
- **AC-35** (added in plan: contention in the prune) — When the prune
  after a drain loses every try, its one log line is a WARNING that names
  contention, and the callbacks already handled stay handled.

## Traceability

| AC | Phase | Test | Status |
| --- | --- | --- | --- |
| AC-1 | 1 | `tests/test_property_list_span_codec.py::test_an_rc5_head_with_fields_parses_as_written` | Passing |
| AC-2 | 1 | `tests/test_property_list_span_codec.py::test_wrap_with_head_fields_is_the_rc5_literal` | Passing |
| AC-3 | 1 | `tests/test_property_list_span_codec.py::test_an_rc5_span_with_head_fields_reads_updates_and_deletes` | Passing |
| AC-4 | 1 | same test as AC-3 | Passing |
| AC-5 | 1 | same test as AC-3 (the all-cut head is a second item in its rows: `head_fields == {}`, `head_fields_cut` named), and `tests/test_property_list_span_codec.py::test_an_rc5_cut_head_parses_as_written` | Passing |
| AC-6 | 1 | manual: read the paragraph in `docs/migration/v4.0.rst`; the docs build passes (a sentence, no behaviour) | Done: the sentence in `docs/migration/v4.0.rst` ("The release candidates and later 4.x") names every release candidate and the head fields; one sentence says going back is not supported |
| AC-7 | 1 | `tests/test_attribute_fault_log_masks_row_name.py::test_dynamodb_lines_mask_the_name` (parametrised: conditional update, conditional delete, `get_attr(strict=False)`) | Passing |
| AC-8 | 1 | `tests/test_attribute_fault_log_masks_row_name.py::test_postgresql_lines_mask_the_name` (same three; `get_connection` patched, `importorskip("psycopg")` inside the test), `tests/test_pg_delete_diagnostics.py::test_the_diagnostic_lines_mask_the_name`, `tests/test_attribute_fault_log_masks_row_name.py::test_the_wrapper_line_masks_the_name`, `::test_the_confirmed_write_line_masks_the_name` (added: the verification read) | Passing |
| AC-9 | 1 | `tests/test_attribute_fault_log_masks_row_name.py::test_mask_row_name_boundaries` (lengths 0, 8, 23, 24, 43; a 40-character address; `@` at the end), `::test_single_use_mask_is_the_helper` | Passing |
| AC-10 | 1 | `tests/test_client_registration_trust.py::test_a_fragment_is_refused_and_nothing_is_stored` (parametrised: `https://c/cb#x`, `https://c/cb#`) | Passing |
| AC-11 | 1 | `tests/test_client_registration_trust.py::test_a_non_list_is_refused_and_nothing_is_stored` (parametrised: a string, `""`, a dict, `{}`, `0`, `False`, a list with a number, a list with `null`) | Passing |
| AC-12 | 1 | `tests/test_client_registration_redirect_uris.py::test_a_stored_string_matches_by_equality_only` (equal: valid; a prefix, a suffix, `""`: not), `::test_a_stored_string_with_userinfo_matches_nothing`, `::test_a_stored_non_list_matches_nothing` (a dict, `null`, a number) | Passing |
| AC-13 | 1 | `tests/test_client_registration_redirect_uris.py::test_a_list_registers_and_validates_as_before` (`create_client`, a list and a tuple), `::test_a_list_registers_over_http_as_before`, `::test_absent_and_null_register_as_the_empty_list` | Passing |
| AC-19 | 2 | `tests/test_mcp_tool_failure_results.py` (existing sync legs) and `tests/test_async_mcp_handler.py` (existing) | Passing |
| AC-20 | 2 | `tests/test_mcp_sync_handler_async_hooks.py::test_an_async_tool_runs_and_answers_like_a_sync_one` (a plain `def` test: no loop running, the Flask path) and `::test_an_async_tool_runs_with_a_loop_running` | Passing |
| AC-21 | 2 | `tests/test_mcp_sync_handler_async_hooks.py::test_an_async_prompt_runs_and_answers_like_a_sync_one` (plain `def`) | Passing |
| AC-22 | 2 | `tests/test_mcp_sync_handler_async_hooks.py::test_an_async_resource_runs_and_answers_like_a_sync_one` (plain `def`) | Passing |
| AC-23 | 2 | `tests/test_mcp_sync_handler_async_hooks.py::test_a_raising_async_tool_answers_and_logs_like_a_sync_one` (plain `def`; parametrised over the exceptions of `tests/test_mcp_tool_failure_results.py:175`, `RuntimeError` among them; envelope equal, exactly one ERROR line), and the synchronous legs added at `tests/test_mcp_tool_failure_results.py:197`, `:245`, `:259` | Passing |
| AC-24 | 2 | `tests/test_mcp_sync_handler_async_hooks.py::test_an_async_tool_sees_the_requests_mcp_context` (plain `def`; the context is set by the handler's own `_set_mcp_runtime_context`, not seeded by the test) | Passing |
| AC-25 | 1 | `tests/test_list_head_fields.py::test_a_declared_list_stores_the_rc5_head` (`new_gen` pinned, literal bytes) | Passing |
| AC-26 | 1 | `tests/test_attribute_fault_log_masks_row_name.py::test_a_sign_in_code_fault_does_not_log_the_challenge_id` (iteration 5: names the challenge, not an actor) | Passing |
| AC-34 | 2 | `tests/test_hook_bridge_errors.py::test_a_hooks_runtime_error_is_its_own` (parametrised: no loop running, a loop running; warnings recorded, `gc.collect()`, none mentions "never awaited"), and `::test_a_public_caller_handles_it_once` (through `execute_action_hooks`: handled once, the hook not run again) | Passing |
| AC-37 | 2 | `tests/test_hook_bridge_errors.py::test_a_cancelled_hook_raises_an_ordinary_exception` (parametrised: no loop running, a loop running), and `tests/test_mcp_sync_handler_async_hooks.py::test_a_cancelled_async_tool_is_a_tool_failure` | Passing |
| AC-38 | 2 | manual: read the hooks reference's Flask lines and the changelog entry; the docs build passes (text, no behaviour) | Done: `docs/reference/hooks-reference.rst` ("Framework-Specific Behavior", Flask) and the `FIXED` entry name the lost tasks, the subscription callbacks of the hook's writes and `with_sync_callbacks()`; the docs build passes |
| AC-39 | it. 1, 10 | `tests/test_client_registration_trust.py::test_a_uri_a_browser_reads_otherwise_is_refused` (25 shapes) | Passing (red first: 9 of 9, then the 16 added in iteration 10) |
| AC-40 | it. 2, 10 | `tests/test_client_registration_redirect_uris.py::test_a_stored_unsafe_uri_matches_nothing` (6 URIs × list, string) | Passing (red first: 7 of 8, then the 4 added in iteration 10) |
| AC-42 | it. 10 | `tests/test_client_registration_trust.py::test_a_legitimate_redirect_uri_still_registers` (10 shapes) | Passing (a guard: green before and after) |
| AC-43 | it. 12 | `tests/test_client_registration_redirect_uris.py::test_a_stored_uri_refused_at_validation_is_logged` | Passing (red first) |
| AC-44 | it. 15 | `tests/test_oauth2_token_endpoint_errors.py::test_the_confirmation_names_the_scheme_of_an_applications_uri` (4 schemes, an `HTTPS` guard) | Passing (red first: 4 of 4) |
| AC-45 | it. 16 | `tests/test_client_registration_trust.py::test_a_scheme_no_redirect_uses_is_refused` (5 URIs) | Passing (red first: 5 of 5) |
| AC-41 | it. 3 | manual: read the three texts; the docs build passes | Done: `docs/migration/v4.0.rst` (item 9 and the backend list), `docs/reference/database-backends.rst` ("Conditional operations keep their meaning"), `actingweb/db/protocols.py` module docstring |
| AC-27 | 1 | `tests/test_sync_processed_none_log_line.py::test_all_duplicates_is_info` (parametrised: sync, async; asserts the baseline fetch was made) | Passing |
| AC-28 | 1 | `tests/test_sync_processed_none_log_line.py::test_queued_or_refused_is_a_warning_with_counts` (parametrised: sync, async; one case each for queued, refused and resync-triggered) | Passing |
| AC-29 | 1 | `tests/test_callback_pending_drain.py::test_a_lost_swap_is_retried_after_a_pause`, `::test_the_pause_sleeps` (iteration 6: only `time.sleep` patched) | Passing |
| AC-30 | 1 | `tests/test_callback_pending_drain.py::test_a_swap_that_keeps_losing_is_logged_as_contention`, `::test_contention_reaches_the_delivery_as_contention` (added: sync and async delivery), and `tests/test_db_fault_http.py::test_pending_queue_contention_answers_503` (Flask and FastAPI) | Passing |
| AC-31 | 1 | `tests/test_callback_pending_drain.py::test_a_store_fault_in_the_swap_is_still_a_database_fault` (parametrised: the fault in the read, in `create_attr_if_absent`, in `conditional_update_attr`; one try, the sleep not called) | Passing |
| AC-35 | 1 | `tests/test_callback_pending_drain.py::test_a_contended_prune_is_logged_as_contention` | Passing |

## Spec Delta

### `thoughts/specs/property-lists.md`

- **MODIFIED PLS-D1** — "Every stored shape 4.0.0rc1 writes is read by
  4.0.0 final without an operator step." → "Every stored shape a 4.0.0
  release candidate writes is read by 4.0.0 final without an operator
  step. The span shapes of rc1 to rc4 (one shape: the span code did not
  change between them) and of rc5 are pinned as literals." (AC-1 to AC-5,
  AC-25)
- **ADDED** (Stored format) — When a head row carries head fields as
  4.0.0rc5 wrote them, it is read, updated and deleted with the same
  fields, absent names and cut names, and a declared list still writes
  that head. [test] the tests of AC-1 to AC-5 and AC-25.
- **DECISION** — A rollback from 4.0.0 to a release candidate is not
  promised or tested (owner, 2026-11-30). From 4.0.0 on, PLS-D2 holds in
  both directions.
- **DECISION** — A stored-format pin is a literal row taken from the tag
  that wrote it, in the codec tests. A plan that changes a stored shape
  adds the new literal and keeps the old ones.

### `thoughts/specs/oauth-client-registration.md`

- **ADDED** (Registration) — When a registration's `redirect_uris` is
  neither absent, `null`, nor a list of strings, or a URI in it contains
  `#`, the registration is refused with 400 `invalid_client_metadata` and
  a fixed text, and nothing is stored. (AC-10, AC-11)
- **ADDED** (Authorization) — When a stored client's `redirect_uris` is a
  string, a redirect URI matches it only by equality, and never when the
  string carries a user name or password; a stored value that is neither a
  list nor a string matches nothing. (AC-12)
- **DECISION** — Client rows stored before 4.0.0 with a fragment in a
  redirect URI are left as they are.

### `thoughts/specs/mcp-server.md`

- **ADDED** (Hooks) — When the synchronous handler reaches an `async def`
  tool, prompt or resource hook, it runs it to completion (one event loop
  per call) and answers as for a synchronous hook; the asynchronous
  handler awaits it. (AC-19 to AC-24)
- **ADDED** (Hooks) — When an `async def` hook runs through the
  synchronous bridge, a `RuntimeError` it raises reaches the caller as
  raised, and its cancellation reaches the caller as an ordinary
  exception. (AC-34, AC-37)
- **ADDED** (Not supported) — An `async def` hook run from synchronous
  code keeps no task past its return: the subscription callbacks of its
  writes (unless `with_sync_callbacks`), async subscription data hooks
  started during a sync, and the peer notification of
  `store_permissions_async` are cancelled with its loop. (AC-38)
- **DECISION** — An `async def` hook behaves the same on `/mcp`,
  `/actions` and `/methods` under either integration. A hook that is not
  `async def` and returns an awaitable is awaited by neither handler.

### `thoughts/specs/subscriptions.md`

- **ADDED** (Subscriber) — When a poll applies none of the diffs it
  fetched, it fetches the baseline and logs why: INFO when all were
  already applied, WARNING with counts when any was queued, refused or
  triggered a resync. (AC-27, AC-28)
- **ADDED** (Subscriber) — When a write to the callback pending queue
  keeps losing to concurrent deliveries, the callback answers 503, the
  publisher keeps the diff, and the log line is a WARNING naming
  contention; a store fault in that write is a database fault at once.
  (AC-29 to AC-31, AC-35)
- **DECISION** — The gap-timeout warning stays WARNING: compared with
  3.15.1 on 2026-11-30, 4.0 logged it only after a delivery was lost, in
  the runs made.

### `thoughts/specs/store-faults.md`

- **ADDED** (Logging) — When an attribute operation faults, its log line
  names the actor and the bucket in full and, of the row name, the first
  eight characters when it has 24 or more and no `@`, and `***`
  otherwise. (AC-7 to AC-9, AC-26)

## Phase 1: the pins, the two security fixes and the subscriber log lines

One phase and one commit for three parts that touch different files and
do not depend on each other (collapsed from one phase per part on
2026-11-30, when the owner asked why more than one was needed). Each part
keeps its own tests and its own changelog entry.

### Part A: rc5's heads as literals, and what is promised

#### Changes

- `tests/test_property_list_span_codec.py` - the rc5 literals beside the
  rc4 ones: a head with fields (a string, an integer, a float, a boolean,
  a null and a non-ASCII value, pasted unescaped; an absent name; a cut
  name), the same head beside `key` and `tok` as a keyed append stores
  it, a head whose fields are all cut, the body rows of two items, and
  the list's meta row.
- `tests/test_list_head_fields.py` - the twin of
  `test_no_declaration_stores_the_rc4_head` for a declared list. Its
  `list_class` fixture runs it for attribute lists on the fake too.
- The rows come from a script run on the `v4.0.0rc5` tag. The script is
  not checked in, but the comment above the literals records it whole,
  with the generation, the append token and the clock it pinned (the
  meta row's timestamps and a keyed head's `tok` vary otherwise), so the
  rows can be produced again from the tag. Before anything is pasted the
  script asserts that the first head has `f`, `no` and `cut` and that the
  all-cut head has `cut` and an empty `f`: under a small threshold a head
  that cannot fit its bookkeeping is written with no `head` at all
  (`actingweb/list_core.py:1099-1111`), which would be the rc4 literal
  again.
- `docs/migration/v4.0.rst` ("Other versions beside this one", `:452`) -
  the existing sentence edited in place: "Every stored shape 4.0.0rc1
  writes" becomes every stored shape a 4.0.0 release candidate wrote; the
  first bullet of its list gains the head fields inside `span`; one
  sentence after the list says going back from 4.0.0 to a release
  candidate is not supported. No second statement of the promise.
- No library code changes.

#### New Tests (written first: `/implement_plan` sees them fail before coding)

These are pins: they pass on unchanged code, as the rc4 pins did. To show
they add something the round-trip tests do not, `/implement_plan` runs two
deliberate changes, records the result of each and reverts it: swap the
order in which `_head_obj()` writes `no` and `cut`
(`actingweb/property_list_span.py:883-886`), and rename `cut` in both
`_head_obj()` and `_parse_span_head()`. Expected: the new tests go red;
whether `TestSpanHead` stays green is recorded either way.

- `tests/test_property_list_span_codec.py::test_an_rc5_head_with_fields_parses_as_written` — AC-1 (both the plain and the keyed head)
- `tests/test_property_list_span_codec.py::test_wrap_with_head_fields_is_the_rc5_literal` — AC-2
- `tests/test_property_list_span_codec.py::test_an_rc5_span_with_head_fields_reads_updates_and_deletes` — AC-3, AC-4, AC-5
- `tests/test_property_list_span_codec.py::test_an_rc5_cut_head_parses_as_written` — AC-5
- `tests/test_list_head_fields.py::test_a_declared_list_stores_the_rc5_head` — AC-25

#### Failure Scenarios

- A later change reorders or renames a member of `span.head` - a store
  written by rc5 would read as "no head fields" with no error (a
  malformed head parses as none): silent. Covered by AC-1, AC-2, AC-25.
- A later change treats an empty field set as no head - the all-cut item
  would look undeclared. Covered by AC-5 at the handle.
- The capture produces an rc4-shaped head - the pin would pin nothing.
  Covered by the script's assertions.

### Part B: no token in a fault's log line; redirect URIs registration refuses

#### Changes

- `actingweb/db/utils.py` - `mask_row_name(name)`: eight characters and
  `...` for a name of 24 or more, `***` otherwise.
- `actingweb/single_use.py` - `_mask` keeps its name (imported by
  `oauth2_server/token_manager.py:33`) and calls the helper.
- `actingweb/db/dynamodb/attribute.py` - `_log_unexpected` takes the actor
  id and masks the name (`:426`, `:435`, `:535` pass it); the read fault
  line (`:267`) masks the name.
- `actingweb/db/postgresql/attribute.py` - the fault lines of the read
  (`:350`), the conditional delete (`:581`) and the conditional update
  (`:680`), and the two delete-diagnostic lines (`:176`, `:211`, `%s`
  arguments, on only with `ACTINGWEB_PG_DELETE_DIAGNOSTICS`).
- `actingweb/attribute.py` (`:414`) - the wrapper's "could not be read"
  line, which is the one an in-library read reaches.
- `actingweb/email_sign_in.py` (`:274`, `:311`) - the `DbError` carries
  the masked challenge id, not the id: the integrations log the
  exception's text (`interface/integrations/_errors.py:253`).
- `actingweb/oauth2_server/client_registry.py` - `register_client`: the
  type check on the raw value first, then userinfo and `#` per URI, all
  before anything is generated or stored; the checked list is what is
  stored. `validate_redirect_uri`: the three-way rule of the decision.
- `docs/migration/v4.0.rst` (the "Redirect URIs" paragraph, `:2874`) and
  `docs/reference/routing-overview.rst` (`:248`) - the two refusals beside
  the userinfo one.
- `CHANGELOG.rst` (`Unreleased`) - `SECURITY`: the log lines, with a
  **Behavior change:** sentence (the texts of the lines, the actor id now
  in the DynamoDB one, a list row found by actor, bucket and request id).
  `CHANGED`: the two registration refusals and the match of a stored
  string, with a **Behavior change:** sentence naming
  `create_client(redirect_uris=...)` as well as the HTTP route.
- `thoughts/todo/conditional-update-fault-log-names-the-row.md`,
  `thoughts/todo/oauth-redirect-uri-registration-checks.md` and their
  `INDEX.md` rows - deleted when the plan lands.

#### New Tests (written first: `/implement_plan` sees them fail before coding)

Fault injection is `seam_fault` or a patched `get_connection`, below the
backend's log line; `backend_fault` replaces the method and would skip
the line. The names used are 43 characters whose ninth onward occur
nowhere else in the line. The backends log at different levels (DynamoDB
WARNING, PostgreSQL ERROR); the tests assert the text, not the level.

- `tests/test_attribute_fault_log_masks_row_name.py::test_dynamodb_lines_mask_the_name` — AC-7
- `tests/test_attribute_fault_log_masks_row_name.py::test_postgresql_lines_mask_the_name` — AC-8
- `tests/test_attribute_fault_log_masks_row_name.py::test_the_wrapper_line_masks_the_name` — AC-8
- `tests/test_pg_delete_diagnostics.py::test_the_diagnostic_lines_mask_the_name` — AC-8
- `tests/test_attribute_fault_log_masks_row_name.py::test_mask_row_name_boundaries` — AC-9
- `tests/test_attribute_fault_log_masks_row_name.py::test_a_sign_in_code_fault_does_not_log_the_challenge_id` — AC-26
- `tests/test_client_registration_trust.py::test_a_fragment_is_refused_and_nothing_is_stored` — AC-10 (the file's `env` and `_nothing_stored`; the userinfo URI joins as one more parameter, since nothing pins "nothing stored" for it either)
- `tests/test_client_registration_trust.py::test_a_non_list_is_refused_and_nothing_is_stored` — AC-11
- `tests/test_client_registration_redirect_uris.py::test_a_stored_string_matches_by_equality_only` — AC-12 (rows seeded with `registry._store_client`, since registration refuses them)
- `tests/test_client_registration_redirect_uris.py::test_a_stored_string_with_userinfo_matches_nothing` — AC-12
- `tests/test_client_registration_redirect_uris.py::test_a_stored_non_list_matches_nothing` — AC-12
- `tests/test_client_registration_redirect_uris.py::test_a_list_registers_and_validates_as_before` — AC-13
- `tests/test_client_registration_redirect_uris.py::test_absent_and_null_register_as_the_empty_list` — AC-13

#### Failure Scenarios

- A stored `redirect_uris` of `null` reaches validation - today a
  `TypeError` out of `complete_client_authorization`
  (`oauth2_server.py:1302`, no `try`). Covered by AC-12: False, nothing
  raised.
- A falsy non-list (`""`, `{}`, `0`, `False`) skips a check written
  behind `or []` and is stored raw. Covered by AC-11's parameters.
- A client registered before the fix with one exact URI as a string
  authorises after the upgrade. Covered by AC-12 (equal: valid).
- An operator cannot find the row behind a masked line. Handled: the
  actor id joins the DynamoDB line; the changelog says how a list row is
  found.
- A new log line added later prints a full name - nothing catches it.
  Not covered beyond the verification grep; accepted.

### Part C: two subscriber log lines say what happened

#### Changes

- `actingweb/interface/subscription_manager.py` - the synchronous and the
  asynchronous poll (`:1629-1745`, `:2778`) count each diff's
  `ProcessResult` (duplicate; pending, rejected or resync-triggered) and
  choose the level and text of the "processed 0" line from the counts.
  The condition and the baseline fetch are unchanged.
- `actingweb/callback_processor.py` - `_swap_pending` (`:628-660`): its
  conditional update is called with `strict=True` (without it both
  backends answer False on a fault, `actingweb/attribute.py:522-531`,
  which would count a fault as a lost try); it pauses between tries (at
  most 25 ms each, with jitter, under 100 ms in all) and, when every try
  lost its condition, raises a subclass of `DbError` for contention. The
  pause runs where the store calls already block, the event loop
  included (the asynchronous `process_callback` calls `_add_pending`
  directly, `:1094`), and is no longer than one of them. The prune's
  handler (`:844`, "Pruning processed callbacks faulted" at ERROR) logs
  the subclass as contention at WARNING.
- `actingweb/interface/integrations/_errors.py` - `log_db_error` logs
  that subclass as a WARNING naming contention, beside its
  `CreatorTaken` and `DeletionInProgress` cases; `db_error_answer` is not
  touched.
- `CHANGELOG.rst` (`Unreleased`, `FIXED`) - the two lines, with a
  **Behavior change:** sentence for anyone alerting on "Database fault
  answered 503" or on the WARNING "processed 0".
- `thoughts/todo/subscriber-gap-timeout-logged-while-in-step.md` and its
  `INDEX.md` row - reduced to the handler-pool item when the plan lands.

#### New Tests (written first: `/implement_plan` sees them fail before coding)

- `tests/test_sync_processed_none_log_line.py::test_all_duplicates_is_info` — AC-27: exactly one line, at INFO, no WARNING
- `tests/test_sync_processed_none_log_line.py::test_queued_or_refused_is_a_warning_with_counts` — AC-28
- `tests/test_callback_pending_drain.py::test_a_lost_swap_is_retried_after_a_pause` — AC-29: the store's conditional write answers False twice, then True; the sleep is patched and its calls counted
- `tests/test_callback_pending_drain.py::test_a_swap_that_keeps_losing_is_logged_as_contention` — AC-30
- `tests/test_db_fault_http.py::test_pending_queue_contention_answers_503` — AC-30: status, headers and body equal to those of a plain `DbError` on the same route
- `tests/test_callback_pending_drain.py::test_a_store_fault_in_the_swap_is_still_a_database_fault` — AC-31
- `tests/test_callback_pending_drain.py::test_a_contended_prune_is_logged_as_contention` — AC-35

#### Failure Scenarios

- An alert keyed on ERROR "Database fault answered 503" stops seeing
  pending-queue contention - intended; the changelog says so, and a real
  fault still logs it (AC-31).
- A throttled store answers False to the conditional update five times -
  it would be reported as contention. Handled: the strict call raises on
  the first; covered by AC-31's third parameter.
- The pause blocks the event loop on the asynchronous path - under
  100 ms in all, beside store calls that block it already; accepted. The
  sleep is patched in tests so the unit tier does not slow.
- An all-duplicate poll now logs at INFO while it still fetches a
  baseline - the fetch is asserted in AC-27's test so the line and the
  behaviour cannot drift apart.
- The contention subclass is caught somewhere as a plain `DbError` and
  handled as a fault - it is one, by inheritance; only the log line
  differs. Covered by AC-30's HTTP test.

### Verification

- [x] Run the contract's `### Checks` fast tier (7,078 passed, 202
  skipped, 2026-11-30; run with `-n auto -p no:rerunfailures`, not
  verbatim)
- [x] Full tier, 2026-11-30: `verify_groups.py` clean; DynamoDB 9,086
  passed, 228 skipped; PostgreSQL 8,789 passed, 525 skipped; docs build
  clean
- [x] Part A: the two mutation runs are recorded, and the new tests went
  red on each (below)
- [x] Part B: every `logger.` call and every `DbError(` in
  `actingweb/db/dynamodb/attribute.py`,
  `actingweb/db/postgresql/attribute.py`, `actingweb/attribute.py` and
  `actingweb/email_sign_in.py` that receives a row name is read; none
  passes it unmasked (`%s` arguments included)

### Implementation Notes (2026-11-30)

**Part A.** The pins are green before any change, as planned (the
red-first exception for pins). The capture ran on a fresh
`git archive v4.0.0rc5 actingweb tests` tree with `actingweb.__file__`
asserted inside it; the script is recorded whole above the literals, and
a one-off comparison checked every pasted row (meta, both heads, the
keyed head, six body rows) byte for byte against the script's JSON dump.
Head-field declaration: eight names (`id`, `title`, `n`, `ratio`, `ok`,
`none`, `folder`, `preview`), `max_bytes` 256, so `preview` (300
characters) is cut and `folder` absent; the all-cut item has `id`,
`title` and `preview` of 300 characters each. The keyed head has no body
rows in the fixture; it is parsed (AC-1) and wrapped (AC-2) only.

Mutation runs (each reverted, `git diff --quiet -- actingweb` after):

| Mutation | Red | `TestSpanHead` |
| --- | --- | --- |
| `_head_obj()` writes `cut` before `no` | `test_wrap_with_head_fields_is_the_rc5_literal`, `test_a_declared_list_stores_the_rc5_head` (property and attribute) | green |
| `cut` renamed in `_head_obj()` and `_parse_span_head()` | all five new tests (AC-25 in both runs) | `test_round_trip` and three `test_a_malformed_head_parses_as_no_head` cases red |

The order swap leaves the parse tests green (parsing does not depend on
order); only the byte literals catch it, which is what they are for.

**Part B.** Deviation: the verification read found two more lines that
name a row, `InternalStore.set_confirmed`'s "Could not confirm the write
of {k}" (`actingweb/attribute.py:129`, `:132`); both are masked, with
`test_the_confirmed_write_line_masks_the_name`. A name there is usually a
short property name and now shows as `***`. The boundary tests failed
on the missing helper (an import, the one way a new function can be
red); every other Part B test failed on its behaviour first.
`OAuth2ClientManager.create_client` and `POST /oauth/register` both
reach `_checked_redirect_uris`; a tuple is stored as a list. A stored
string whose URI `urlparse` cannot split matches nothing (a `ValueError`
there is answered False, not raised). The userinfo URI joins AC-10's
parameters, as planned.

**Part C.** The contention fault is `DbContention` in
`actingweb/db/exceptions.py`, a `DbError` subclass whose text is
`contention on the callback pending queue for actor ...`; the
integrations log it as `Request answered 503: ...` at WARNING, and the
prune as `Pruning processed callbacks met contention ...`. A new public
exception name in a release candidate of the major; the migration guide
lists it beside `DeletionInProgress`. The pause is
`random.uniform(0.005, 0.024)` through `_contention_pause` (patched in the
tests), four pauses at most. AC-31's read and create cases were green
before the change (one try and no pause already held there); its
conditional-update case went red (five tries), as did AC-29, AC-30 and
AC-35. `ProcessResult` is now imported at the top of
`interface/subscription_manager.py` (no cycle).

Todos: `conditional-update-fault-log-names-the-row.md` and
`oauth-redirect-uri-registration-checks.md` deleted with their rows;
`subscriber-gap-timeout-logged-while-in-step.md` reduced to the
handler-pool item, its row renamed.

### Implementation Status: Complete

---

## Phase 2: async hooks through the synchronous bridge

Its own phase and commit (owner, 2026-11-30): it changes what an
`async def` hook does through `/mcp` on Flask, and what every caller of
the bridge sees when such a hook raises `RuntimeError` or is cancelled.
Reviewed before implementation (owner's request); the review cut it to
what is below.

### Changes

- `actingweb/handlers/mcp.py` - the three hook calls (`tools/call`
  `:1875`, `prompts/get` `:1976`, `resources/read` `:2092`) go through
  `self.hooks._execute_hook_in_sync_context(hook, ...)`, inside the same
  `try` they are in now, so a raising async hook is answered and logged
  as a raising synchronous one. Nothing else in the handler changes; the
  asynchronous handler has its own methods and is not touched
  (`fastapi_integration.py:2572`).
- `actingweb/interface/hooks.py` (`:743-791`) - the bridge: the
  `except RuntimeError` covers only `asyncio.get_running_loop()`; an
  `asyncio.CancelledError` out of the hook's own loop (`asyncio.run`, on
  either branch) is raised as a `RuntimeError` naming the hook, chained
  to it. A cancellation of the caller's own task is not touched.
- `docs/reference/hooks-reference.rst` (`:1028`, `:1134-1137`) - the
  Flask lines gain the limits: a loop of its own per call, not
  concurrent; no task outlives the hook, the library's included (the
  callbacks of its writes unless `with_sync_callbacks()`, async
  subscription data hooks during a sync, a permission change's peer
  notification).
- `docs/guides/mcp-applications.rst` (`:597`) - the sentence that an
  `async def` resource hook on Flask answers its coroutine's `repr` is
  replaced: on Flask it runs to completion, as on `/actions`.
- `docs/guides/mcp-quickstart.rst` ("Async Hook Support", `:80`) - one
  sentence for Flask beside the FastAPI one, pointing at the hooks
  reference for the limits.
- `tests/test_mcp_tool_failure_results.py` (`:197-199`, `:245`, `:259`) -
  the comment that the sync handler cannot await goes; the
  `failing_async` tool is sent through both handlers, log assertion
  included.
- `CHANGELOG.rst` (`Unreleased`, `FIXED`) - a tool, prompt or resource
  written `async def` answered a coroutine's `repr` through MCP on Flask
  and never ran; **Behavior change:** it now runs, in a loop of its own
  for the call, and like every `async def` hook run from synchronous code
  it loses the callbacks of its writes unless `with_sync_callbacks()` is
  set. A second sentence for the bridge: a `RuntimeError` such a hook
  raised could be replaced by another, and a cancellation escaped the
  handlers' error handling.
- `thoughts/todo/async-hooks-in-sync-context-lose-loop-tasks.md` and its
  `INDEX.md` row - written with this plan (not by the phase): the three
  task sites, why the wait was withdrawn, and the shape the review
  probed (the bridge records its loop; `deliver` and the two other sites
  test for it; a hand-off to the caller's loop when there is one; the
  budget carried across).
- `thoughts/todo/sync-mcp-handler-does-not-await-async-tool-hooks.md` and
  its `INDEX.md` row - deleted when the phase lands.

### New Tests (written first: `/implement_plan` sees them fail before coding)

The handler tests are plain `def` tests that call `MCPHandler.post` with
no event loop running: that is the Flask path (`asyncio.run`). `_call` of
`tests/test_mcp_tool_failure_results.py:109` is `async def`, so through
it the bridge takes its worker-thread branch; one test keeps that branch
covered. The app and handler are built with that module's `_app` and
`tests/mcp_helpers.py:43` `make_mcp_handler`, not a third harness. Each
asserts the exact envelope against the one a synchronous twin of the hook
gets, and that the hook's body ran (a flag set after an `await`).

- `tests/test_mcp_sync_handler_async_hooks.py::test_an_async_tool_runs_and_answers_like_a_sync_one` — AC-20
- `tests/test_mcp_sync_handler_async_hooks.py::test_an_async_tool_runs_with_a_loop_running` — AC-20
- `tests/test_mcp_sync_handler_async_hooks.py::test_an_async_prompt_runs_and_answers_like_a_sync_one` — AC-21
- `tests/test_mcp_sync_handler_async_hooks.py::test_an_async_resource_runs_and_answers_like_a_sync_one` — AC-22
- `tests/test_mcp_sync_handler_async_hooks.py::test_a_raising_async_tool_answers_and_logs_like_a_sync_one` — AC-23
- `tests/test_mcp_sync_handler_async_hooks.py::test_an_async_tool_sees_the_requests_mcp_context` — AC-24
- `tests/test_mcp_sync_handler_async_hooks.py::test_a_cancelled_async_tool_is_a_tool_failure` — AC-37
- `tests/test_hook_bridge_errors.py::test_a_hooks_runtime_error_is_its_own` — AC-34
- `tests/test_hook_bridge_errors.py::test_a_public_caller_handles_it_once` — AC-34
- `tests/test_hook_bridge_errors.py::test_a_cancelled_hook_raises_an_ordinary_exception` — AC-37

### Failure Scenarios

- An `async def` tool writes a subscribed property on Flask without
  `with_sync_callbacks()` - its callbacks are cancelled with the loop,
  silently; the subscriber catches up at its next callback or poll. Not
  fixed: stated in the reference and the changelog (AC-38), and filed.
- The hook raises `RuntimeError` with a loop running in the caller - it
  was replaced by "asyncio.run() cannot be called from a running event
  loop" and the coroutine was never awaited. Covered by AC-34.
- The hook is cancelled in its own loop - a `BaseException` passed every
  `except Exception` between the bridge and the server. Covered by AC-37.
- The async hook uses a client or lock bound to another event loop - it
  raises inside the call. Handled: the tool-failure result and its ERROR
  line (AC-23); the hooks reference says a hook gets a loop of its own
  per call on Flask.
- The async hook reads the MCP runtime context - both branches of the
  bridge start from the caller's context. Covered by AC-24. A context
  variable the hook sets does not come back; nothing in the handler reads
  one after the hook.
- A slow async hook holds a WSGI worker - as a slow synchronous hook
  does. Not new.

### Verification

- [x] Run the contract's `### Checks` fast tier (7,110 passed, 202
  skipped, 2026-11-30; `-n auto -p no:rerunfailures`)
- [x] Before the pull request: the Full tier, both backends, and the docs
  build (2026-11-30: `verify_groups.py` clean; DynamoDB 9,118 passed, 228
  skipped; PostgreSQL 8,821 passed, 525 skipped; docs build clean)
- [ ] The release PR is `Pre-release v4.0.0rc6`; the consumer's suite runs
  on it before the final (a `/release` step, after verification; not
  part of implementing the plan)

### Implementation Notes (2026-11-30)

Red first: with the library change stashed, 22 of the 23 new tests failed
on behaviour (the handler answered the coroutine's `repr`; the bridge
replaced the hook's `RuntimeError` and let `CancelledError` through). The
one green case, `test_a_hooks_runtime_error_is_its_own[no loop]`, was
already right: only the worker-thread branch replaced the error.

- The bridge (`actingweb/interface/hooks.py`): the running-loop probe is
  the only statement in its `try`; a `CancelledError` out of either
  branch is raised as `RuntimeError("Async hook <name> was cancelled")`
  from it. On the worker-thread branch the coroutine is now created on
  the worker (`_run_hook_coroutine`), so it is never left un-awaited.
  `concurrent.futures.CancelledError` is a different class from
  `asyncio.CancelledError` on 3.14; the worker re-raises the asyncio one
  through `future.result()`, which is what is caught.
- The handler tests seed the MCP context as `_call` does (the handler
  refuses a call with no trust otherwise); AC-24's test lets the
  handler's own `_set_mcp_runtime_context` set it, with a trust stub.
- AC-23: the log assertion compares the async tool's one line with the
  synchronous twin's line and level (not always ERROR: a conflict or a
  deletion in progress is a WARNING on both), as the existing AC-8 test
  does. The existing tests (`tests/test_mcp_tool_failure_results.py`) now
  send `failing_async` through both handlers, and the log test expects
  one line per handler.
- Docs: the hooks reference's Flask lines, the MCP applications guide
  (the `repr` sentence replaced) and the quickstart note. The FIXED entry
  carries the **Behavior change:** sentence and the bridge's two
  corrections.
- Todo `sync-mcp-handler-does-not-await-async-tool-hooks.md` deleted with
  its row; `async-hooks-in-sync-context-lose-loop-tasks.md` stays.

### Implementation Status: Complete

---

## Evaluation Notes

**Outside voice:** codex (`gpt-5.6-sol`, read-only) on the pins, the security fixes and the async hooks, and a fresh-context reviewer on everything; the subscriber log lines (Part C) had the fresh-context reviewer only

| # | From | Finding (`file:line` quoted) | Disposition |
| --- | --- | --- | --- |
| 1 | Architecture, Usability | `actingweb/interface/hooks.py:789` "return asyncio.run(hook(*args, **kwargs))"; `docs/reference/hooks-reference.rst:1028` "**Flask**: Async hooks are executed via ``asyncio.run()``" - the library already runs async hooks from sync code on `/actions` and documents it; refusing on `/mcp` would split one hook's behaviour by route | User decided: run through the bridge (Phase 2 rewritten; AC-14 to AC-18 dropped, AC-20 to AC-24 added) |
| 2 | Architecture, Security, Tests | `actingweb/oauth2_server/client_registry.py:119` "for uri in registration_data.get("redirect_uris") or []:" and `:133` "\"redirect_uris\": registration_data.get(\"redirect_uris\", [])," - falsy non-lists skip the loop and are stored raw; `null` undecided | Folded into Part B: type check on the raw value, the checked list stored, `null` is the empty list; AC-11's parameters |
| 3 | Architecture, Security | `client_registry.py:296` "return redirect_uri in registered_uris" - a stored dict matches by key, a stored `null` raises `TypeError` (uncaught at `oauth2_server.py:1302`) | Folded: AC-12's three-way rule |
| 4 | Security | `client_registry.py:119-121` - a string is iterated per character, so a stored string never passed the userinfo check | Folded: a stored string with userinfo matches nothing (AC-12) |
| 5 | Architecture, Security | `actingweb/oauth2_server/oauth2_server.py:83` "base, hash_mark, fragment = redirect_uri.partition(\"#\")" - `urlparse().fragment` is empty for a bare trailing `#` | Folded: a fragment is "contains `#`" (AC-10) |
| 6 | Security | `actingweb/handlers/oauth2_endpoints.py:243` "return self._token_error(400, \"invalid_client_metadata\", str(e))" - the text goes to an unauthenticated registrant | Folded: two fixed texts in the decision and in AC-10, AC-11 |
| 7 | Usability | `CHANGELOG.rst:769-770` "a redirect URI with a user name or password is refused at registration (``invalid_client_metadata``)" - RFC 7591 also has `invalid_redirect_uri` | Kept `invalid_client_metadata`: one code for the field, as the release candidates document; docs added to Part B |
| 8 | Architecture, Security, Usability, Tests | `actingweb/db/dynamodb/attribute.py:267` "logger.error(f\"Error reading attribute {bucket}/{name} of {actor_id}: {e}\")"; `actingweb/db/postgresql/attribute.py:176` "\"PG_DELETE_DIAG attr=%s/%s/%s ..."; `actingweb/attribute.py:414-415` "f\"Attribute {self.bucket}/{name} of {self.actor_id} could \"" - full names outside the lines the draft named; the `{name}` grep misses `%s` | Folded: all named in Part B with tests; verification reads every logger call that receives a name |
| 9 | Security | `actingweb/email_sign_in.py:311` "raise DbError(\"email sign-in code consume\", challenge_id)" with `interface/integrations/_errors.py:253` "logger.error(f\"Database fault answered {status}: {exc} ({detail})\")" - the challenge id in full, one line later | Folded: AC-26 |
| 10 | Security, Tests | `actingweb/single_use.py:196-198` "if not name or len(name) < 8:" ... "return f\"{name[:8]}...\"" - an 8-character name is shown whole; `actingweb/oauth2.py:2592` names a row by the creator | Folded: prefix only from 24 characters (AC-9, boundaries tested) |
| 11 | Usability | `actingweb/db/dynamodb/attribute.py:45` "logger.warning(f\"{op} on {bucket}:{name} failed: ..." - no actor id, so a masked line cannot be traced | Folded: the actor id joins the line (AC-7) |
| 12 | Usability | `actingweb/db/dynamodb/attribute.py:215` "name ``list:{name}:{index}``" - eight characters of a list row are mostly `list:` | Folded as a stated consequence (decision, changelog): found by actor, bucket and request id. No locator added |
| 13 | Security, Architecture | `actingweb/db/exceptions.py:104` "f\"attribute key {bucket!r}/{name!r} is held by another bucket\"" - the library's own exception carries the name | Out of scope bullet reworded to say so |
| 14 | Usability | `docs/migration/v4.0.rst:452-453` "Every stored shape 4.0.0rc1 writes is read by 4.0.0 without an operator step." - a new paragraph would state the promise twice | Folded: the sentence edited in place, head fields added to its list |
| 15 | Architecture | `actingweb/list_core.py:1099` "if not finished.stored:" ... `:1111` "return bare" - an all-cut capture can come out with no `head` | Folded: the capture script's assertions |
| 16 | Architecture, Tests | `actingweb/property_list_span.py:882` "obj: dict[str, Any] = {\"f\": dict(fields)}" - the draft's mutation named the wrong functions, and `TestSpanHead.test_round_trip` already fails on it | Folded: two mutations that only a byte literal or a literal row catches |
| 17 | Tests | `actingweb/property_list_span.py:989` "if span is None or span.head is None:" - the empty-set-versus-none distinction lives at the handle; a parse test does not pin it | Folded: AC-5 asserted at the handle in the AC-3 rows |
| 18 | Tests | `actingweb/list_core.py:1124-1128` "return replace(bare, head=finished.fields, ..." - field order and what lands in `no` or `cut` are decided before `wrap()` | Folded: AC-25, the write-path pin; float and keyed-head literals added |
| 19 | Tests | `tests/mcp_oauth_server_helpers.py:55` "MCPClientRegistry, \"_create_client_trust_relationship\", _no_trust_row" - "no trust row" cannot fail on that helper | Folded: AC-10, AC-11 live in `tests/test_client_registration_trust.py` |
| 20 | Tests | `actingweb/db/postgresql/attribute.py:348-350` "if strict:" / "raise DbError(...)" - the read line logs only with `strict=False` | Folded: AC-7, AC-8 call it that way; `importorskip` inside the test |
| 21 | Tests | plan draft "a stored `\"https://a.example/cb\"` does not validate `\"https://a.example\"`" - an implementation answering False for every string passes | Folded: AC-12 asserts the equal string is valid |
| 22 | Tests | `actingweb/interface/oauth_client_manager.py:71-77` "registration_data = {" ... "**kwargs," - the SDK path gets a `ValueError`; a tuple would be refused | Folded: a tuple is accepted; AC-13 covers `create_client` |
| 23 | Scalability | none: masking runs on fault branches only; `validate_redirect_uri` keeps its one load; the hook check is once per request | No change |
| 24 | Architecture, Tests, Security, Usability | findings on the refusal design (helper must return not raise; resource refusal must not echo the URI; a listing-time warning; `pytest.warns` cannot assert absence; "closes it" needs a guard) | Moot: the refusal was replaced by the bridge (finding 1) |
| 25 | Outside voice | `actingweb/callback_sender.py:279-281` "Otherwise, on a running loop, schedule the sends as kept tasks and return False"; `actingweb/interface/hooks.py:789` "return asyncio.run(hook(*args, **kwargs))" - a bridged async hook's callbacks are cancelled with its loop, silently | User first decided: fixed in the bridge. Withdrawn after the pre-implementation review (rows 38 to 40): documented and filed (AC-38) |
| 26 | Outside voice | `actingweb/interface/hooks.py:787` "except RuntimeError:" encloses `:786` "return future.result()" - a hook's own `RuntimeError` is replaced on the worker-thread branch | Folded: the `except` narrowed (AC-34) |
| 27 | Outside voice (codex) | `tests/test_mcp_tool_failure_results.py:109` "async def _call(" - the planned tests would run the worker-thread branch, not Flask's | Folded: plain `def` tests for AC-20 to AC-24 |
| 28 | Outside voice (codex) | `tests/test_mcp_tool_failure_results.py:245` "await _call(_app(...), sync=False)" - the one-ERROR-line assertion has no sync leg; `:121` "RuntimeContext(actor).set_mcp_context(" - the context is seeded by hand | Folded: AC-23 and AC-24's tests |
| 29 | Outside voice | `actingweb/callback_processor.py:658` "elif db.conditional_update_attr(name=name, old_data=row, new_data=written):" with `actingweb/attribute.py:522-523` "By default both backends also answer False on a fault" - a fault would be relabelled contention | Folded: `strict=True`, AC-31 parametrised over the three store calls |
| 30 | Outside voice | `actingweb/callback_processor.py:844` "logger.error(f\"Pruning processed callbacks faulted: {e}\")" - the prune is the swap's other caller | Folded: AC-35 |
| 31 | Outside voice | `actingweb/callback_processor.py:1081` "await asyncio.sleep(self._retry_backoff * (2**attempt))" - the same method yields for its other backoff; half a second of blocking pause stalls the loop | Folded: the pause cut to under 100 ms in all and stated as accepted |
| 32 | Outside voice | `actingweb/interface/subscription_manager.py:1732-1733` "# If we fetched diffs but processed none (all duplicates/rejected), # fetch baseline to ensure we're in sync" - the INFO line still announces a full fetch | Folded: the reason in the decision; the fetch asserted in AC-27 |
| 33 | Outside voice | `actingweb/property_list_span.py:883-884` "if absent: obj[\"no\"] = list(absent)" - the second mutation would leave AC-1, AC-2 green | Folded: the mutation is a rename of `cut` |
| 34 | Outside voice | `actingweb/oauth2.py:2592` "name = normalise_creator(creator)" - an address of 24 characters or more shows its first eight | Folded: a name with `@` is `***` |
| 35 | Outside voice | `docs/reference/hooks-reference.rst:1135-1136` "Async hooks are executed via ``asyncio.run()``" / "Compatible with async libraries but not truly concurrent" - the limits Phase 2 points readers at are not written | Folded: the reference added to Phase 2 |
| 36 | Outside voice (codex) | `actingweb/property_list_span.py:519` "return f\"{int(time.time() * 1000):013d}-{secrets.token_hex(8)}\"" - the capture is not reproducible as described | Folded: the script and its pinned values recorded above the literals |
| 37 | Outside voice | verdict: Parts C and D change runtime behaviour in a final with no release candidate | User decided: 4.0.0rc6 first |
| 38 | Pre-implementation review (codex and fresh-context, probes on 3.11 and 3.14) | `actingweb/interface/hooks.py:786` "return future.result()" with `actingweb/callback_sender.py:290` "if running is not None and not wait:" - on the worker-thread branch a waiting write blocks while the caller's loop sits in `future.result()`; a same-host subscriber on that loop cannot answer | User decided: the wait is withdrawn; Phase 2 keeps `/mcp` through the bridge and the error handling |
| 39 | Pre-implementation review | `actingweb/handlers/callbacks.py:136` "task = loop.create_task(hook(*args))" and `actingweb/trust_permissions.py:411` "task = asyncio.create_task(_notify_with_error_handling())" - two more library tasks cancelled with the hook's loop, which the mark did not cover | As 38: in the todo |
| 40 | Pre-implementation review (codex) | `actingweb/callback_sender.py:149` "request_context.set_delivery_deadline(end)" - set in the hook Task's context copy, so the request's budget does not cross the bridge | As 38: in the todo |
| 41 | Pre-implementation review | `actingweb/handlers/mcp.py:1876` "except Exception" - a `CancelledError` out of the hook's loop is a `BaseException` and passes it | Folded: AC-37, converted once in the bridge |
| 42 | Pre-implementation review (codex) | `actingweb/email_sign_in.py:365` "hooks._execute_hook_in_sync_context(" - the narrowed `except` changes what every caller sees; AC-34 exercised the bridge only | Folded: a public-caller test under AC-34 |

**Unverified notes** (concerns that could not cite a line):
- What Flask's development server or a gunicorn sync worker does with a
  `BaseException` leaving the application was not traced.
- Whether rc2 or rc3 wrote a stored shape that neither the rc4 nor the
  rc5 literals cover was not checked beyond the 2026-11-29 note's diff of
  the two span modules (empty from rc1 to rc4).
- Whether a 4.0 publisher backs off on a contention 503 or redelivers at
  once into the same row was not traced.
- Whether pynamodb, botocore or psycopg put a row name in an exception's
  text was not checked against their sources.
- Non-http schemes (`javascript:`, `data:`) register and match by
  equality today; no rule is proposed here.
- An `async def` generator hook is neither a coroutine function nor
  awaitable; it is formatted as its `repr` on both handlers.
- The rc4 fixture computes its body rows with today's `json.dumps`; the
  rc5 fixture pastes them.
- `actingweb/handlers/oauth2_endpoints.py:251` answers 500 with
  "Client registration failed" where `docs/reference/routing-overview.rst:254`
  describes `"error": "server_error"`; outside this plan.

## Implementation Summary

**Completed:** 2026-11-30
**All phases:** Complete
**Test status:** All passing (Full tier on both backends and the docs
build after each phase)

### Deviations from Plan
- Phase 1 Part B: `InternalStore.set_confirmed`'s two "Could not confirm
  the write" lines also named the row and are masked too (found by the
  verification read), with a test.
- Phase 1 Part C: the contention fault is a new public exception,
  `DbContention` (`actingweb/db/exceptions.py`), listed in the migration
  guide beside `DeletionInProgress`; a test through a real delivery (sync
  and async) was added under AC-30.
- Phase 1 Part B: a stored string `redirect_uris` that `urlparse` cannot
  split matches nothing rather than raising.
- Phase 2: the worker-thread branch creates the hook's coroutine on the
  worker, so a failed submit leaves no un-awaited coroutine.
- The fast tier was run with `-n auto -p no:rerunfailures`, not verbatim.
- Phase 2: the handler tests (`tests/test_mcp_sync_handler_async_hooks.py`)
  build their app and call the handler with their own `_app` and `_post`,
  not the failure module's `_app` with `make_mcp_handler` as planned: the
  tests need synchronous twins of each hook and a plain synchronous call
  (the failure module's `_call` is `async def`). The raising-tool test
  reuses that module's `_app` and `CASES`.
- Phase 2: `test_a_public_caller_handles_it_once` asserts the caller's one
  ERROR line carries the hook's own text (`execute_action_hooks` logs a
  hook's exception, it does not raise it); red against the old bridge.
- The Phase 1 and Phase 2 tests also pass on Python 3.11 (`.venv311`,
  330 passed), the version of the required CI contexts.

- Iterations 10 to 14 (after the second verification): the redirect URI
  rule checks the host a browser uses (scheme required, every special
  scheme, plain ASCII hosts, ports); validation logs a refused stored URI;
  every `DbError` survives copy and pickle.
- Iterations 1 to 9 (after the 2026-11-30 verification): the redirect URI
  shapes a browser reads otherwise, stored unsafe URIs, the custom-backend
  `strict` contract and five smaller fixes; see the iterations log.

### Learnings
- A byte-order mutation of the head is caught only by the byte literals;
  the parse pins and `TestSpanHead` stay green on it.
- `concurrent.futures.CancelledError` is not `asyncio.CancelledError`
  (3.14); the bridge catches the asyncio one, which the worker re-raises.
- The synchronous MCP handler refuses a call with no MCP trust context, so
  a handler test either seeds it or runs the handler's own setter.
- The Spec Delta is not merged here; `/verify_implementation` merges it.
- `urlparse` is not a browser: a URI it splits with no host or no user
  name can still reach a host through a user name in a browser
  (`https:\\a@b`, `http:/a@b`); a rule about what a browser will do has to
  refuse the shapes the two parse differently.
- The first widening (iteration 1) still trusted `urlparse` for URIs
  without a scheme and for hosts; the rule that holds is stated about the
  outcome (the host a browser uses equals the host shown), and each shape
  is tested against a WHATWG parser (Node's `URL`).
