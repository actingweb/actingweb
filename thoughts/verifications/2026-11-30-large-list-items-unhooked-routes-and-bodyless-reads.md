# Verification: hooks on every list route, a spanned item's fields without its body

**Date:** 2026-11-30
**Plan:** thoughts/plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md
**Research:** thoughts/research/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md
**Branch:** fix/4.0.0-list-hooks-and-head-fields
**Commit:** 7068537

First verification of this plan: three phases plus iterations 1–2 of the
iterations log (AC-53, AC-54).

## Automated Check Results

- **Browser QA:** Ran, provider gstack browse (headless Chromium), demo in
  local QA mode on `localhost:5055`, throwaway actor (deleted, 204 then
  404). Pages: `/www/properties`, `/www/properties/<list>` (with `?edit=`),
  `/www/init`, `/www`. No new defect, nothing worse than the known three.
  Two low findings (F-001, F-002 below). Escaping held for
  `<b>`, `<script>`, `<img onerror>`, quotes and an RTL override; 375 px has
  no horizontal scroll; a stale delete answers 409; a hook-refused list
  delete answers 403 "The application refused the delete; nothing was
  deleted". Screenshots in `/tmp/qa-list-hooks-verify/`. The page's Google
  Fonts requests went out (the tool cannot block them); credentials were
  only in the URL for localhost, which Chromium never forwards.
- **Second opinion:** outside-voice agent, two providers: codex
  (`codex review --base f7b32ff`): no findings; fresh-context Claude: 7
  findings (V1–V7 below). Built-in code review (`/code-review high`): 1
  important, 8 nits. Built-in security review: one candidate (the same as
  V1) at confidence 7, below that review's report bar of 8; a
  false-positive filter confirmed it a true positive. It is carried here at
  High, because it bypasses the guarantee the plan's SECURITY entry makes.
- `ruff check actingweb tests`: pass
- `ruff format --check actingweb tests`: pass (649 files)
- `pyright actingweb tests`: pass, 0 errors, 0 warnings
- `tests/integration/verify_groups.py`: pass
- `make test-all-parallel` (DynamoDB): pass, 8,987 passed, 226 skipped, 2 xfailed (parallel run, 2026-11-30)
- `make test-all-parallel` (PostgreSQL): pass, 8,700 passed, 513 skipped, 2 xfailed (parallel run, 2026-11-30)
- `sphinx-build -W ...`: build succeeded
- Benchmarks (`tests/performance -m benchmark`, alone): 26 passed
- The same tree's Full tier on 2026-11-29, before the iteration commit
  (only thoughts files differ): DynamoDB 8,987 passed, 226 skipped;
  PostgreSQL 8,700 passed, 513 skipped.

## Phase Verification

### Phase 1: the key-prefix design, the stored-format rules checked against it - VERIFIED

**Changes verified:**
- `thoughts/todo/prop-list-key-prefix-scheme.md` - the Design section, the
  verdict table (no rule "must change"), the outside-voice table and the
  owner's decisions with the consumer's production data; the trigger is
  restated. `thoughts/todo/INDEX.md` row updated to match.

**Deviations from plan:** none. The todo stays (the scheme is not built, by
decision), as the plan says.

### Phase 2: every list route asks the hook; a tool declares `_meta` - ISSUES FOUND

**Changes verified:**
- `actingweb/handlers/properties.py` - `/items` POST (parse first, bounds
  before the hook, delete needs the `delete` grant), `/items` GET (`get`
  hook, `_storage_indices`), metadata PUT and `_type: list` on an existing
  list (`hooked_metadata`), bulk `items` (`_bulk_item_hook`,
  `_bulk_delete_allowed`), `delete_list_item` reading one body. Matches the
  plan.
- `actingweb/handlers/www.py` - `_post_list_items`, `_item_hook`,
  `_delete_hook`, `_target_value`; the metadata form asks the hook; whole-list
  delete passes the items. Matches.
- `actingweb/mcp/decorators.py`, `actingweb/handlers/mcp.py` - `meta=` →
  `_meta`, deep copy, TypeError on a bad value. Matches.

**Tests verified:** see Acceptance Criteria. All pass.

**Deviations from plan:** the ones the plan records (Phase 2 notes). Issues
V1, V4 and V5 below are in this phase's code.

### Phase 3: declared head fields of a spanned item; the store-layout guard - VERIFIED (nits)

**Changes verified:**
- `actingweb/property_list_span.py`, `actingweb/list_core.py`,
  `actingweb/property_list.py`, `actingweb/attribute_list.py` - head
  encoding (UTF-8, partial heads, `cut`), `HeadFields`, rows form,
  `refresh_head_fields`. Matches.
- `actingweb/interface/app.py`, `actingweb/maintenance/check_ready.py`,
  `actingweb/constants.py` - `StoreLayoutNewer`, the layout gate first in
  `check_ready()` and in `actingweb-check-ready`. Matches.
- `actingweb/maintenance/verify_property_lists.py` - the head counts.

**Deviations from plan:** the documented one (operator commands other than
`actingweb-check-ready` do not read the marker). Nit N6 below.

### Iterations 1–2 (commit 7068537) - ISSUES FOUND

- `project_bulk_batch` and `_bulk_post_hook_allows`
  (`actingweb/handlers/properties.py:567`, the two call sites): the hook is
  asked before the write, as AC-53 says, but the projection is not faithful
  in two cases (V2, V3).
- `_declares_property_name`, `_property_hook_kwargs`
  (`actingweb/interface/hooks.py`): as AC-54 says; V6 is an edge.

## Acceptance Criteria

From a full traceability audit (every named test located and its assertion
read). None is missing, none is struck through. Abbreviations: tpip =
`tests/integration/test_property_item_paths.py`, tlil =
`tests/test_list_item_limits.py`, thf = `tests/test_list_head_fields.py`.

| AC | Test | Asserts the behaviour? | Result |
| --- | --- | --- | --- |
| AC-1 | tpip:689 - `assert _items(client)[-1] == {"t": "d", "hooked": True}` | Yes | Pass |
| AC-2 | tpip:274 (named) has no `/items` request; tpip:702 (unnamed) - `assert client.status(r) == 400`, `assert diffs == []` | Partly (the table names the wrong test; "Item rejected by hooks" is asserted nowhere) | Pass |
| AC-3 | tpip:712 - `assert _items_of(client, name)[1] == {"t": "B", "hooked": True}` | Partly (`old_item` in the diff not asserted, though the row says so) | Pass |
| AC-4 | tpip:736 - `assert SEEN_VALUES[-1] == ("delete", {"t": "b"})`, `assert client.status(r) == 403` | Yes | Pass |
| AC-5 | test_wire_grants.py:1146, :1167 - `assert _owner_items(a) == before` | Partly (the passing control is a status only) | Pass |
| AC-6 | test_flask_items_route_parity.py:94 - `assert data["items"] == [...]` | Yes | Pass |
| AC-7 | tpip:752, :771 - `assert [e for e in EVENTS if e[1] != "get"] == []` | Yes | Pass |
| AC-8 | tpip:778, :793 - `assert meta["description"] == "MY NOTES"` | Yes | Pass |
| AC-9 | tpip:812 - `assert (meta["description"], meta["explanation"]) == ("", "")` | Yes | Pass |
| AC-10 | tlil:1267, :1297, :1322 - `assert lst.to_list() == [{"t": "A", "h": 1}, ...]` | Yes | Pass |
| AC-11 | tlil:1348 - `assert lst.to_list() == [{"t": "a"}, {"t": "b"}]` | Yes | Pass |
| AC-12 | tlil:1368 - `assert lst.get_description() == "d0"` | Yes | Pass |
| AC-13 | test_mcp_tool_schema_fields.py:161, :180 - `assertEqual(tool.get("_meta"), {...})` | Yes | Pass |
| AC-14 | test_mcp_tool_schema_fields.py:196 - `assertNotIn("_meta", tool)` | Yes | Pass |
| AC-15 | test_mcp_tool_schema_fields.py:207 - `assertRaises(TypeError)` | Yes | Pass |
| AC-16 | manual: the todo's verdict table (:373-386), "No row is "must change"" (:388) | n/a (document) | Pass |
| AC-17 | thf:164 - `assert slot is UNRESOLVED`, `assert handle.head_fields == {...}`, `assert aux_reads(calls) == []` | Yes | Pass |
| AC-18 | thf:202 - the raw envelope literal | Yes | Pass |
| AC-19 | thf:229, :239 | Yes | Pass |
| AC-20 | thf:254, test_verify_property_lists.py:130 | Yes | Pass |
| AC-21 | thf:271, :289 - `assert handle.head_fields_cut == frozenset({"preview"})` | Partly (the warning's size not asserted) | Pass |
| AC-22 | thf:346 - `assert handle.head_fields is None` | Yes | Pass |
| AC-23 | test_property_list_span_codec.py:306 | Yes | Pass |
| AC-24 | thf:360-384 | Yes | Pass |
| AC-25 | test_list_head_field_declarations.py:21, :115, :121 | Yes | Pass |
| AC-26 | thf:395, :418 - `assert calls == []` | Yes (format 2; v1 raises, per the docstring) | Pass |
| AC-27 | parity fixture + test_attribute_list_head_fields.py:30, :68, :86 | Partly (no attribute-list rc4-rows case) | Pass |
| AC-28 | test_list_head_fields_authenticated_view.py:55 - `assert peer_pairs == owner_pairs` | Yes | Pass |
| AC-29 | test_property_list_spans.py:249 - `assert answers["hdocs"] == answers["docs"]` | Yes | Pass |
| AC-30 | test_verify_property_lists.py:97, :109 | Yes | Pass |
| AC-31 | test_bulk_list_update_handles.py:808 - `assert lst.to_list() == [...]` | Partly ("before anything is written" pinned only through AC-32) | Pass |
| AC-32 | test_bulk_list_update_handles.py:870 - `assert lst.to_list() == [{"n": 0}, {"n": 1}, {"n": 2}]`, `diff.assert_not_called()` | Yes | Pass |
| AC-33 | tpip:832 - JSON leg `assert meta["description"] == ""`; form leg asserts only that | Partly (form leg would pass if the route ignored `description`) | Pass |
| AC-34 | tpip:857 | Yes | Pass |
| AC-35 | tpip:872 - `assert client.status(r) == 404` | Yes | Pass |
| AC-36 | test_wire_grants.py:1197 - `assert r.status_code == 403`, `assert _owner_items(a) == before` | Yes | Pass |
| AC-37 | test_grant_edges.py:570 | Yes | Pass |
| AC-38 | test_property_list_spans.py:1110 - `assert len(aux_reads(calls)) == 1` | Partly (helper level; the web UI leg unpinned) | Pass |
| AC-39 | tpip:879, :895 | Yes | Pass |
| AC-40 | tlil:1401 - `assert w.response.status_code == 413`, `assert lst.to_list() == ["a"]` | Yes (web UI only) | Pass |
| AC-41 | test_demo_www_text_item.py:65 - `assert lst.to_list() == ["123"]` | Yes | Pass |
| AC-42 | tpip:905 | Yes | Pass |
| AC-43 | test_wire_grants.py:1088 - `assert seen == [...]` | Yes | Pass |
| AC-44 | thf:435 | Yes | Pass |
| AC-45 | test_property_list_span_codec.py:436 - `assert env.span.head is None` | Partly (codec only; no list read or `verify()`) | Pass |
| AC-46 | thf:450 | Yes | Pass |
| AC-47 | thf:465, :484 | Yes | Pass |
| AC-48 | test_verify_property_lists.py:157 | Yes | Pass |
| AC-49 | thf:499; actor deletion in test_property_list_spans.py:307-313 (not cited by the row) | Partly (row cites the wrong file for one clause) | Pass |
| AC-50 | tlil:1440 - `assert deletes == [["a", "b"]]` | Yes | Pass |
| AC-51 | test_store_layout_check.py:46-88, test_check_ready_command.py:228 | Yes for the code; the deploy-order clause is documentation | Pass |
| AC-52 | thf:303, test_property_list_span_codec.py:401 - `assert "\\u" not in raw` | Partly (the bound case passes for both byte and character counting) | Pass |
| AC-53 | test_bulk_list_update_handles.py:954, :992 - `assert lst.to_list() == start`, `assert projected == after` | Yes, for the batches tested (V1-V3 are shapes it does not cover) | Pass |
| AC-54 | test_property_hook_property_name.py:20-74, test_bulk_list_update_handles.py:1026 | Partly (`"*"` for a whole-collection call not asserted) | Pass |

**Security property demonstrated** (addendum): the SECURITY entry's claim
"a refused bulk entry 403 with nothing of that list's batch applied" is
pinned by `test_bulk_list_update_handles.py::test_one_refused_entry_applies_nothing`
(`assert lst.to_list() == [{"n": 0}, {"n": 1}, {"n": 2}]`). The claim that
every delete asks the hook does **not** hold for a v1 batch that repeats an
index (V1).

## Remaining Tasks

- [ ] Fix V1-V5 through `/iterate_plan`, each with a regression test that
  checks stored state, then re-verify (owner rule: fix a plan's findings
  inside the plan).
- [ ] Decide V6, V7 and the nits; fold the AC test gaps (AC-2, AC-3, AC-33,
  AC-52, AC-54 first) into the same iteration.
- [ ] Correct the Traceability rows for AC-2 and AC-49 (wrong test cited).

## Issues Found

### V1. A v1 bulk delete that repeats an index deletes an item its hook never saw
**Severity:** High (peer-reachable; bypasses the guarantee of this plan's SECURITY entry)
**Description:** each index-only entry asks the `delete` hook about the item
at that index before the batch, then the v1 pass deletes positionally once
per entry with no dedup, so `[{"index":1},{"index":1}]` asks about item 1
twice and deletes items 1 and 2. v2 is not affected (the second handle is
stale). The whole-list `post` hook does see the true result.
**Location:** `actingweb/handlers/properties.py:2873` `lambda index=index, lp=list_prop: lp[index],`
and `:2977-2981` `for index in sorted(pending_deletes, reverse=True): ... del list_prop[index]`;
the double delete is pinned as v1 behaviour at
`tests/test_bulk_list_update_handles.py:596-615`.
**Recommendation:** answer 400 for a batch naming the same index-only entry
twice (both formats), or delete each pre-batch index at most once on v1 too
and change the projection to match.

### V2. v2: an update and a delete of one index with an unchanged value deletes the item the post hook was told stays
**Severity:** Medium (peer-reachable)
**Description:** the projection keeps a pre-batch item that the batch
updates and deletes (the v2 "update wins" rule), but when the update writes
byte-identical JSON the head is unchanged, the delete's compare still
matches, and the item is deleted.
**Location:** `actingweb/handlers/properties.py:592-593` (projection) and
`actingweb/list_core.py:4088-4093` `set_if_value_equals ... expected=handle.raw_value`.
**Recommendation:** answer 400 for a same-index update and delete on both
formats, or skip the delete explicitly when the batch updated that index.

### V3. v2: the post hook's projection comes from a second read, not the write snapshot
**Severity:** Medium
**Description:** the writes are pinned to `pairs = list_prop.items_with_handles(resolve=False)`,
while the projection reads `list_prop.to_list` again. A concurrent write
between the two makes the hook approve a different list than the one the
batch leaves (an index-3 update projected as a replacement is written as an
append); two parallel batches each pass a cap the store then exceeds.
**Location:** `actingweb/handlers/properties.py:2617` and `:2687` `list_prop.to_list,`.
**Recommendation:** build the projection from `pairs` (resolved), and
document that a `post` hook's whole-list invariant is not atomic against
concurrent writers.

### V4. `GET /items` maps storage indices by position whenever the hook returns the same count
**Severity:** Medium (a client's next delete or update hits the wrong item)
**Description:** a `get` hook that sorts, or hides one item and adds a
placeholder, keeps the count, so items are labelled with other items'
indices. This contradicts the CHANGELOG's "an index a client sends back
always names the item it was shown". (Code review "important", and outside
voice 7.)
**Location:** `actingweb/handlers/properties.py:551` `if len(shown) == len(indexed):`.
**Recommendation:** match by equality in the equal-count case too; fall
back to position only for a pure transform (no item equal), or give
unmatched items `null`.

### V5. A new list's description and explanation never reach the metadata hook
**Severity:** Medium (docs overclaim; a peer with a create grant writes unhooked metadata)
**Description:** the metadata hook runs only for a list that exists
(the plan scoped it so), but the hooks reference says every route that
writes a list's metadata asks the hook. Deleting and re-creating a list
also skips it.
**Location:** `actingweb/handlers/properties.py:2533` `if existed and ("description" in val or "explanation" in val):`;
`docs/reference/hooks-reference.rst:47-48`.
**Recommendation:** ask `hooked_metadata` whenever `description` or
`explanation` is sent, new list or not (preferred, closes the gap), or narrow
the docs.

### V6. A `property_name` hook behind a `functools.wraps` wrapper fails, and on `get` fails open
**Severity:** Low (application-side configuration; ERROR logged)
**Description:** `inspect.signature` follows `__wrapped__`, so a wrapper
with a fixed four-argument signature is passed `property_name` and raises;
a raising `get` hook keeps the unfiltered value.
**Location:** `actingweb/interface/hooks.py` `_declares_property_name`
(`inspect.signature(func)`), and the `except Exception` in the dispatch.
**Recommendation:** use `inspect.signature(func, follow_wrapped=False)`.

### V7. The docs tell `"*"` hooks to identify a list from `path[0]`
**Severity:** Low (docs)
**Description:** a scalar nested PUT (`/properties/settings/inbox/0`)
reaches a `"*"` hook as `["inbox", "0"]`, the shape of an item write to list
`inbox`.
**Location:** `docs/reference/hooks-reference.rst`, the "A ``"*"`` hook is
given the same paths" paragraph.
**Recommendation:** point `"*"` hooks that dispatch on the name at
`property_name`.

### Nits (code review)
- N1 `actingweb/handlers/properties.py:520` - a metadata hook answering
  `None` for a field stores the text "None".
- N2 `actingweb/handlers/properties.py:3526` - `/items` POST parses before
  the permission check, so an ungranted caller gets 400 for a bad body
  where it got 403.
- N3 `actingweb/handlers/properties.py:3471` - the comment says a
  different count is indexed by position; the code returns `None` for made-up
  items.
- N4 `actingweb/handlers/www.py:361` - a rank-addressed web UI delete of a
  spanned item another writer removed answers 400 "Index None out of range"
  instead of 409.
- N5 `actingweb/handlers/www.py:1747` (and `/items` add) - `len(list_prop)`
  for the advisory position costs a whole-list read on v2 when a hook is
  registered; `list_length_hint` would not.
- N6 `actingweb/property_list_span.py:724` - `_check_fits` measures the
  skeleton without a `no` key, so a declaration at the bound can still
  produce no head and a warning per write.
- N7 `tests/test_property_hook_property_name.py:23-77` - nested test hooks
  lack type hints (CLAUDE.md: type hints on all functions).

### Browser findings
- F-001 (low) `/www/init`: a refused property write shows "Failed to save
  property: 403 FORBIDDEN", the same class as the known bare FORBIDDEN alert.
- F-002 (low) list page: a whitespace-only add or edit passes the browser's
  `required` check and lands on an unstyled 400 page ("The item is empty;
  nothing was added", Back keeps the text). Nothing is written.

## Spec Merge

- Not merged: V1 is an open High issue. The Spec Delta (property-lists,
  web-ui, startup-readiness, mcp-server, plus iterations 1-2) is merged by
  the verification that follows the fixes.

## Overall Assessment

The plan's three phases and both iterations are implemented as planned and
the whole suite passes on both backends, with the docs build and benchmarks
green. Head fields, the store-layout guard and `mcp_tool(meta=)` verify
cleanly apart from nits.

The security claim at the centre of the plan, that every list write asks the
application's hook, does not yet hold in full: a peer can shape a bulk batch
so that a v1 delete removes an item its hook never saw (V1, High), and on v2
the before-write `post` hook can be shown a different list than the batch
leaves (V2, V3). `GET /items` can label items with other items' indices
(V4), and a new list's metadata skips the hook while the docs say it does
not (V5). By the verify-loop rule (no peer-reachable Medium or higher) this
run is not clean: V1-V5 go through `/iterate_plan` with stored-state
regression tests, then a re-verification, before the PR opens.
