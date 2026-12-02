# Research: A bounded read of a list (pages, newest first, before and after a marker)

**Date:** 2026-12-02
**Feature:** thoughts/features/2026-12-02-bounded-list-read.md
**Branch:** release/4.1.0-bounded-list-read
**Commit:** 14b59fd

## Research Questions

1. **Is rank order the list order on both backends after every write?** —
   Yes, by construction: every read sorts by rank in Python; only
   `compact()`'s crash window leaves duplicates. See "Ranks and order".
2. **How does `slice()` read, and is there a bounded range primitive?** —
   Whole list, sliced in memory. The only ordered, limited read is
   `get_last_in_range` (limit 1, backward). `get_range` is unordered and
   unlimited. See "Reads today".
3. **What does PostgreSQL need?** — For property lists, a new
   `(id, name COLLATE "C")` index and a migration; the `attributes` table
   already has one (`ix_attributes_list_rows`). See "PostgreSQL".
4. **What does `compact()` do to a marker?** — It renumbers every rank from
   `a0`; an old rank then names another item or position, and nothing
   stored detects it. Ranks are also reissued without `compact()`. See "Rank
   reuse".
5. **Does "after" cost the same as "before"?** — Yes on both backends, by
   the same mechanism; neither exists today. See "Reads today".
6. **Spanned items on a page?** — One prefix Query per spanned item, not
   batched; body-free reads need no body read. See "Spanned items".
7. **v1 lists, and their deprecation?** — Rank-based reads raise on v1
   today; v1 `slice` is already bounded by point reads. The changelog says
   v1 is "supported indefinitely"; no removal todo exists. See "v1 and the
   old attribute layout".
8. **`append_once`'s whole-head read?** — A separate mechanism (a
   position-free scan for a key); this feature does not change it. See
   "What this does not deliver".
9. **Can rows read be observed?** — Not in production; tests count calls,
   not rows. See "Observability".
10. **The consumer's patterns** — Every list read is whole-then-sliced;
    comments are planned on app-private **attribute lists**; the only marker
    in use is an ISO `since`. See "The consumer".
11. **Layers, permissions, handles** — The pattern is: core method, two
    pass-throughs, surface tests enforce it. Permission is per list, not per
    item. No string marker exists; the web UI's rank-plus-digest is the
    precedent. See "Layers" and "Markers".
12. **Docs** — Three method lists gain the method; the handle section
    collides with a transmitted marker; `slice`'s "efficient range load" is
    already misleading. See "Documentation Impact".
13. **Size** — Lean about 1× #163 in library lines, as written about
    1.3×. See "Size Estimate".

Feature questions 11 and 12 (other long lists, page size and polling
interval) need the owner; the consumer's documents name only "the newest ten
versions" and pages of 50-100 elsewhere.

## Summary

The hypothesis holds in its storage half. A v2 list's items are stored in
rank order on both backends: DynamoDB's sort key, and PostgreSQL's `name`
compared with `COLLATE "C"`. A backward read with a limit already exists for
one row (`get_last_in_range`). A page is the same read with a limit of N and
either direction. For property lists on PostgreSQL the read needs a byte-order
index the `properties` table does not have; the `attributes` table already has
it, with a migration, a readiness check and an `EXPLAIN` test to copy. Every
v2 read today, `slice()` included, reads the whole list's range.

The marker half is contradicted. A rank is not a stable address: deleting
the newest item and appending reissues its rank, and `compact()` renumbers
every rank from `a0`. The list stores no generation that would show either
happened. A marker of (actor, list, rank) alone silently misses a comment in
the "after" case (AC-5) and silently repeats or skips after a compact. The
library documents ranks and handles as "never persist or transmit". The web
UI already transmits a rank and pairs it with a digest of the item, which
detects reuse at the marked item. The marker's content is the central
decision below. AC-16 and AC-15 also read differently against the code: the
authenticated check is per list, and rank-based reads raise on v1.

What the consumer passes through matters more than the four property-side
layers. Its comments are planned on application-private attribute lists,
opened without an actor load, with no notifying or authenticated wrapper. So
AC-7 (attribute lists) is the primary path, not parity. Two things this
feature leaves as they are: a first `append_once` still reads every head
(the consumer's comment write path), and "newest" means storage order, so it
helps append-ordered lists (comments, versions, runs), not lists the consumer
sorts by a field or overwrites in place. No success measure is observable
today; a row count has to be added to the test helpers.

## Detailed Findings

### Ranks and order

- A rank is a `fractional_indexing` key over base62 ASCII
  (`list_core.py:89-90`, `_v2_is_rank` `:179-189`), capped at 180 characters
  (`:110`).
- Item rows: `list:{name}-#{rank}`, range `("list:{name}-#",
  "list:{name}-$")` (`list_core.py:1461-1470`). Meta row `list:{name}-meta`
  (`:719-721`). Span bodies and key rows are in the side partition
  `{actor_id}$aux` (`property_list_span.py:529-547`).
- Every read sorts the rows in Python: `_v2_load_full` (`list_core.py:1556-1560`),
  `_v2_ensure_rank_cache` (`:1485`), `prime_from_rows` (`:2134`). Base62 ASCII
  code-point order equals byte order.
- Writes keep order: update keeps the rank (`:2405`, `:4091`); deletes remove
  one row (`:2452`, `:3551`, `:4038`); append, extend, insert and
  `append_once` generate ranks between neighbours (`:2616`, `:3248`,
  `:3581-3591`, `:3109`).
- Foreign rows inside the range: a v1 list named before the `#` ban (for
  example `foo-#bar`) has rows inside v2 list `foo`'s range, so every reader
  filters with `_v2_is_rank` (`:100-108`). A database limit of N can
  therefore return fewer than N items.

### Reads today

- `ListCore.slice` (`list_core.py:3459-3481`): `_v2_to_list` then
  `values[start:end]`; its docstring says "exactly one range query (the full
  list), sliced in memory". `to_list`, `__iter__`, `find`, `index`, `count`
  and `items_with_handles` are the same whole-range read; `__getitem__` is a
  whole keys-only read plus one point read (`:2233-2268`).
- Contract (`db/protocols.py`): `get_range` is inclusive and explicitly
  unordered, with no limit (`:387-447`, "Ordering is NOT guaranteed …"
  `:407-412`). `get_last_in_range` is the only ordered, limited read
  (`:637-674`), always strongly consistent.
- DynamoDB property `get_range`: `Property.query(actor_id,
  range_key_condition=Property.name.between(lower, upper))`, no limit
  (`db/dynamodb/property.py:642-654`). `get_last_in_range`:
  `scan_index_forward=False, limit=1` (`:794-804`).
- DynamoDB accepts one sort-key condition, so a two-sided range is `between`,
  which is inclusive (`protocols.py:400-405`). A page "before rank r" is
  `between(item_prefix, row(r))` read backward, and includes r itself.
- PynamoDB: `limit` is a client-side total across pages; `page_size` is the
  DynamoDB `Limit` and caps items evaluated per request. A recorded note
  agrees (`thoughts/plans/2026-11-01-single-mode-and-consumer-primitives.md:1600`).
- DynamoDB attribute lists: the hash key is the actor, the range key is
  `bucket:name`, and rows of another bucket under a colliding composite key
  are dropped after the read (`db/dynamodb/attribute.py:640-655`).
  `get_last_attr_in_range` reads backward with `page_size=10` and loops past
  them (`:686-712`), the pattern a limited page read copies.
- Forward and backward are the same mechanism on both backends
  (`scan_index_forward`; `ORDER BY … ASC/DESC`). No "after a rank" read
  exists.

### PostgreSQL

- `properties`: primary key `(id, name)`, `name` TEXT with no explicit
  collation, no other index (`db/postgresql/schema.py:69-81`; migrations
  `3307e3616c5e`, `c3d4e5f6a7b8` dropping `idx_properties_value`,
  `e5f6a7b8c9d0` widening `name`).
- Property range reads use `name COLLATE "C" >= %s AND name COLLATE "C" <=
  %s`, no ORDER BY, no LIMIT (`db/postgresql/property.py:557-577`);
  `get_last_in_range` uses `ORDER BY name COLLATE "C" DESC LIMIT 1`
  (`:784-792`), with the comment that the collation "is load-bearing"
  (`:771-775`). The code records the default collation as libc `en_US.utf8`
  or ICU, which disagree with byte order on case (`:598-609`).
- **Inference, not `EXPLAIN`-verified:** the primary key's `name` column is
  in the default collation, so these `COLLATE "C"` conditions can only use
  the key's `id` prefix, and the planner filters and sorts the actor's rows.
  PostgreSQL's documentation says an index serves only comparisons in its
  own collation (External References). A bounded page needs an index on
  `(id, name COLLATE "C")`, and both the comparison and the ORDER BY must
  carry `COLLATE "C"`.
- Precedent, `attributes`: revision `a7b8c9d0e1f2`
  (`migrations/versions/a7b8c9d0e1f2_attribute_list_rows.py`, 85 lines)
  builds `ix_attributes_list_rows ON attributes (id, bucket, name COLLATE
  "C") WHERE starts_with(name, 'list:')`, concurrently on a populated table
  and plainly on an empty one (`:42-68`). `attribute_schema_problems()`
  refuses a missing or INVALID index at `check_ready()`
  (`db/postgresql/attribute.py:28-71`). `tests/integration/test_attribute_list_migration.py:218-247`
  asserts the plan uses the index with `EXPLAIN EXECUTE`. The PostgreSQL
  attribute range already orders by `name COLLATE "C"`, with no limit
  (`attribute.py:816-823`).
- Latest revision: `a7b8c9d0e1f2` (`down_revision = "f6a7b8c9d0e1"`).
- A `CREATE INDEX CONCURRENTLY` runs in `op.get_context().autocommit_block()`;
  a failed build leaves an INVALID index that `IF NOT EXISTS` skips, which
  the precedent handles (External References).

### Rank reuse

- **Reissue after a delete.** Append generates `generate_key_between(last,
  None)` from the current last rank (`list_core.py:2616-2618`); generation is
  deterministic. When the newest item is deleted, the next append gets the
  same rank. `item_at` documents it: "if it was deleted and its trailing
  rank reissued to a later append … this returns that other item"
  (`:3956-3960`).
- **`delete()` or `clear()` and a re-create** start again at `a0`
  (`:417-422`). `clear()` writes fresh metadata with a new `created_at`
  (`:3387`); `delete()` removes the meta row (`:3431`).
- **`compact()`** writes targets `generate_n_keys_between(None, None, n)`,
  that is `a0, a1, …` (`:4860`); unchanged ranks stay, others move, old rows
  are deleted last (`:4891-4948`). After deletions, `a0, a2, a5` becomes
  `a0, a1, a2`: old `a2` now names the item that was at `a5`. It writes only
  `count_hint` to the metadata (`:4961`).
- **No generation field.** Meta fields are `format, created_at, updated_at,
  item_type, chunk_size, version, count_hint, description, explanation,
  format_ever_changed` (`:1597-1608`). Nothing records a compact or a rank
  reissue. `append_once` key rows find a moved head by scanning, so keyed
  items do not depend on rank stability (`:2857-2870`).
- **The recorded rule.** `ListItemHandle`'s docstring (`:407-428`): "**Not
  wire-stable.** A rank is unique only within a list's current
  'generation' … A handle from before the delete would silently address the
  wrong (new) item … never persist or transmit one." The guide repeats it
  (`docs/guides/property-lists.rst:502-517`). The reason is in
  `thoughts/plans/2026-08-20-v2-positional-access-cost.md:1105-1113` and
  `:2774-2778`: handles must not let an application hand a peer something
  that addresses a row in a later list generation.
- **The precedent against it.** The web UI already sends a rank across
  requests: `?edit=<rank>`, and the forms post `item_rank` and
  `item_digest`; the handler reads the list, finds the handle with that
  rank, and answers 409 when the digest of `raw_value` differs or the rank
  is gone (`handlers/www.py:324-353`; `CHANGELOG.rst:2596-2604`; spec
  `thoughts/specs/web-ui.md` WUI-8). The digest detects reuse at the marked
  item only.

### Spanned items

- A resolving read does one side-partition prefix Query per spanned item,
  sequentially (`_resolve` → `_read_span`, `list_core.py:1282-1306`,
  `:1397-1443`; `_resolve_pairs` `:1574-1586`), with up to two strong
  re-reads of a short body (`_SPAN_MAX_REREADS`, `:121`). `ListStorage` has
  no batch get (`:561-610`).
- PostgreSQL spans nothing unless configured (`db/postgresql/property.py:58-61`).
- Body-free: `_handle_and_slot` gives a spanned item `UNRESOLVED` and its
  head fields with no body read (`:1362-1395`). A page with `resolve=False`
  reuses this unchanged.
- The consumer's own research: "A comment list of small items never spans"
  (`actingweb_mcp/thoughts/research/2026-11-27-larger-documents-and-memories.md:517-525`).

### v1 and the old attribute layout

- Format comes from the meta row's `format`; absent means 1; no meta row
  means a new v2 list (`list_core.py:723-735`, `:1610-1640`).
- `items_with_handles` and `item_at` raise on v1: "v1 has no rank identity"
  (`list_core.py:3826-3829`, `property_list.py:597-601`). A rank-based page
  call raises there too unless it branches.
- v1 `slice` is already bounded: `len()` from the metadata `length`, then one
  point read per index (`property_list.py:1197-1229`, `:765-804`). A v1
  "newest N" by index costs N point reads plus the meta read, not the whole
  list. AC-15's "whole-list cost" does not describe it.
- The old attribute layout (`list:{name}:meta`, `list:{name}:{i}`) reads
  whole in `slice` (`attribute_list.py:693-704`) and raises on handle reads
  (`:439-442`).
- Deprecation: the 3.14 changelog says v1 "is fully supported indefinitely"
  (`CHANGELOG.rst:6247-6249`). `thoughts/plans/2026-11-06-attribute-list-v2-port.md:258-260`
  records that third-party v1 lists stay readable and that removal waits on
  the tool reporting none. The only live removal todo is the old attribute
  layout's (`thoughts/todo/attribute-list-old-layout-removal.md`). Lazy
  migration is off by default (`property_list.py:82`, `:113-153`). Tooling:
  `actingweb-migrate-property-lists --migrate` and
  `actingweb-verify-property-lists`. Nothing measures how many v1 lists
  exist in a deployment other than running that tool.

### Layers

- **L0 `ListCore`** (`list_core.py:613`): the v2 logic, shared by both list
  kinds since the attribute-list v2 port (`thoughts/plans/2026-11-13-attribute-list-v2-port.md:357-409`).
- **L1a `ListProperty`** (`property_list.py:511`): overrides only dual-format
  reads (`slice` `:1197-1229`, `to_list` `:1166-1195`).
- **L1b `ListAttribute`** (`attribute_list.py:312`): overrides reads for the
  old layout (`:668-777`). `AttributeListStore` returns it bare
  (`attribute_list_store.py:161-184`); `actor.attribute_lists(bucket)`
  "registers no subscription diffs" (`interface/actor_interface.py:359-377`).
- **L2 `NotifyingListProperty`** (`interface/property_store.py:325`): reads
  pass through unchanged (`:416-507`).
- **L3 `_PermissionEnforcingListView`**, handed out by
  `AuthenticatedPropertyListStore.__getattr__` after a `read` check on the
  list name (`interface/authenticated_views.py:594-626`); reads delegate
  with no further check (`:350-422`).
- **The pattern**, as `append_once` and the head-field reads were added
  (`thoughts/plans/2026-10-30-spanned-list-items.md:1513-1576`;
  `thoughts/plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md:961-1020`):
  a core method, a pass-through on L2, a pass-through on L3 (a `_check` only
  for writes). Tests enforce it: `tests/test_authenticated_views.py:480-496`
  (surfaces equal), `_PROXY_READS` (`:532-554`) with a completeness test
  (`:575`), `tests/test_list_core.py:320-364` (`_FROZEN_SURFACE`), and the
  `list_class` parity fixture (`tests/_attribute_parity.py:198`).
- **Permission is per list.** `decide()` matches the grant against the list
  name (`access_decision.py:147-216`; `permission_evaluator.py:1139-1207`);
  `drop_excluded` does not descend into arrays, "a list's unit is its name"
  (`permission_evaluator.py:222-226`). `docs/sdk/authenticated-views.rst:189-195`:
  "the check is per list, never per item or per field". Item hiding exists
  only on HTTP, through the application's `get` hook (PLS-9). A page through
  L3 therefore holds either every item or the read is refused.

### Markers

- `ListItemHandle` (`list_core.py:407-459`) is a frozen dataclass (`rank`,
  `raw_value`, `spanned`, `bytes`, `key_hash`, head fields) with no string
  form, not exported from `actingweb`, and checked against nothing: it
  carries no actor or list, and the list instance supplies the name.
- Writes by handle compare-and-swap on `raw_value` and return `False` on any
  change (`:4008-4095`; PLS-24).
- The only actor-bound value is `append_once`'s key hash, HMAC-SHA256 keyed
  by `storage.key_scope`, the actor id on both storages (`:2710-2716`;
  `property_list.py:384-385`; `attribute_list.py:124-125`). It is never
  handed out.
- Other handed-out tokens: maintenance `--start-after` is a plain actor id,
  unchecked (`maintenance/mark_actors_vouched.py:246-262`); the OAuth2 state
  is Fernet-encrypted JSON, validated with a lifetime
  (`oauth2_server/state_manager.py:36-117`). MCP has no list cursor.

### Observability

- Production: no log line, counter or consumed-capacity request on any range
  read (`db/dynamodb/property.py:619-656`; `db/postgresql/property.py:532-581`).
- Tests count calls: `tests/_read_counters.py:38` `count_dynamodb_operations`
  patches botocore and counts operation names, passing the response (with
  `Count` and `ScannedCount`) through uncounted; `RecordingDb`
  (`tests/test_property_list_spans.py:44`); `MemoryListStorage.calls`
  (`tests/test_list_core.py:41`), whose `test_absolute_pins_on_the_core`
  (`:664`) pins `to_list()` to one `get_range`. A call count cannot prove
  "about N rows": the whole-list read is already one call.
- Benchmarks (`tests/performance/test_backend_performance.py`) time 1,000-item
  lists (`v2_list_1000` `:560`, `attribute_list_1000` `:633`,
  `v2_list_1000_20_spanned` `:695`), no slice or page, no 10,000-item
  fixture; `-m benchmark`, excluded from CI.

### The consumer (`../actingweb_mcp`, read only)

- Every list read loads the whole list and narrows in Python
  (`repositories/property_list_accessor.py:166-739`). `slice` and
  `append_once` have no production call site.
- Comments: no design yet. The library ask is
  `thoughts/research/2026-11-19-actingweb-4-0-inbound-report.md:265-330`:
  comments and versions in **application-private attribute lists** ("No
  route serves them, no grant reaches them, no diffs are registered, they
  can be opened from an id without loading the actor"), written by the
  server on the reader's behalf, `append_once` for repeatable writes. V1:
  "'the newest ten versions' and 'comments since X' cost what they return".
  Feature notes defer comments as "its own feature, planned next"
  (`thoughts/features/2026-11-27-larger-documents-and-memories.md:212-213`).
- Paging today is page-number over a whole read
  (`api/memory_api.py:112-193`, default 50, max 200), whose frontend hook
  has no caller; client "Show more" over loaded arrays (`PAGE_SIZE = 100`).
  The only "after" marker is an ISO `created_at` `since`
  (`api/outputs_api.py:1455-1466`). No browser-held paging state exists.
- Views sort by a field, not storage order: Wiki by `updated_at`
  (`repositories/output_repository.py:1008`), runs by `started_at`
  (`run_records_repo.py:285-288`); the audit list overwrites its oldest slot
  in place (`audit_log_repository.py:158-186`).
- Sizes: the largest list measured 964 KB
  (`thoughts/research/2026-08-20-v2-list-read-cost.md:38-42`); runs are
  capped at 250 on write; memory lists grow without bound. Live updates for
  sharing go over WebSocket (`helpers/websocket.py:581-584`).
- A bug the agent noticed in passing: MCP `output_list` keeps the oldest N
  (`hooks/mcp/tools/outputs/list.py:228`) while saying "most recent"
  (`:272`). Not this repository's to fix.

### What this does not deliver

- **`append_once` stays O(list) on a first call with a new key.** With no key
  row it reads every head strongly, because a head may have landed before
  its key row (`list_core.py:2792-2795`, `:2878-2884`; cost documented at
  `:3047-3054`). The search is position-free (a moved or late head can be
  anywhere), so a rank-range page does not narrow it. This is the
  consumer's planned comment write path.
- **"Newest" is storage order.** Lists the consumer sorts by a field, or
  overwrites in place, do not get "newest by that field" from this.
- **No exact count**, as the feature already says; `count_hint` stays
  advisory.

## Acceptance Criteria Testability

| AC | Code path | Test level and harness |
| --- | --- | --- |
| AC-1 | new `ListCore` page method → new limited, directed range primitive → backends | unit on `MemoryListStorage` and the `list_class` parity fixture; integration on both backends beside `tests/integration/test_db_property_range.py` |
| AC-2 | the page method's result (marker codec) | unit |
| AC-3 | backward range from the marker's rank, excluding it | unit and integration |
| AC-4 | the page result's "nothing before" flag (a limit of N+1, or the range's end) | unit |
| AC-5 | forward range from the marker; the reissued-rank case depends on Decision 1 | unit with an explicit delete-newest-then-append case |
| AC-6 | the primitive's limit | DynamoDB: `ScannedCount` through an extended `tests/_read_counters.py`; PostgreSQL: an `EXPLAIN` test as in `test_attribute_list_migration.py:218-247` (a `LIMIT` result's length proves nothing); benchmark for timing only. "About N" must allow for foreign rows, bucket collisions, the inclusive `between` and the 1 MB page |
| AC-7 | `ListAttribute` inherits the core method; attribute primitive on both backends | the `list_class` parity fixture; `tests/integration/test_attribute_list_primitives.py` (parametrised double and backend) |
| AC-8 | empty range, or no meta row | unit |
| AC-9 | a missing row at the marker's rank; depends on Decision 1 | unit |
| AC-10 | marker as a string decoded in a new list instance | unit; integration across two app instances is possible but not required |
| AC-11 | marker check against actor and list | unit |
| AC-12 | records a limit; no code | a unit test pinning the documented behaviour |
| AC-13 | existing `_resolve_pairs` on the page's pairs | unit with `RecordingDb` |
| AC-14 | existing `_handle_and_slot` with `resolve=False` | unit; "no body row read" asserted on `RecordingDb.aux_reads` as PLS-20's tests do |
| AC-15 | contradicted: rank-based reads raise on v1 today (Simplification S2) | unit, `property_only` |
| AC-16 | contradicted in wording: the check is per list (Simplification S1) | `tests/test_authenticated_views.py` surface and `_PROXY_READS` tests |

## Documentation Impact

### The page method

- `docs/guides/property-lists.rst:37-45` — "Common Operations" lists
  "`slice(start, end)` (efficient range load)": already misleading against
  `list_core.py:3459-3481`; the new method joins the list and `slice` needs
  a note.
- `property-lists.rst:159-173` — positional reads are a whole-list range
  query: stands; needs a pointer to the page read for part of a long list.
- `property-lists.rst:294-321` — the `consistent` keyword on reads: the new
  method must say where it stands.
- `property-lists.rst:723-743`, `:799-807` — body-free reads and listing cost:
  stand; add the page form.
- `docs/sdk/developer-api.rst:76-80` — the list API list: the method joins it.
- `docs/sdk/authenticated-views.rst:184-187` — every list method is reachable
  through the view: the method joins it. `:189-195` "never per item": stands,
  and conflicts with AC-16 as worded.
- `docs/sdk/attributes-buckets.rst:282-305` — attribute lists have "the
  `ListProperty` interface": stands if the method is in the core.
- `README.rst`, `examples/`, `skills/actingweb-app/SKILL.md`: none.
- A minor's `docs/migration/v4.1.rst` and its `docs/migration/index.rst`
  row (CLAUDE.md, Changelog).

### The marker

- `property-lists.rst:491-517` — handles "unsafe to persist or transmit", a
  rank repeats after `delete()` + `append()`: collides with a transmitted
  marker; needs a section on how a marker differs from a handle.
- `property-lists.rst:738-739` — a trailing rank "can be reissued": bears on
  markers; cite it there.
- `list_core.py:417-424` docstring: same as the guide.
- `docs/migration/v3.14.rst:55-84`, `docs/migration/common-pitfalls.rst:20-29`:
  "don't save a handle": historical or stands for handles.

### The storage primitive

- `docs/sdk/attributes-buckets.rst:318`, `docs/contributing/architecture.rst:475`,
  `docs/migration/v4.0.rst:3768-3769` — "nine more `DbAttribute` methods
  (`ATTRIBUTE_LIST_PRIMITIVES`)": false once a primitive joins
  `protocols.py:1726-1736` (the released v4.0 guide stays; the current
  pages change).
- `architecture.rst:461-464` — `ListStorage` "point, range and prefix reads":
  gains the limited read.

### The PostgreSQL index

- `docs/quickstart/` and the configuration and deployment pages that name
  `alembic upgrade head` for attribute lists: the same step now also covers
  the properties index; the 4.1 migration guide states it.

### Released history

- `CHANGELOG.rst` released sections and `docs/migration/v3.13.rst`,
  `v3.14.rst`, `v4.0.rst`: historical; they stay.

## Reuse and New Patterns

**Nearest analogue:** `get_last_in_range` / `get_last_attr_in_range`, an
ordered, limited, strongly consistent range read on both backends and both
stores, with the `COLLATE "C"` ORDER BY on PostgreSQL and the `page_size`
loop past foreign-bucket rows on DynamoDB. A page read is the same read with
a limit of N, both directions and an exclusive start. For the marker: the web
UI's `item_rank` + `item_digest` (`handlers/www.py:324-353`).

| Need | Existing piece | State | Evidence |
| --- | --- | --- | --- |
| Limited, directed range read | `get_last_in_range`, `get_last_attr_in_range` | exists but limit 1; extend or add a sibling primitive | `protocols.py:637-674`; `dynamodb/property.py:794-804`; `dynamodb/attribute.py:686-712`; `postgresql/property.py:784-792` |
| Attribute byte-order index on PostgreSQL | `ix_attributes_list_rows` | reusable as-is | `migrations/versions/a7b8c9d0e1f2_attribute_list_rows.py:42-68` |
| Properties byte-order index | none | nothing exists; copy the attribute precedent (migration, `check_ready` refusal, `EXPLAIN` test) | `schema.py:69-81`; `postgresql/attribute.py:28-71` |
| Readiness refusal for a missing primitive or index | `check_ready` with `ATTRIBUTE_LIST_PRIMITIVES`, `attribute_schema_problems()` | reusable as-is (extend the list) | `interface/app.py:2162-2175`; `protocols.py:1726-1736` |
| Rank sort, foreign-row filter | `_v2_is_rank`, the sort in `_v2_load_full` | reusable as-is | `list_core.py:100-108`, `:1556-1560` |
| Span resolution and body-free slots | `_resolve_pairs`, `_handle_and_slot` | reusable as-is | `list_core.py:1574-1586`, `:1362-1395` |
| Wrapper pass-throughs | L2 and L3 read pass-throughs | reusable as-is (one line each) | `property_store.py:416-507`; `authenticated_views.py:350-422` |
| Reuse detection at the marked item | web UI rank + digest | embedded in `handlers/www.py`; a local copy in the core is a few lines | `handlers/www.py:324-353` |
| Actor binding | `append_once` HMAC keyed by `key_scope` | embedded; the key-scope is reusable, the HMAC is not needed for an unsigned marker | `list_core.py:2710-2716` |
| List generation (compact or re-create detector) | none; `created_at` changes on `clear()` and re-create, nothing on `compact()` | nothing exists | `list_core.py:1597-1608`, `:3387`, `:4961` |
| Row count in tests | `count_dynamodb_operations` | exists but counts calls; extend to `ScannedCount` | `tests/_read_counters.py:38` |

**New paradigms on the table:**

- A new storage primitive on the `ListStorage` and `DbProperty`/`DbAttribute`
  contracts: a third-party backend must implement it, and `check_ready`
  refuses one that lacks it.
- A new PostgreSQL index on `properties` (migration, operator step at
  upgrade, a readiness refusal).
- A string the library issues and accepts back from an untrusted place,
  reversing the recorded "never persist or transmit" rule for ranks.
- Possibly a new stored meta field (a generation), which a 4.0.0 process
  beside it would not maintain (Decision 1).

**Simplifications that change an AC or the scope** (owner's call):

- **S1. AC-16 as the existing per-list check.** The authenticated view
  checks `read` on the list name once; a page through it holds every item or
  is refused. Rewording AC-16 to "a caller without read on the list is
  refused before anything is read" needs no new code beyond a pass-through.
  Keeping "only the items the caller may read" means a per-item permission
  model, which does not exist and contradicts the documented "never per
  item".
- **S2. AC-15 as a refusal on v1.** Rank-based reads raise on v1 with
  "Call migrate_to_v2() first" today (`property_list.py:597-601`). The page
  read can do the same, or branch to v1's index reads (already bounded by
  point reads, so not "whole-list cost"). Refusing avoids a second code path;
  it is a behaviour for v1 lists only, which the changelog promises stay
  readable through the existing reads.
- **S3. The old attribute layout refused** the same way (it raises on
  handle reads today, `attribute_list.py:439-442`).
- **S4. No properties index in this round.** The consumer's comments are on
  attribute lists, which already have the PostgreSQL index. Property lists
  on PostgreSQL would page correctly but read the actor's range unbounded
  until a later index. Changes AC-6 to "on DynamoDB for both list kinds, and
  on PostgreSQL for attribute lists".

## Size Estimate

**Method:** library and test lines from `git diff --shortstat <merge>^1
<merge>` over `actingweb/` and `tests/`; calendar from the first and last
commit dates.

| PR | Shape | Library | Tests | Total | Calendar |
| --- | --- | --- | --- | --- | --- |
| #163 idempotent append | one new list primitive across the layers | +983 / −27 | +1,191 | +3,724 / −123 | 1 day, 2 commits |
| #191 attribute compare-and-delete | a new store primitive on both backends | +389 / −66 | +978 | +2,953 / −122 | 1 day, 4 commits |
| #162 spanned list items | a new storage shape, cross-cutting | +3,897 / −508 | +5,085 | +14,975 / −918 | 2 days, 20 commits |

Test-to-library ratio for this shape: 1.2 (#163) to 2.5 (#191).

| Part | Unit of comparison | Library | Note |
| --- | --- | --- | --- |
| Core page method (newest, before, after, `resolve=`, result and flag) | ≈ 0.3× #163 | 200–350 | reuses sort, filter and span resolution |
| Marker codec and checks | ≈ 0.1× #163 | 60–150 | grows with Decision 1's option |
| Limited range primitive: protocol, two property backends, two attribute backends, `ListStorage` adapters, `check_ready` list | ≈ 0.7× #191 | 200–300 | under-fill loop on DynamoDB attributes |
| Wrapper pass-throughs, exports | — | 20–40 | |
| PostgreSQL properties index: migration, schema check, `check_ready` refusal | ≈ the `a7b8c9d0e1f2` migration + its check | 150–250 | |
| List generation field (Decision 1, option C) | — | 60–120 | meta write on compact, clear; check on read |

| Scope | Contents | Library | Tests | Total | Phases | Calendar |
| --- | --- | --- | --- | --- | --- | --- |
| Lean | S1–S4 taken; marker option B | 500–800 | 800–1,600 | 2,000–3,500 with docs and thoughts | 2 | 1–2 days |
| As written | lean + properties index (no S4) + v1 branch (no S2) + option C | 800–1,300 | 1,300–2,800 | 3,000–5,500 | 3 | 2–3 days |

**Not counted:** the consumer's adoption, a spec backfill for list reads
(the property-lists spec covers none today), the check tiers, the release PR.
**Confidence:** medium for the lean scope (the primitive and the method have
close precedents). Lower for option C: a stored generation has no precedent
in the list core, and its interplay with a 4.0.0 process beside it is
unverified, so its upper bound is open.

## Decisions Needed

Each option carries a **Size** line against the lean scope.

### Decision 1: What does a marker hold, and what happens when its rank no longer means the same thing?

Scenarios: (a) the marked item is deleted; (b) the newest item is deleted
and an append lands, reissuing its rank, while a reader polls "after" it;
(c) `compact()` runs between pages; (d) `delete()` or `clear()` and a
re-create.

1. **A: (actor, list, rank).** Range read only, no extra read.
   - (a) holds (AC-9): position is the rank. (b) **fails silently** (AC-5):
     the new item has the marked rank, so "after r" excludes it. (c) **fails
     silently**: the positions mean something else, so pages repeat or skip.
     (d) fails silently.
   - No stored state. Reverses "never persist or transmit" without guarding
     its reason.
   - **Size:** baseline −20 lines.
2. **B: (actor, list, rank, digest of the marked item's stored bytes)**, the
   web UI's precedent. "Before r" always excludes the row at r (whatever is
   there sits at the marker's position, not before it). "After r" reads
   inclusive of r (the `between` already is) and drops the row at r only when
   its digest matches; a different digest is a reissued, newer item and is
   returned. No extra read.
   - (a) holds. (b) **holds**: the reissued row's digest differs, so it is
     returned. (c) **fails silently** unless the marked row's digest is also
     used to refuse: with a refusal on mismatch, (a) becomes a loud failure
     too, contradicting AC-9, because a deleted item and a compact look the
     same. (d) holds for (b)-like cases, fails silently for positions.
   - No stored state. The digest of a peer-visible item reveals nothing the
     reader cannot read.
   - **Size:** baseline.
3. **C: B plus a list generation in the meta row**, written by `compact()`,
   `clear()` and re-create (`created_at` already changes on the last two).
   The page already reads the meta row (format dispatch), so the check costs
   no extra read; a mismatch refuses the marker loudly ("restart from the
   newest page").
   - (a), (b) hold; (c) and (d) **fail loudly**.
   - **New stored state.** A 4.0.0 process running `compact()` beside 4.1
     does not bump it, so (c) is silent during a mixed-version window;
     whether 4.0.0's metadata write keeps an unknown field is unverified.
     The release rule allows it as a minor if 4.0.0 reads the list unchanged,
     which needs checking.
   - **Size:** +60–120 library, +1 phase or folded into phase 1.
4. **D: B, with `compact()` documented as invalidating markers.**
   `compact()` is an operator action (`thoughts/todo/whole-list-rewrite-atomicity.md`
   calls it that). (c) stays silent but documented.
   - **Size:** baseline + docs.

**Recommendation:** none on evidence alone: B is the lowest cost that closes
the "after" case (AC-5), and C is the only option that makes a compact loud.
Size favours B or D; correctness on (c) favours C. The owner's call.

### Decision 2: AC-16, per-item or per-list (S1)

1. **Per list** (the existing check): AC-16 reworded. **Size:** baseline.
2. **Per item**: a new permission model on lists; new paradigm (a permission
   category below the list name), contradicts
   `docs/sdk/authenticated-views.rst:189-195`. **Size:** open; no precedent.

**Recommendation:** per list. The evidence is the documented design, and the
consumer's comments do not pass through this layer.

### Decision 3: v1 lists and the old attribute layout (S2, S3)

1. **Refuse**, as the other rank-based reads do. **Size:** baseline.
2. **Branch to index reads on v1** (bounded by point reads, not whole-list),
   with markers holding an index for v1. **Size:** +80–150 library, a second
   marker shape.

v1 deprecation itself is not decided here: the changelog promises v1 stays
readable, and no todo plans its removal.

### Decision 4: The PostgreSQL properties index in this round (S4)

1. **Include it**: migration on `properties` (`CREATE INDEX CONCURRENTLY` on
   a populated table), a `check_ready` refusal, an `EXPLAIN` test. An
   operator step at upgrade, told at start-up. **Size:** +150–250 library,
   +1 phase.
2. **Defer it**: attribute lists bounded everywhere; property lists on
   PostgreSQL correct but unbounded. **Size:** baseline.

### Decision 5: The storage primitive's shape

1. **Generalise `get_last_in_range`** into `get_range_page(lower, upper, *,
   limit, reverse, exclusive_start)` and keep the old one as a call to it.
   **Size:** baseline.
2. **A sibling primitive**, leaving `get_last_in_range` alone. **Size:**
   +30–60 library.

Either is a new required method for a third-party backend
(`ATTRIBUTE_LIST_PRIMITIVES`, `check_ready`); the docs' "nine more methods"
count changes.

### Decision 6: Consistency

`items_with_handles` is always strongly consistent; `slice` and `to_list`
take `consistent=` (`CHANGELOG.rst:5934-5938`). A page that returns markers
is closest to `items_with_handles`. Options: always strong, or a
`consistent=` keyword defaulting to strong. **Size:** none either way.

### Release shape

A minor, 4.1.0: a new public method and a new required backend primitive (a
documented interface grows), an index migration that is an operator step
told at start-up by `check_ready`, and no change to what an unchanged
application does. A `docs/migration/v4.1.rst` and its index row. Option C's
meta field must be checked against "stored data stays readable by the
previous minor" before the plan commits to it.

## Code References

- `actingweb/list_core.py:89-121` — rank format, cap, span re-reads
- `actingweb/list_core.py:407-459` — `ListItemHandle`, "never persist or transmit"
- `actingweb/list_core.py:497-610` — `ListStorage` protocol
- `actingweb/list_core.py:1362-1395`, `:1397-1457`, `:1574-1586` — body-free slots and span resolution
- `actingweb/list_core.py:1461-1470`, `:1534-1562` — item row names, whole-list load
- `actingweb/list_core.py:1597-1608` — meta fields
- `actingweb/list_core.py:2616-2618` — deterministic append rank
- `actingweb/list_core.py:2792-2884`, `:3047-3054` — `append_once` head scan
- `actingweb/list_core.py:3459-3481` — `slice`
- `actingweb/list_core.py:3820-3880`, `:3950-3975` — `items_with_handles`, `item_at`
- `actingweb/list_core.py:4758-4962` — `compact`
- `actingweb/db/protocols.py:387-447`, `:637-674`, `:1726-1736` — range contracts, attribute primitives
- `actingweb/db/dynamodb/property.py:619-656`, `:778-805` — property range reads
- `actingweb/db/dynamodb/attribute.py:628-712` — attribute range reads, the `page_size` loop
- `actingweb/db/postgresql/property.py:532-627`, `:762-797` — property range reads, collation notes
- `actingweb/db/postgresql/attribute.py:28-71`, `:786-823` — schema check, ordered attribute range
- `actingweb/db/postgresql/schema.py:69-81` — `properties` table
- `actingweb/db/postgresql/migrations/versions/a7b8c9d0e1f2_attribute_list_rows.py` — index precedent
- `actingweb/property_list.py:597-601`, `:1197-1229` — v1 refusal, v1 `slice`
- `actingweb/attribute_list.py:312-330`, `:439-442`, `:668-777` — `ListAttribute`, old layout
- `actingweb/interface/property_store.py:325-507` — `NotifyingListProperty`
- `actingweb/interface/authenticated_views.py:321-626` — the permission view
- `actingweb/handlers/www.py:324-353` — rank + digest across requests
- `tests/_read_counters.py:38`, `tests/test_list_core.py:41`, `:320-364`, `:664`, `tests/_attribute_parity.py:198`, `tests/test_authenticated_views.py:480-575`, `tests/integration/test_attribute_list_migration.py:218-247` — harness

## External References

- https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_Query.html — `Limit` caps items evaluated; filter after read; billing unaffected by filter; `ScanIndexForward`; UTF-8 byte order for strings
- https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Query.FilterExpression.html — 1 MB applies before the filter
- https://pynamodb.readthedocs.io/en/stable/api.html and PynamoDB `models.py`, `pagination.py` — `limit` client-side, `page_size` is DynamoDB's `Limit`
- https://www.postgresql.org/docs/current/indexes-collations.html — an index serves one collation per column
- https://www.postgresql.org/docs/current/indexes-ordering.html — ORDER BY … LIMIT from an index, backward scans for DESC
- https://www.postgresql.org/docs/current/indexes-opclass.html — `text_pattern_ops` does not serve `<`/`>`
- https://www.postgresql.org/docs/current/sql-createindex.html — `CONCURRENTLY`, invalid indexes on failure
- https://alembic.sqlalchemy.org/en/latest/api/runtime.html — `autocommit_block()`
