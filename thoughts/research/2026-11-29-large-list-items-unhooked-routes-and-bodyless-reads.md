# Research: a consumer's large-list-item report, triaged for 4.0.0

**Date:** 2026-11-29
**Source:** `thoughts/inbound/large-list-items-unhooked-routes-and-bodyless-reads.md`,
filed 2026-11-28 by Greger Wedel with Claude Code from Emm AI
(`actingweb_mcp`), out of Emm's plan to store Wiki documents of up to 4 MiB
with 4.0's multi-row list items
(`actingweb_mcp/thoughts/plans/2026-11-27-larger-documents-and-memories.md`,
Decisions 2, 15 and 17). Emm pins `4.0.0rc4`. The report is deleted; this
note is the record.
**Owner, 2026-11-29:** no todos are filed from this report. What is valid
is done in 4.0.0, because Emm is adopting now. Items 1, 2 and 4 go into
one plan before the final.
**Checked against:** `master` at `f7b32ff`, which is the `v4.0.0rc4` tag.
Everything below was read in the tree; nothing was run.

Emm's spanning phase waits for items 1 and 3. Item 2 decides how much of
that phase Emm builds.

## Reported, not checkable here

From the report; Emm's measurements on its local server, 2026-11-28, rc4:

- The owner's `/items` add answered 201 and its metadata PUT 204. A
  read/write MCP client and a connected peer (trust secret) got 403 on
  both.
- Emm's `property_hook("*")` refuses writes to its `memory_*`, `output_*`
  and `output_embeddings_*` lists on the hooked routes (item PUT, append
  POST, item DELETE, whole-list DELETE).
- Emm's own writes check sizes, clean HTML, count ids and guard memory
  size; a write through `/items` skips all of it. With the default ceiling
  one row (390,000 bytes) bounds an item; with a ceiling of several MB the
  route can write an item of that size into any list.
- For item 2, the fields Emm wants on the head of a document: `id`,
  `slug`, `folder`, `origin_category`, `created_at`, `updated_at` (stored
  today) and `title`, `preview`, `size` (derived from the body today,
  would be stored). A few hundred bytes. A Wiki category is one list;
  locating a document, checking slug and path conflicts and listing a
  category, a folder or Recent each read every item. Emm has measured
  neither `resolve=False` nor `resolve=True` on real categories. Its
  alternatives are a metadata sidecar list or a head/body split with a
  migration of every document.
- Emm's first irreversible step is storing a spanned document for some
  production accounts, as a beta, on rc4.
- Emm's `output_get` returns a long document in parts of up to 100,000
  characters.

## Summary

| # | Report | Verdict | For 4.0.0? |
| --- | --- | --- | --- |
| 1 | `/items` POST and the metadata PUT call no property hook | Confirmed, and wider than reported: a peer with a write grant reaches both, and the web UI has the same gap | **Yes.** After 4.0.0 it is a change to what an unchanged application does |
| 2 | A spanned item's small fields cannot be read without its body | Confirmed | **Yes** (owner, 2026-11-29). It could also follow as a compatible extension, see below |
| 3 | Will 4.0.0 read spans written on rc4? | Yes (PLS-D1), with one check still owed before the final | An answer, and one owner decision |
| - | Verify and sweep commands with a raised ceiling | Dropped: neither applies the ceiling | No |
| 4 | `mcp_tool` cannot declare `_meta` | Confirmed | **Yes**; additive |

## 1. The list-item and list-metadata routes call no property hook

**Confirmed.**

- `PropertyListItemsHandler.post` (`actingweb/handlers/properties.py:3079`)
  calls `list_prop.append(item_value)` (`:3139`),
  `list_prop.update_by_handle(...)` or `list_prop[index] = ...` in the
  update branch, and `delete_list_item(...)` in the delete branch. The
  class (`:2999` to the end of the file) has no `_run_hooks` call.
- `PropertyMetadataHandler.put` (`:2929`) calls `set_description` and
  `set_explanation` (`:2979`, `:2981`) with no hook call.
- `PropertiesHandler` runs `_run_hooks` (`:688`) on its writes, the last at
  `:2850`.

**What the check changed.**

- **It is a recorded decision, not an oversight.**
  `docs/guides/property-lists.rst:974-1006` ("Three ways to address an
  item") documents "no hook" for every `/items` action and says the three
  forms "are kept as they are (unifying them would change forms clients
  use)". The decision is in `thoughts/plans/2026-11-06-spec-1-5.md:397-399`,
  under what the plan does not do: "Unifying the hooks and out-of-range
  answers of `?index`, `/items` and the path forms - a wire change to forms
  consumers use, with no defect behind it." This report is the defect. Only
  the hook half of that sentence is asked for; the out-of-range answers
  (400 on `/items`, 404 on the path form) can stay.
- **The reach is wider than an owner session.** `_decide_property`
  (`:215-271`) sends a peer through the shared access decision on the list
  name, so a peer whose grant allows a write to the list passes the check
  at `:3094` (and `:2938` for the metadata PUT). A recorded transcript
  shows it for `/items`: in `tests/integration/wire/WG6.json` (step "F adds
  a notes item", `test_wire_grants.py:331-334`) peer F's trust bearer posts
  an `add` to `/properties/notes/items` and is answered 201. No recording
  of a granted peer's metadata PUT was found; that half is read from the
  code. Why Emm's read/write MCP client and its peer got 403 cannot be told
  from here (their grants are Emm's); it does not show that peers cannot
  reach the routes. For an application that validates in a hook and grants
  a peer write access to a list, `/items` is a peer-reachable way round the
  hook today.
- **The metadata PUT has no hooked equivalent to mirror.** The other
  `set_description`/`set_explanation` calls in the handler (`:1985-1991`,
  `:2239-2245`) sit inside list creation, behind the `post` hook for the
  new list. Which operation and path a metadata change runs is a design
  choice (see the decisions).
- **The web UI has the same gap for an item's content.**
  `actingweb/handlers/www.py:263-280` (`_list_is_read_only`) probes the
  `put` hook with the list's current value or `{}`, never with the item
  being written. The add at `:1385` and the metadata update at
  `:1283-1285` then write with no further hook call. A hook that refuses a
  list by name makes the list read-only in the web UI too; a hook that
  checks or transforms the item (size, cleaning) is not asked.
- **The hook to run on `/items`** is the one the path forms run, per the
  table in the guide: `put` with `[name, str(n)]` for an update, `put` with
  `[name, str(length)]` for an add (the path form's append runs `put`, not
  `post`), `delete` with `[name, str(n)]` for a delete. The report's
  "put/post on add" is `put`.

**Release shape.** A hook that starts to run on a route changes what an
unchanged application does: its refusal becomes a 403 and its transform
changes the stored item. By the rule in `CLAUDE.md` ("a default changes
what an unchanged application does") that is 4.0.0 or the next major,
unless it is classed as a security fix, which may land in any release.
4.0.0 is the cheap place for it.

## 2. A spanned item's small fields cannot be read without its body

**Confirmed.** `_unresolved_or_item` (`actingweb/list_core.py:1873-1889`)
returns `UNRESOLVED` for any envelope with a span;
`to_list_from_rows(rows, resolve=False)` (`:1958`) and
`items_with_handles(resolve=False)` put it in the slot (`:151-155`). The
head carries `span.bytes` and nothing of the item (`sizes_from_rows`,
`:1891-1905`).

**What the check changed.**

- **It was asked for before and not built.** The consumer's October report
  listed "cheap first-row reads for lists and previews" among five
  constraints (`thoughts/research/2026-10-26-inbound-triage-factory-squat-list-item-size-spa-prompt.md:186`,
  `thoughts/todo/prop-list-key-prefix-scheme.md:103`). The spanned-items
  plan delivered sizes without bodies and stopped there.
- **It does not have to land before the format freeze.** The worry is real
  for a naive design: 4.0 carries envelope fields it does not know across a
  rewrite. `_make_head` copies `carry.extra` (`:980`), and both value
  updates pass the old envelope as `carry` (`_v2_setitem` at `:2243`,
  `update_by_handle` at `:3815`); a compaction that re-spans does the same
  (`_copy_span_head`, `:4684`). So a 4.0.0 process that updates an item
  would keep head fields a later version wrote, now stale. PLS-D2 forbids
  exactly that ("neither reuses a field 4.0.0 ignores for something a
  writer must maintain"), and the alternative it offers, a `need`, makes
  the item a 409 to every 4.0.0 process.
- **A design that needs neither exists.** Every body write takes a new
  generation (`_write_bodies`, `:936-944`, `new_gen()`). If the head fields
  are stored with the span generation they describe, a reader trusts them
  only when that generation equals `span.gen`. A 4.0.0 writer that changes
  the value writes a new generation and carries the old fields along; they
  no longer match and the reader falls back to the body, which is the
  fallback Emm already accepts for items written before the declaration.
  Nothing a 4.0.0 writer must maintain, so PLS-D2 holds and no `need` is
  used. This is a sketch to be proven in a plan, not a design.
- **On PostgreSQL the question does not arise by default**: no span
  threshold is set there (`actingweb/config.py:244-263`), an item never
  spans, and a body-free read returns the whole item.
- **Attribute lists need the same accessor** (owner, 2026-11-13: the two
  list kinds offer one storage-layer interface).

**Release shape.** Additive and opt-in (a declaration per list). It goes
into 4.0.0 (owner, 2026-11-29). Landing it there means every 4.0.0
process knows the field; the generation binding is still wanted, because
rc1 to rc4 processes carry the field as an unknown one and Emm's beta
writes spans on rc4.

**Open, for the plan:**

- Where the declaration lives: per list name or prefix on `Config`
  (`ActingWebApp.with_...`), or on the list handle. The operator commands
  build a bare `Config()` and must not need it to read.
- A bound on the declared fields' encoded size, so a head stays one row
  and the per-actor Query page does not fill with them.
- The accessor's shape (a partial marker or a separate accessor), the same
  on property lists and attribute lists, through the four wrapper layers
  `thoughts/todo/bounded-list-read.md` names, with the permission filter.
- What a reader gets for a spanned item written before the declaration or
  without the fields: "fetch the body" is acceptable to Emm.
- What a subscriber's diff and a peer's read see (nothing new is the
  default).
- Every path that rewrites a head keeps the fields right or drops them:
  update, compaction, an item that shrinks under the threshold and grows
  again.
- PLS-D1 still holds: a span rc4 wrote, with no fields, reads as before.

## 3. Will 4.0.0 read spans written on rc4?

**Yes.** PLS-D1 (`thoughts/specs/property-lists.md`, "Decisions in
force"): "Every stored shape 4.0.0rc1 writes is read by 4.0.0 final
without an operator step." It covers reads; update and delete follow from
the same code reading the same envelope.

What stands behind it today:

- `actingweb/property_list_span.py` and `actingweb/list_core.py` are
  byte-identical from `v4.0.0rc1` to `master` (`git diff v4.0.0rc1 HEAD`
  on both files is empty). rc4 is `master`. A span rc4 writes is a span
  `master` writes.
- The codec's tests parse literal envelopes
  (`tests/test_property_list_span_codec.py`, and seven other test files
  write `__aw_env` rows by hand), so the envelope's shape is pinned at the
  codec. No test was found that reads a whole spanned item (head and body
  rows) from rows stored as an rc wrote them. A change to either file
  before the final has to keep PLS-D1, and such a fixture test would pin
  it end to end.

Two conditions on the answer:

- **A check is still owed before the final.**
  `thoughts/todo/prop-list-key-prefix-scheme.md:15-19` (owner, 2026-11-19)
  says the key-prefix design "is written between 4.0.0rc1 and 4.0.0 final,
  so the final's stored-format rules ... are checked against it before
  they are frozen". The file holds requirements and no design, and no other document
  under `thoughts/` written since 2026-11-19 holds one. That check
  cannot make an rc4 span unreadable (PLS-D1 stands apart from it), but it
  could change the extension rules (`need`, `format`, the side-row names).
  Either the design is written or the owner waives the check; Emm should
  record which.
- **Items 1 and 2 as recommended here change no stored shape.**

Also for Emm's plan: `ITEM_MAX_BYTES_DEFAULT` is 2 MiB
(`property_list_span.py:62`), so 4 MiB documents need
`with_list_item_limits(max_bytes=...)`; "raising it later strands nothing;
lowering it later would leave stored items over the ceiling" (`:59-61`).

## Verify and sweep commands with a raised ceiling: dropped

The report listed this as unverified. `actingweb-verify-property-lists`
does build a bare `Config()` (`actingweb/maintenance/verify_property_lists.py:795`),
so its ceiling is the 2 MiB default. It does not matter:

- The ceiling is applied in one place, `_check_item_size`
  (`list_core.py:775-793`), and every caller writes a new value: the
  public `check_item_size` (`:822-828`), `_v2_setitem` (`:2222`),
  `_v2_append` (`:2402`), `_v2_append_once` (`:2907`), `_v2_extend`
  (`:3038`), `_v2_insert` (`:3391`) and `update_by_handle` (`:3788`).
- A read never calls it.
- A compaction that moves a spanned item re-writes its bodies through
  `_copy_span_head` → `_write_bodies` (`:4660-4684`), which does not call
  it. `sweep_span_orphans()` deletes and writes no item.

So `--spans` and `--repair --sweep-spans` handle an item over the default
ceiling. This is from reading the code; no test stores an item above the
command's own ceiling and runs the command over it. A plan that touches
this area can add that test.

## 4. A tool cannot declare `_meta`

**Confirmed.** `mcp_tool` (`actingweb/mcp/decorators.py:14`) has no `meta`
parameter and its metadata dict (`:114-125`) no such key. `tools/list` is
built in one place (`actingweb/handlers/mcp.py:1507-1535`: `name`,
`description`, `title`, `inputSchema`, `outputSchema`, `annotations`). A
tool *result's* `_meta` is already forwarded (`:769-771`); the definition's
is not.

What Claude Code does with `anthropic/maxResultSizeChars` is the reporter's
statement and cannot be checked here. The library's part is only to emit
what the application declares.

**Release shape.** An optional keyword-only `meta: dict | None`, emitted as
`_meta` when set: a patch-level change, in 4.0.0 or any release after. It
blocks nothing in Emm's spanning phase. Neighbour:
`thoughts/todo/action-hook-output-schema-not-visible-to-mcp.md` (the same
decorator-to-`tools/list` path).

## Recommendation

One plan before the 4.0.0 final, carrying items 1, 2 and 4 (owner,
2026-11-29):

- `/items` add, update and delete run the path forms' hooks, with the
  item; a refusal answers as on the path forms (400 for `put`, 403 for
  `delete`); the out-of-range answers stay.
- The metadata PUT runs a hook.
- The web UI's list add, update and metadata actions pass the real value
  to the hook, not only the read-only probe.
- `mcp_tool(meta=...)`.
- Declared head fields for spanned items, with a body-free accessor on
  both list kinds (item 2).
- The guide's table and the changelog say so, with a **Behavior change:**
  sentence.

Item 3 is answered above; with item 2 in, the plan must show that an
rc4-written span still reads (PLS-D1).

## Decisions for the owner

1. **Items 1, 2 and 4 in 4.0.0:** decided, yes (2026-11-29).
2. **Changelog category for item 1**: `SECURITY` (a peer with a write
   grant passes the application's hook) or `CHANGED` with a behaviour
   note. The reach is peer-with-a-grant, not any peer.
3. **Does the hook's transform apply on `/items`**, as on the path forms,
   or only its refusal? Recommended: the same as the path forms, so the
   three forms store the same thing.
4. **The metadata PUT's hook**: recommended `put` with the path
   `[name, "metadata"]` and the changed fields as the value. `metadata`
   cannot be an item index, so a hook that reads `path[1]` as an index is
   the one thing to check against Emm's and the demo's hooks.
5. **The web UI in the same plan?** Recommended; it is the same defect and
   the demo is the consumer-experience proxy.
6. **Item 2's design points** (the list under item 2): the declaration's
   place, the size bound and the accessor's shape.
7. **The key-prefix design check** (item 3): write the design before the
   final, or waive the check and say so in the todo.
8. **A stored-fixture test for PLS-D1** before the final: recommended, so
   the answer to Emm is pinned by a test and not by an unchanged file.

**Plan:** `thoughts/plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md`
settles all eight (2026-11-29). Its evaluation found four more routes of
item 1 that this note missed: the bulk `POST /properties` with `items`,
metadata sent with `_type: list` to an existing list, `GET /items` (no
`get` hook), and the `/items` delete asking for a `write` grant only.
