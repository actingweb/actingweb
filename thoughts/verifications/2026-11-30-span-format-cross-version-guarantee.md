# Verification: rc5's stored heads pinned, and four small fixes, for 4.0.0rc6

**Date:** 2026-11-30
**Plan:** thoughts/plans/2026-11-30-span-format-cross-version-guarantee.md
**Research:** thoughts/research/2026-11-30-span-format-cross-version-guarantee.md
**Branch:** release/4.0.0rc6-head-pins-and-small-fixes
**Commit:** 3504c71 (range verified: `72ceaee..HEAD`, Phase 1 `5314125`, Phase 2 `3504c71`)

A whole-plan verification: both phases. No feature document.

> **Not for pushing before the fix.** Issue 1 describes a way around a
> security check that is in a published release candidate. Per the owner's
> rule (security records stay local until the fix), this document is not
> pushed until `/iterate_plan` has fixed it on this branch.

## Automated Check Results

- **Browser QA:** N/A. No phase touches a page a user sees (the
  consent page's template is unchanged; Issue 1 concerns what it is given,
  checked by probe below).
- **Second opinion:** the outside-voice agent ran codex (`gpt-5.6-sol`,
  `codex exec -s read-only`) and a fresh-context Claude (Opus 5.5). Also,
  in this session, the built-in code review (`/code-review high
  72ceaee..HEAD`, no `--fix`) and the built-in security review (the diff
  touches client registration and log lines). Security review: no finding
  at confidence 8 or above. The other three are folded into Issues Found.
- `poetry run ruff check actingweb tests`: pass (all checks passed)
- `poetry run ruff format --check actingweb tests`: pass (654 files)
- `poetry run pyright actingweb tests`: pass (0 errors, 0 warnings)
- `poetry run python tests/integration/verify_groups.py`: pass (44 groups
  documented, wire rows and Wire-Phase trailers consistent)
- `make test-all-parallel` (DynamoDB): pass, **9,118 passed, 228 skipped,
  2 xfailed**, 17 subtests (parallel run, no failures to re-run)
- `make test-all-parallel` (PostgreSQL, the Full tier's environment):
  pass, **8,821 passed, 525 skipped, 2 xfailed**, 17 subtests (parallel
  run, no failures)
- `sphinx-build -W --keep-going ...`: pass (exit 0, no warnings)
- Benchmarks: not run, although the addendum's condition (the attribute
  layer touched) is met by the letter. A decision for the owner to see: the
  plan changes the attribute layer only inside `except` branches
  (`mask_row_name` on fault log lines), and list storage not at all (Part A
  is tests only), so no measured path changed.

## Phase Verification

### Phase 1: the pins, the two security fixes and the subscriber log lines - VERIFIED (issues below)

**Changes verified:**
- Part A: `tests/test_property_list_span_codec.py:521-617` (four rc5 pins,
  literals with the capture script recorded above them),
  `tests/test_list_head_fields.py:226` (write-path pin);
  `docs/migration/v4.0.rst` "Other versions beside this one" edited in
  place. No library code changed: matches the plan.
- Part B: `actingweb/db/utils.py:63` `mask_row_name`;
  `actingweb/single_use.py:194` `_mask` delegates;
  `actingweb/db/dynamodb/attribute.py:39` `_log_unexpected(op, actor_id,
  bucket, name, e)` and `:274`; `actingweb/db/postgresql/attribute.py:180`,
  `:216`, `:353`, `:586`, `:686`; `actingweb/attribute.py:131`, `:135`,
  `:418`; `actingweb/email_sign_in.py:276`, `:314`;
  `actingweb/oauth2_server/client_registry.py:53-78`, `:318-330`. Matches
  the plan, plus the two `set_confirmed` lines (deviation, recorded).
- Part C: `actingweb/interface/subscription_manager.py:395-422`
  (`_log_processed_none`, `:402`), counting at `:1714` and `:2747`;
  `actingweb/callback_processor.py:42-50`, `:641-679`, `:862-863`;
  `actingweb/db/exceptions.py` `DbContention`;
  `actingweb/interface/integrations/_errors.py:251-254`. Matches.
- The plan's verification grep was repeated: no `logger.*` call in the four
  Part B files passes a row name unmasked; no `DbError(` there receives a
  row name except through `mask_row_name`.
- Value completeness: `ProcessResult` has seven members. `IN_PROGRESS`
  breaks the poll with `in_flight` set (no line), `REBUILD` breaks or is
  turned into `PROCESSED` before counting, so `outcomes` only ever holds
  the four members `_log_processed_none` names. `DbContention` is handled
  wherever `DeletionInProgress` is classified for logging
  (`_errors.py`); `faults.py:152` and `mcp/errors.py:53` classify it as a
  plain `DbError`, which is the planned answer (503).
  Between the processor and the integration, the delivery's `try`
  (`actingweb/handlers/callbacks.py:1410`) re-raises at `:1648`
  `except DbError: raise`, and every other `except DbError` in that file
  re-raises too, except `:294`, which belongs to the rebuild-owed mark
  (not the pending queue). So a `DbContention` reaches `log_db_error`
  without being logged on the way, and AC-30's one WARNING holds end to
  end. The poll paths (`subscription_manager.py:1680`, `:2713`) let it
  propagate.

**Tests verified:** every test the phase lists exists and asserts the
behaviour (table below). The mutation runs are recorded in the plan.

**Deviations from plan:** the `set_confirmed` lines masked (acceptable,
tested); `DbContention` is a new public name (acceptable, in the migration
guide); a stored string `urlparse` cannot split matches nothing
(acceptable). All recorded in the plan's Implementation Summary.

### Phase 2: async hooks through the synchronous bridge - VERIFIED (issues below)

**Changes verified:**
- `actingweb/handlers/mcp.py:1877`, `:1980`, `:2098`: the three calls go
  through `self.hooks._execute_hook_in_sync_context`, each inside the
  `try` that already answered a raising hook. Matches.
- `actingweb/interface/hooks.py:393-398` `_run_hook_coroutine`,
  `:770-809`: the `except RuntimeError` covers the probe only; a
  `CancelledError` out of either branch becomes `RuntimeError("Async hook
  <name> was cancelled")` chained to it. Matches.
- Docs: `docs/reference/hooks-reference.rst` (Flask limits),
  `docs/guides/mcp-applications.rst` (the `repr` sentence replaced),
  `docs/guides/mcp-quickstart.rst`. `CHANGELOG.rst` FIXED entry. Matches.

**Tests verified:** `tests/test_mcp_sync_handler_async_hooks.py` (plain
`def` tests on the Flask path, one on the worker-thread branch),
`tests/test_hook_bridge_errors.py`, `tests/test_mcp_tool_failure_results.py`
(the async tool through both handlers).

**Deviations from plan:** the handler tests use their own `_app`/`_post`
(acceptable, recorded). `test_a_hooks_runtime_error_is_its_own[no loop]`
was green before the change (recorded; it guards against a regression,
the `[loop running]` case is the red one).

### Failure Scenarios

| Scenario (plan) | Evidence |
| --- | --- |
| Head member reordered or renamed | `tests/test_property_list_span_codec.py:547` `assert wrap(span=span) == _RC5_HEAD`; `tests/test_list_head_fields.py:244` `assert raw == _RC5_HEAD`; mutation table in the plan |
| Empty field set read as no head | `tests/test_property_list_span_codec.py:592` `assert h1.spanned and h1.head_fields is not None and dict(h1.head_fields) == {}` |
| Capture produced an rc4-shaped head | the capture script's assertions, recorded above the literals |
| Stored `null` `redirect_uris` raised `TypeError` | `tests/test_client_registration_redirect_uris.py:83` |
| Falsy non-list stored raw | `tests/test_client_registration_trust.py:363` (parameters `""`, `{}`, `0`, `False`) |
| Pre-fix string client still authorises | `tests/test_client_registration_redirect_uris.py:55` (equal: valid) |
| Throttled store counted as contention | `tests/test_callback_pending_drain.py:523` `[conditional update]` |
| Pause blocks the loop | accepted in the plan (Evaluation Note 31) |
| All-duplicate INFO line while still fetching | `tests/test_sync_processed_none_log_line.py:108` `assert_called_once()` |
| `DbContention` handled as a fault elsewhere | `tests/test_db_fault_http.py:331` (answers equal to a plain `DbError`) |
| Async tool's callbacks lost on Flask | documented (AC-38), filed in `thoughts/todo/async-hooks-in-sync-context-lose-loop-tasks.md` |
| Hook `RuntimeError` replaced | `tests/test_hook_bridge_errors.py:41` |
| Cancellation escaped `except Exception` | `tests/test_hook_bridge_errors.py:97`, `tests/test_mcp_sync_handler_async_hooks.py:230` |
| Hook reads the MCP context | `tests/test_mcp_sync_handler_async_hooks.py:222` |

## Acceptance Criteria

Every test file below ran and passed in both backend runs of step 2
(checked in each log as `PASSED`, not skipped: per file, the same counts on
both backends; the one skip in `tests/test_list_head_fields.py` is
`test_the_rows_read_of_a_v1_list_names_the_migration[attribute]`, not an AC
test).

| AC | Test | Asserts the behaviour? | Result |
| --- | --- | --- | --- |
| AC-1 | `tests/test_property_list_span_codec.py:521` `test_an_rc5_head_with_fields_parses_as_written` - `assert env.span.head == _RC5_FIELDS`, `head_absent == ("folder",)`, `head_cut == ("preview",)` (plain and keyed) | Yes | Pass |
| AC-2 | `:547` `test_wrap_with_head_fields_is_the_rc5_literal` - `assert wrap(span=span) == _RC5_HEAD`, keyed and all-cut likewise | Yes (red under both mutations) | Pass |
| AC-3 | `:575` `test_an_rc5_span_with_head_fields_reads_updates_and_deletes` - `assert h0.head_fields == dict(_RC5_FIELDS)`, `assert lst.to_list() == [_RC5_ITEM, _RC5_CUT_ITEM]` | Yes | Pass |
| AC-4 | same - `assert not any(_RC5_GEN in name for (_, name) in store)` after the update; `assert not any("$span-" in name ...)` after the deletes | Yes | Pass |
| AC-5 | same, `dict(h1.head_fields) == {}` and `head_fields_cut == frozenset({"id", "title", "preview"})`; `:537` `test_an_rc5_cut_head_parses_as_written` - `assert env.span.head == ()` | Yes | Pass |
| AC-6 | manual: `docs/migration/v4.0.rst` "Other versions beside this one" names every release candidate and the head fields, and says going back is not supported; docs build passes | n/a | Pass |
| AC-7 | `tests/test_attribute_fault_log_masks_row_name.py:62` `test_dynamodb_lines_mask_the_name` (3 ops) - `assert SECRET_PART not in line`, `NAME[:8] in line`, `ACTOR in line`, `BUCKET in line` | Yes | Pass |
| AC-8 | `:77` `test_postgresql_lines_mask_the_name`, `:95` wrapper line, `:111` confirmed-write line, `tests/test_pg_delete_diagnostics.py:273` | Yes | Pass (the PostgreSQL leg ran in the DynamoDB run too: `importorskip` passed) |
| AC-9 | `:150` `test_mask_row_name_boundaries` (0, 8, 23, 24, 43, address, trailing `@`) - `assert mask_row_name(name) == shown` | Yes | Pass |
| AC-10 | `tests/test_client_registration_trust.py:333` `test_a_fragment_is_refused_and_nothing_is_stored` (`#x`, bare `#`, userinfo) - 400 `invalid_client_metadata`, fixed text, `_nothing_stored` | Yes | Pass (but see Issue 1: the userinfo parameter's property has a hole) |
| AC-11 | `:363` `test_a_non_list_is_refused_and_nothing_is_stored` (8 values) | Yes | Pass |
| AC-12 | `tests/test_client_registration_redirect_uris.py:55`, `:68`, `:83` - equal string valid, prefix/suffix/`""` not, userinfo string not, dict/`null`/number not and nothing raised | Yes | Pass |
| AC-13 | `:94`, `:110`, `:124` - list and tuple through `create_client`, a list over HTTP, absent and `null` stored as `[]` | Yes | Pass |
| AC-19 | existing sync legs in `tests/test_mcp_tool_failure_results.py`; `tests/test_async_mcp_handler.py` | Yes | Pass |
| AC-20 | `tests/test_mcp_sync_handler_async_hooks.py:146`, `:156` - `assert ran == ["tool"]`, `assert answer == _post(app, "tools/call", _tool("sync_tool"))` | Yes (red before: the coroutine's `repr`) | Pass |
| AC-21 | `:167` - `ran == ["prompt"]`, answer equal to the sync twin's | Yes | Pass |
| AC-22 | `:177` - `ran == ["resource"]`, answers equal with the URI masked, `"coroutine" not in repr(answer)` | Yes | Pass |
| AC-23 | `:191` (all `CASES`) - `assert answer == twin`, one line each, `async_lines[0].levelno == sync_lines[0].levelno` | Yes | Pass |
| AC-24 | `:222` - `"client-from-request" in repr(answer["result"])`, set by the handler's own `_set_mcp_runtime_context` | Yes | Pass |
| AC-25 | `tests/test_list_head_fields.py:226` `test_a_declared_list_stores_the_rc5_head` - `assert raw == _RC5_HEAD` (property and attribute lists) | Yes | Pass |
| AC-26 | `tests/test_attribute_fault_log_masks_row_name.py:168` (consume, attempt count) - `challenge[8:] not in str(raised.value)` and in no log line | Yes (asserts the exception text the integrations log; see Issue 7) | Pass |
| AC-27 | `tests/test_sync_processed_none_log_line.py:94` (sync, async) - one line at INFO, "already applied", no WARNING, baseline fetched once | Yes | Pass |
| AC-28 | `:122` (queued, refused, resync × sync, async) - WARNING, `f"2 {word}"`, `"1 already applied"`, `"Fetched 3 diffs"` | Yes | Pass |
| AC-29 | `tests/test_callback_pending_drain.py:472` - three calls, two pauses each `<= 0.025`, queued `[2, 3]`, nothing above DEBUG | Yes (pause is patched: Issue 10) | Pass |
| AC-30 | `:491`, `:600` (sync, async), `tests/test_db_fault_http.py:331` (Flask, FastAPI) - `DbContention` raised, one WARNING naming contention, answers equal to a plain `DbError`'s, 503 | Yes | Pass |
| AC-31 | `:523` (read, create, conditional update) - one try, `pauses == []`, one ERROR "Database fault answered 503" | Yes | Pass |
| AC-34 | `tests/test_hook_bridge_errors.py:41` (both branches) - `str(raised.value) == "the hook's own error"`, `calls == [1]`, no "never awaited"; `:63` one ERROR line with the hook's text through `execute_action_hooks` | Yes (`[no loop]` was green before; recorded) | Pass |
| AC-37 | `:97` (both branches) - `"cancelled_hook" in str(raised.value)`, `__cause__` is `asyncio.CancelledError`; `tests/test_mcp_sync_handler_async_hooks.py:230` - `isError` with the fixed text | Yes | Pass |
| AC-35 | `tests/test_callback_pending_drain.py:577` - handlers ran `[1, 2]`, sequence 2, one WARNING naming contention | Yes | Pass |
| AC-38 | manual: `docs/reference/hooks-reference.rst` Flask lines and the FIXED entry name the lost tasks, the callbacks of the hook's writes and `with_sync_callbacks()`; docs build passes | n/a | Pass |

Struck ACs (AC-14 to AC-18, AC-32, AC-33, AC-36) each carry a reason; no
code claims a refusal of async hooks or a callback wait in the bridge
(the three hook calls in `handlers/mcp.py` run the hook; nothing in `actingweb/` refuses one or waits for callbacks in the bridge).

**Security properties** (addendum): masking is pinned by
`_assert_masked` (`assert SECRET_PART not in line`) on every fault line
the plan names, both backends; the registration refusals by
`_nothing_stored` after a 400. The userinfo refusal, which this plan
re-houses in `_checked_redirect_uris`, holds only for URIs `urlparse`
splits the way a browser does: Issue 1.

**Scope.** Nothing outside the phases' Changes lists was changed except
the recorded deviations. No behaviour the diff adds lacks an AC.

## Remaining Tasks

- [ ] Fix Issues 1 and 2 through `/iterate_plan` before the branch is
  pushed (owner rule: address plan findings in the plan, not as todos).
- [ ] Decide the Low issues (3 to 10): fix in the same iteration, or
  accept.
- [ ] The release PR `Pre-release v4.0.0rc6` and the consumer's suite on
  it (a `/release` step).

Todos (addendum): `conditional-update-fault-log-names-the-row.md`,
`oauth-redirect-uri-registration-checks.md` and
`sync-mcp-handler-does-not-await-async-tool-hooks.md` are deleted with their
`INDEX.md` rows; `subscriber-gap-timeout-logged-while-in-step.md` is reduced
to the handler-pool item with its row renamed;
`async-hooks-in-sync-context-lose-loop-tasks.md` (the named deferral) exists
with its row. The plan has no consumer message phase.

## Issues Found

### 1. The userinfo refusal and the confirmation page's host are bypassed by URL forms browsers repair
**Severity:** Medium (peer-reachable: anonymous dynamic registration; from an earlier release candidate, re-housed by this plan)
**Description:** `_has_userinfo` asks `urlparse`, which finds no netloc in
`https:\\a.example@evil.test/cb`, `http:/a.example@evil.test/cb` or
`https:///a.example@evil.test/cb`. A WHATWG parser (every browser)
reads each as host `evil.test` with user `a.example`. Registration accepts
them (probed: `_checked_redirect_uris` returns them unchanged), they match
by equality at authorization, and `_shown_host()` returns `""`, so the
consent page names no destination while the code goes to `evil.test`. The
plan's own AC-10 parameter (a userinfo URI is refused) passes only for the
form `urlparse` understands. Found by the code review and the fresh-context
reviewer independently.
**Location:** `actingweb/oauth2_server/client_registry.py:53-55`
`return parsed.username is not None or parsed.password is not None`;
`actingweb/oauth2_server/oauth2_server.py:36-37` `parsed = urlparse(redirect_uri)` / `host = parsed.hostname or ""`
**Recommendation:** for `http` and `https`, refuse at registration a URI
that does not start with `scheme + "://"`, that contains `\`, or whose
`urlparse(...).hostname` is empty; apply the same rule at validation to
stored values (Issue 5). Add the three forms to AC-10's parameters.

### 2. The pending queue is the first caller of `conditional_update_attr(strict=True)`, which the custom-backend contract does not require
**Severity:** Medium (introduced by this plan; custom backends only)
**Description:** `db/protocols.py:32-35` says `strict` "is passed the
keyword only by a caller that asks for it", and the migration guide's
custom-backend list requires `strict` on reads only and says conditional
updates answer False on a fault. Before this plan no library caller passed
it (checked on `72ceaee`). A backend written to the documented contract now
raises `TypeError` from `Attributes.conditional_update_attr` at the first
gap callback (500, not PENDING) and at the prune, which runs after the
handlers and catches only `DbContention`/`DbError`, so an applied callback
answers an error.
**Location:** `actingweb/callback_processor.py:676` `name=name, old_data=row, new_data=written, strict=True`
**Recommendation:** add `conditional_update_attr(..., strict=...)` to the
required list in `docs/migration/v4.0.rst` and to the `protocols`
docstring (a 4.0 release candidate may still require it), or fall back to
the non-strict call when the backend does not take the keyword.

### 3. On Flask a hook's own timeout does not bound the request
**Severity:** Low
**Description:** `asyncio.run` closes its loop with
`shutdown_default_executor`, which waits for every `to_thread` call the
hook started: probed, a hook whose `wait_for(to_thread(sleep 1.5), 0.2)`
times out returns after 1.51 s. Unbounded on 3.11, 300 s on 3.14. Already
true on `/actions`; now on `/mcp` too. Nothing is logged.
**Location:** `actingweb/interface/hooks.py:783` `return asyncio.run(hook(*args, **kwargs))`
**Recommendation:** state it in the hooks reference beside the lost loop
tasks, or run the hook on an explicit loop and shut its executor down
without waiting.

### 4. A `urlparse` error's text, with the client's netloc, is answered to the registrant
**Severity:** Low
**Description:** `urlparse('https://exa＠mple.com/cb')` raises `ValueError`
naming the netloc; `oauth2_server.py:177` re-raises it as `Client
registration failed: ...` and `oauth2_endpoints.py:243` answers `str(e)`.
The plan's decision says the texts are fixed and echo nothing. The client
sees only its own input (JSON, not HTML), so the impact is the broken
guarantee.
**Location:** `actingweb/oauth2_server/client_registry.py:74` `if _has_userinfo(uri):`
**Recommendation:** catch `ValueError` in `_checked_redirect_uris` and raise
a fixed text (`redirect_uris must be absolute URLs` or the existing list
text).

### 5. Stored lists are not checked for userinfo at validation; stored strings are
**Severity:** Low
**Description:** a list registered before the userinfo check
(`10f95630`, 2026-11-10) still matches a userinfo entry, while the same
value stored as a string matches nothing. The plan decided fragments in
stored rows stay; it said nothing about userinfo in lists.
**Location:** `actingweb/oauth2_server/client_registry.py:320` `return redirect_uri in registered`
**Recommendation:** apply the registration rule (with Issue 1's forms) to
the matched entry, or record the decision that stored lists are left alone.

### 6. A copied or pickled `DbContention` doubles its message
**Severity:** Low
**Description:** `__init__` replaces `self.args` with the full text, and
copy, pickle and process pools rebuild with `cls(*args)`. Probed:
`str(copy.copy(DbContention("callback pending queue", "a1")))` is
`contention on the contention on the callback pending queue for actor a1`.
**Location:** `actingweb/db/exceptions.py` `self.args = (f"contention on the {op}{actor_part}",)`
**Recommendation:** keep `args` as the constructor's and override
`__str__`, or pass the text through `Exception.__init__` with a
`__reduce__`.

### 7. The sign-in code's fault line calls the masked challenge an actor
**Severity:** Low (the slot was used for the challenge before this plan)
**Description:** `DbError(op, mask_row_name(challenge_id))` reads
`database error during email sign-in code consume for actor AbCdEfGh...`;
the changelog tells operators to find rows by the actor.
**Location:** `actingweb/email_sign_in.py:276`, `:314`
**Recommendation:** pass `ACTINGWEB_SYSTEM_ACTOR` (or no actor) and put
`challenge <masked>` in the op text.

### 8. A pending row another bucket holds is reported as contention
**Severity:** Low
**Description:** when the read finds no row and `create_attr_if_absent`
answers False because another bucket holds the key, the loop tries five
times and raises `DbContention`, a WARNING, for a permanent collision.
**Location:** `actingweb/callback_processor.py:672` `if db.create_attr_if_absent(name=name, data=written):`
**Recommendation:** after a False create followed by an empty read on the
last try, raise a plain `DbError` (or accept: pending names are
`pending:<peer>:<sub>` in the callback bucket; no collision is known).

### 9. The redirect URI entry has no **Breaking:** lead
**Severity:** Low
**Description:** CLAUDE.md: "a wire-shape or API change gets a
**Breaking:** lead under `CHANGED`". `POST /oauth/register` and
`create_client(redirect_uris=...)` now refuse values they stored; the entry
has a **Behavior change:** sentence only.
**Location:** `CHANGELOG.rst:32` (the `CHANGED` entry)
**Recommendation:** lead the consequence with **Breaking:**, or say in the
plan why a refusal of malformed metadata is not counted as one.

### 10. Two test gaps
**Severity:** Low
**Description:** every contention test patches `_contention_pause`, so
nothing pins that it sleeps at all (a no-op would pass);
`test_a_hooks_runtime_error_is_its_own[no loop]` passed before the change
(recorded in the plan).
**Location:** `tests/test_callback_pending_drain.py` `_pauses`
**Recommendation:** one test that patches `time.sleep` and calls
`_contention_pause`; keep the `[no loop]` case as a guard.

**Accepted by the plan, not raised again:** the blocking pause on the
asynchronous path (Evaluation Note 31); hooks that are not `async def` but
return an awaitable (What We're NOT Doing); the tasks lost on the hook's
loop (AC-38, todo); no scheme rule (What We're NOT Doing); `{e}` driver
text and `AttributeKeyCollision` (Evaluation Note 13).

## Spec Merge

- `thoughts/specs/property-lists.md` - merged: 1 added (PLS-28), 1
  modified (PLS-D1), 2 decisions (PLS-D11, PLS-D12)
- `thoughts/specs/oauth-client-registration.md` - merged: 2 added (OCR-9,
  OCR-10), 1 decision (OCR-D4). OCR-9 says what the code checks; Issue 1
  is listed under Untested until fixed
- `thoughts/specs/mcp-server.md` - merged: 2 added (MCP-24, MCP-25), 1
  "Not supported" statement, 1 decision (MCP-D6)
- `thoughts/specs/subscriptions.md` - merged: 2 added (SUB-2, SUB-3), 1
  decision (SUB-D1)
- `thoughts/specs/store-faults.md` - merged: 1 added (SFT-19)

No High issue is open, so the delta is merged with this whole-plan
verification.

## Overall Assessment

The plan is implemented as written and both phases do what their ACs
say: rc5's stored heads are byte-pinned on the read and the write path,
fault log lines mask row names on both backends, registration refuses the
two malformed shapes, the subscriber's two lines say what happened, and an
`async def` MCP hook runs on Flask with the bridge's error handling
corrected. The Full tier is green on both backends (DynamoDB 9,118
passed; PostgreSQL 8,821 passed) and the docs build is clean.

Two Medium issues need a fix before the PR: the userinfo refusal (and the
consent page's host) can be bypassed with URL forms browsers repair and
`urlparse` does not (Issue 1, from an earlier release candidate but in
the code this plan re-housed, and reachable by an anonymous registrant),
and the pending queue's new `strict=True` call breaks a custom backend
written to the documented contract (Issue 2). Under the verify-loop stop
rule the plan is not clean until both are fixed. Run `/iterate_plan` on
them (and the Lows the owner takes), then verify again. Keep the branch
local until Issue 1 is fixed.
