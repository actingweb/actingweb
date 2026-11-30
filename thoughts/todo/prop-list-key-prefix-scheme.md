# A `prop#`/`list#` key-prefix scheme for the property partition

**Created:** 2026-08-21 (v3.14 development)
**Trigger, restated (owner, 2026-11-29):** a hot path that must read
the whole partition, after the application has narrowed its own reads to
the lists it needs, measured as a latency or cost problem. Partition size
alone is no longer the trigger: it fired (15.4 MB in production) with no
cost behind it; see "Decisions (owner, 2026-11-29)" at the end.

**Trigger until 2026-11-29:** measured, not a version (owner, 2026-11-18): a real actor that
needs more than two Query pages (about 2 MB) for its plain properties and
list heads together, after spanning; or a consumer that needs a per-field
out-of-band payload which a lower `span_threshold` does not give. The
release after 3.15.1 is 4.0.0 and does not carry this: it was judged against
that release in
`thoughts/research/2026-11-18-3-16-release-validation.md` ("The two storage
todos") and left out. A scheme that converts a list only on an operator's
step can ship in a minor (`CONTRIBUTING.rst`, "Which number a release
gets"); one that converts on first write is a major.

**2026-11-19 (owner, `2026-11-19-emm-4-0-adoption-findings`):** still not
in 4.0. **2026-11-29:** the design is the "Design" section below, and the
final's stored-format rules (an envelope's `need`, a list's `format`,
side rows named `list:{name}-$<kind>-...`, PLS-D1 to PLS-D4, `span.head`
and the handle contract) are checked against it: none has to change
(the verdict table). The scheme itself is still not built.

Filed from the "Scalability" evaluation notes in
`thoughts/plans/2026-08-20-v2-positional-access-cost.md`: "the 1 MB Query
ceiling is close... the ceiling itself belongs to the `prop#`/`list#` scheme
filed for the next major."

## The problem this doesn't fix, and why it is not a patch

Plain properties and every list's rows (`list:<name>-<rank>`) share one
DynamoDB partition, keyed on `actor_id`. Plain-property reads no longer pay for
the list rows in that partition — they use a range-constrained query rather
than a client-side filter — but the rows are still in the **same partition**, so
an actor with enough list data still approaches DynamoDB's per-partition 1 MB
Query response ceiling. The
consumer's largest list measured at 964 KB in one page — 94% of the limit.
Past it, `get_range` correctly follows `LastEvaluatedKey` into N sequential
queries, and N then multiplies against anything per-item — which is exactly
what 3.14's Phases 7–11 worked to remove the multiplier on, not to raise the
ceiling itself.

A `prop#<name>` / `list#<name>` (or similar) key-prefix split — giving list
storage its own partition space, separate from plain properties, possibly
per-list rather than per-actor — would raise or remove the ceiling instead of
just amortizing what's under it. That's a storage-key-layout change: every
row this library has ever written uses the current scheme, so it needs a
migration path (mirroring the v1→v2 `format` migration's shape: dual-read
during a transition, `migrate_to_v2()`-style explicit per-list conversion,
`verify_property_lists.py`-style sweep for stragglers) rather than a patch.

## Scope, roughly

1. Design the new key scheme itself — decide whether list rows move to a
   fully separate DynamoDB partition key (not just a range-key prefix under
   the same partition, which doesn't move the 1 MB ceiling) or a separate
   table entirely; the two have different migration and cost tradeoffs.
2. A migration primitive analogous to `migrate_to_v2()`/`downgrade_to_v1()`,
   with the same crash-recovery discipline that migration needed (see
   `thoughts/todo/whole-list-rewrite-atomicity.md` for what "changing where a
   list's rows live" gets wrong if done without one).
3. PostgreSQL needs the equivalent analysis — its per-row-count characteristics
   differ from DynamoDB's per-partition byte ceiling, so the case for moving
   PostgreSQL's `properties` table layout at all should be argued
   independently rather than assumed to follow DynamoDB's reasoning.
4. The legacy GSI machinery is gone (4.0, `thoughts/plans/2026-11-01-single-mode-and-consumer-primitives.md`),
   so the new scheme is designed against the final lookup-table-only shape,
   with the lookup row written in the same `TransactWriteItems` as an indexed
   property.

## A second requirement: out-of-band per-item payload

A consumer's partition measured **66.3% embedding payload no page renders**
(`thoughts/research/2026-08-29-bulk-list-reads-from-a-consumer.md`). Scoped bulk
reads (`property_lists.list_prefix_with_rows(prefix)`) already exclude the 49.8%
that lives in a separate `output_embeddings_*` sidecar list, and needed nothing
from this scheme.

**The remaining 16.7% cannot be reached that way: vectors stored inside
`memory_*` item bodies** (90.6% of all `memory_*` bytes are vector). Those bytes
are inside rows the page *does* render, and no range read can exclude part of a
row.

A consumer-side sidecar does not fix it either — that experiment has been run.
Outputs moved their vectors into `output_embeddings_*` and those rows landed in
the **same partition**, still costing 678 RCU on every whole-partition dump.
**Relocating bytes within a partition does not reduce what a partition read
costs** — the same insight as the 1 MB-ceiling argument above, arriving from the
cost side rather than the limit side.

So the scheme must also give a list **a way to carry large per-item payload out
of band**, so bulk and range reads over item bodies do not pay for it. Whether
that is a separate partition per list, a payload-carrying row class excluded by
key shape, or a separate table, is the §1 design decision — this constrains it
rather than adding a mechanism. The consumer's need is real but not blocked:
scoped bulk reads already took it from 1,361 RCU to 685.

## A fourth requirement: items larger than one row, as a layout concern

Filed 2026-10-18 by the Emm AI project (`actingweb_mcp`, read-only HTML
output documents plan, Decision D2) and triaged 2026-10-26
(`thoughts/research/2026-10-26-inbound-triage-factory-squat-list-item-size-spa-prompt.md`):
a list item is one row, DynamoDB caps a row at 400 KB, and the consumer has
no way to store a longer document body. Its five constraints: atomic or
generation-stamped commit with the compare-and-swap guard still meaning "the
item changed since I read it"; cheap first-row reads for lists and previews;
delete and rank moves cascade with no orphan rows; one item stays one item
for subscription diffs and the `/properties` handlers; a DynamoDB test path.

The part a minor could deliver is in place
(`thoughts/plans/2026-10-30-spanned-list-items.md`): a v2 item over the span
threshold keeps a small envelope head in the list's own range and stores its
gen-stamped body rows in a **derived side partition**, `{actor_id}$aux`
(`list:{name}-$span-{gen}-p{NNNN}`), which no per-actor read touches. That is
the out-of-band payload answer for spanned items: their bodies are in no
dump or range read of the actor's partition. What this scheme still owes:
the partition-wide 1 MB Query page ceiling (plain properties plus every head
and unspanned item stay in one partition), out-of-band payload for items
*under* the span threshold (the `memory_*` vectors above are inside ordinary
rows), and the plain-property layout. A spanned item's diff carries a
reference, not the value, because a `SubscriptionDiff` row has the same row
cap.

## A third requirement: an attribute key delimiter that cannot collide

The attribute composite key `bucket + ":" + name` can collide, because both
halves may contain `:`. Both backends now attribute a colliding row to the last
writer and compare `bucket` exactly on every read and delete, which is the most
that can be done without a key change. Since 4.0 every attribute write is
conditioned on its bucket (`AttributeKeyCollision`), so a colliding write
fails instead of replacing another bucket's row
(`thoughts/plans/2026-11-13-attribute-list-v2-port.md`); the two names still
cannot both exist. The real fix is a delimiter that cannot appear in either
half — a key-layout change with a migration, so it belongs here alongside the
`prop#`/`list#` prefixes. Attribute lists now use the property list rows
(`list:<name>-meta`, `list:<name>-#<rank>`, a `<bucket>$aux` side bucket), so
the prefix scheme covers both.

## Design (2026-11-29)

Written for Phase 1 of
`thoughts/plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md`
(AC-16), against the tree at `f7b32ff` (`v4.0.0rc4`). Nothing here is
built. Paths are under `actingweb/`; `ddb/` is `db/dynamodb/`, `pg/` is
`db/postgresql/`. That plan's Phase 3 is not built either: what is said
about `span.head` and `head_fields` rests on the plan's text.

### Requirement 1: list format 3, items in the side partition

The 1 MB limit belongs to one Query response, not to a partition: a 2 MB
list takes two pages wherever it lives. A scheme can only stop a read
paying for rows it does not want. Plain-property reads already skip list
rows (two range queries, `ddb/property.py:860-886`), so **plain properties
get no `prop#` prefix**. The read that pays is the whole-partition dump
(`ddb/property.py:897-917`), used by `list_all()` (names only),
`list_all_with_rows()` and `GET /properties` (`property.py:101`, `:151`;
`handlers/properties.py:1273`). That is what the trigger measures.

**Layout.** The meta row stays at `list:{name}-meta` in the actor's
partition, with `format: 3`. Item rows (heads and unspanned items, the
same bytes and ranks as format 2) live in `{actor_id}$aux`, named
`list:{name}-$item-{rank}`. Body and key rows stay where they are
(`property_list_span.py:27-32`). `$item-`, `$key-` and `$span-` are three
contiguous ranges per list, so a head read returns no body byte.

**Separate partition key or separate table: neither; the existing side
partition.** The deciding fact is what a 4.0.0 process removes directly.
Actor deletion sweeps the actor's partition and every `list:` row under
`{actor_id}$aux`, nothing else (`property.py:470-516`); trust revocation
removes a bucket and `{bucket}$aux` (`attribute.py:736-752`). Rows under a
new partition key or in a new table would silently outlive an actor that a
4.0.0 process deletes, and they are user data. A new table also needs
provisioning in every deployment and makes no read cheaper.

**Costs.** A bulk read of many format 3 lists is one range Query per list
(concurrent), not one dump: a prefix read across lists in `$aux` would
return body bytes. So conversion is per list, for large lists, never a
default. A format 3 row name is five bytes longer and its partition key
four, inside the 19 KB headroom of the default threshold
(`property_list_span.py:43-49`).

**Lookup table.** Untouched: lookup rows exist only for configured plain
names, never `list:` rows (`ddb/property.py:114-125`), and the transaction
that writes a property with its lookup row (`ddb/property.py:393-455`)
involves no list row.

**Attribute lists.** On DynamoDB all of an actor's buckets share one hash
key and `{bucket}$aux` is a key prefix, not a partition
(`ddb/attribute.py:76-77`; `attribute_list.py:153-166`). Format 3 there
only takes item rows out of `get_bucket()` (`ddb/attribute.py:227-231`).
The list core is shared, so the format exists for both stores; no case to
convert an attribute list is known.

**PostgreSQL, argued by itself.** No page limit: the dump is one `SELECT`
(`pg/property.py:932-944`). No row cap, so nothing spans by default
(`pg/property.py:61`; `property_list_span.py:77-87`). Format 3 works there
because the list core implements it, with no Alembic revision (same
table and columns), but nothing asks for a conversion. PostgreSQL needs
one thing from this todo: the delimiter.

### Requirement 2: payload out of band under the span threshold

In order of cost; the first three need nothing new in the stored format.
(1) A lower `span_threshold` with `resolve=False`, in 4.0.0
(`property_list_span.py:90-107`; `list_core.py:151-155`). (2) Declared
head fields, up to 4,096 bytes (the plan's Phase 3). (3) A threshold per
list, a writer's setting: a reader decides by the envelope, never by size
(`property_list_span.py:279-343`). (4) A per-field split (the vector out,
the text in), only if rendered fields exceed what a head may carry: the
envelope names the split in `need` and the parts are side rows
`list:{name}-$part-...`. A 4.0.0 process refuses such an item and keeps
it (PLS-3).

### Requirement 3, examined first: the attribute key delimiter

**The code.** Both backends build `bucket + ":" + name`
(`ddb/attribute.py:371`, also `:261`, `:347`, `:484`, `:564`, `:726`;
`pg/attribute.py:320`, `:429`, `:462`) as the row key: the range key on
DynamoDB (`ddb/attribute.py:77`), half the primary key on PostgreSQL
(`pg/schema.py:219`).

**A collision.** Bucket `remote:abc` with name `x`, and bucket `remote`
with name `abc:x`, both give `remote:abc:x` (`ddb/attribute.py:215-217`).
In general the pair with the longer bucket has `:` in its bucket and the
other has `:` in its name. In 4.0.0 the second write raises
`AttributeKeyCollision` (`ddb/attribute.py:381-386`;
`pg/attribute.py:487-513`) and reads compare `bucket` exactly
(`ddb/attribute.py:232`; `pg/attribute.py:333`): it fails closed, and the
two pairs cannot both exist. Nothing validates `:` in either half; the
`_` prefix of the library's buckets is a convention
(`constants.py:115-122`).

**Does the fix need a stored-format change in 4.0.0? No.** Every row
stores `bucket` and `name` as separate fields (`ddb/attribute.py:78-79`;
`pg/schema.py:250-251`), so a later release can derive any new key from
the row alone. Three fixes against the release rule
(`CONTRIBUTING.rst:186-204`):

| Fix | A 4.0.0 process afterwards | Release |
| --- | --- | --- |
| PostgreSQL: primary key `(id, bucket, name)`, one Alembic revision; `bucket_name` stays a column | reads, conditional updates and deletes work (they filter by `WHERE`, `pg/attribute.py:572`, `:659`); every insert and upsert fails loudly, `ON CONFLICT (id, bucket_name)` has no constraint left (`:487`, `:728`, `:921`, `:1051`) | minor: an operator's step, refused at start-up until run, as revision `a7b8c9d0e1f2` is (`pg/attribute.py:31-70`) |
| DynamoDB: escape `:` and `%` in the bucket half. Only buckets containing either are re-keyed: `remote:{peer}` (`remote_storage.py:123-134`) and an application's own; the library's `_...` buckets keep their keys. An operator switches modes (old keys; read both, write new; new only) around a row-by-row converter | lists there are refused if the converter leaves each meta row at its old key with a newer `format`; **a plain attribute in a re-keyed bucket reads as absent, with no error** | minor: unreadable only after an operator's step |
| Refuse `:` in bucket names | no key changes | major only: it refuses input an unchanged application sends |

The DynamoDB row is the one place where 4.0.0 gives a later release
nothing to hold on to: lists have `format`, items have `need`, side rows
have a naming rule, plain attributes have none, and `check_ready()` has no
gate a later layout could trip (`interface/app.py:1787-1838`). Waiting for
a major would not change this: a major lifts the release rule, not what a
running 4.0.0 process reads. So the verdict is **minor, by an operator's
step, on both backends**, with the silent read on DynamoDB as named
residue that only the operator's sequence (no 4.0.0 process left before
the switch) covers. Only a change in 4.0.0 could turn that read into a
refusal: the DynamoDB reads that skip a row another bucket owns
(`ddb/attribute.py`) would raise on a reserved owner. The design does not
ask for it: a collision is rare and loud today, the fix has no trigger of
its own, and the check would sit on every token and session read.

### Requirement 4: items larger than one row

Done for list items in 4.0 by spanning. This design moves no body row and
creates no body generation: conversion copies heads only, and a head names
its bodies by list name and generation (`property_list_span.py:484-493`),
which do not change. A plain property is still one row.

### Major or minor, per requirement

| Requirement | A minor can carry | Only a major can |
| --- | --- | --- |
| 1 ceiling | format 3 by an explicit per-list conversion (as `migrate_to_v2()`, `property_list.py:1746-1787`) or an opt-in setting | make format 3 the default for new lists, or convert on first write |
| 2 out of band | a per-list threshold; a per-field split on declaration | apply a split to an unchanged application |
| 3 delimiter | both backends, by an operator's step | restrict input instead of re-keying |
| 4 larger than a row | nothing owed for list items | - |

The conversion **is** an operator's step for lists, tested rather than
assumed: each step below is run per list by a command, and a 4.0.0 process
refuses the result.

### The conversion (format 2 to 3) and its crash matrix

A v1 list goes to v2 first. Steps, each resumable:

1. **Freeze.** Compare-and-swap the meta row (`db/protocols.py:588`) to
   `format: 3` with a `converting` member. 4.0.0 refuses the list from
   here; this release reads it from the old range and refuses writes with
   a retryable error.
2. **Settle, then copy** every head to `$aux`, same rank, same bytes. The
   source is frozen and never written.
3. **Verify** with strongly consistent reads that both ranges hold the
   same `(rank, bytes)` pairs; repeat from 2 until two reads agree.
4. **Mark.** Put one head into the old range, at a valid rank after the
   last item (other names are dropped by readers, `list_core.py:1377`),
   whose envelope carries `need: ["layout3"]`.
5. **Flip.** Compare-and-swap the meta row to plain `format: 3`.
6. **Retire** the old rows: a separate, later operator's step, never part
   of the conversion. The marker stays.

| Crash after | State | Re-run |
| --- | --- | --- |
| 1 | readable from the old range, read-only | resumes; an abort removes the marker, then swaps back to `format: 2` |
| 2, 3 | staged rows no reader of any version looks at | deletes staged rows the source lacks, copies again |
| 4 | as 3; this release skips the marker | resumes |
| 5 | live on format 3; old rows are residue | reported as foreign rows; step 6 |
| 6, part-way | as 5 | deletes are idempotent |

### Why this does not repeat the two designs that died

The post-mortem is `thoughts/todo/whole-list-rewrite-atomicity.md` (a
todo; no research file has that name) and "Designs cut" in
`thoughts/plans/2026-08-15-property-list-metadata-integrity.md`, which
holds no finding the todo lacks. This design is a staged copy with a
metadata flip, the shape that died, so each finding is taken by name.

- **The journal.** A rewrite in place overwrote its own sources, so a
  resume needed an exact cursor, and "new" ranks were guessed from their
  value. Here sources and targets are disjoint key ranges, the source is
  frozen, the target is a pure function of it, and old from new is told
  by location.
- **Stage-and-flip 1** (a list resting on a scratch marker another
  migration never wrote). No alternating namespace: location follows
  `format`, the field every commit writes and every mutator re-reads
  (`list_core.py:701-747`, `:3736`, `:3785`). A `$item-` row in `$aux`
  cannot be read as a format 2 item, which is a `-#` row in the actor's
  partition (`list_core.py:1279-1288`).
- **Stage-and-flip 2, the paginated dump.** The rule reads "no scheme that
  stores which namespace is live in the item partition", and `format`
  does sit in the partition a dump pages through. The failure behind the
  rule does not arise: a format 3 list's items are never taken from the
  dump, they are read from `$aux` after the meta row was seen; and a
  reader that saw `format: 2` read the old rows before the meta row (`-#`
  sorts before `-meta`), while old rows are removed only after the flip.
  Step 6 is separate for the same reason: no reader may have the old
  range removed under it.
- **Stage-and-flip 3, cached meta.** A retained 4.0.0 instance reads
  through its cache (`list_core.py:1430-1431`, `:658-661`). From step 4 a
  whole-list read (`to_list`, `slice`, iteration; `:1352-1380`,
  `:3272-3289`) meets the marker and raises
  (`property_list_span.py:299-302`). The marker also protects the bodies:
  a stale instance's span sweep removes nothing from a list holding a
  `need` head (`list_core.py:4690-4711`) and its `compact()` raises
  (`:4538-4545`); without it the sweep would find no head after step 6
  and delete every body older than an hour. Hence 4 before 5.
- **Constraints.** No transaction over items (the 100-action cap); no
  stored length; the swap is used for the two meta writes only.

**Residue.** (a) A 4.0.0 writer that dispatched just before step 1 lands
its row in the old range, then gets `ListItemNewerFormatError` from its
metadata touch (`list_core.py:1646-1650` to `:1548`; the touch swallows
only `DbError` and `RuntimeError`, `:2177-2180`, and this is neither,
`:246`); steps 2 and 3 pick the row up, or it is reported as a foreign
row. (b) A retained 4.0.0 instance holding meta from before the
conversion: `len()` parses no head and is one too high after step 4
(`:2046-2049`), and a positional read parses only the head it addresses
(`:2051-2086`), so `lst[i]` returns the frozen item until step 6. Both are
wrong, silent and limited to such an instance.

### What a 4.0.0 process sees (mixed fleets, rolling deploys)

A rolling deploy to the release that implements this changes nothing
until an operator converts a list.

| A later release has | A 4.0.0 process |
| --- | --- |
| converted a list to format 3 | refuses every operation on it, `delete()` and `clear()` included (`list_core.py:1496-1510`, `:1483`, `:1548`, `:3159`); a dump fails for that list only (`:1942-1947`); 409 and a marker in the listing (PLS-3) |
| a format 3 list, and 4.0.0 deletes the actor or revokes the trust | every row removed, `$item-` rows included (`property.py:495-516`; `attribute.py:736-752`; `ddb/attribute.py:1060-1069`) |
| stored an item with a `need` | cannot read, write or move it; a whole-list read fails; its sweeps leave side rows of a kind they do not know (`list_core.py:880-887`) |
| lowered a list's threshold | reads every item; writes with its own threshold (every writer needs the same limits, as today) |

### Verdict table: the 4.0.0 stored-format rules against this design

| Rule | Verdict | Reason and evidence |
| --- | --- | --- |
| The envelope's `need` | holds with note | Used for the per-field split and for the marker head. Checked first, before any other field (`property_list_span.py:297-302`); names fit `[a-z0-9_-]{1,32}` (`:170`). Note: the marker is load-bearing and is written before the flip. |
| A list's `format` | holds with note | Format 3 is refused wherever a meta row is read (`list_core.py:1483`, `:1548`, `:1943`). Note: a retained instance does not re-read it for reads; hence the marker, and old rows kept until step 6. |
| Side rows named `list:{name}-$<kind>-...` | holds | `$item-` and `$part-` follow it: reaped with the actor by the `list:` prefix (`property.py:495`), left by sweeps that match only `$span-` and `$key-` shapes (`list_core.py:880-887`), reported when the list has no meta row (`maintenance/verify_property_lists.py:512-541`). |
| PLS-D1 | holds | The design changes nothing 4.0.0 reads or writes. |
| PLS-D2, as the plan restates it | holds with note | Layout raises `format`, item storage names `need`. Note: 4.0.0 carries unknown top-level envelope fields across a rewrite (`property_list_span.py:335`; `list_core.py:978-982`) and drops unknown `span` members (`:388-391`), so the split needs `need` wherever it is recorded. |
| PLS-D3 | holds with note | Holds because the design stays in `$aux`; a new partition key or table would not be reaped by 4.0.0. A constraint on the scheme, not on 4.0.0. |
| PLS-D4 | holds | The refusal keeps a 4.0.0 `delete()` or `clear()`, which knows only `-#` rows, off a converted list; direct removals reach `$aux`. |
| `span.head`: format | holds | Heads are copied byte for byte: no declaration needed, fields kept, `_copy_span_head` (`list_core.py:4660-4684`) not used. rc1 to rc4 read four `span` members (`property_list_span.py:310-332`) and rebuild `span` on a body write (`:388-391`). The read bounds (4,096 bytes, 32 names, scalars; plan AC-45) are frozen in the reader: a later, larger head reads on 4.0.0 as no head fields, never a wrong value. Rests on the plan. |
| `span.head`: byte budget | holds with note | Below. Head fields bring the two-page trigger forward by up to 5 times at the default bound and 17 times at the maximum; format 3 moves heads out of the plain-property partition, per converted list. |
| Handle contract (`UNRESOLVED`, `head_fields`, "unspanned means the whole item is in the slot") | holds with note | Conversion keeps rank and raw value, the two things a handle pins (`list_core.py:410-416`); a handle is single-use (`:396-403`). Note: a per-field split must present its item as `UNRESOLVED` with the in-row fields in `head_fields`, never a partial item in the slot. |

No row is "must change".

**The byte budget.** Assumed: a 32-character actor id, a list name of 16
to 30 characters, a rank of 2 to 6, three attribute names
(`ddb/property.py:55-57`), a page of 1,048,576 bytes (5% fewer rows at
10^6). A spanned head's envelope is 174 bytes today, 290 with a key and a
writer token (measured with `wrap()`, `property_list_span.py:365-394`; the
token length is assumed).

| Head | Row, bytes | Heads per page | Heads in two pages |
| --- | --- | --- | --- |
| today | 242 to 260 (keyed: about 370) | 4,000 to 4,300 (keyed: about 2,800) | about 8,000 |
| with 1,024 bytes of fields | about 1,280 | about 815 | about 1,630 |
| with 4,096 bytes of fields | about 4,350 | about 240 | about 480 |
| with about 600 bytes (the consumer's estimate, plan finding 23) | about 850 | about 1,230 | about 2,460 |

With the default threshold, unspanned items reach the trigger first (one
weighs as much as 300 full default heads); heads reach it for an
application that lowers the threshold and declares fields. The trigger's
wording stands: head fields count toward "list heads".

**Undecided until the trigger fires:** which lists to convert, and
whether a reader of many format 3 lists needs a batched read; whether one
`$aux` partition key per actor needs spreading (the table declares no
index, `ddb/property.py:23-57`); the settle interval of step 2 and what
gates step 6; whether the per-field split is needed at all; when DynamoDB's
delimiter fix is worth its cutover; the way back (3 to 2), not designed;
whether any attribute list is ever converted.

**Unverified:** the in-flight writer's path through `_save_metadata()`
under a format change (argued from the code, not run); that PostgreSQL
rejects `ON CONFLICT` with no matching constraint (documented behaviour,
not run); that every attribute write path refuses an empty bucket (seen at
`ddb/attribute.py:339` only); how DynamoDB spreads one hot partition key;
the attribute list's row-key overhead against the longer `$item-` name
(`attribute_list.py:144`); the consumer's item counts and field sizes;
`span.head`, its bounds and `head_fields` (from the plan, not from code).

### Outcome for 4.0.0

**(a) The scheme fits a minor on the 4.0.0 rules; nothing more in
4.0.0.** Every row the design moves for lists is covered by a refusal
4.0.0 already has: `format` for a list, `need` for an item, the `list:`
prefix under `$aux` for side rows. The conversion is an operator's step
per list, plain properties are left alone, and Phase 3's `span.head` is
carried unchanged and unread. The delimiter fix needs no change to what
4.0.0 stores and is an operator's step on both backends; its one silent
case, a plain attribute in a re-keyed DynamoDB bucket read by a 4.0.0
process, is named above and accepted as residue of that later step.

### Outside-voice review (2026-11-29)

Reviewed by Codex (`gpt-5.6-sol`, read-only) and a fresh-context Claude
against `f7b32ff`. Dispositions; the findings that bind the later minor
are requirements on it, not on 4.0.0.

| # | Finding | Disposition |
| --- | --- | --- |
| 1 | Body generations and key rows are shared by source and copy: a 4.0.0 `setitem`/`delitem` dispatched before the freeze runs `_cascade(old_raw)` (`list_core.py:2243-2245`, `:2273-2277`, `:925-933`) and can delete what a copied head names after step 3 | Binds the minor: step 3 also checks every body generation and key row a copied head names, after a settle longer than the longest 4.0.0 mutation; crash-matrix row "in-flight positional write lands after verify" |
| 2 | The DynamoDB re-key residue is three residues, not one: read as absent, `delete_bucket` (`ddb/attribute.py:897-909`) leaves re-keyed `remote:{peer}` rows after trust teardown, and a 4.0.0 `set_attr` (`:375-386`) lands at the vacated key | Accepted as the stronger statement; precondition is "no 4.0.0 process before the first new-key write"; rollback to 4.0.0 is not covered by any operator sequence. See finding 3 |
| 3 | A store-layout floor marker in `check_ready()` (one point read of `READINESS_STORE`/`READINESS_BUCKET`, the pattern of `_check_email_as_creator_ready`, `interface/app.py:2024`) can only be added in 4.0.0, and turns every silent case into a start-up refusal for a 4.0.0 process started after a later operator step, including rollback and PostgreSQL after the key revision | Owner decision pending: outcome (b) |
| 4 | One PostgreSQL revision leaves a window with no working attribute writes | Binds the minor: two revisions (add a unique index on `(id, bucket, name)` and use it; drop the old key after 4.0.0 is retired) |
| 5 | Cached-meta residue: a retained 4.0.0 `ListProperty` reads through cached meta (`list_core.py:658-661`, `:2046-2049`, `:2097-2098`), wrong and silent for as long as it lives, also after step 6 | Owner decision pending: 4.0.0 re-reads meta in `__getitem__`, or the minor replaces every old head with a `need` marker at step 4 |
| 6 | "Returns the frozen item" is wrong for a spanned item once the new release cascades its generation: it raises | Text correction: that case is loud |
| 7 | AC-26's "no read at all" must be scoped to lists whose heads are in `rows` | Folded into the plan's AC-26 |
| 8 | Escaping `:` as `%3A` lengthens sort keys past `_SORT_KEY_BYTES = 1024` (`remote_storage.py:117-118`) | Binds the minor: the converter reports oversize keys; added to Unverified |
| 9 | A 4.0.0 append dispatched before the freeze can land after the marker (`list_core.py:1330-1335`, `:2434-2443`); it gets `ListItemNewerFormatError`, but a row copied before the error is in the list and a retry duplicates it | Binds the minor: same settle and reconcile as finding 1 |
| 10 | `prime_from_rows`/`sizes_from_rows`/`to_list_from_rows` (`list_core.py:1891-1958`) assume heads are in the dump | Binds the minor: a per-format head fetch; 4.0.0 docstrings scoped (finding 7) |
| 11 | Simpler: keep `-#{rank}` names, only move them to `$aux` | Rejected: PLS-D3; 4.0.0's verify skips names without `-$` (`maintenance/verify_property_lists.py:526`), so orphans would go unreported |
| 12 | The delimiter residue is a policy choice, not forced by the release rule | Answered by finding 3 |

**Outcome, revised (owner, 2026-11-29): (b).** Finding 3 is adopted:
4.0.0 carries the store-layout check (plan AC-51), and every later
re-layout (the attribute re-key on either backend, list format 3) sets the
marker in its operator step before its first new-layout write. With it,
findings 2 and 4's silent windows close for any 4.0.0 process started
after that step; a 4.0.0 process already running is still covered only by
the operator retiring it. Finding 5 is open, with the consumer's feedback
asked for; the default is the minor-side fix. The list format otherwise
fits a minor as written above.

### Decisions (owner, 2026-11-29)

Taken on the consumer's measurements (its Claude session, read-only, at
the owner's request):

| Measurement | Value | Source |
| --- | --- | --- |
| Busiest actor's partition | about 15.4 MB, 15 Query pages, about 1,900 RCU per whole read; its `$aux` partition empty | production DynamoDB, `Select=COUNT` |
| Whole table | 27 MB, so no other partition over about 11.6 MB | `describe-table` |
| Growth of that actor | 1.2 to 1.7 MB a month | local copy |
| Where the bytes are (12.9 MB copy) | outputs 4.3 MB, document embeddings 4.3 MB, memories 2.6 MB (vectors about 13.8 KB of each item), audit lists 1.5 MB; about 9 MB once outputs span | local copy |
| Whole-partition reads | about 30 to 40 a day, almost all on that actor; the only one a user waits on is memory search (about 15 a weekday, p50 1.8 s, p95 2.2 s), which needs only the memory lists and their vectors | production logs, 30 days |
| Other whole reads | outputs pages and the power-user page, a few a day, p50 0.4 to 0.6 s | production logs |
| Cost | about $0.01 a day: latency, not money | consumer's estimate |
| `:` in attribute names | everywhere: the library's `_internal`, `_trust_permissions`, `_callback_state`, `_peer_*`, and the consumer's own buckets | local copies |

1. **List format 3: not planned.** It makes whole-partition reads and name
   listings cheap, not one list's read; the read that matters needs every
   memory item with its vector, and a prefix read on 4.0.0 already limits
   it to those lists. Building it in 4.0.0 would not save a migration:
   every format 2 list needs the conversion either way. The design above
   stays, with the outside-voice findings as requirements on whichever
   release builds it, under the restated trigger.
2. **The attribute key delimiter: left as is.** A collision fails loudly
   today and no case is known; refusing `:` in names is ruled out by the
   data; a later minor re-keys by an operator's step only if a real
   collision appears.
3. **Payload out of band: nothing in 4.0.0.** Spanning memory items would
   not help search, which needs the vectors; head fields and
   `resolve=False` cover the listing paths.
4. **The store-layout guard stays in 4.0.0** (plan AC-51): one read per
   start, and only 4.0.0 can add it.
