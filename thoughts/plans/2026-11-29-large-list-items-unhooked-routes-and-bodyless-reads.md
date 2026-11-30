---
status: done
approved: 2026-11-29 by Greger Wedel (again 2026-11-29, after the Phase 1 changes: AC-51, AC-52, partial heads)
iterations: thoughts/plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.iterations.md
verified: thoughts/verifications/2026-11-30-large-list-items-unhooked-routes-and-bodyless-reads-2.md
spec_merged: 2026-11-30
---

# Implementation Plan: hooks on every list route, a spanned item's fields without its body

**Date:** 2026-11-29
**Research:** thoughts/research/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md
**Branch:** master (work goes on `fix/4.0.0-list-hooks-and-head-fields`; one pull request, one commit per phase)

This plan and its research note describe peer-reachable gaps that are not
fixed yet. Neither file is pushed before the pull request that carries
Phase 2 (owner's rule, 2026-11-07).

## Overview

A consumer adopting 4.0.0 stores documents of up to 4 MiB as spanned list
items and reported three gaps (triaged in the research note). This plan
closes all three in 4.0.0: every route that reads a list's items over HTTP
or writes its items or metadata asks the application's property hook, a
tool can
declare `_meta`, and a list can declare small fields of a spanned item that
a body-free read returns from the head row. It first writes the key-prefix
design the 4.0.0 stored-format rules were to be checked against, because
the head row gains a field.

## Decisions Made

- **Everything valid goes into 4.0.0, no todos** (owner, 2026-11-29) - the
  consumer is adopting now.
- **One pull request, one commit per phase** (owner, 2026-11-29, against
  the outside voice's advice to ship the fix first) - released as the next
  release candidate.
- **`/items` runs the path forms' hooks, transform included** (owner,
  2026-11-29). Add and update run `put` with the item and `[name, str(n)]`
  (`n` is the list's length for an add, read before the write and advisory
  under concurrent adds); delete runs `delete` with `[name, str(n)]` and
  the item. The answers are the path forms' own: a `put` hook returning
  `None` (or raising) answers 400 "Item rejected by hooks", a `delete` hook
  returning `None` answers 403, a permission denial answers 403. A refusal
  has no body; the status is the contract, as on the path forms.
- **All four further gaps the evaluation found are closed in the same
  phase** (owner, 2026-11-29): the bulk `POST /properties` with `items`,
  metadata sent with `_type: list` to an existing list, `GET /items`, and
  the `/items` delete's grant.
  - Bulk: each entry runs the per-item hook in the validation pass, before
    anything is written (`put` for a write, `delete` for an index-only
    entry); the hook's value is what is size-checked and stored. One
    refusal answers 403 "Bulk update rejected by hooks" with nothing
    applied. The existing whole-list `post` hook after the batch stays as
    it is.
  - `GET /items` runs the `get` hook the whole-list path form runs (all
    items, path `[]`) and answers with what it returns, indexed by
    position; `None` or a non-list answers 404 with no item, as that path
    form does (`handlers/properties.py:1100-1105`).
  - A delete through `/items`, and an index-only bulk entry, asks for a
    `delete` grant on the list, as the path form does.
- **The metadata routes run `put` with the path `[name, "metadata"]`**
  (owner, 2026-11-29). The value is a dict of the fields sent, each already
  a string. The hook returns a dict: only `description` and `explanation`
  are read from it, each stored as a string; a key it leaves out is left
  unchanged; `None`, a raise or a non-dict answers 400 "Metadata rejected
  by hooks" with nothing changed. The same hook runs when a `_type: list`
  POST (JSON or form) carries a description or explanation for a list that
  already exists; creating a list keeps its `post` hook.
- **The web UI's list actions pass the real value to the hook** (owner,
  2026-11-29). The read-only probe (`put`, `{}`, `[name]`) stays, for
  rendering and as the first gate of an action: a hook that refuses the
  list by name keeps it read-only, and the real call follows. Two hook
  calls per action is accepted; dropping the gate would let a crafted POST
  write a list the page shows as read-only.
- **A delete hook is given the one item, read once** - the shared delete
  reads the heads without bodies and resolves only the target
  (`item_at`), then deletes through the handle that read returned.
- **A raising `delete` hook does not refuse** - today's rule
  (`interface/hooks.py`, only `put` and `post` fail closed); pinned by a
  test and stated in the hooks reference, not changed here.
- **The changelog entry for the hooks goes under `SECURITY`** (owner,
  2026-11-29), and says that 3.15.x and earlier are affected, with the
  mitigation; **no 3.15.2** (owner, 2026-11-29).
- **The out-of-range answers of `/items` stay** (400) - the 2026-11-06
  decision stands for that half.
- **`_meta` is emitted only for a non-empty dict**, as `annotations` is; it
  is checked to be JSON-serialisable where the tool is declared and a copy
  is emitted. It is not filtered per client and does not appear in
  `GET /<actor_id>/actions`.
- **Head fields are declared on the application, per list** (owner,
  2026-11-29). A pattern is an exact list name or a prefix ending in `*`;
  an exact name wins, then the longest prefix. (Narrowed from "name or
  glob" by the evaluation: with general globs an overlap cannot be
  predicted; `output_*` and `output_embeddings_*` work as before.)
- **A body-free read returns head fields on the item's handle, never in
  the item's slot** (owner, 2026-11-29). The outside voice's alternative,
  a function over the handle's raw value, is not taken: the attribute is
  what was chosen, and `compare=False` with a read-only mapping answers
  the frozen-dataclass concern.
- **Head fields are stored inside the envelope's `span` object**
  (`span.head`) - every 4.0 release candidate rebuilds `span` from its own
  four fields on each body write (`wrap()`, `property_list_span.py:365-394`;
  confirmed by the architecture evaluator, Codex and the fresh reviewer),
  so a process that does not know the fields drops them and never carries
  stale ones. No `need`; PLS-D1 holds; PLS-D2 is restated (Spec Delta).
- **Head fields are hints.** They are not covered by the body's digest and
  do not prove the body exists; they are never used by the library for
  identity or authorisation.
- **Head field values are JSON scalars** (string, number, boolean, null).
  An item with a declared field that holds anything else gets no head.
- **The bound is 1,024 bytes for the whole `head` object by default, at
  most 4,096** (`max_bytes=` on the declaration call), and never more than
  fits under the list's span threshold. It is a writer's limit only.
- **Head fields are measured and stored as UTF-8** (consumer review,
  2026-11-29): a head row that carries fields is written with
  `ensure_ascii=False` and the bound counts its UTF-8 bytes, so a
  200-character Cyrillic title costs about 400 bytes, not 1,200. A head
  row with no fields is written as today (AC-18).
- **Over the bound, the fields that fit are kept, in declaration order**
  (consumer review, 2026-11-29). Each declared field is added in the
  order the declaration names it while the head stays under the bound; a
  field that would pass it is cut and the next one is tried. Cut names
  are stored (`span.head.cut`) and returned on the handle as
  `head_fields_cut`, apart from the names the item did not have. The item
  is stored, and one WARNING per item write (never per read) names the
  list, the cut fields, the size and the bound.
- **A head that does not cover a field the list declares now reads as no
  fields** (`None`; a cut name counts as covered), and the stored fields are filtered to the names
  declared now. Returning the covered fields with a list of missing names
  was considered and not taken: one rule ("`None` means read the body") is
  what makes a conflict check safe. `refresh_head_fields()` and the
  verify counts are the way out of the cost.
- **Items under the span threshold are read whole, as today** (owner,
  2026-11-29) - the guide says so.
- **The key-prefix design is written first** (owner, 2026-11-29: in this
  plan; placed first by the evaluation, because it is the only phase that
  can change the plan). If it finds that a stored-format rule must change,
  implementation stops and this plan is updated and approved again.
- **The scheme itself is not built in this plan** (owner, 2026-11-29,
  asked whether to include the whole todo now: "Do as recommended"). A
  major does not remove the migration (3.x and rc data are in today's
  layout and PLS-D1 keeps them readable), no measured trigger has fired,
  and one pull request would hold the security fix behind it. The design
  ends with a recorded outcome, one of three: the scheme fits a minor on
  the 4.0.0 rules (nothing more here); it needs a small change in 4.0.0
  (this plan is updated and approved again); or the owner wants it built
  before the final (a second plan and pull request after this one).
- **4.0.0 refuses to start on a store a later release has re-laid**
  (owner, 2026-11-29, on the Phase 1 design's outside-voice finding 3;
  outcome (b)). `check_ready()` reads one store-layout marker; a later
  release's operator step sets it, and a 4.0.0 process started afterwards
  (rollback, a late instance, a cold start) refuses instead of misreading
  re-keyed attributes or a re-laid list. Only 4.0.0 can carry this check.
  This changed the plan after its approval; the owner approved it again
  on 2026-11-29.
- **The key-prefix scheme is not planned; the delimiter is left as is;
  no out-of-band payload work in 4.0.0; the store-layout guard stays**
  (owner, 2026-11-29, on the consumer's production measurements: a 15.4 MB
  partition read whole about 30 to 40 times a day, latency not cost, and
  the read a user waits on needs only the memory lists, which a prefix
  read on 4.0.0 already limits it to). The trigger is restated in the
  todo; the decisions and the data are recorded there.
- **A retained 4.0.0 `ListProperty` reading through cached meta after a
  later conversion is fixed in the later minor** (design finding 5; the
  consumer, asked on 2026-11-29 at the owner's request, keeps no list
  object across requests): its conversion replaces old heads with `need`
  markers; nothing in 4.0.0.

## What We're NOT Doing

- Unifying the out-of-range answers of the three item forms - a wire
  change with no defect behind it (2026-11-06, unchanged).
- Making the bulk route's whole-list `post` hook run before the batch - a
  separate behaviour (applied, then 403) that the per-item hooks now
  guard; changing it alters what its diff carries.
- Hooks on `interface/property_store.py` writes - application code calling
  the library is the application's own; "route" means HTTP and the web UI.
- A 3.15.2 backport - owner, 2026-11-29; the changelog names the line as
  affected.
- Head fields for unspanned items, or a per-list span threshold - the
  whole item is in the slot today; a per-list threshold is a writer's
  setting with no format change and can follow in a minor when a
  measurement asks for it.
- Head fields in any HTTP response, subscription diff or web UI page - no
  consumer asked; the wire stays as it is.
- Rewriting stored items when a declaration changes - the application
  calls `refresh_head_fields()`; the library does not sweep.
- Building the key-prefix scheme - only its design; a major does not
  remove its migration, and it would hold the security fix (Decisions
  Made).
- A bounded read of a list (`thoughts/todo/bounded-list-read.md`) - a
  separate cost.
- An environment variable for the declaration - a nested map; the nearest
  sibling, `with_list_item_limits`, has none either.
- `output_schema` on `action_hook`
  (`thoughts/todo/action-hook-output-schema-not-visible-to-mcp.md`) -
  unrelated to `_meta`.

## The routes, enumerated

Every list read and write in `actingweb/handlers/` at `f7b32ff` (grep for
the list API calls; `trust.py:1835` lists names only, no handler outside
`properties.py` and `www.py` touches a list). "After" is this plan.

| Route | Site | Hook today | After |
| --- | --- | --- | --- |
| Item `GET` (path, `?index=`) | `properties.py:1016` | `get`, `[str(n)]` | unchanged |
| Whole-list `GET` | `:1069` | `get`, `[]` | unchanged |
| `GET /properties` with items (`format=full`) | `:1441-1465` | `get` per list | unchanged |
| `GET /items` | `:3058` | none | `get`, `[]` (AC-34) |
| Item `PUT`, append `POST` (path, `?index=`) | `:1616-1665`, `:851-890` | `put`, `[name, str(n)]` | unchanged |
| `/items` add, update | `:3139`, `:3193-3215` | none | `put` (AC-1, AC-3) |
| Item `DELETE` (path) | `:798-830`, `:400` | `delete`, whole list resolved | `delete`, one body (AC-38) |
| `/items` delete | `:3266` | none, `write` grant | `delete`, `delete` grant (AC-4, AC-36) |
| Bulk `POST` with `items` | `:2252-2600` | `post` on the whole list, after the batch | per-entry hooks first (AC-31, AC-32); the `post` hook stays |
| Whole-list `DELETE` | `:2749-2775` | `delete`, all items | unchanged |
| List creation (`_type: list`, JSON and form) | `:1959-1991`, `:2217-2245` | `post`, `[]` | unchanged for a new list; metadata hook for an existing one (AC-33) [Updated 2026-11-30, iteration 7: for a new list too, AC-59] |
| Metadata `PUT` | `:2979-2981` | none | `put`, `[name, "metadata"]` (AC-8) |
| Metadata `GET`, and description/explanation in listings | `:2885`, `:1062`, `:1425`, `:1478` | none | none: no route asks a hook to read a list's description; out of scope |
| Web UI list page and item page (reads) | `www.py:202-252`, `:502`, `:709` | the read-only probe only | unchanged: the web UI is the owner's own session and shows what is stored |
| Web UI item add, update, delete | `www.py:1385`, `:1514`, `:1618` | the probe only | the real hook after the probe (AC-10, AC-11) |
| Web UI metadata update | `www.py:1283-1285` | none | metadata hook (AC-12) |
| Web UI list creation | `www.py:1716-1764` | `post` (`:1739`) | unchanged |
| Web UI whole-list delete | `www.py:585-612` | `delete` with `{}` | `delete` with the list's items, as the path form (AC-50) |

## What Already Exists

- `handlers/properties.py` `delete_list_item(list_prop, index, approve)`
  (`:382`) - the shared delete; reused, changed to resolve one item.
- `handlers/properties.py` `_append_item`, `_delete_item` (`:798-890`) on
  `PropertiesHandler` - the path forms' hook-and-write cores; their hook
  part moves to module-level functions `/items`, the bulk route and
  `handlers/www.py` can call.
- `handlers/properties.py` `_ITEM_INDEX_RE`, `item_index()` (`:363`) - the
  canonical index parse; reused by `/items`.
- `list_core.py` `check_item_size`, `item_at`, `items_with_handles`,
  `_v2_pairs_from_rows`, `_handle_for`, `_unresolved_or_item` - the
  rows-based handle read composes these; no second parser.
- `permission_evaluator.py` `glob_match` and its bounded `lru_cache` - not
  needed once patterns are exact names and prefixes.
- `tests/integration/test_property_item_paths.py` (Flask and FastAPI
  client, `EVENTS`/`REFUSE`, the diff spy), `tests/test_list_item_limits.py`
  (`_www_post`), `tests/integration/test_harness.py`
  (`PROPERTY_HOOK_PATHS` toggle), `tests/_attribute_parity.py`
  (`list_class`), `tests/test_property_list_spans.py` (`RecordingDb`,
  `aux_reads`) - the harnesses the new tests extend.

## Acceptance Criteria

Hooks on the list routes:

- **AC-1** (main path) — When `POST /properties/<list>/items` adds an item
  and a `put` hook is registered for the list, the hook is called with the
  item and the path `[name, str(length)]`, and the value it returns is the
  item stored and the item in the diff.
- **AC-2** (edge: refused add) — When that hook returns `None`, the answer
  is 400 "Item rejected by hooks", nothing is stored and no diff is
  registered.
- **AC-3** (main path) — When `/items` updates an item, on a v1 or a v2
  list, the `put` hook is called with the item and `[name, str(index)]`
  and its return value is stored and announced; when it returns `None` the
  answer is 400 and the stored item is unchanged.
- **AC-4** (main path) — When `/items` deletes an item, the `delete` hook
  is called with the item and `[name, str(index)]`; when it returns `None`
  the answer is 403 and the item is kept.
- **AC-5** (edge: peer) — When a peer with a write grant on the list adds
  through `/items`, the add is stored while the application's hook passes
  and answers 400 with nothing stored once the hook refuses.
- **AC-6** (edge: no hook) — When the application registers no property
  hook, every `/items` action and the metadata PUT answer and store as
  today.
- **AC-7** (edge: bad index) — When `/items` update or delete names an
  index that is out of range, negative or not a canonical integer, on a v1
  or a v2 list, the answer is 400 and no hook is called; a body that is
  not a JSON object answers 400 on `/items` and the metadata PUT.
- **AC-8** (main path) — When `PUT /properties/<list>/metadata` is sent,
  the `put` hook is called with a dict of the fields sent and the path
  `[name, "metadata"]`; the `description` and `explanation` of the dict it
  returns are stored, and a key it leaves out is unchanged.
- **AC-9** (edge: refused metadata) — When that hook returns `None`,
  raises or returns a non-dict, the answer is 400, both fields are
  unchanged and no diff is registered.
- **AC-10** (web UI) — When the web UI adds or updates a list item, by
  index or by rank, the `put` hook is called with the item and
  `[name, str(position)]`, its return value is stored, and a `None` from
  that call (with the probe passing) shows the item's refusal, not
  "read-only", with a Back link and nothing stored.
- **AC-11** (web UI) — When the web UI deletes a list item, the `delete`
  hook is called with the item and its path, and a `None` keeps the item.
- **AC-12** (web UI) — When the web UI updates a list's metadata, the hook
  of AC-8 is called, and a refusal shows an error with a Back link and
  leaves the metadata unchanged.
- **AC-31** (added in plan: evaluation 1) — When a bulk
  `POST /properties` carries `items` for a list, each entry's `put` hook
  (or `delete` hook, for an index-only entry) runs before anything is
  written, and the values the hooks return are what is stored.
- **AC-32** (added in plan: evaluation 1) — When one of those hooks
  refuses, the answer is 403, no entry of that list's batch is applied and
  no diff is registered.
- **AC-53** (added in iteration 1: a consumer's report, owner 2026-11-29) —
  When a bulk `POST /properties` carries `items` for a list and the
  whole-list `post` hook refuses, the answer is 403 "Bulk update rejected
  by hooks", nothing of that list's batch is stored and no diff is
  registered; the hook is asked once, before any write, with the list as
  the batch will leave it (v1 and v2 write rules) and `[name]`.
- **AC-54** (added in iteration 2: a consumer's report, owner 2026-11-29) —
  When a property hook (named or `"*"`, sync or async) declares a
  keyword-only `property_name` parameter, every call gives it the name the
  request addresses (`"*"` for the whole collection), including the routes
  that pass `path=[]`; a hook without it, or with only `**kwargs`, is
  called with the four arguments as before.
- **AC-55** (added in iteration 3: verification V1) — When a bulk `items`
  update names one index in two index-only entries, the answer is 400
  "Index N is deleted twice", no hook is asked and nothing of the request
  is written, on both list formats.
- **AC-56** (added in iteration 4: verification V2) — When a v2 bulk
  `items` update updates and deletes one pre-batch index, the update is
  stored and the item stays, also when the update writes the same value.
- **AC-57** (added in iteration 5: verification V3) — When another writer
  changes a v2 list after a bulk `items` update read its snapshot, the
  `post` hook is given the projection of that snapshot, not of the changed
  list.
- ~~**AC-58** (added in iteration 6: verification V4) — When the whole-list
  `get` hook answers the same number of items but sorted, or with one
  hidden and another made up, `GET /items` lists each item with the storage
  index of the item it shows (`null` for a made-up one); an in-place
  transform keeps every index.~~ — dropped in iteration 17: which item a
  changed value came from cannot be told from the hook's answer (`[1,2,3]`
  → `[2,3,4]` is a transform or a reorder), and equality matching
  mislabelled in-place transforms; replaced by AC-60, a documented contract.
- **AC-59** (added in iteration 7: verification V5; extended in iteration
  20) — When a `_type: list` POST (JSON or form), or the web UI's
  create-list form, that creates a list carries a description or
  explanation, the metadata hook is asked with `[name, "metadata"]` before
  the `post` hook; its refusal answers 400, creates nothing and asks no
  `post` hook, and its answer is what is stored.
- **AC-60** (added in iteration 17: replaces AC-58) — When the whole-list
  `get` hook keeps the items' order (drops or changes items), `GET /items`
  lists each item with its own storage index (by position for the same
  count, including a changed item equal to another original; in order by
  equality for a different count; `null` for a made-up one or one equal to
  more than one stored item). The docs say indices are matched by value,
  reliable for a hook that only drops or only changes items in place, and
  that a hook that does both, reorders, or hides one and adds another can be
  given another item's index.
- **AC-33** (added in plan: evaluation 2) — When a `_type: list` POST
  (JSON or form) carries a description or explanation for a list that
  exists, the hook of AC-8 runs, and its refusal leaves the metadata
  unchanged.
- **AC-34** (added in plan: outside voice 1) — When
  `GET /properties/<list>/items` is read, the `get` hook runs with all
  items and the path `[]`, and the response carries what it returns.
- **AC-35** (added in plan: outside voice 1) — When that hook returns
  `None` or a non-list, the answer is 404 and no item is returned.
- **AC-36** (added in plan: evaluation 3) — When a peer whose grant allows
  `write` but not `delete` on the list deletes through `/items`, or sends
  an index-only bulk entry, the answer is 403 and the item is kept.
- **AC-37** (added in plan: evaluation 4) — When the hook's own permission
  check denies an `/items` add, update or delete or a metadata PUT, the
  answer is 403 (not 500), nothing is stored and no diff is registered.
- **AC-38** (added in plan: evaluation 7) — When a hooked delete removes
  one item of a list of spanned items, on the path form, `/items` or the
  web UI, only the deleted item's body is read.
- **AC-39** (added in plan: evaluation 10) — When a `put` hook raises on
  `/items`, the answer is 400 and nothing is stored; when a `delete` hook
  raises, the delete proceeds.
- **AC-40** (added in plan: tests 8) — When a hook returns an item over
  the list's ceiling, the answer is 413 and nothing is stored; when it
  shrinks an oversized request item under the ceiling, the item is stored.
- **AC-41** (added in plan: evaluation 13) — When the demo application's
  web UI saves the text item `123`, the stored item is the string `"123"`.
- **AC-42** (added in plan: tests 8) — When the hook is an `async def` on
  the FastAPI integration, an `/items` add stores the value it returns.
- **AC-50** (added in plan: security 10) — When the web UI deletes a whole
  list, the `delete` hook is given the list's items, as the path form
  gives them.
- **AC-51** (added in plan: Phase 1 design, outside-voice 3) — When the
  store-layout marker names a layout above this release's (1), start-up
  refuses with `StoreLayoutNewer` naming the marker's release and its
  reason; with no marker, or a marker at 1, it starts; a marker that
  cannot be read fails closed, as the other checks do; the marker row's
  key has no `:` or `%` in its bucket, so a later attribute re-key cannot
  move it. The readiness docs say the order: deploy the new release
  everywhere before running its re-layout step; 4.0.0 instances already
  running keep serving until recycled, new starts refuse.
- **AC-43** (added in plan: evaluation 14) — When the application's hook
  passes every value through, the recorded wire transcripts do not change,
  and a `"*"` hook is called for `/items` add, update, delete and the
  metadata PUT with the paths above.

Tool `_meta`:

- **AC-13** — When a tool is declared with `mcp_tool(meta={...})`, its
  entry in `tools/list` carries `_meta` equal to that dict and no `meta`
  key, for every client formatting.
- **AC-14** — When a tool is declared without `meta`, or with `{}`, its
  entry has no `_meta` key.
- **AC-15** — When `meta` is not a dict, or is not JSON-serialisable,
  `mcp_tool` raises `TypeError` where the tool is declared.

The stored-format check:

- **AC-16** — The key-prefix design is written in
  `thoughts/todo/prop-list-key-prefix-scheme.md`, and each stored-format
  rule (the envelope's `need`, a list's `format`, the side-row names,
  PLS-D1 to PLS-D4, `span.head` with its byte budget per Query page, and
  the handle contract: `UNRESOLVED`, `head_fields`, "unspanned means the
  whole item is in the slot") has a recorded verdict against it, none of
  them "must change". The design ends with one of the three outcomes
  named in Decisions Made, and says for each of the todo's four
  requirements whether it needs a major (converts on first write, or
  writes what 4.0.0 cannot read) or can follow in a minor.

Head fields:

- **AC-17** (main path) — When a list matches a declaration and a dict
  item that spans is written (append, indexed append, keyed append,
  extend, insert, set, update by handle, update where), a body-free read
  returns the declared fields the item has on its handle (`head_fields`),
  with `UNRESOLVED` in the slot, and the read touches no body row.
- **AC-18** (edge: no declaration) — When a list matches no declaration,
  the stored head is byte-for-byte the head 4.0.0rc4 writes and
  `head_fields` is `None`.
- **AC-19** (edge: value changes) — When a spanned item is updated, its
  head fields are those of the new value, also after it shrank under the
  threshold and grew again.
- **AC-20** (edge: compaction) — When a compaction moves a spanned item's
  head, in the application or in
  `actingweb-verify-property-lists --repair` with no declaration
  configured, the item gets a new body generation and keeps its head
  fields.
- **AC-21** (edge: over the bound) — When an item's declared fields
  together pass the bound, or the finished head row would exceed the
  list's span threshold, the item is stored; its head keeps the fields
  that fit in declaration order, skipping each one that would pass the
  bound; `head_fields` holds the kept fields, `head_fields_cut` names the
  cut ones, and one WARNING per write names the list, the cut fields, the
  size and the bound.
- **AC-52** (added in plan: consumer review) — When a declared field
  holds non-ASCII text, the head is measured and stored as UTF-8: a
  200-character Cyrillic value counts about 400 bytes against the bound,
  and the stored head row contains the text unescaped.
- **AC-22** (edge: no head) — When the item is not a dict, was stored
  through the string fallback, or has a declared field with a non-scalar
  value, `head_fields` is `None`; when it does not span, the slot holds
  the item and `head_fields` is `None`.
- **AC-23** (edge: written by rc4) — When a span has no `head` (rows as
  4.0.0rc4 stores them), it is read, updated and deleted as before and
  `head_fields` is `None`.
- **AC-24** (edge: declaration changed) — When a head does not cover a
  field the list declares now, `head_fields` is `None`; when a declared
  field was absent from the item at its write, `head_fields` is a dict
  without that key; when the head holds a field no longer declared, the
  dict leaves it out; a process with no declaration for the list gets all
  stored fields.
- **AC-25** (edge: declaration rules) — When two patterns match one list,
  the exact name wins, then the longest prefix; a pattern with `*`
  anywhere but the end, a bare string in place of a list of names, a field
  name that is empty, longer than 64 characters or `gen`, more than 32
  names, or a `max_bytes` over 4,096 is refused when the application is
  configured, with an error naming the pattern; a second call replaces the
  first.
- **AC-26** (rows) — When the heads come from a pre-fetched dump
  (`items_with_handles_from_rows(rows, resolve=False)`), the handles,
  slots and head fields equal those of the range read for the same rows,
  with no read at all, for a list whose heads are in `rows` (formats 1
  and 2; the docstring says so, so a later layout can keep heads
  elsewhere); a write through a stale one of these handles
  returns `False` and leaves no body row.
- **AC-27** (attribute lists) — AC-17, AC-19 and AC-23 hold for an
  attribute list whose bucket and name match an attribute declaration,
  including one written by a subscription replica and one converted from
  the old layout.
- **AC-28** (peer view) — When a peer that may read the list reads through
  the authenticated list view, it gets the same handles and head fields as
  the owner.
- **AC-29** (wire unchanged) — When a list has head fields, `GET /items`,
  the item path forms, the properties listing and the registered diff
  equal those of the same items in a list without a declaration.
- **AC-30** (operator commands) — When an item larger than the command's
  own ceiling is stored, `actingweb-verify-property-lists --spans` reports
  the list healthy, and `--repair --sweep-spans` leaves the item readable.
- **AC-44** (added in plan: tests 14) — When a spanned item with head
  fields is updated by a process with no declaration for the list, the new
  head carries no `head`.
- **AC-45** (added in plan: evaluation 28) — When a stored head's `head`
  is malformed (not an object, fields not an object of scalars, over 32
  names or 4,096 bytes), the item reads as one with no head fields and is
  not reported as a broken envelope.
- **AC-46** (added in plan: outside voice 6) — When a head's body rows are
  gone, a body-free read still returns its head fields and `item_at()`
  raises `ListItemSpanError`.
- **AC-47** (added in plan: outside voice 7) — When
  `refresh_head_fields(handle)` is called on a spanned item, its head
  gains the fields its stored value has under the declaration, the body
  rows and generation are unchanged, and a concurrent change returns
  `False`.
- **AC-48** (added in plan: usability 8) — When a list is verified,
  `verify()` and the operator command report how many spanned items carry
  head fields and how many do not.
- **AC-49** (added in plan: Codex 4) — When a list with head fields is
  cleared or deleted, or its actor is deleted, no row of it remains.

## Traceability

`tpip` = `tests/integration/test_property_item_paths.py`; `tlil` =
`tests/test_list_item_limits.py`; `thf` = `tests/test_list_head_fields.py`.

| AC | Phase | Test | Status |
| --- | --- | --- | --- |
| AC-1 | 2 | `tpip::test_items_add_runs_the_put_hook_and_stores_its_value` (hook args, stored item, diff item, response index) | Passing (red before the change) |
| AC-2 | 2 | `tpip::test_a_refused_items_add_stores_nothing` (`/items` add 400, list and diffs unchanged; the row named `test_a_refusing_hook_stops_each_form`, which covers the path forms, corrected 2026-11-30) | Passing (red before the change) |
| AC-3 | 2 | `tpip::test_items_update_runs_the_put_hook` (v1 and v2; stored, diff `item`, and `old_item` on v2, where it is carried; refusal 400 with the item unchanged) | Passing (red before the change) |
| AC-4 | 2 | `tpip::test_items_delete_runs_the_delete_hook` (value and path), `::test_a_refusing_hook_stops_each_form` (exactly 403) | Passing (red before the change) |
| AC-5 | 2 | `tests/integration/test_wire_grants.py::test_a_granted_peer_is_refused_by_the_hook` (control 201, then 400; owner's `GET /items` unchanged), `::test_a_granted_peer_metadata_put_is_refused_by_the_hook` | Passing (red before the change) |
| AC-6 | 2 | `tests/integration/test_flask_items_route_parity.py::TestFlaskItemsRoute` (extended: update, delete, metadata PUT; statuses and stored result) | Passing (pin: green before and after) |
| AC-7 | 2 | `tpip::test_a_bad_index_answers_400_and_calls_no_hook` (v1 and v2; out of range, `-1`, `"1.9"`, `true`), `::test_a_non_object_body_answers_400` | Passing (red before the change) |
| AC-8 | 2 | `tpip::test_metadata_put_runs_the_put_hook`, `::test_a_metadata_hook_leaving_a_key_out_keeps_it` | Passing (red before the change) |
| AC-9 | 2 | `tpip::test_a_refused_metadata_put_changes_nothing` (None, raise, non-dict; 400, both fields, no diff) | Passing (red before the change) |
| AC-10 | 2 | `tlil::test_www_add_and_update_pass_the_item_to_the_hook`, `::test_www_a_rank_addressed_update_passes_the_position`, `::test_www_a_refused_item_is_not_read_only` | Passing (red before the change) |
| AC-11 | 2 | `tlil::test_www_delete_runs_the_delete_hook` | Passing (red before the change) |
| AC-12 | 2 | `tlil::test_www_metadata_update_runs_the_hook` (args; refusal: unchanged, no diff, Back link) | Passing (red before the change) |
| AC-13 | 2 | `tests/test_mcp_tool_schema_fields.py::test_meta_is_listed_as__meta`, `::test_meta_survives_the_chatgpt_formatting` | Passing (red before the change) |
| AC-14 | 2 | `tests/test_mcp_tool_schema_fields.py::test_no_meta_or_empty_meta_means_no__meta_key` | Passing (red before the change) |
| AC-15 | 2 | `tests/test_mcp_tool_schema_fields.py::test_meta_must_be_a_serialisable_dict` | Passing (red before the change) |
| AC-16 | 1 | manual: read the design section and the verdict table in the todo (a document, no behaviour) | Done: design, verdict table (no "must change") and outcome (b) recorded; owner read it 2026-11-29 |
| AC-17 | 3 | `thf::test_each_write_path_stores_the_declared_fields` (parametrised per write path), `tests/test_property_list_spans.py::test_a_body_free_read_returns_fields_and_reads_no_body_row` | Passing (red on the stubs before the change) |
| AC-18 | 3 | `thf::test_no_declaration_stores_the_rc4_head` (pinned gen, literal bytes) | Passing (pin: green on the stubs) |
| AC-19 | 3 | `thf::test_an_update_replaces_the_fields`, `::test_shrink_then_grow_rebuilds_the_fields` | Passing (red on the stubs before the change) |
| AC-20 | 3 | `thf::test_a_moved_head_keeps_its_fields` (generation changed), `tests/test_verify_property_lists.py::test_repair_keeps_head_fields_without_a_declaration` | Passing (red on the stubs before the change) |
| AC-21 | 3 | `thf::test_fields_over_the_bound_are_cut_in_declaration_order`, `::test_a_head_never_exceeds_the_span_threshold` | Passing (red on the stubs before the change) |
| AC-22 | 3 | `thf::test_items_that_get_no_head` (parametrised: non-dict, fallback string, non-scalar field, unspanned) | Passing (pin: green on the stubs) |
| AC-23 | 2, 3 | `tests/test_property_list_span_codec.py::test_an_rc4_span_reads_updates_and_deletes` (literal rows from the `v4.0.0rc4` tag; green on unchanged code in Phase 2, `head_fields is None` added in Phase 3) | Passing (pin; `head_fields is None` added in Phase 3) |
| AC-24 | 3 | `thf::test_a_head_missing_a_declared_field_reads_as_none`, `::test_an_absent_field_is_absent_not_unknown`, `::test_a_narrowed_declaration_filters`, `::test_a_reader_without_a_declaration_gets_all_stored_fields` | Passing (red on the stubs before the change) |
| AC-25 | 3 | `tests/test_list_head_field_declarations.py::test_precedence`, `::test_refused_declarations` (one id per refusal), `::test_a_second_call_replaces` | Passing (red on the stubs before the change) |
| AC-26 | 3 | `thf::test_rows_read_matches_the_range_read`, `::test_a_stale_rows_handle_fails_its_write_cleanly` | Passing (red on the stubs before the change) |
| AC-27 | 3 | `thf` through the `list_class` parity fixture; `tests/test_attribute_list_head_fields.py::test_attribute_declaration_precedence`, `::test_a_replica_writes_heads_by_the_receivers_declaration`, `::test_old_layout_conversion_writes_heads` | Passing (red on the stubs before the change) |
| AC-28 | 3 | `tests/test_list_head_fields_authenticated_view.py::test_a_reading_peer_gets_the_owners_handles_and_fields`, and the proxy surface test | Passing (red on the stubs before the change) |
| AC-29 | 3 | `tests/integration/test_property_list_spans.py::test_head_fields_change_no_response` (DynamoDB; PostgreSQL with a configured threshold) | Passing (wire pin; written after the code) |
| AC-30 | 2 | `tests/test_verify_property_lists.py::test_an_item_over_the_commands_ceiling_is_verified`, `::test_an_item_over_the_commands_ceiling_survives_repair` (pins: pass before coding) | Passing (pin: green before and after) |
| AC-31 | 2 | `tests/test_bulk_list_update_handles.py::test_each_entry_runs_its_hook_before_any_write` | Passing (red before the change) |
| AC-32 | 2 | `tests/test_bulk_list_update_handles.py::test_one_refused_entry_applies_nothing`, `tests/integration/test_wire_grants.py::test_a_granted_peer_bulk_items_is_refused_by_the_hook` | Passing (red before the change) |
| AC-54 | iteration 2 | `tests/test_property_hook_property_name.py` (keyword-only, named hook, four-argument unchanged, `**kwargs` and an early positional not opted in, async; a `functools.wraps` wrapper judged by its own signature, iteration 8; `"*"` for the whole collection, `::test_the_whole_collection_is_named_star`), `tests/test_bulk_list_update_handles.py::TestWildcardHookIsToldTheName::test_a_plain_value_post_names_the_property` | Passing (red before the change) |
| AC-55 | iteration 3 | `tests/test_bulk_list_update_handles.py::TestABatchMayNotDeleteAnIndexTwice::test_a_twice_deleted_index_is_400_with_nothing_written` (v1, v2: stored items, no hook, no diff), `::test_duplicate_delete_of_the_same_pre_existing_index_is_refused` | Passing (red before the change) |
| AC-56 | iteration 4 | `tests/test_bulk_list_update_handles.py::TestAnUnchangedUpdateWinsOverItsDelete::test_the_item_stays`, `::test_the_post_hook_sees_the_list_the_batch_leaves[unchanged-update-and-delete-v2]` | Passing (red before the change) |
| AC-57 | iteration 5 | `tests/test_bulk_list_update_handles.py::TestThePostHookSeesTheWriteSnapshot::test_a_concurrent_append_is_not_in_the_projection` | Passing (red before the change) |
| ~~AC-58~~ | iteration 6 | dropped (iteration 17) | — |
| AC-60 | iteration 17 | `tests/integration/test_property_item_paths.py::test_an_order_keeping_get_hook_keeps_each_items_index` (in-place, in-place-equal-to-another, hidden; Flask and FastAPI), `::test_a_get_hook_that_hides_an_item_keeps_storage_indices`, `tests/test_grant_edges.py::test_items_indices_never_name_a_hidden_equal_row` (iteration 23) | Passing (pins the restored rule; the duplicate case red before iteration 23) |
| AC-59 | iteration 7, 20 | `tests/integration/test_property_item_paths.py::test_a_new_lists_metadata_runs_the_metadata_hook` (JSON, form; Flask and FastAPI; no `post` hook on refusal), `tests/test_list_diff_publishers.py::test_the_www_create_list_form_asks_the_metadata_hook`, `::test_list_type_post_to_an_existing_list_runs_the_metadata_hook` (form leg now asserts 400 and the hook call) | Passing (red before the change) |
| AC-53 | iteration 1 | `tests/test_bulk_list_update_handles.py::TestBulkPostHookRunsBeforeTheWrite::test_a_post_hook_refusal_writes_nothing` (v1, v2: stored items, no diff), `::test_the_post_hook_sees_the_list_the_batch_leaves` (4 batches × v1, v2), `tests/test_list_diff_publishers.py::TestBulk::test_a_hook_rejected_batch_writes_and_announces_nothing`, `tests/test_grant_edges.py::test_a_bulk_items_update_a_hook_refuses_is_403_before_the_write` | Passing (red before the change) |
| AC-33 | 2 | `tpip::test_list_type_post_to_an_existing_list_runs_the_metadata_hook` (JSON and form) | Passing (red before the change) |
| AC-34 | 2 | `tpip::test_items_get_runs_the_get_hook` | Passing (red before the change) |
| AC-35 | 2 | `tpip::test_a_refused_items_get_returns_no_item` | Passing (red before the change) |
| AC-36 | 2 | `tests/integration/test_wire_grants.py::test_a_write_only_peer_cannot_delete_through_items` | Passing (red before the change) |
| AC-37 | 2 | `tests/test_grant_edges.py::test_a_hook_permission_denial_on_items_is_403` (add, update, delete, metadata) | Passing (red before the change) |
| AC-38 | 2 | `tests/test_property_list_spans.py::test_a_hooked_delete_reads_one_body` | Passing (red before the change) |
| AC-39 | 2 | `tpip::test_a_raising_put_hook_refuses`, `::test_a_raising_delete_hook_does_not_refuse` | Passing (red before the change) |
| AC-40 | 2 | `tlil::test_the_hook_value_is_what_the_ceiling_checks` (inflate: 413, unchanged, no diff; shrink: 201) | Passing (red before the change) |
| AC-41 | 2 | `tests/integration/test_demo_www_text_item.py::test_a_text_item_stays_text` | Passing (red before the change) |
| AC-42 | 2 | `tpip::test_an_async_hook_on_fastapi` | Passing (red before the change) |
| AC-43 | 2 | the wire recordings (`WG*`, `WL*`) unchanged; `tests/integration/test_wire_grants.py::test_a_wildcard_hook_receives_the_path_it_always_has` (extended) | Passing (recordings unchanged; wildcard test red before) |
| AC-50 | 2 | `tlil::test_www_whole_list_delete_passes_the_items` | Passing (red before the change) |
| AC-52 | 3 | `thf::test_non_ascii_fields_count_utf8_bytes`, `thf::test_the_bound_is_bytes_not_characters` (added 2026-11-30: tells byte counting from character counting), `tests/test_property_list_span_codec.py::test_a_head_with_fields_is_stored_unescaped` | Passing (red on the stubs before the change) |
| AC-51 | 3 | `tests/test_store_layout_check.py::test_a_newer_layout_refuses_start`, `::test_no_marker_or_current_layout_starts`, `::test_an_unreadable_marker_fails_closed`, `::test_the_marker_bucket_cannot_be_re_keyed`; `tests/test_check_ready_command.py::test_the_store_layout_gate` | Passing (red: the symbol was missing, a collection error, not an assertion) |
| AC-44 | 3 | `thf::test_an_update_without_a_declaration_drops_the_fields` | Passing (pin: green on the stubs) |
| AC-45 | 3 | `tests/test_property_list_span_codec.py::test_a_malformed_head_parses_as_no_head` (parametrised) | Passing (pin: green on the stubs) |
| AC-46 | 3 | `thf::test_fields_do_not_prove_the_body` | Passing (red on the stubs before the change) |
| AC-47 | 3 | `thf::test_refresh_writes_the_head_only`, `::test_refresh_under_a_concurrent_change` | Passing (red on the stubs before the change) |
| AC-48 | 3 | `tests/test_verify_property_lists.py::test_head_field_counts_are_reported` | Passing (red on the stubs before the change) |
| AC-49 | 3 | `thf::test_clear_delete_and_actor_deletion_leave_no_row` (clear, delete), `tests/integration/test_property_list_spans.py` (actor deletion, :307-313) | Passing (pin: green on the stubs) |

## Spec Delta

### `thoughts/specs/property-lists.md`

- **ADDED** (HTTP) — When `/properties/<list>/items` adds or updates an
  item, the `put` hook runs with the item and `[name, str(n)]` and its
  value is stored; a `None` or a raise answers 400. (AC-1 to AC-3, AC-39)
- **ADDED** (HTTP) — When `/properties/<list>/items` deletes an item, the
  caller needs a `delete` grant, and the `delete` hook runs with the item
  and `[name, str(n)]`; a `None` answers 403. (AC-4, AC-36)
- **ADDED** (HTTP) — When `/properties/<list>/items` is read, the `get`
  hook runs with all items and its value is the response. (AC-34, AC-35)
- **ADDED** (HTTP) — When a bulk POST carries `items`, each entry's hook
  runs before anything is written; one refusal answers 403 with nothing
  applied. (AC-31, AC-32)
- **MODIFIED** (HTTP; added in iteration 1) — The bulk update's whole-list
  `post` hook is asked before anything is written, with the list as the
  batch will leave it and `[name]`; its refusal answers 403 with nothing of
  that list's batch applied and no diff (it ran after the writes, which a
  refusal did not undo). (AC-53)
- **ADDED** (Hooks; added in iteration 2) — A property hook that declares
  a keyword-only `property_name` is given the name the request addresses
  on every route; `path` keeps its pre-4.0 shape for every hook. (AC-54)
- **ADDED** (HTTP; iteration 3) — A bulk `items` update that deletes one
  index twice answers 400 with nothing written. (AC-55)
- **MODIFIED** (HTTP; iteration 4) — On v2 an index a batch both updates
  and deletes keeps its update; the delete is reported, not applied, also
  for an unchanged value. (AC-56)
- **MODIFIED** (HTTP; iteration 5) — The bulk `post` hook's list is
  projected from the batch's own snapshot; a whole-list check in it is not
  atomic against other writers. (AC-57)
- **DECISION** (HTTP; iterations 17, 23, 25, replaces iteration 6's
  entry) — `GET /items` matches a `get` hook's answer to storage indices by
  value: the same count by position, a different count in order by
  equality, `null` for a made-up item or one equal to more than one stored
  item; reliable for a hook that keeps order and only drops or only
  changes items; one that does both, reorders, or hides and adds can be
  given another item's index and should give items an id field. (AC-60)
- **MODIFIED** (HTTP, web UI; iterations 7, 20) — A `_type: list` POST or
  the web UI create-list form that creates a list asks the metadata hook
  for the description and explanation it carries, before the `post` hook.
  (AC-59)
- **DECISION** — The property name is opt-in through the hook's signature,
  never added to `path`: the hooks reference promises `path` as it was
  before 4.0.
- **ADDED** (HTTP) — When a list's metadata is changed (the metadata PUT,
  or a `_type: list` POST to an existing list), the `put` hook runs with
  the fields sent and `[name, "metadata"]`; `None`, a raise or a non-dict
  answers 400 and nothing changes. (AC-8, AC-9, AC-33)
- **ADDED** (HTTP) — A hooked delete reads the body of the deleted item
  only. (AC-38)
- **ADDED** (Stored format) — When a list matches a head-field declaration
  and a dict item spans, the declared scalar fields the item has are
  stored in the head's `span.head` as UTF-8; fields that would pass the
  bound or the span threshold are cut in declaration order and named in
  `span.head.cut`. (AC-17, AC-21, AC-22, AC-52)
- **ADDED** (Stored format) — A body-free read returns a spanned item's
  head fields on its handle and `UNRESOLVED` in its slot; a head that does
  not cover a name the list declares now reads as none. (AC-17, AC-24)
- **ADDED** (Stored format) — A span without `head`, or with a malformed
  one, reads, updates and deletes as before. (AC-23, AC-45)
- **ADDED** (Stored format) — Head fields do not prove the body exists.
  (AC-46)
- **ADDED** (Limits) — The operator commands read, verify and repair an
  item over their own ceiling. (AC-30)
- **ADDED** (Stored format) — A head-field declaration names a list
  exactly or by a prefix ending in `*`; the exact name wins, then the
  longest prefix; at most 32 scalar fields, 1,024 encoded bytes by default
  and 4,096 at most. (AC-25)
- **ADDED** (Stored format) — Handles built from a pre-fetched dump carry
  the same head fields; they are for reading and `item_at()`. (AC-26)
- **ADDED** (Stored format) — `refresh_head_fields(handle)` rewrites a
  spanned item's head from its stored value without writing a body.
  (AC-47)
- **ADDED** (Operator) — `verify()` and the operator command count
  spanned items with and without head fields. (AC-48)
- **MODIFIED PLS-D2** — "Neither reuses a field 4.0.0 ignores for
  something a writer must maintain." → the same, with: "A member of the
  envelope's `span` object is not such a field: every 4.0 process rebuilds
  `span` on a body write and drops members it does not know."
- **DECISION** — Head fields live inside `span`; a process that does not
  know them, or has no declaration for the list, drops them on a value
  write and never carries stale ones. No `need`.
- **DECISION** — Head fields are hints: never in the item's slot, on the
  wire or in a diff, never used for identity or authorisation.
- **DECISION** — Every HTTP route that reads a list's items, and every
  HTTP and web UI route that writes a list's items or metadata, asks the
  application's property hook (the table "The routes, enumerated" in the
  plan). Creating a list asks its `post` hook; the bulk route's whole-list
  `post` hook runs before anything is written (iteration 1); reading a list's description and
  explanation asks no hook; the web UI's pages show the owner what is
  stored.
- **DECISION** — The key-prefix design the stored-format rules were
  checked against is in `thoughts/todo/prop-list-key-prefix-scheme.md`.

### `thoughts/specs/web-ui.md`

- **ADDED** (Lists) — When a list item is added, updated or deleted, or a
  list's metadata is updated, from the web UI, the property hook runs with
  the value written, after the read-only probe. (AC-10 to AC-12)

### `thoughts/specs/startup-readiness.md`

- **ADDED** (Store layout) — When the store-layout marker
  (`READINESS_STORE`, bucket `_readiness`, name `store_layout`) names a
  layout above the running release's, start-up refuses with
  `StoreLayoutNewer`; absent or at the release's layout, it starts.
  (AC-51)
- **DECISION** — A release that re-lays stored rows (re-keyed attributes,
  a list format a previous release cannot read) sets the marker in its
  operator step before its first new-layout write; 4.0.0's layout is 1.

### `thoughts/specs/mcp-server.md`

- **ADDED** (Tools) — When a tool declares a non-empty `meta`,
  `tools/list` carries it as the tool's `_meta`; otherwise there is no
  `_meta` key. (AC-13, AC-14)

## Phase 1: The key-prefix design, and the stored-format rules checked against it

No code. First, because it is the only phase that can change the plan.

### Changes

- `thoughts/todo/prop-list-key-prefix-scheme.md` - a "Design" section
  answering the todo's four requirements (the partition ceiling,
  out-of-band payload under the threshold, the attribute key delimiter,
  items larger than a row as a layout concern): the key scheme on DynamoDB
  and its PostgreSQL equivalent, the conversion step (an operator's step,
  so a minor), what a process on 4.0.0 sees of a converted list, and what
  stays undecided until the trigger fires. The conversion being an
  operator's step is a claim the design tests, not a premise: for each of
  the four requirements it says whether a minor can carry it, and the
  attribute key delimiter (a correctness gap, two bucket and name pairs
  can collide) is examined first as the one most likely to need the
  major. Then a verdict table: each
  stored-format rule against the design (`need`, `format`, side rows named
  `list:{name}-$<kind>-...`, PLS-D1 to PLS-D4), and for `span.head` both a
  format verdict and a byte budget (heads per 1 MB page at 1,024 and at
  4,096 bytes, the effect on the todo's two-page trigger, whether the
  design moves heads out of the plain-property partition), and the handle
  contract. The line saying the design "is written between 4.0.0rc1 and
  4.0.0 final" becomes a present-tense statement that the rules were
  checked. The section closes with an "Outcome for 4.0.0" paragraph: one
  of the three outcomes, with its reason.
- `thoughts/todo/INDEX.md` - the row's "waiting on" text, if the design
  changes it.
- This plan - if a verdict is "must change": stop, `/update_plan`, new
  approval.

### New Tests

- None (a document). AC-16 is a manual check.

### Failure Scenarios

- The design is written to fit the rules instead of testing them -
  covered by the outside-voice review of the design (Verification).
- A "must change" verdict found after Phase 2 or 3 is built - covered by
  the order: this phase is first, and Phase 3's verification re-reads the
  table.

### Verification

- [x] The owner reads the design and the verdict table
- [x] An outside-voice review of the design (codex), findings folded or
      answered in the todo
- [x] The verdict table has no "must change" row
- [x] The owner confirms the recorded outcome before Phase 2 starts; on
      the second or third outcome, stop

### Implementation Status: Complete

Notes (2026-11-29):
- The design was written by a Claude Fable agent (owner's request) and
  reviewed by Codex (`gpt-5.6-sol`) and a fresh-context Claude; 12
  findings, dispositions in the todo.
- Outcome (b): the review's finding 3 added the store-layout start-up
  guard to 4.0.0 (AC-51, Phase 3). That changed the plan after approval;
  Phase 2 waits for a new approval.
- The consumer reviewed the plan (C1 to C8 in Evaluation Notes): UTF-8
  head fields (AC-52) and partial heads with `head_fields_cut` (AC-21)
  were added.
- On the consumer's production measurements the owner decided the scheme
  is not planned and restated its trigger (Decisions Made; the todo).
- AC-16: done (manual) - design, verdict table and outcome recorded in
  `thoughts/todo/prop-list-key-prefix-scheme.md`.

---

## Phase 2: Every list route asks the hook; a tool declares `_meta`

### Changes

- `actingweb/handlers/properties.py`
  - Module-level functions for the hook-and-refusal core of an item write,
    an item delete, a metadata change and a whole-list read, taken from
    `_append_item`/`_delete_item` and used by the path forms, `/items`,
    the bulk route and `handlers/www.py`. Each always passes the request's
    auth context (so the hook's own check uses the request's decision, not
    the doubled path of `interface/hooks.py:761`) and treats
    `PERMISSION_DENIED` as a refusal for callers without the 403
    decorator.
  - `PropertyListItemsHandler.post`: index parsed with `item_index()`; a
    non-object body answers 400; the bounds check first on both formats
    (on v1 a length read before the hook); the hook before the write and
    outside the catch-all `except Exception`; `delete` asks for a `delete`
    grant. The add reads the length once before the hook and reuses it.
  - `PropertyListItemsHandler.get`: the whole-list `get` hook.
  - `PropertyMetadataHandler.put`: non-object body 400; the metadata hook.
  - The bulk `items` branch: per-entry hooks in the validation pass, next
    to `check_item_size`; an index-only entry asks for a `delete` grant.
  - The `_type: list` branches (JSON and form): the metadata hook when the
    list exists.
  - `delete_list_item`: heads without bodies, `item_at()` for the target,
    delete through the handle it returns.
- `actingweb/handlers/www.py` - the whole-list delete passes the list's
  items to the `delete` hook. The list add, update and delete actions
  and the metadata update call those functions with the real value and
  `[name, str(self._target_position)]`; refusals go through
  `_list_action_error` (item 400 "The item was refused by the application;
  nothing was saved", delete 403, metadata 400); the metadata branch sets
  `_list_back`. The add reads the length only when a hook is registered.
- `actingweb/mcp/decorators.py`, `actingweb/handlers/mcp.py` - `meta`.
- `examples/demo/shared_hooks/app/property_hooks.py` - the `*` hook leaves
  list item and metadata paths alone (`len(path) > 1`); its two docstrings
  about `path` are corrected.
- `tests/integration/test_harness.py` - a refuse-on-demand hook for one
  list name, by the `PROPERTY_HOOK_PATHS` toggle pattern.
- Docs: `docs/guides/property-lists.rst` (the lead sentence and the table
  of "Three ways to address an item", a bulk row, a "what a refusal
  answers" table: put 400, delete 403, bulk 403, metadata 400; a client
  re-reads to see what a hook stored); `docs/reference/hooks-reference.rst`
  and `docs/guides/hooks.rst` (the list shapes of `path` and value, the
  dispatch sample below in prose and code, the probe's shape, that an
  exception refuses a `put` and not a `delete`, that `path[1]` on an add
  is advisory); `docs/guides/web-ui.rst` and
  `docs/guides/troubleshooting.rst` (read-only and the real call);
  `docs/guides/mcp-applications.rst` (`meta`, not in `/actions`);
  `docs/migration/v4.0.rst` (its `Hooks` section, the one-line list, the
  line at `:1793-1795` that says the forms' hooks stay; what a hook author
  checks; that clients of `/items` can start getting 400 or 403).

  ```python
  @app.property_hook("notes")
  def notes(actor, operation, value, path):
      if operation != "put" or len(path) == 1:
          return value                 # the whole list, or the web UI's probe ({})
      if path[1] == "metadata":
          return value                 # {"description": ..., "explanation": ...}
      return check_item(value)         # path[1] is the item's index as a string
  ```

- `CHANGELOG.rst` - `SECURITY` entry (the routes, the reach, a **Behavior
  change:** sentence, 3.15.x and earlier affected with the mitigation);
  `ADDED` for `mcp_tool(meta=)`. Written for any consumer; nothing copied
  from the research note.

### New Tests (written first: `/implement_plan` sees them fail before coding)

- The tests named in Traceability for AC-1 to AC-15 and AC-31 to AC-43,
  in the existing harnesses.
- `tests/integration/test_mcp_tools.py` - the allowed tool keys gain
  `_meta`.
- Pins, green before coding and marked so: AC-30, and the rc4 span fixture
  (AC-23): the head and body rows of one spanned item as the `v4.0.0rc4`
  tag writes them (generated once from a checkout of the tag, pasted as a
  literal with a fixed generation into
  `tests/test_property_list_span_codec.py`), read, updated and deleted.

### Failure Scenarios

- The hook's denial inside the action block's catch-all answers 500 -
  the hook runs outside it; AC-37.
- A hook returns a larger item than was sent - the ceiling checks the
  hook's value before anything is written; AC-40.
- A bulk batch half applied when an entry's hook refuses - hooks run in
  the validation pass; AC-32.
- An existing `"*"` hook that reads every value as an item raises on the
  metadata dict, and a 204 becomes a 400 - handled by the migration text
  and the dispatch sample; AC-9 pins the answer; the demo's hook is fixed
  (AC-41).
- A hooked delete in a list of large items times out reading every body -
  one body read; AC-38.
- Two adds at once give both hooks the same `path[1]` - documented as
  advisory; no handling.
- A raising `delete` hook lets the delete through - today's rule, pinned
  (AC-39) and documented.
- A v1 list's update calls the hook before the bounds are known - a
  length read first; AC-7 on v1.
- The actor interface cannot be built, so the hook is skipped and the
  write proceeds - today's behaviour on every hooked route; inherited, not
  changed.

### Verification

- [x] Run the contract's `### Checks` fast tier verbatim
- [x] Full tier on both backends before the commit
- [x] Browser walk of the demo in local QA mode: add, update and delete a
      list item and edit a list's metadata, with a passing and with a
      refusing hook; a text item stays text

### Implementation Status: Complete

Notes (2026-11-29):
- Red before green: the tests were written first for `/items`, metadata
  and `_type: list` (39 red on the behaviour). The bulk, spans, web UI,
  peer and grant-edge tests were confirmed red by running them against
  the old handlers. AC-6, AC-30 and the rc4 span rows (AC-23) are pins:
  green before and after.
- Deviation: the dispatch sample in the docs is `len(path) < 2`, not
  `== 1`. A whole-property PUT passes `path == []`, and the planned
  sample would raise there, which counts as a refusal.
- Deviation: `WwwHandler.post` became too complex for pyright to
  analyse. The list item actions moved, unchanged, into
  `_post_list_items`.
- Deviation: `GET /items` with a `get` hook that answers a different
  number of items keeps the storage index of each item equal to one it
  was given (in order), and `null` for one it made up. Positions would
  have pointed a later update or delete at a hidden item. (Review
  finding 1.)
- Deviation: a `_type: list` POST on an existing list writes no
  metadata the hook did not return. A bare one used to blank the
  description, without the hook. (Review findings 4 and 5.)
- `tests/test_list_diff_publishers.py::TestBulk::test_a_hook_rejected_batch_still_announces_what_landed`
  is narrowed to the whole-list `post` hook it was written for: entry
  hooks now refuse before anything is written (AC-32).
- Codex review of the diff (`gpt-5.6-sol`) plus a fresh-context Claude:
  10 findings, all fixed with regression tests:
  - `item_at` raising `IndexError` mid-delete is a contention (503).
  - A hooked v1 batch that creates and then deletes an index no longer
    answers 500 (a bug this phase introduced).
  - The web UI whole-list delete answers 409 on an unreadable list.
  - `/items` add resyncs when the index cannot be read.
  - Doc overclaims corrected: the web UI pages and `GET .../metadata`
    still read without the hook.
  - Codex's other 8 were by design, not reachable, or pre-existing
    (ranked in its report).
- Browser walk (headless, demo in local QA mode): every list action
  passes with the demo's pass-through hook; text `123` stays text; the
  error pages have Back links at 390 px. Pre-existing, not in scope:
  - the demo's list page has no metadata form;
  - a protected property shows Delete and a bare "FORBIDDEN" alert;
  - the number 123 and the text "123" look alike.
  The agent's first login leaked the throwaway passphrase to
  fonts.gstatic.com through a global header; that actor is deleted.
- Release: the new `meta` kwarg and the new hook calls are 4.0.0
  changes (SECURITY and ADDED in the changelog).

---

## Phase 3: Declared head fields of a spanned item

### Changes

- `actingweb/interface/app.py` - `StoreLayoutNewer(StoreNotReady)` and
  `_check_store_layout_ready`, added to `check_ready()`'s steps: one
  point read of the marker through `_probe` (retries and fail-closed as
  the email-as-creator check), refuse when its `layout` is above
  `STORE_LAYOUT` (1); the message names the marker's `by` release and
  `why`.
- `actingweb/constants.py` - `STORE_LAYOUT = 1`,
  `STORE_LAYOUT_MARKER = "store_layout"`. Marker value:
  `{"layout": 2, "by": "4.x.y", "why": "...", "at": "<iso>"}`. 4.0.0 never
  writes it.
- `docs/reference/` (the readiness section) and `CHANGELOG.rst` (ADDED) -
  the refusal and what an operator does (run the release that set it).

- `actingweb/property_list_span.py` - `SpanInfo` gains `head` (the fields)
  `head_absent` (declared names the item did not have) and `head_cut`
  (names cut for the bound); `parse()`
  reads `span.head`, bounded as the writer bounds it, and a malformed one
  reads as no head; `wrap()` writes it. `HEAD_FIELDS_DEFAULT_BYTES`
  (1,024), `HEAD_FIELDS_MAX_BYTES` (4,096), `HEAD_FIELDS_MAX_NAMES` (32).
  Pure functions: build the head from a decoded item, the names and the
  limits (UTF-8 sizes, fields taken in declaration order, a field that
  would pass the bound cut and the next tried); `wrap()` uses
  `ensure_ascii=False` only for a head that carries fields; resolve a
  list name against compiled declarations (an exact-name dict, then
  prefixes longest first; no per-name cache). The module docstring's
  envelope description and stored-format rule are updated.

  ```json
  {"__aw_env": 1, "span": {"gen": "...", "parts": 9, "bytes": 3500000,
   "sha256": "...", "head": {"f": {"id": "d1", "slug": "a"}, "no": ["folder"],
                             "cut": ["preview"]}}}
  ```

- `actingweb/list_core.py` - `ListStorage` gains
  `head_field_names(list_name)` and the bound. `_make_head` and
  `_write_spanning` take the head built by the caller from the item it
  holds; every caller passes it: set, append, indexed append, keyed
  append, extend, insert, update by handle, update where, and the
  carry-forced span. A value write never takes the head from the old
  envelope. `_copy_span_head` copies `head` onto the new `SpanInfo`
  unchanged. `ListItemHandle` gains
  `head_fields: Mapping[str, Any] | None` and
  `head_fields_cut: frozenset[str]` (both `compare=False`, read-only,
  not in the repr), filled as the decisions say; each head is parsed once
  for handle, slot and fields. New `items_with_handles_from_rows(rows, *,
  resolve=True)` (v2 only, as `items_with_handles`; sets the rank cache as
  `to_list_from_rows` does; its handles are for reading and `item_at()`).
  New `refresh_head_fields(handle) -> bool` (reads the body, compare-and-
  set of the head, same generation). `verify()` gains
  `spanned_items_with_head` and `spanned_items_without_head`.
- `actingweb/config.py`, `actingweb/interface/app.py` -
  `Config.list_head_fields` (also a `Config(...)` keyword) and:

  ```python
  def with_list_head_fields(
      self,
      *,
      property_lists: Mapping[str, Sequence[str]] | None = None,
      attribute_lists: Mapping[tuple[str, str], Sequence[str]] | None = None,
      max_bytes: int = 1024,
  ) -> "ActingWebApp": ...
  ```

  An attribute key is `(bucket pattern, name pattern)`; the bucket decides
  first (exact, then longest prefix), then the name.
- `actingweb/property_list.py`, `actingweb/attribute_list.py` - the two
  storage adapters answer `head_field_names` (a `Mock()` config answers
  `None`); `property_list.py` states the v1 answer of the rows read;
  `attribute_list.py:_create_batch` builds heads on conversion.
- `actingweb/interface/property_store.py`,
  `actingweb/interface/authenticated_views.py` - pass
  `items_with_handles_from_rows` and `refresh_head_fields` through (the
  latter as a write); the proxy surface test lists both.
- `actingweb/maintenance/verify_property_lists.py` - prints the two
  counts; never prints a head's content.
- Docs: `docs/guides/property-lists.rst` - "Fields of a large item
  without its body": the declaration; that a derived field must be stored
  as a top-level scalar key; one read loop that works on both backends
  (slot resolved, else `head_fields` with `.get()`, else `item_at()`, with
  `ListItemSpanError` handled per item); the rows form and what its
  handles are for; the bound with the heads-per-page arithmetic; items
  under the threshold are read whole; `None` and its causes, the WARNING,
  the counts and the `refresh_head_fields()` loop with its cost; a changed
  declaration, including that a removed field stays stored until the item
  is written; every process that writes the list carries the same
  declaration, and an older release candidate drops the fields on a
  rewrite; attribute lists and replicas; PostgreSQL. The two sentences
  that say a listing only benefits when fields live outside the item
  (`property-lists.rst:739-741`, `migration/v4.0.rst:1527-1528`) are
  corrected. Also `docs/quickstart/configuration.rst`,
  `docs/sdk/developer-api.rst`, `docs/sdk/authenticated-views.rst`,
  `docs/sdk/attributes-buckets.rst`, `docs/migration/v4.0.rst`.
- `CHANGELOG.rst` - `ADDED` entry.

### New Tests (written first)

- The tests named in Traceability for AC-17 to AC-29, AC-44 to AC-49 and
  AC-51.
  `thf` uses the `list_class` parity fixture and `RecordingDb`; live
  backends in `tests/integration/test_property_list_spans.py`, with one
  declared list name added to `tests/integration/test_harness.py`.
- `tests/test_property_list_span_codec.py` - `span.head` round trip;
  `wrap()` without a head is the rc4 literal.
- Argued, not tested (no rc4 code in the tree): an rc4 process drops the
  fields of an item it rewrites or moves.

### Failure Scenarios

- A process with another declaration, or none, updates an item - the head
  is rebuilt from that process's declaration, never carried; AC-44; the
  guide's every-process rule.
- An rc-era process or operator command compacts the list - fields of
  moved items are dropped, not stale; they read as "fetch the body";
  documented, argued.
- A head served for a body that is gone (a delete racing an append, a
  fault between the two partitions) - AC-46; the read loop in the guide.
- A declaration grows and every listing reads bodies - the counts
  (AC-48), the WARNING for the bound, `refresh_head_fields()` (AC-47).
- A stored head is forged or damaged - bounded on read, reads as no head;
  AC-45; fields are hints by decision.
- A head pushes its row over the threshold or the row cap - left out;
  AC-21.
- A handle from a stale dump is used for a write - returns `False`, no
  body left; AC-26.
- A replica's heads follow the receiver's declaration, not the
  publisher's - by design; AC-27.
- Heads fill the actor's Query page - the default bound, the page
  arithmetic in the guide and in Phase 1's verdict table.

### Verification

- [x] Run the contract's `### Checks` fast tier verbatim
- [x] Full tier on both backends before the commit
- [x] `poetry run pytest tests/performance -m benchmark` alone (the change
      touches list storage)
- [x] The docs build
- [x] Phase 1's verdict table re-read: no "must change" row

### Implementation Status: Complete

Notes (2026-11-29):
- Head fields were implemented by a subagent from this plan, tests first
  against stubs (82 red on the behaviour). The pins (AC-18, AC-22, AC-23,
  AC-44, AC-45, AC-49) were green on the stubs. The store-layout guard
  (AC-51) was done separately; its first red run was a collection error
  (the symbol was missing), not an assertion.
- Choices beyond the plan:
  - `no` and `cut` are left out when empty.
  - A stored head is UTF-8 even when `f` is empty.
  - A declared field holding a non-finite float or a lone surrogate gives
    the item no head.
  - An empty or repeated field list is refused at declaration, and so is
    a name set that cannot fit `max_bytes` on its own.
  - For attribute lists, the best bucket pattern decides, with no
    fallback to another.
  - `head_fields` is a read-only `HeadFields` dict that copies and
    pickles.
- The store-layout check runs first and alone: its refusal runs no other
  start-up check (some of them write). `actingweb-check-ready` reports it
  first. One decision (`maintenance.check_ready.layout_refusal`) serves
  both, and a marker row that is present but unreadable refuses in both.
- Deviation (owner to confirm): 4.0's other operator commands do not
  read the marker. The deployment guide says to run none of them against
  a store a later release has re-laid. Wrapping all eight commands was
  judged too risky this late.
- Codex review of the diff (`gpt-5.6-sol`) plus a fresh-context Claude:
  13 findings, all fixed or documented:
  - check order;
  - operator commands (documented);
  - UTF-8 is not true for attribute lists on DynamoDB (`JSONAttribute`
    escapes; docs scoped);
  - verify counts with a bare `Config()` (documented);
  - the read loop falls through on a cut field;
  - a silent no-head now warns;
  - the `refresh_head_fields` shortcut;
  - non-str keys;
  - handle copying;
  - parse bounds;
  - a reserved key on conversion (documented);
  - overlapping names are malformed.
- `tests/test_unique_creator_default.py::test_a_failed_index_build_refuses`
  patches the new check, as it patches the other four.
- Phase 1's verdict table, re-read: `cut` is a member inside `span.head`,
  which rc1-rc4 drop whole on a rewrite; no row is "must change".
- Benchmarks: 26 passed, run alone.

---

## Evaluation Notes

**Outside voice:** Codex (run outside the sandbox) and a fresh-context Claude reviewer; both confirmed the `span.head` storage claim independently.

Five evaluators and the outside voice read the draft against the tree at
`f7b32ff`; nothing was run. The plan body passes the 600-line guide
because the owner chose one plan and one pull request for the three items.

| # | From | Finding (`file:line` quoted) | Disposition |
| --- | --- | --- | --- |
| 1 | Architecture, Security (High), Usability | `handlers/properties.py:762` "The batch was applied before the hook ran (it is not rolled back)"; `:2412` `if list_prop.update_by_handle(`, `:2428` `list_prop.append(final_value_by_index[index])` - the bulk `POST /properties` with `{"<list>": {"items": [...]}}` writes, replaces and deletes items before any hook, with no per-item `put`/`delete` hook and no transform; a granted peer reaches it | User decided: closed in Phase 2 (AC-31, AC-32) |
| 2 | Security (Medium) | `properties.py:2217` `list_prop = getattr(self.property_lists, key)` (no existence check), `:2238-2242` `list_prop.set_description(val["description"])` - a `{"_type": "list", "description": ...}` POST (and the form twin `:1959`, `:1984-1987`) rewrites an existing list's metadata behind a `post` hook that sees `[]` | User decided: closed in Phase 2 (AC-33) |
| 3 | Security (Medium) | `properties.py:3094` `_check_property_permission(actor_id, check, name, "write")` covers the `/items` delete; the path form asks `"delete"` (`:2693-2694`); `interface/hooks.py:464-466` reuses the request's decision, so the delete hook's own check cannot refuse | User decided: a `delete` grant is asked (AC-36) |
| 4 | Architecture, Security, Tests | `properties.py:3313-3316` `except Exception as e:` ... `set_status(500, "Error processing list item")` - a `_HookDenied` raised inside the `/items` action block answers 500, not 403 | Folded into Phase 2 (AC-37) |
| 5 | Architecture, Tests | `handlers/www.py:123` `class WwwHandler(base_handler.BaseHandler):` - a helper on `_PropertyHandlerBase` does not reach the web UI; `www.py:1428` `index = int(item_index) if item_index is not None else None` - rank-addressed actions need `self._target_position` (`:1498`); the metadata branch sets no `_list_back` (`:1325` is the only place) | Folded into Phase 2 (module-level functions; AC-10, AC-12) |
| 6 | Architecture, Usability, Scalability, Tests | `www.py:1332-1336` `read_only = action in (...) and self._list_is_read_only(myself, prop_name)` with `value or {}` on `[prop_name]` (`:277`) - the probe still gates the actions: two hook calls per action, a hook that rejects `{}` locks the list, and AC-10/11 can pass on the probe alone | Folded: the probe stays as the first gate, by decision; AC-10 asserts the real call |
| 7 | Architecture, Scalability, Usability | `properties.py:400` `pairs = list_prop.items_with_handles(resolve=approve is not None)` - a hooked delete resolves every spanned body in the list (about 79,200 strong RCU and 300 MiB for 300 items of 1 MiB) to hand the hook one item | Folded into Phase 2 (AC-38) |
| 8 | Architecture, Usability, Security, Tests | `properties.py:2978-2979` `if "description" in params: list_prop.set_description(str(params["description"]))`; `interface/hooks.py:783-786` `if operation in ["put", "post"]: return None` - the metadata hook's return contract is unspecified (non-dict, added or dropped keys), and an item-shaped `*` hook that raises on the metadata dict turns a 204 into a 400 | Folded: the return contract is a decision; AC-8, AC-9; migration text |
| 9 | Security (Low) | `properties.py:3176` `index = int(item_index)` against `:363` `_ITEM_INDEX_RE`; `:3215` `list_prop[index] = item_value` (v1, no negative guard); `:2967` a non-object JSON body passes the `in` check | Folded into Phase 2 (AC-7) |
| 10 | Security, Tests | `interface/hooks.py:783-786` - a raising `delete` hook does not refuse (only `put`/`post` fail closed) | Folded: pinned and documented (AC-39) |
| 11 | Security (Low) | `interface/hooks.py:761` `property_path = "/".join([property_name] + (path or []))` - the hook's fallback permission path doubles the list name unless the request's decision rides in the auth context | Folded into Phase 2 (the functions always pass the auth context) |
| 12 | Scalability, Usability | `properties.py:881` `[name, str(len(list_prop))]`; `www.py:1375-1377` "under v2 len() is a whole-list range query" - the add's path needs the length; it is advisory under concurrent adds | Folded: one length read, advisory, documented |
| 13 | Tests | `examples/demo/shared_hooks/app/property_hooks.py:159-166` `if isinstance(value, str): ... parsed = json.loads(value); return parsed` - the demo's `*` hook would turn a text item saved from the web UI into parsed JSON (`www.py:1440-1442` "the text is the item, never parsed as JSON") | Folded into Phase 2 (AC-41) |
| 14 | Tests | `tests/integration/test_harness.py:465` `@aw_app.property_hook("*")` - AC-6's named tests run with a pass-through hook, not with none; the no-hook app is `test_flask_items_route_parity.py:37-46`; AC-5 has no peer-plus-refusing-hook harness and no control | Folded: AC-5 and AC-6 rewritten, AC-43 added, harness hook added |
| 15 | Tests | `tests/integration/test_property_item_paths.py:62-135`, `tests/test_list_item_limits.py:433` - the proposed Phase 1 test files duplicate existing harnesses | Folded: tests go into the existing harnesses |
| 16 | Tests, Security | `handlers/mcp.py:1531-1533` `if annotations:`; `tests/integration/test_mcp_tools.py:455-463` whitelists `"meta"`, not `"_meta"`; the declared dict is emitted as the same object; `interface/hooks.py:263-286` has no meta field (`/actions` discovery) | Folded (AC-13 to AC-15; not in `/actions`, by decision) |
| 17 | Architecture, Scalability, Tests | `list_core.py:964-968` `def _make_head(self, value_str: str, span, carry=None)`; `:3050` `heads.append(self._make_head(value_str, span))` (extend); `attribute_list.py:561` (old-layout conversion); `:1042` `spans = True` (carry-forced span) - the head must be built where the decoded item is, and three spanning writes bypass `_write_spanning` | Folded into Phase 3 (the caller builds the head; AC-17 lists the paths) |
| 18 | Architecture | `property_list.py:365` `def __init__(self, actor_id: str, config: Any)` - a `ListStorage` does not know its list name | Folded into Phase 3 (`head_field_names(list_name)`) |
| 19 | Architecture, Tests | `property_list_span.py:423-426` `encoded = json.dumps(item)` / `except (TypeError, ValueError): encoded = _sanitize(str(item))` - a dict stored through the fallback reads back as a string but would get head fields | Folded (AC-22) |
| 20 | Architecture | `property_list_span.py:24-25` "A later version never reuses a field this one ignores for something a writer must maintain." - `span.head` is safe because `span` sub-fields are rebuilt, which the rule does not say | Folded (Spec Delta, MODIFIED PLS-D2) |
| 21 | Architecture, Usability | `list_core.py:386` `@dataclass(frozen=True)` - a dict field makes the handle unhashable and part of `==`; `:421-422` the repr must stay rank-only | Folded into Phase 3 (`compare=False`, read-only, not in the repr) |
| 22 | Architecture, Tests | `authenticated_views.py:350` "# Reads -- `read` was already checked before this view was constructed." - there is no item-level filter; AC-28 is a list-level statement; `property_list.py:668` `if self._is_v2():` - the rows read needs a v1 answer | Folded (AC-28 reworded; v1 answer stated) |
| 23 | Scalability | `thoughts/todo/prop-list-key-prefix-scheme.md:113-116` "the partition-wide 1 MB Query page ceiling (plain properties plus every head and unspanned item stay in one partition)" - at 4,096 bytes a page holds about 238 heads (about 3,800 today); the consumer needs about 600 bytes | Folded: default 1,024, maximum 4,096; byte budget in AC-16 |
| 24 | Scalability, Tests | `property_list_span.py:101` `or not 0 < value <= SPAN_THRESHOLD_DEFAULT` - with a small threshold a head with fields can exceed the threshold that made the item span | Folded (AC-21) |
| 25 | Scalability, Usability | plan AC-24 "`head_fields` is `None`" - adding one declared field turns every listing into body reads until each item is rewritten, with no signal; over-the-bound omission is silent too | Decided in plan: `None` stays the one rule; `refresh_head_fields()`, the counts and the WARNING answer the cost (AC-47, AC-48); see Decisions |
| 26 | Scalability | `property.py:266` `return ListProperty(self._actor_id, k, self._config)` - "cached per name" has no bounded home; `permission_evaluator.py:113` is the bounded precedent | Folded: compiled once, no per-name cache |
| 27 | Usability, Tests, Security | plan AC-25 "two globs of equal length that can match one name ... are refused" - glob intersection is unpredictable; a bare `str` satisfies `Sequence[str]`; "longest" is undefined for a `(bucket, name)` pair | Folded: exact name or trailing `*` (AC-25); narrows the owner's "name or glob", flagged for approval |
| 28 | Security (Medium) | `property_list_span.py:327-332` (`sha256` covers the body only), `attribute_list.py:547-550` - head fields are not integrity-checked against the body; the reader must bound and treat them as hints | Folded: hints by decision; bounded on read (AC-45) |
| 29 | Security (Low) | `property_list_span.py:249-252` `obj = json.loads(raw)` - nested head values deepen every head parse | Folded: scalar values only (AC-22) |
| 30 | Scalability, Tests | `list_core.py:3646-3651` "**Always strongly consistent** ... A handle read from a stale replica would fail its condition" - handles from a dump are for reading and `item_at()`; `:1976` the rank-cache side effect | Folded (AC-26) |
| 31 | Tests | `tests/test_property_list_spans.py:236-239` `assert aux_reads(calls) == []` already passes; `list_core.py:4567` copies only heads that move; `tests/test_verify_property_lists.py:51-53` `sweep_actor(ACTOR, object(), ...)` sets no limit - AC-17, AC-20 and AC-30 as named would pass vacuously; `tests/fixtures/` is not a convention | Folded: assertions named in Traceability; AC-30 marked a pin; literal fixture in the codec test |
| 32 | Usability | `docs/migration/v4.0.rst:1508-1510` "**Every process that writes lists sets the same limits.**" - the same holds for the declaration; and the docs the plan does not list (`property-lists.rst:739-741`, `:975-977`; `v4.0.rst:472`, `:940`, `:1527-1528`, `:1793-1795`; `guides/hooks.rst:17-28`; `guides/troubleshooting.rst:207`; `guides/web-ui.rst:155`; `guides/mcp-applications.rst:131`, `:362`; `sdk/authenticated-views.rst:223`; `sdk/developer-api.rst:77`; `sdk/attributes-buckets.rst`) | Folded into the phases' docs lists |
| 33 | Architecture | plan "one pull request, one commit per phase" against Phase 2's "stop, update the plan" - Phase 2 is the only phase that can change the plan | Folded: the design is Phase 1 |
| 34 | Outside voice (fresh, high) | `handlers/properties.py:3058` "indexed = list_prop.to_indexed_list()" against `:1069` and the `get` hook after it - `GET /items` runs no `get` hook; a redacting hook is skipped | User decided: closed in Phase 2 (AC-34, AC-35) |
| 35 | Outside voice (fresh and Codex, high) | plan "What We're NOT Doing": "Head fields for unspanned items"; `config.py:262` "self.list_item_span_threshold = span_default" - the feature helps only items over one process-wide threshold, and the consumer has measured no category | User decided: build as planned; the guide says so; a per-list threshold is listed under not doing |
| 36 | Outside voice (fresh, high) | `git show v3.15.1:actingweb/handlers/properties.py` has `class PropertyListItemsHandler` with no hook call - the stable line has the same gap | User decided: the changelog names 3.15.x as affected with the mitigation; no 3.15.2 |
| 37 | Outside voice (fresh and Codex, high) | plan "one pull request, one commit per phase" against Phase 1's "The owner reads the design" - the security fix waits for a design document, and the plan describes unfixed holes | User decided: one pull request. The files stay local until it (header note) |
| 38 | Outside voice (fresh) | research "byte-identical from `v4.0.0rc1` to `master`" - a fixture produced by the head-fields branch tests the new code against itself | Folded: the literal comes from the `v4.0.0rc4` tag and is committed green in Phase 2 |
| 39 | Outside voice (fresh) | `list_core.py:3242` "head without bodies (a 409 the sweep removes)"; `attribute.py:740` "The side bucket goes first; a fault there still deletes the main bucket" - a head can outlive its bodies and would serve fields | Folded (AC-46, the guide's read loop) |
| 40 | Outside voice (fresh) | `list_core.py:3809-3811` "Bodies first, then the head CAS" - no cheap way to give existing items their fields | Folded: `refresh_head_fields()` (AC-47) |
| 41 | Outside voice (fresh and Codex) | `list_core.py:411` "raw_value: str" ... "a spanned head's raw value is its envelope"; `:403` "never persist or transmit one" - a function over the handle would do without a new field | Rejected: the owner chose the attribute; `compare=False` and a read-only mapping answer the concern |
| 42 | Outside voice (fresh and Codex) | `examples/demo/shared_hooks/app/property_hooks.py:89` "nested-subkey remainder, never the top-level property name" against `docs/reference/hooks-reference.rst:27` | Folded into Phase 2 (docstrings corrected) |
| 43 | Outside voice (fresh, low) | `property_list_span.py:276` `GEN_IN_RAW_RE = re.compile(r'"gen"\s*:...` applied to malformed heads - a field named `gen` could shield an orphan generation | Folded: `gen` is refused as a field name (AC-25) |
| 44 | Outside voice (Codex) | `list_core.py:925-934`, `:3173-3178`; `actor.py:1688-1712` - no criterion pins the lifecycle of a head with fields | Folded (AC-49; AC-19 for span to plain and back) |
| 45 | Outside voice (Codex) | `remote_storage.py:855` "list_attr.append(data["item"])" - a replica's heads follow the receiver's declaration | Folded (AC-27) |
| 46 | Outside voice (Codex, high) | research "a metadata sidecar list" - a consumer sidecar needs no format change | Rejected: settled by the owner; the todo records a same-partition sidecar still costing 678 RCU, and two lists are two unlinked writes |

Rows 1 to 33 were written against the draft, where the hooks were Phase 1
and the design Phase 2; the dispositions name the final phases. Also
checked after the review: the permissions spec states no rule about which
grant the `/items` delete asks for (no MODIFIED entry); the consumer
declares tools through a wrapper that passes keywords to `mcp_tool`, so
`meta=` reaches it.

| # | From | Finding | Disposition |
| --- | --- | --- | --- |
| 47 | Security (Low) | `handlers/www.py:585-590` the web UI's whole-list delete gives the `delete` hook `lookup or {}`, the path form gives the items (`properties.py:2760`) | Folded into Phase 2 (AC-50) |
| 48 | Final check | `handlers/properties.py:2885`, `:1062`, `:1425`, `:1478` - a list's description and explanation are read with no hook on any route | Out of scope, named in "The routes, enumerated" and the Spec Delta |

**Consumer review** (the consumer's Claude session, 2026-11-29, read-only, at the owner's request):

| # | Finding | Disposition |
| --- | --- | --- |
| C1 | Its one hook is a `"*"` hook that reads only `path[0]`; it refuses put, post and delete on its app-owned lists, so the new 400 and 403 answers on `/items` and the metadata PUT are what it wants | No change |
| C2 | A string item on `/items` goes through the hook's `json.loads`, as on the path forms; a delete of an item stored as JSON null gets `None` back and reads as refused | No change: the path forms behave the same; the hook contract is not changed in this plan |
| C3 | Its read/write trust type grants `read` and `write` only, so a peer loses `/items` delete; no client of it uses that | No change (AC on the `delete` grant stands) |
| C4 | Its head fields measure about 900-1,024 bytes for ASCII text, and up to about 3,700 escaped for non-ASCII; it will pass `max_bytes=4096` | Folded: UTF-8 measurement and storage (AC-52) |
| C5 | On overflow keep declaration order and keep what fits, telling "cut for the bound" from "not stored", so a non-ASCII title does not force a body read for the whole item | Folded: partial heads with `head_fields_cut` (AC-21); WARNING per write, not per read |
| C6 | It keeps no list object across requests | Decided: finding 5 goes to the later minor |
| C7 | On Lambda, old instances keep serving after a re-layout while cold starts refuse; say the deploy order | Folded into AC-51's docs |
| C8 | `mcp_tool(meta=)`, spans (threshold 390,000, ceiling 4 MiB) and verify/sweep with a bare `Config()` match its use | No change |

**Unverified notes** (concerns that could not cite a line):
- Whether an empty `HookRegistry` is falsy, which decides whether the no-hook app skips the helper.
- The operator commands' output was not read for raw head printing.
- MCP reserves some `_meta` key prefixes; not checked against the specification.
- `PUT /properties/list:<x>` appears to answer 500 (`property.py:286-290`); it fails closed and is outside this plan.
- Whether peers could in practice reach `/items` on 3.15.1 depends on its permission evaluator; only the peer branch was seen.
- The consumer's document size distribution is not in the tree, so how many items exceed the span threshold is unknown.

## Implementation Summary

**Completed:** 2026-11-29
**All phases:** Complete
**Test status:** All passing. Full tier on DynamoDB (8,971) and
PostgreSQL (8,695), docs build, benchmarks.

### Deviations from Plan
- Phase 1: outcome (b). The store-layout guard (AC-51) was added. The
  key-prefix scheme is not planned, and its trigger is restated in the
  todo.
- Phase 2: the docs' dispatch sample is `len(path) < 2`. `GET /items`
  keeps storage indices for the items a hook kept (`null` for made-up
  ones). A `_type: list` POST on an existing list writes no metadata the
  hook did not return. The web UI's `post` was split for pyright.
- Phase 3: partial heads with `head_fields_cut`, UTF-8 measurement
  (AC-52, after the consumer's review). The layout check runs first.
  Operator commands other than `actingweb-check-ready` do not read the
  marker (documented).
- [Updated 2026-11-29, iterations 1 and 2] The bulk update's whole-list
  `post` hook moved before the write (AC-53), and property hooks gained an
  opt-in `property_name` (AC-54), both from a consumer's report; see the
  iterations log.
- [Updated 2026-11-30, iterations 3-16, after the first verification] A
  batch deleting an index twice is 400 (AC-55); on v2 an update wins over a
  delete of the same index explicitly (AC-56); the post hook sees the write
  snapshot (AC-57); `GET /items` matches indices by equality (AC-58); a new
  list's metadata asks the hook (AC-59); a `"*"` hook runs once for the
  whole collection; plus V6, V7 and nits N1-N6.

### Learnings
- The consumer's production numbers (15.4 MB in one partition, read whole
  about 30 to 40 times a day) showed that partition size is the wrong
  trigger for the key-prefix scheme. The cost is one hot path that reads
  more than it needs.
- PynamoDB's `JSONAttribute` re-escapes text, so "stored as UTF-8" does
  not hold for attribute rows on DynamoDB.
