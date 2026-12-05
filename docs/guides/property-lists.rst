===============
Property Lists
===============

Why
---

Use property lists for ordered collections that can grow beyond DynamoDB’s 400KB item limit. Items are stored individually with list metadata for scalable operations.

Basics
------

.. code-block:: python

   notes = actor.property_lists.notes
   notes.append("First note")
   notes.append({"title": "Meeting", "content": "Team sync"})
   first = notes[0]
   count = len(notes)  # see "Storage Format" below -- not free under v2
   for item in notes:
       print(item)
   all_items = notes.to_list()

Metadata
--------

.. code-block:: python

   notes.set_description("Personal notes")
   notes.set_explanation("User‑generated notes and reminders")
   desc = notes.get_description()
   expl = notes.get_explanation()

Common Operations
-----------------

- ``append(item)``
- ``insert(index, item)``
- ``pop(index=-1)``
- ``remove(value)``
- ``clear()``
- ``delete()`` (delete entire list)
- ``slice(start, end)`` (reads the whole list, then slices it; use
  ``page()`` for a bounded read)
- ``page(limit, before=, after=)`` (a bounded read: see `Reading a page`_)
- ``index(value, start=0, stop=None)``
- ``count(value)``

Use Cases
---------

.. code-block:: python

   # Blog posts
   blog_posts = actor.property_lists.blog_posts
   blog_posts.append({"title": "Getting Started", "tags": ["tutorial"]})

   # Webhooks
   webhooks = actor.property_lists.webhook_endpoints
   webhooks.append({"url": "https://api.example.com/webhook", "events": ["property_change"]})

   # Activity log
   activity = actor.property_lists.activity_log
   activity.append({"timestamp": "2024-01-15T14:30:00Z", "action": "property_updated"})

When to Use
-----------

- Regular properties: small key–value data, under ~50KB
- Property lists: growing collections, list ops, complex items, or large datasets
- Attribute lists (below): the same, for data no peer may read or subscribe to

Attribute Lists
---------------

``actor.attribute_lists(bucket)`` (4.0) returns an ``AttributeListStore``
over one of the actor's attribute buckets. Its lists, from ``.get(name)``
or attribute access, are ``ListAttribute`` instances with the
``ListProperty`` interface: the list operations above, handles,
``append_once()``, spanned items, ``verify()`` and ``compact()``.

.. code-block:: python

   drafts = actor.attribute_lists("app_state").get("drafts")
   drafts.append({"id": 1, "text": "not shared"})
   drafts.set_description("Unsent drafts")
   for item in drafts:
       print(item)

   store = actor.attribute_lists("app_state")
   store.exists("drafts")   # True
   store.list_all()         # ["drafts"]

As on ``actor.property_lists``, ``list_all()``, ``list_all_with_rows()`` and
``list_prefix_with_rows()`` raise ``DbError`` on a store fault rather than
answering an empty result (``list_all()`` accepts ``strict=`` and ignores
it).

Choose by who may see the data:

- A **property list** is served under ``/properties``, governed by grants,
  and its changes reach subscribers as list diffs.
- An **attribute list** is private to the actor: no route serves it, no
  grant reaches it, and it registers no diffs, so a peer cannot subscribe to
  it. Use it for application state, caches and queues. Names are per
  bucket: creating a list where an attribute of the same name exists in
  that bucket raises ``ListNameTakenError`` (a ``ValueError``), as a
  property list does beside a property.

Both use one format (``actingweb.list_core.ListCore``): an attribute list is
stored as ``list:<name>-meta`` and one ``list:<name>-#<rank>`` row per item
in its bucket, with an item over the span threshold in the side bucket
``<bucket>$aux``. ``get_metadata()["length"]`` is advisory, as for a v2
property list. An attribute list written before 4.0 (``list:<name>:meta``,
``list:<name>:<i>``) is read in place and converted on its first change; a
pre-4.0 process reads a converted list as empty (see
:doc:`../migration/v4.0`, "Attribute lists and list diffs"). A list holding
rows of both layouts raises ``ListLayoutConflictError`` on every access until
it is resolved (see :doc:`troubleshooting`). The replicas of peers' lists in
``remote:<peer_id>`` use the same layout (:doc:`subscriptions`).

Namespace Collision Detection
------------------------------

Property names and list property names share the same namespace. Attempting to create a property when a list with the same name exists, or vice versa, will raise ``ListNameTakenError`` (from ``actingweb.list_core``, a ``ValueError``; over HTTP a 409, see "Name collisions over HTTP" below):

.. code-block:: python

   # This will raise ListNameTakenError if a list named 'notes' already exists
   actor.properties.notes = "some value"

   # This will raise ListNameTakenError if a property named 'tags' already exists
   tags = actor.property_lists.tags
   tags.append("python")

To resolve collisions:

- Delete the existing property/list first, or
- Use a different name for the new property/list

Migration Example
-----------------

.. code-block:: python

   # Old: large JSON array (risk hitting 400KB limit)
   actor.properties.user_notes = ["Note 1", "Note 2"]

   # New: scalable list
   notes = actor.property_lists.user_notes
   for n in ["Note 1", "Note 2"]:
       notes.append(n)

Storage Format (v1 / v2)
-------------------------

List properties have two internal storage formats. Both are fully
supported, and which one a given list uses does not change any REST
response or any value the API returns.

It is not entirely invisible in one respect: **reading items one at a time
by index costs more under v2, and the cost is per item, not a fixed
factor**. ``lst[i]`` re-derives the position from the list's key ordering
before resolving it, because a cached ordering can be stale and resolving
against a stale one returns the wrong item, and that re-derivation is a
**whole-list range query** -- the same query ``to_list()`` issues to read
every item. So a ``for i in range(len(lst)): lst[i]`` loop over an
*n*-item v2 list issues *n* whole-list queries -- O(n) total capacity for
the loop, not "two queries per item" -- where the same loop under v1 costs
one point read per item. On a 2026-08-19 production incident this made a
10-item delete cost roughly 1.19M RCU. Use ``to_list()``,
``to_indexed_list()`` or plain iteration instead -- each is a **single**
query for the whole list regardless of length, in both formats, and
``to_indexed_list()`` returns the ``(index, item)`` pairs such a loop is
usually after.

``append()``/``extend()`` do **not** share that shape: as of 3.14, each
reads only the list's current LAST rank (one item's read capacity, via
``get_last_in_range``) rather than the whole ordering -- a fixed cost
regardless of list length. Before 3.14, append() *did* re-read the whole
key ordering before writing, matching the positional-read cost above;
this is the one exception the "positional access costs the whole list"
rule used to have no exception for. ``extend()`` of *n* items pays that
one read ONCE for the whole batch, not once per item.

- **v1** (dense integers): items stored as ``list:{name}-{index}``, with
  an authoritative ``length`` in metadata. Every list created before this
  format existed.
- **v2** (fractional rank keys): items stored as ``list:{name}-#{rank}``,
  where position is derived from sorting the rank keys -- there is no
  separate stored length to disagree with, so the corruption class
  ``verify()``/``compact()`` exist to repair (holes and orphans from an
  interrupted delete/insert) cannot occur. Every **new** list is created
  in this format.

New list names may not contain ``#`` (reserved for internal storage
keys); creating one raises ``ValueError`` immediately.

**Counting items without paying for the whole list**

``len(lst)`` is always exact, on both formats -- under v2 it counts the
rank-key range, which is the same whole-list query ``to_list()`` issues.
When you only need an approximate count -- a UI badge, a rough quota
check -- ``lst.get_metadata()["length"]`` avoids that query entirely
under v2, where it is served from ``count_hint``: an item count list
mutations maintain as a side effect, not counted fresh on every call.
(Under v1 the two are identical -- ``length`` has always been an
authoritative stored field there.)

``count_hint`` is **advisory, and the drift bound is a documented
contract**: at any moment, ``|count_hint - len(lst)|`` is at most the
number of mutations currently in flight against the list, plus -- during
a rolling deploy only -- mutations applied by pre-3.14 writers since the
last rank-counting 3.14 mutation, plus one per mutation whose advisory
metadata touch failed (contention that outlasted its retries, or a
backend fault after the item write) since the last rank-counting
mutation. It never accumulates beyond those three terms, and it
self-corrects: the next ``insert()``/``pop()``/``remove()``/``del
lst[i]``/``compact()`` call overwrites the hint with the counted truth
(``append()``/``extend()`` merge stored-plus-delta and never re-count on
their own). A quiesced list whose mutations all landed cleanly reports an
exact hint.

**What a returned mutation guarantees**

- Once a v2 mutator returns, its item write is committed, and a fault in
  the metadata bookkeeping that follows it can neither fail that
  mutation nor be the reason it raised.
- A v2 mutator that raises ``DbError``, ``RuntimeError`` or
  ``ListMetadataContentionError`` did NOT commit its item row. The
  exception is ``append_once()``: any exception after its item write (a
  timeout on that write, a fault on the key row or on deleting a losing
  copy, a span read) may follow an item that committed, and a repeat with
  the same key converges on one item (see `Idempotent appends`_). Two facts
  about the *meta* row go with that: a raise on a list's first mutation
  may still have created the list (a fault on the item write, after the
  meta row was created, leaves an empty, visible list that a retry then
  appends to); and a *return* may, in one rare race (a concurrent
  ``delete()`` landing between the meta-row create and the item write,
  followed by a fault on the touch's recreation write), leave the
  committed item without a meta row -- logged as a WARNING and reported
  by ``verify()``'s ``meta_row_present`` key.
- A ``ValueError`` is not covered by that sentence: an unparsable
  metadata row read on a compare-and-swap retry, or a scalar property
  created under the list's name between dispatch and the touch, raises
  *after* the item write by design -- corruption and name collisions
  stay visible, and the REST handlers map it to 400. The exception is
  ``ListItemTooLargeError``, which is raised before any write (see
  `Items larger than one row`_ below).
- ``extend()``, ``remove_where()`` and ``update_where()`` are batches: a
  raise part-way through means the earlier items landed, exactly as
  today. The exception is an oversized item: ``extend()`` size-checks the
  whole batch first, so ``ListItemTooLargeError`` means nothing landed.
- Deleting or rewriting a spanned item deletes its old body rows after the
  head write committed, best-effort: a failure there logs a WARNING naming
  the list and generation (the only signal) and leaves an orphan for the
  aged sweep, never a broken item.
- None of this makes retrying a *raised* unkeyed ``append()``,
  ``extend()``, ``insert()`` or ``pop()`` safe: a timed-out conditional
  write retried by the SDK can itself report ``False`` for a write that
  actually landed, independent of anything above (see
  ``thoughts/todo/conditional-write-ambiguous-after-sdk-retry.md``). A
  create that must survive a repeat uses ``append_once()`` (see
  `Idempotent appends`_ below), which recognises its own landed write.

A quota check that must never over-admit should trust the hint while
strictly below its limit, and confirm with the exact ``len()`` only once
the hint reaches the limit -- the whole-list read is then paid at the
quota boundary, not on every save::

    def within_quota(lst, limit: int) -> bool:
        hint = lst.get_metadata()["length"]
        if hint < limit:
            return True          # trust the advisory count
        return len(lst) < limit  # at the boundary: pay for the exact count

``verify()`` reports drift beyond what a healthy list should show as
``count_hint_drift`` (informational, not part of ``healthy`` -- expected
drift under concurrent mutation is not corruption), and ``compact()``
always rewrites the hint to the counted truth as part of its rebalance.

``verify()`` also reports ``meta_row_present``: whether the list's meta
row physically exists. It is ``False`` for a never-created list (no meta
row, no items) as well as for an *orphan* -- item rows with no meta row
at all, the state described above, where the list is invisible to
``exists()``/``list_all()`` and is swept as residue by the next
``delete()``/``clear()``/``migrate_to_v2()``. The orphan condition is the
combination ``meta_row_present is False and length > 0``, and unlike
``count_hint_drift`` that combination IS part of ``healthy``:
``healthy`` is ``False`` for an orphan and ``True`` for a never-created
list. Read ``healthy`` (or test both keys) to classify an orphan; do not
treat ``meta_row_present`` alone as the orphan flag. The next mutation
through ``ListProperty``, or ``compact()``, recreates the row and clears
the state.

**Reading with `consistent=False`**

``to_list()``, ``slice()`` and ``to_indexed_list()`` accept a
``consistent`` keyword, default ``True`` -- the default does not change,
so nothing about an existing call changes on upgrade. On DynamoDB, an
eventually consistent range read costs **half** the read capacity of a
strongly consistent one (measured on an 81-row list: 241 RCU -> 120.5
RCU). PostgreSQL accepts and ignores the parameter -- its reads are
consistent by construction.

Whether a stale read is acceptable is an application question, not a
library one, which is why the library does not second-guess the choice:
``consistent=False`` on an instance that just wrote to this list may not
see that write. It is only correct where the caller cannot have just
written the rows it is about to read -- a background report, a
read-mostly cache refresh, a different actor's read of data it did not
just produce::

    recent_notes = actor.property_lists.notes.to_list(consistent=False)

Positional access (``lst[i]``, ``__setitem__``, ``__delitem__``,
``insert()``, ``pop()``, ``remove()``) always reads strongly consistent
and takes no such parameter -- a stale rank feeding a positional write
touches the wrong row, which is a correctness bug, not a cost trade.
``__iter__`` (plain ``for item in lst``) also takes no parameter for the
same reason iteration exists as a convenience over ``to_list()``; use
``to_list(consistent=False)`` directly when the saving matters for a full
scan.

.. note::

   A list created before this restriction existed may legitimately contain
   ``#`` in its name. Such a list keeps working as v1 forever (migration
   refuses it, see below), and the library keeps it isolated from any v2
   list whose name is a prefix of it: a list named ``foo-#bar`` stores rows
   that fall inside the byte range a v2 list named ``foo`` reads, so the
   range read additionally requires a well-formed rank key. Renaming such
   lists is still the cleaner long-term answer, and it is what unblocks
   migrating them.

**Migrating existing v1 lists to v2**

Existing v1 lists keep working indefinitely -- migration is optional and
gradual, never required for a list to keep functioning:

- **Lazy** (**off by default**): set
  ``ACTINGWEB_LAZY_MIGRATION_MAX_LENGTH`` to a positive number and a v1 list
  with at most that many items migrates automatically the next time it's
  mutated (``append``, ``insert``, item assignment, or item deletion). 50 is
  a reasonable value. A failed lazy migration is logged and the mutation
  still succeeds against the v1 storage -- migration never turns an ordinary
  write into a failure.

  It defaults to off because it is a **rollback-safety** control: see the
  danger box below. Leaving it off means the upgrade changes no stored data
  at all, so rolling back stays a pure code rollback. Turn it on once the
  release has been live long enough that rollback is off the table -- or
  skip it and use the bulk script, which is the same operation on a rate
  limiter and at a time you choose.

  This does not make v2 opt-in: **every list created from now on is v2**
  regardless of this setting. Only the conversion of lists that already
  exist is deferred.

  Two further things lazy migration deliberately will **not** do, whenever
  it is enabled:

  - **It never migrates a damaged list.** If ``verify()`` reports the list
    unhealthy, migration is skipped with an operator-actionable warning.
    Migration closes holes in flight, which is correct when an operator
    runs the script and reads its report -- but silently, under an
    ordinary write, it would erase the evidence: the hole disappears, the
    lost item stays lost, duplicate residue becomes indistinguishable from
    real data, and ``verify()`` starts reporting the list healthy. Repair
    is an explicit decision. Run ``compact()`` (or
    ``verify_property_lists.py --repair``), then migrate.
  - **It runs inline, in the request.** One ``append()`` to a 40-item v1
    list performs the whole migration before the append itself -- dozens of
    sequential writes plus two full-partition reads. That is the second
    reason to leave it at ``0`` on Lambda or any latency-sensitive
    deployment, after the rollback hazard below.

  When enabled, the size threshold is checked **at the moment of the
  mutation**, which is not the same as "large lists stay v1 until I run the
  script". A
  ``clear()`` followed by ``extend()`` -- a whole-list rewrite, the shape a
  prune or a re-sync usually takes -- migrates a list of *any* original
  size, because the first ``append()`` inside ``extend()`` sees a list of
  length 0. If you are planning a controlled rollout, that is the case to
  know about; ``ACTINGWEB_LAZY_MIGRATION_MAX_LENGTH=0`` -- the default -- is
  the only setting that makes "no list migrates without me" true.
- **Bulk**: larger or idle lists are migrated with the operator script::

    actingweb-migrate-property-lists              # dry run
    actingweb-migrate-property-lists --migrate

  The script reports lists it refuses to migrate -- names containing ``#``
  (rename first) and lists with holes or orphans (repair first) -- and any
  duplicate-value residue it preserves as-is. The dry run exits ``1`` if
  anything would be refused, so ``0`` means the migration has nothing to
  trip over; treat that as the gate rather than reading the log.
- **Programmatic**: ``actor.property_lists.<name>._list_prop.migrate_to_v2()``
  migrates one list directly. Idempotent -- safe to call again (a no-op
  once the list is already v2) and safe to re-run after an interruption.

.. warning::

   **Migration refuses a damaged list, and this is worth understanding
   rather than working around.** Migrating a list with a hole in it is not
   merely lossy -- it is *unreportably* lossy. The surviving rows are
   renumbered, so afterwards the hole is gone, the list verifies healthy,
   and nothing is left to say an item was ever destroyed. Repair first
   (``actingweb-verify-property-lists --repair``, or ``compact()``), which
   closes the hole while leaving the duplicate evidence intact, and the
   question does not arise.

   ``--migrate-damaged`` (or ``migrate_to_v2(allow_damaged=True)``) exists
   for the operator who has looked at the damage and decided to move on. It
   logs what it is giving up.

   Duplicate residue does **not** block migration, because it survives the
   conversion visibly -- a v2 list's ``verify()`` reports duplicates the
   same way a v1 list's does. Only holes and orphans gate.

.. danger::

   **No list may become v2 until every process that serves it can read v2 --
   and that includes the release you might roll back to.**

   An older process does not error on a v2 list. It reads it as **empty**,
   silently: the metadata row still exists (so the list "exists"), but a v2
   list stores no ``length`` field and a pre-v2 reader takes the absence as
   zero. Worse, a write from that process lands in v1 storage and the list
   **forks** -- two versions, two disjoint views of one list, neither
   reporting anything wrong. ``--downgrade`` cannot reconcile a forked list
   afterwards; it overwrites v1 storage with the v2 content, destroying
   whatever the older process wrote there.

   The dangerous direction is **rollback**, not deployment. A deploy leaves
   at most a brief mixed-version window. A rollback does not: deploy, let
   lazy migration convert lists for hours or days, then roll back for an
   unrelated reason, and *every list that migrated* now reads as empty in
   production. There is no timing to be lucky about, and recovery is
   ``--downgrade`` one list at a time, from a v2-capable checkout, against a
   database being served by the code you just rolled back to.

   Migration forward is automatic, fleet-wide and inline. Recovery back is
   manual and per-list. Size your caution to that asymmetry.

   **This is why ``ACTINGWEB_LAZY_MIGRATION_MAX_LENGTH`` defaults to 0.**
   Out of the box, no existing list changes format, so an upgrade stays a
   pure code change with no data to reconcile if you roll back. Convert
   later, once the release has been live long enough that rollback is off
   the table, as a deliberate rate-limited step via
   ``scripts/migrate_property_lists.py --migrate`` -- or by setting the
   variable to a positive number and letting ordinary writes do it. Either
   way it is your decision and your timing, which is the point.

.. warning::

   There is no supported forward path from v1 to v2 other than migration,
   and downgrading a v2 list back to v1 is an **emergency-only** operation
   (``scripts/migrate_property_lists.py --downgrade ACTOR_ID/list_name``),
   intended for rolling back to a release that predates v2 support. It
   takes no lock against concurrent writes and is not part of the normal
   operational flow -- do not script it into routine tooling.

   **Order matters.** Where lazy migration has been enabled, a downgraded
   list at or under ``ACTINGWEB_LAZY_MIGRATION_MAX_LENGTH`` is, by
   definition, a lazy-migration candidate again -- if the *current*
   application (the one with v2 support) is still running against it, its
   very next mutation (``append``/``insert``/item ``__setitem__``/
   ``__delitem__``) migrates it straight back to v2, silently undoing the
   downgrade. At the default of 0 that particular race is off, but the
   ordering rule is the same either way, because a v2-aware application
   still writes v2 to any list it creates or converts.
   Roll the application back to the pre-v2 release **first**,
   then run ``--downgrade`` against the database from a checkout that
   still has v2 support (the tool itself needs the v2 code to read the
   list it's converting) -- never the other way around.

Finding Items by Value
-----------------------

Most lists are addressed by position (``lst[i]``), but items are often
looked up by an identifying field instead -- the same ``identity_key``
``verify()`` already checks for duplicates::

    task = tasks.find("id", "task-42")           # first match, or None
    matches = tasks.find_all("id", "task-42")     # every match

Both are a single whole-list read (``to_list()``), matched in memory --
the same cost as any hand-written scan loop, just without every consumer
writing one. An item that is not a dict, or that lacks ``identity_key``
entirely, never matches and never raises. Both accept the same
``consistent`` keyword ``to_list()`` does (see above).

**Handles: reading for a later write**

``items_with_handles()`` (v2 lists only -- raises on a v1 list, naming
``migrate_to_v2()``) returns ``[(handle, item), ...]`` for the whole list
in one read::

    for handle, item in tasks.items_with_handles():
        if item.get("status") == "done":
            ...  # a later phase's update_by_handle()/delete_by_handle()
                 # write conditioned on this exact handle

A handle is an opaque, **single-use read receipt** -- not a durable
identifier. It carries the item's rank key and the exact raw stored
string the read returned, and is only valid against the SAME list
instance, within the same request or process that read it. Two things
make it unsafe to persist or transmit:

- **It is not wire-stable across a list "generation".** A rank is unique
  only until the list is emptied: ``delete()`` followed by ``append()``
  starts a brand new rank sequence from the same deterministic starting
  point, so a fresh list's first item gets the identical rank the
  original list's first item had. A handle read before the delete would
  silently address the wrong (new) item after one.
- **It is always read strongly consistent**, regardless of any
  ``consistent=False`` used elsewhere against the same list -- a stale
  handle's conditional write would fail against a row nobody actually
  touched.

**Writing by handle, or by value**

``delete_by_handle(handle)`` and ``update_by_handle(handle, item)`` (v2
lists only) condition a single write on the exact bytes a handle read::

    for handle, item in tasks.items_with_handles():
        if item.get("status") == "done":
            tasks.delete_by_handle(handle)

Both are **single-shot** -- there is no retry loop. A handle pins the
exact stored bytes, so a failed condition (the row changed or vanished
since the read) simply returns ``False``; there is nothing to re-resolve,
and retrying would mean "delete/overwrite whatever is there now" rather
than the item the handle addressed. Check the return value if the answer
matters to the caller.

For the common case of "every item matching a field", ``remove_where()``
and ``update_where()`` wrap the scan-and-mutate loop above, and work on
**both** storage formats::

    removed = tasks.remove_where("status", "archived")
    updated = tasks.update_where("status", "open", {"status": "in_progress"})

    # stop after the first match instead of every match
    tasks.remove_where("id", "task-42", first_only=True)

Through ``actor.property_lists.<name>`` (as above), both return the
number of items actually affected; on the core ``ListProperty`` layer
they instead return the affected items themselves (the removed values /
the pre-update values), which is what the notifying wrapper builds its
per-item subscription diffs from -- ``len()`` of that list is the same
count. Under v2 they are
built on ``items_with_handles()`` plus the handle mutators above -- one
whole-list read, then one conditional write per match, same single-shot
semantics per match (a match lost to a concurrent mutation between the
read and its write is simply not counted, never retried). Under v1 they
fall back to positional access; ``remove_where()`` applies multi-match
deletes in **descending index order** specifically, since deleting
ascending would shift every later match onto the wrong row as each
earlier delete closes a hole.

A multi-match ``remove_where()``/``update_where()`` call against a list
with subscribers registers one diff per affected item -- see
:doc:`subscriptions` for what that means for callback fan-out, and for
the ``old_item`` field ``update_where()``/``update_by_handle()`` diffs
carry.

Reading a page
--------------

``page(limit)`` reads the newest ``limit`` items (1 to 1,000) of a v2 list
without reading the rest, in list order (newest last). The page carries two
markers and two flags:

.. code-block:: python

   page = actor.property_lists.messages.page(20)
   page.items        # the items; page.entries pairs each with its handle
   page.has_older    # True: more items precede this page

   older = actor.property_lists.messages.page(20, before=page.older)
   newer = actor.property_lists.messages.page(20, after=page.newer)

- ``before=page.older`` returns the items before the page's first item.
  ``after=page.newer`` returns the items after its last one, oldest first:
  appends since the page was read.
- ``has_older`` is set on a newest or older page and ``has_newer`` on a
  newer page. A flag the read did not compute is ``None``, meaning
  unknown, not ``False``: test ``is False`` to stop paging. A page can hold
  fewer than ``limit`` items while more remain (an item deleted during the
  read is left out), so test the flags, not the count.
- An empty newer page returns the marker you passed as its ``newer``, so
  a poll loop keeps its position. The newest page of an empty or missing
  list is empty, with a ``newer`` marker for the list's start. Reading it
  creates nothing.
- ``resolve=False`` reads no body rows. A spanned item's slot is then
  ``UNRESOLVED``, as with ``items_with_handles(resolve=False)``.
- ``page()`` is v2 only. A v1 property list raises a ``ValueError`` naming
  ``migrate_to_v2()``. An attribute list still in the old layout raises one
  naming ``convert()``.
- A version listing pages differently (:doc:`version-history`):
  ``versions.…all(limit=, before=)`` is newest first, takes a version id
  for ``before`` and ends with a short page. ``page()`` returns a page
  oldest first, takes markers and ends when a flag is ``False``.

"Newest" means storage order: the end the list's ``append()`` writes to.
``insert()`` places items in the middle, and a newer page from a later
position does not return them.

**Cost.** A page is one range read of at most ``limit + 2`` item heads,
strongly consistent, plus one body read per spanned item when
``resolve=True``. The number of rows read does not grow with the list.
Read capacity follows the bytes of those heads.

**What a marker is.** A marker (``m1.`` followed by base64) is a position
in one list: send it to a client and accept it back. It is not a rank and
not a handle. It is bound to the list kind, the actor, the bucket (for an
attribute list) and the list name. A marker issued for any other list, or
one that is malformed or over 600 characters, raises ``ListMarkerError`` (a
``ValueError``, with ``reason`` ``"malformed"`` or ``"foreign"`` and a
fixed message) before anything is read. Answer it with a 400. The marker
carries the marked item's SHA-256, so treat it as confidential as the item
itself. The binding guards against mistakes, not forgery. A rank edited
inside a marker is a position in the same list, not an error.

**What a marker does not notice:**

- An item inserted into a range a page has already read is not returned
  on later pages in that direction.
- When the marked newest item is deleted and an *identical* item appended
  in its place, a newer page does not return it. A different item there is
  returned. Dedupe by your own item id.
- An item updated in place at the marked position is returned again by a
  newer page.
- Newer pages show appends only. Edits and deletes of items already shown
  need the visible window read again.
- Anything that moves or resets ranks makes old markers page by the old
  positions without noticing. That includes ``compact()`` (run by the
  application, by a peer with ``write``, or by an operator's
  ``--repair``), ``clear()``, ``delete()`` followed by re-creation, and a
  replica's baseline rebuild. Drop your markers after one.

A recipe, for a message thread kept as an attribute list:

.. code-block:: python

   from actingweb import ListMarkerError

   thread = actor.attribute_lists("messages").get("thread_42")

   def open_thread():
       page = thread.page(30)
       return page.items, page.older, page.newer

   def show_older(marker):
       page = thread.page(30, before=marker)
       return page.items, page.older, page.has_older  # stop when False

   def poll(newer):
       try:
           page = thread.page(50, after=newer)
       except ListMarkerError:
           return 400
       return page.items, page.newer  # keep page.newer across empty polls

   def edit(page, i, new_item):
       handle, _old = page.entries[i]
       return thread.update_by_handle(handle, new_item)  # False: changed since

Reading Many Lists Cheaply
---------------------------

If your code needs the *contents* of several of an actor's lists at once
-- rendering a dashboard, say -- fetching each list separately means one
database read per list. Two methods return the names **and** the raw rows
in one read, so you can fill in each list from data you already have.
The rows never include a spanned item's body (see `Items larger than one
row`_): ``to_list_from_rows()`` pays one extra read per spanned item, and
none with ``resolve=False``.

**All of them**, when you want everything the actor has:

.. code-block:: python

   names, rows = actor.property_lists.list_all_with_rows()
   for name in names:
       lst = getattr(actor.property_lists, name)
       lst.prime_from_rows(rows)          # uses `rows`, no extra read
       items = lst.to_list_from_rows(rows)

**One namespace of them**, when your page only renders lists sharing a
name prefix -- ``memory_personal``, ``memory_travel``, ``memory_food``:

.. code-block:: python

   names, rows = actor.property_lists.list_prefix_with_rows("memory_")
   for name in names:                     # only the memory_* lists
       lst = getattr(actor.property_lists, name)
       items = lst.to_list_from_rows(rows)

``prefix`` is a **prefix, not a namespace**. It also matches a list named
exactly ``memory``, and siblings such as ``memory-old``. Pass the
delimiter if you mean a namespace: ``"memory_"``, not ``"memory"``.

Both halves of the return are scoped: ``names`` holds only the matching
lists. That is worth reading twice, because it is the way a switch from
``list_all_with_rows()`` goes wrong quietly -- code that keeps iterating
``names`` simply stops seeing every list outside the prefix, and nothing
raises.

Both raise ``DbError`` if the read fails (``list_all_with_rows()``
since 4.0; it returned ``([], {})``). An empty result is a perfectly
ordinary answer, so swallowing a failure would present a throttled query
as "you have no memories". An empty prefix raises ``ValueError`` rather
than silently becoming the whole-partition read.

When the scoped read actually pays
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Not universally, and the naming invites the wrong assumption. On a
measured production account, ``list_all_with_rows()`` cost 1,361.0 read
units across 11 chained pages; the five scoped reads covering the same
lists cost 1,363.5 across 15 queries. **Summing several scoped reads over
everything is marginally worse than one whole-partition read.** The
saving comes entirely from the lists you *skip*: reading one namespace
out of five cost 685.0 units across 8 queries, half the dump.

The latency win is yours to take, not the library's. Each call is one
synchronous query; the library issues no concurrent reads and spawns no
threads. What makes several scoped reads faster than one dump is issuing
them from independent request handlers or an async gather -- and the
floor is not one round trip but the deepest pagination chain among them,
since a large list still pages.

One consequence of reading each namespace separately: two lists returned
by two different calls reflect two different instants. There is no
snapshot isolation across calls, and none across lists within one call
either.

For both methods, treat ``rows`` as a snapshot from the moment you
fetched it -- it won't reflect a change made a moment later -- and pass
it straight into ``prime_from_rows()``/``to_list_from_rows()`` rather
than inspecting it yourself; its internal shape isn't part of the public
API and may change in a future release. Neither changes the cost of
position-based access covered above (``lst[i]``, ``pop()``,
``remove()``) -- those still check the list's current state directly, on
purpose, so they can't return or destroy the wrong item using data that
might already be out of date.

There is deliberately no names-only ``list_prefix()``. A keys-only
projection saves no read capacity on DynamoDB -- it still pays for the
whole item -- so it would break the ``list_all()``/``list_all_with_rows()``
pairing for nothing.

Items larger than one row
-------------------------

Each item is stored in its own row, so a backend's row-size limit applies
per item, not per list. Two settings bound an item's size, in bytes of its
encoded JSON (``json.dumps`` with ``ensure_ascii=True``, so a non-ASCII
character costs up to six bytes as ``\uXXXX``):

- ``list_item_span_threshold``: the largest item one row holds. On a v2
  list, a larger item **spans**: it is stored across several rows and
  reads back whole. On a v1 list it is refused (``migrate_to_v2()`` is the
  path to store it).
- ``list_item_max_bytes``: the largest item the library stores at all. A
  larger item raises ``ListItemTooLargeError`` (``from actingweb import
  ListItemTooLargeError``) before anything is written, on both formats.

.. list-table::
   :header-rows: 1
   :widths: 30 35 35

   * - Backend
     - ``list_item_span_threshold``
     - ``list_item_max_bytes``
   * - DynamoDB (400 KB rows)
     - 390,000
     - 2 MiB (4.0; 4 MiB in 4.0.0rc1)
   * - PostgreSQL (no row cap)
     - ``None`` (never spans)
     - ``None`` (no ceiling)

Change them with
``ActingWebApp.with_list_item_limits(span_threshold=..., max_bytes=...)``;
see :doc:`../quickstart/configuration`. A deployment that develops on
PostgreSQL and runs DynamoDB in production sets both, so spanning happens
in development too. ``ListItemTooLargeError`` subclasses ``ValueError``, so
catch it ahead of any generic ``except ValueError``. ``extend()`` checks
every item before writing the first, so an oversized item anywhere in the
batch writes nothing.

.. code-block:: python

    from actingweb import ListItemTooLargeError

    try:
        actor.property_lists.documents.append(document)
    except ListItemTooLargeError as e:
        # e.list_name, e.bytes, e.limit; nothing was written
        ...

**How a spanned item is stored.** Its row in the list holds a small
*envelope* naming a body generation; the bodies live in the actor's *side
partition* (rows under ``{actor_id}$aux``), which no read of the actor's
own properties ever returns. So ``list_all_with_rows()``, range reads and
the bulk ``GET /properties`` never carry a body byte. Every rewrite of a
spanned item writes a fresh generation and then deletes the old one, so a
reader never sees a mix of two versions. ``$`` is reserved: new list names
may not contain it, and ``Actor.create`` refuses a caller-supplied actor id
containing ``$`` (or longer than 251 characters).

**What it costs.** A read that returns a spanned item pays one extra paged
read of its bodies, in order, per spanned item: on DynamoDB about 144
eventually consistent read units (288 strongly consistent) over 2 pages for
a 1 MiB item, about 528 (1,056) over 6 pages for 4 MiB, so a 2 MiB item
(the default ceiling) costs roughly half the 4 MiB figure. Writing one costs
its body rows plus the head (about 4,300 write units at 4 MiB, roughly half
that at 2 MiB); an update
of a spanned item costs about twice that, since it writes the new
generation and deletes the old. A lost compare-and-swap wastes the new
generation's writes. Enumerating body rows (``verify(spans=True)``,
``compact(sweep_span_orphans=True)``, ``delete()``) costs every body byte on
DynamoDB, which is why it is opt-in.

**Reading bodies on demand.** A list read resolves every spanned item. A
caller that lists items and opens one at a time can skip that:

.. code-block:: python

    from actingweb import UNRESOLVED

    for handle, item in lst.items_with_handles(resolve=False):
        if item is UNRESOLVED:              # a spanned item, not read
            print(handle.bytes)             # its encoded size, from the head
    fresh_handle, item = lst.item_at(handle)  # one item, read now

``to_list_from_rows(rows, resolve=False)`` does the same for a dump. Handles
carry ``spanned`` and ``bytes``. ``item_at()`` reads whatever is at the
handle's rank *now*; compare ``fresh_handle.raw_value`` to
``handle.raw_value`` if you need "unchanged since I read it" (a deleted
item's trailing rank can be reissued, see ``ListItemHandle``). A listing
that shows a few small fields of each large item (an id, a title, a date)
does not need the bodies either: declare those fields and a body-free read
returns them from the head row (see `Fields of a large item without its
body`_ below).

**Broken spans.** A head whose body rows are missing, or whose bodies do
not match the size and SHA-256 digest the head records, raises
``ListItemSpanError`` (a ``ListCorruptionError``) instead of returning a
partial or wrong item; before raising, the reader re-reads the head and
bodies strongly, so a concurrent update is never mistaken for damage. An
item deleted while it is being read is simply gone: a list read leaves it
out and a point read raises ``IndexError``. The REST
handlers answer 409 with ``"remedy": "run actingweb-verify-property-lists
--repair --sweep-spans, or remove the item with delete_by_handle()"``; the
error names the list, the item's rank and the part counts, never content.

**Orphans and repair.** A crash between writing bodies and the head, or a
failed best-effort cleanup after a rewrite, leaves an *orphan generation*:
body rows no head names. They are inert. ``verify()`` reports
``spanned_items`` and ``span_bytes`` from the heads; ``verify(spans=True)``
also enumerates body rows and reports ``span_body_rows``,
``orphan_span_gens`` and ``broken_spans`` (a span is broken when a body row
is missing or the bodies do not match the size and digest its head records,
so this reads every body). ``sweep_span_orphans()`` (the
script's ``--repair --sweep-spans``) removes orphan generations older than
one hour (younger ones may belong to an append still in flight), heads whose
bodies are gone (``broken_spans_removed``) and malformed envelopes that
carry the library's marker (``malformed_heads_removed``), without moving
any other head. A head that is not valid JSON is kept, with the bodies it
names, for recovery (``malformed_heads_kept``): save its value, then remove
the item with ``delete_by_handle()``. The script reports a list whose sweep
left a broken span or malformed head in place as unhealthy.
``compact(sweep_span_orphans=True)`` does the same and then rebalances. A
``compact()`` that moves a spanned item copies its bodies to a fresh
generation first, and stops with nothing moved if one cannot be read.

**Writes with an unknown outcome.** A head write that raises while its
backend call is in flight (a timeout after the backend applied it) keeps the
new bodies: if the head did not land they are an orphan for the sweep. A
failure known not to have written anything (a collision storm, the rank cap,
a fault before the write) deletes them. A conditional write that answers ``False``
is checked by reading the head back, so an SDK retry of a write that
committed is reported as the success it was. ``check_item_size(item)``
raises ``ListItemTooLargeError`` without writing, for a caller that
validates a batch before its first write.

**Lifecycles.** A list's ``delete()`` removes its side-partition rows,
orphans included, and like an actor delete it assumes writes to the list
are quiesced (an append whose head lands after the delete leaves a head
without bodies, which the sweep removes); ``clear()`` removes the bodies of
the items it deletes; an actor delete removes its whole side partition. Anything else waits for
the opt-in, age-gated sweep, and the default ``verify()`` does not count
leaked bodies.

**Rolling deploys.** A pre-4.0 process reads a spanned item as the
envelope dict, and its ``clear()``/``delete()`` leave the bodies behind for
the aged sweep. Deploy 4.0 everywhere before raising a client's size
limit. ``downgrade_to_v1`` refuses a list holding spanned items.

Fields of a large item without its body
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A list can declare a few small top-level fields of its items. When an item
spans, the declared fields it has are stored in its head row, and a
body-free read (``items_with_handles(resolve=False)``) returns them on the
item's handle as ``handle.head_fields``, with ``UNRESOLVED`` in the item's
slot. A listing of large documents then costs one read of the list's heads,
not one body read per document.

.. code-block:: python

    app = (
        ActingWebApp(...)
        .with_list_head_fields(
            property_lists={
                "documents": ["id", "title", "updated"],
                "archive_*": ["id", "title"],
            },
            attribute_lists={("remote:*", "documents"): ["id", "title"]},
        )
    )

A key is an exact list name or a prefix ending in ``*``; an exact name
wins, then the longest prefix. An attribute list's key is ``(bucket
pattern, name pattern)``: the bucket decides first, then the name. A value
names the fields, at most 32, each a non-empty name of at most 64
characters other than ``gen``. A second call replaces the first. Anything
else (a ``*`` inside a pattern, a bare string in place of a list of names,
``max_bytes`` over 4,096) is refused when the application is configured,
with an error naming the pattern. ``Config(list_head_fields={...})`` takes
the same keywords.

**What a field must be.** A top-level key of a dict item whose value is a
JSON scalar (a string, a finite number, a boolean or ``null``). A field
derived from the body (a word count, a summary) must be stored in the item
as its own top-level scalar key; the library never computes one. An item
that is not a dict, that JSON cannot encode (it is stored as its
``str()``), or whose declared field holds a list, an object or a string
with a lone surrogate gets no head fields at all.

**Items under the threshold are read whole.** Only a spanned item has a
head row separate from its value. An item at or under
``list_item_span_threshold`` is in its slot already, decoded, and its
handle's ``head_fields`` is ``None``. A read loop handles both, and an item
whose head cannot answer:

.. code-block:: python

    from actingweb import UNRESOLVED, ListItemSpanError

    NEEDED = {"id", "title"}

    rows = []
    for handle, item in lst.items_with_handles(resolve=False):
        if item is not UNRESOLVED:              # small item: the value itself
            rows.append((item.get("id"), item.get("title")))
        elif handle.head_fields is not None and not (
            NEEDED & handle.head_fields_cut     # a needed field was cut
        ):
            fields = handle.head_fields         # spanned, head answers
            rows.append((fields.get("id"), fields.get("title")))
        else:                                   # spanned, read its body
            try:
                _, full = lst.item_at(handle)
            except ListItemSpanError:
                continue                        # broken: report, skip
            except IndexError:
                continue                        # deleted since the read
            rows.append((full.get("id"), full.get("title")))

A field missing from ``head_fields`` is one of two things. If its name is
in ``head_fields_cut``, the item has it but the head had no room (below):
read the body when you need it, as the loop does. Otherwise the item did
not have it when it was written: it is absent, not unknown, so ``.get()``
answers ``None`` as the item itself would. The same loop works on DynamoDB
and on PostgreSQL.

**From a dump.** ``items_with_handles_from_rows(rows, resolve=False)``
gives the same handles, slots and head fields from the rows a
``list_all_with_rows()`` read already returned, with no further read. Its
handles are for reading and for ``item_at()``: they carry the dump's raw
values, so a write through one (``update_by_handle()``,
``delete_by_handle()``) compares against bytes that may be stale, returns
``False`` and leaves no body row. Read with ``items_with_handles()``
before writing.

**The bound.** The whole head object of one item (the fields, the names of
fields it did not have, the names cut) is at most 1,024 bytes by default,
counted as UTF-8, so a Cyrillic character costs two bytes, not six;
``max_bytes=`` raises it to at most 4,096. A head with fields is stored as
UTF-8 in a property list (both backends) and in an attribute list on
PostgreSQL; the DynamoDB attribute backend re-encodes a row's data with
ASCII escapes, so there the stored row is larger than the bound counts (the
span threshold of an attribute list already leaves room for that). A head also never grows its row past the list's span threshold.
Over the bound, the fields that fit are kept in declaration order: each
field is added while the head stays under the bound, a field that would
pass it is cut and the next one tried. The item is stored whole either way;
``handle.head_fields_cut`` names the cut fields, and each write that cuts
logs one WARNING on ``actingweb.property_list`` naming the list, the cut
fields, the size and the bound (never a value). When not even the head's
own list of names fits (a span threshold that leaves the head no room),
the item gets no head and the WARNING says so. A declaration whose names
alone cannot fit ``max_bytes`` is refused when it is made. Put the fields a
listing cannot do without first.

The bound is a writer's limit, and the heads share the actor's partition
with its plain properties and small list items. For property lists on
DynamoDB, where one Query page is 1 MB, a spanned head row without fields
is about 250 bytes (about 4,000 heads a page); with 1,024 bytes of fields
it is about 1,280 (about 815 a page), with 4,096 about 4,350 (about 240 a
page). A read of every list in the partition pays for each page. (An
attribute list on DynamoDB stores non-ASCII fields escaped, so its rows can
be larger.)

**When** ``head_fields`` **is** ``None``. The item does not span; it has
no head (it was written before the declaration, by a process with no
declaration for the list, or by an older release candidate); it gets no
head (see "What a field must be"); or its head does not cover a field the
list declares now. A cut field counts as covered. ``None`` always means
"read the body": a read never returns some fields with others missing
unmarked. Head fields are hints: they are not covered by the body's digest
and do not prove the body exists (a head whose bodies are gone still
returns its fields; ``item_at()`` then raises ``ListItemSpanError``), so
never use them for identity or authorisation.

**Counting and refreshing.** ``verify()`` called in the application
reports ``spanned_items_with_head`` and ``spanned_items_without_head``
under the application's declaration: "with" means a body-free read returns
head fields. ``actingweb-verify-property-lists`` prints both counts too,
but it runs with a bare ``Config()`` and no declaration, so its "with"
counts every spanned item that has any stored head, whatever the
application declares now. ``refresh_head_fields(handle)`` gives an item a
head from its stored value without writing a body: it reads the body (its
full read cost: about 288 strongly consistent read units on DynamoDB at
1 MiB) and compare-and-sets the head row, keeping the body generation. It
registers no diff. ``True`` means the row now holds the head the current
declaration builds; ``False`` means the item changed or was deleted since
the handle was read. Run it as one pass, not until every count is zero:
an item that cannot get head fields (not a dict, a declared field that is
not a scalar, a head over the bound) still reads as ``None`` after its
refresh, and a loop that retried those would never end.

.. code-block:: python

    for handle, item in lst.items_with_handles(resolve=False):
        if item is UNRESOLVED and handle.head_fields is None:
            lst.refresh_head_fields(handle)     # one pass; False: changed

**A changed declaration.** Adding a field makes every existing head read as
``None`` until the item is written again or refreshed; removing one hides
it at once (a read returns only the fields declared now) but the value
stays in the stored head until the item is written. Rewriting stored items
is the application's call; the library never sweeps.

**Every process that writes the list carries the same declaration.** A
write rebuilds the head from the writer's own declaration: a process with
none, or with fewer fields, writes a head without them. An older release
candidate drops them when it rewrites or moves an item (they then read as
``None``, never stale). A compaction copies a moved head's fields as they
are. A process with no declaration for the list reads every stored field.

**Attribute lists and replicas.** ``attribute_lists`` declares fields for
attribute lists. A subscription replica (bucket ``remote:<peer id>``)
follows the **receiver's** declaration: the publisher's is not sent, and
the wire carries no head fields. A list converted from the pre-4.0
attribute layout gets heads as it converts, except an old item that carries
the reserved ``__aw_env`` key: it is kept inside an envelope as it is and
gets no head (``refresh_head_fields()`` does not give it one either).

**PostgreSQL.** PostgreSQL has no row cap and never spans at its defaults,
so its items are read whole and no item gets head fields. A deployment that
sets ``with_list_item_limits(span_threshold=...)`` on PostgreSQL spans, and
then gets head fields as on DynamoDB.

Head fields never appear in an HTTP response, a subscription diff or the
web UI: the wire is the same with and without a declaration.

Idempotent appends
------------------

A client whose create timed out cannot tell "not stored" from "stored, the
answer was lost" (a gateway that gives up while the server finishes the
write). ``append_once(item, key=...)`` lets it repeat the create safely:

.. code-block:: python

    # The client mints the key with the first attempt and keeps it with the
    # draft; every repeat sends the same key.
    result = actor.property_lists.drafts.append_once(draft, key=draft_key)
    result.created  # True: stored now. False: already stored under this key.
    result.item     # the stored item (on a repeat: the FIRST call's item)
    result.handle   # its ListItemHandle; handle.key_hash is set

There is no "retry later" status: an answer means what it says, except
the ``RuntimeError`` and ``DbError`` cases below. What each result means:

- ``created=True``: this call stored ``item``.
- ``created=False``: an item with this key was already in the list. The
  call stored nothing and returns that item **whatever payload it was
  sent**: a key identifies a create, not its content. Compare
  ``result.item`` yourself if a changed payload matters.

An answer can be overtaken only by an operator rewrite (``compact()``,
``repair_keys()``) or a delete running at the same moment, which is why
those expect writes to be quiesced. One such case is narrow but real: if
the winner of a key race is deleted, and a repeat adopts the losing call's
copy, both inside the instant before that losing call deletes its copy,
the repeat answers ``created=False`` for an item that is then removed; the
key row is left dangling and the next repeat creates the item again.

**Keys.** A non-empty ``str`` of at most 512 characters without control
characters, minted by the client and unguessable (a UUID4 or 128 random
bits). The key is never stored or logged: rows carry
``HMAC-SHA256(actor_id, key)``. The list layer's own log lines name
neither the key nor its hash; a backend's error log may name the failing
row, ``list:{name}-$key-{hash}`` (PostgreSQL does). The hash separates actors (one key
hashes differently on each) but does not make a guessable key safe,
because the actor id is public. A key is bound to its item: once the item
is deleted (``delete_by_handle``, ``pop``, ``remove``, ``del``, ``clear``,
``delete``) a repeat with the key creates it again, so a retry that
arrives after a user deleted the item brings it back. (If a losing copy
was left behind by a faulted delete, see Concurrency, the repeat instead
returns that copy with ``created=False`` until ``repair_keys()`` has
removed it.) A rewrite
(``update_by_handle``, ``lst[i] = ...``, ``update_where``) keeps the key.

**Cost.** A repeat is two point reads (the key row, then the item's head);
after a ``compact()`` moved the item, the first repeat also makes one
strongly consistent range read of the heads and rewrites the key row's
rank. A first call adds one strongly consistent range read of the list's
heads before writing (a spanned item's head is small, but a plain item
costs its full size, as in any list read), then the item write and one
small key-row create in the actor's side partition. On a long list of
large plain items that read dominates a first call: keep large content in
spanned items or outside the list, or use plain ``append()`` where a
duplicate is acceptable. The read is strong so
that an item deleted a moment ago is never mistaken for the stored one,
and an item written a moment ago by a call that then stopped is always
found.

**Concurrency.** The key row (``list:{name}-$key-{hash}`` in the side
partition) is the authority, and its conditional create decides between
calls that overlap. Two calls with one key that run at the same moment
both write the item; the one that loses the key row deletes its own copy
and returns the winner's, so two items are visible for the length of that
delete. Nothing waits or sleeps inside the call. Two windows remain, and
both converge:

- The loser's delete faults: the ``DbError`` propagates and the duplicate
  stays. Once it is an hour old, ``verify()`` reports
  ``duplicate_keyed_items`` (and the list as unhealthy), and
  ``repair_keys()`` (the script's ``--repair``) or ``compact()`` keeps the
  item the key row names and removes the others
  (``duplicate_keyed_items_removed``).
- A call stops after writing the item and before its key row (its
  ``DbError`` or a crash): the next call with the key finds the item,
  writes the key row and returns ``created=False`` with
  ``announced=True``. The repeat also makes the metadata touch and,
  through the notifying wrapper, the diff the first call never made: an
  ``insert`` at ``announce_index``, the item's position in the stored list
  when it was adopted (a subscriber that missed other items may place it
  slightly differently). A call that was only slow, not stopped, sees that
  another call wrote its key row and stays quiet. Subscribers hear of an item **at most
  once**: a call that stops between writing the key row and registering
  its diff (the creating call, or a repeat that adopted the item) leaves it
  unannounced, and later repeats stay quiet. Until a repeat comes,
  ``verify()`` reports the item under ``unkeyed_keyed_items`` (after an
  hour); ``compact()`` or ``repair_keys()`` writes its key row
  (``key_rows_created``) and corrects ``count_hint``, but sends no diff, so
  that item is never announced either.

A key row whose item was deleted while its own delete failed is reported
as ``dangling_key_rows``; the next call with the key, ``repair_keys()`` or
``compact()`` (``dangling_key_rows_removed``) removes it. ``verify()``
always reads the list's key rows (small) and reports ``key_rows``; its
key findings report ranks, never hashes. **They leave out anything an
``append_once()`` call wrote in the last hour** (by its writer token's
timestamp): a second copy, or an item without its key row, is the normal
state of a call still running, and repairing it then could delete the
item of a call about to answer ``created=True``. ``repair_keys()`` and
``compact()`` follow the same rule, and ``repair_keys()`` does not
rebalance ranks. The hour is measured on the writer token's timestamp, so
it assumes the hosts' clocks agree to well within an hour (a token dated
more than an hour ahead counts as old). ``clear()`` deletes the key rows
of the items it deleted and dangling rows older than an hour, so an
``append_once()`` whose item lands after ``clear()`` read the list keeps
its key; one whose item ``clear()`` deleted before its key row was written
answers ``created=True`` for an item that is gone, as a plain ``append()``
racing ``clear()`` does.

``compact()`` does not rewrite key rows when it moves items: a repeat
finds a moved item by scanning and repairs its key row. A call that keeps
losing the key-row create (three arbitration passes) raises
``RuntimeError``; the item it wrote may be stored without its key row,
and a repeat with the key finishes it.

**Limits.** v2 lists only (``ValueError`` naming ``migrate_to_v2()`` on
v1). ``extend()``, ``insert()`` and the REST handlers take no keys. The
first keyed item, like a spanned one, makes the list unreadable to readers
older than 4.0 and blocks ``downgrade_to_v1``: deploy 4.0 everywhere
first.

REST API
--------

List properties integrate with the standard ``/properties`` endpoints:

**Create an empty list**::

  POST /{actor_id}/properties
  Content-Type: application/json
  {"notes": {"_type": "list"}}
  # Returns 201: {"notes": "[Empty list property created]"}

  # The list must exist before the /items endpoint below will accept
  # anything for it -- POST /items on an unknown list is a 404.

**GET all items**::

  GET /{actor_id}/properties/{list_name}
  # Returns: [item1, item2, ...]

**Items by path** (4.0; the form the specification defines)::

  GET    /{actor_id}/properties/{list_name}/2      # item 2; 404 out of range
  PUT    /{actor_id}/properties/{list_name}/2      # replace item 2, 204
  PUT    /{actor_id}/properties/{list_name}/3      # 3 == length: append, 204
  DELETE /{actor_id}/properties/{list_name}/2      # remove item 2, the rest
                                                   # close up, 204
  POST   /{actor_id}/properties/{list_name}        # append the body as one item
  # Returns 201, Location: .../properties/{list_name}/{index}, {"index": N}

The second segment is an item only when it is a canonical non-negative
integer (``0``, ``7``; not ``-1``, ``01`` or ``+1``) and the first segment
is an existing list. Any other segment keeps its meaning: ``items`` and
``metadata`` are the routes below, and under a name that is not a list a
numeric segment is a nested key (``PUT /properties/obj/0`` writes key
``"0"`` of the object ``obj``). Before 4.0 ``GET
/properties/{list_name}/0`` answered the whole list and ``POST
/properties/{list_name}`` answered 400.

``Location`` names the index the append landed at, read after the write:
on a list in the current storage format (v2, every list created since
3.14) two appends at the same time get two different locations; a v1 list
can give both the same index, as its appends always could (convert it with
``migrate_to_v2()``). Reading the index costs a whole-list key-only read.
When that read fails after the item was stored, the answer is 201 without
``Location`` and the list's subscribers get a resync in place of the
diff; do not retry such an append.

Access is decided on the list name: a grant must allow the list itself,
not only ``{list_name}/*``, and a peer that may not write a name gets the
same 403 from the append whether or not the name is a list.

**Four ways to address an item.** The path forms above, ``?index=N``,
``/items`` and the bulk update reach the same items, and since 4.0 every
one of them asks the application's property hook (before 4.0 ``/items``,
the metadata ``PUT`` and the bulk entries wrote without it). They differ in
the hook's path and in what an index out of range answers. They are kept as
they are (unifying them would change forms clients use):

.. list-table::
   :header-rows: 1
   :widths: 16 22 18 24 20

   * - Operation
     - Path form
     - ``?index=N``
     - ``/items``
     - Bulk ``POST /properties``
   * - Read one item
     - ``get`` hook with ``[str(n)]``; 404 out of range
     - ``get`` hook with ``[str(n)]``; 404 out of range
     - no item read; ``GET /items`` lists all with their indices, after
       the whole-list ``get`` hook with ``[]`` (an item the hook made up
       has ``"index": null``)
     - not offered
   * - Replace or append
     - ``put`` hook with ``[name, str(n)]``; 404 beyond the length; an
       ``update`` or ``append`` diff
     - the same as the path form
     - ``add`` and ``update`` actions: ``put`` hook with ``[name,
       str(n)]``; 400 out of range (no hook runs); an ``append`` or
       ``update`` diff
     - an entry ``{"index": n, ...}``: ``put`` hook with ``[name,
       str(n)]``; 400 beyond the length
   * - Append (``POST``)
     - ``put`` hook with ``[name, str(length)]``; 201 with ``Location``; an
       ``append`` diff
     - not offered
     - ``add`` action: ``put`` hook with ``[name, str(length)]``; 201
     - an entry at the length, as above
   * - Delete one item
     - ``delete`` hook with ``[name, str(n)]``; 404 out of range; a
       ``delete`` diff with ``old_item``
     - not offered: ``DELETE ?index=N`` deletes the whole list
     - ``delete`` action: ``delete`` hook with ``[name, str(n)]``; 400 out
       of range (no hook runs); the same ``delete`` diff
     - an index-only entry ``{"index": n}``: ``delete`` hook with ``[name,
       str(n)]``
   * - Grant a peer needs
     - ``read``, ``write``, or ``delete`` for a delete
     - ``read`` or ``write``
     - ``read`` for ``GET``; ``write`` for ``add`` and ``update``;
       ``delete`` for ``delete`` (4.0; it was ``write``)
     - ``write``, and ``delete`` as well for an index-only entry

In every form the hook is given the item itself (the value sent, or for a
delete the stored item) and the ``n`` it is about to address. On an append
(``POST``, the ``add`` action, an entry at the length) ``n`` is the index
the item will most likely land at, read before the write: two appends at
the same time can both be given the same ``n``. The hook's return value is
what is stored, what the item-size ceiling checks (413 when the hook
inflates it past the limit) and what subscribers are told; a client that
needs to know what was stored reads the item back. The bulk hooks all run
before any entry is written: each entry's in the validation pass, then
the whole-list ``post`` hook once, given the list as the batch will leave
it (its return value is not stored). That list is worked out from the
batch's own snapshot, so a check over the whole list (a cap on its length,
an item that must stay) is not atomic: another writer's change that lands
after the snapshot is neither shown to the hook nor undone. A batch that
deletes one index twice answers 400 with nothing written, and on a v2
list an item a batch both updates and deletes keeps its update (on a v1
list the delete applies after the update). When the application
registers no property hook nothing of this changes an answer.

**What a refusal answers.** A hook refuses a ``put`` by returning ``None``
or raising; it refuses a ``delete`` only by returning ``None`` (a raising
``delete`` hook is logged and the delete goes ahead, as on every delete
route). A hook's own permission check that denies the caller answers 403 on
every route:

.. list-table::
   :header-rows: 1
   :widths: 40 15 45

   * - Refused
     - Status
     - What stays
   * - ``put`` of one item (path form, ``?index=N``, ``/items`` ``add``
       or ``update``)
     - 400 ``Item rejected by hooks``
     - nothing stored, the item unchanged, no diff
   * - ``delete`` of one item (path form, ``/items`` ``delete``)
     - 403
     - the item stays, no diff
   * - any entry of a bulk update, or its whole-list ``post``
     - 403
     - nothing of that list's batch is applied (keys of the same ``POST``
       written before it stay)
   * - list metadata (``PUT .../metadata``, a ``_type: list`` ``POST``
       that carries a description or explanation)
     - 400 ``Metadata rejected by hooks``
     - description and explanation unchanged, no diff

On ``/items`` an index that is out of range, negative, not a canonical
integer (``"1.9"``, ``"01"``) or not an integer at all (``1.9``,
``true``) answers 400 before any hook runs, and so does a body that is not
a JSON object (on ``/items`` and on the metadata ``PUT``). Before 4.0 a
JSON number such as ``1.9`` or a ``true`` was truncated to an index.

**GET all properties (default / format=short)**::

  GET /{actor_id}/properties
  # Returns: {"name": "Alice", "notes": {"_list": true, "count": 2}}

**GET all properties with full list data (format=full)**::

  GET /{actor_id}/properties?format=full
  # Returns: {"name": "Alice", "notes": {"_list": true, "count": 2, "description": "...", "items": [...]}}

**GET metadata only (metadata=true)**::

  GET /{actor_id}/properties?metadata=true
  # Returns: {"simple": {"properties": [...], "total_bytes": N}, "lists": {...}}

**GET/POST items** (an implementation extension, not part of the ActingWeb
spec -- the spec addresses items by path index, the path forms above)::

  GET /{actor_id}/properties/{list_name}/items
  # Returns: {"items": [{"index": 0, "item": item0}, {"index": 1, "item": item1}, ...], "count": N}
  # "index" is the STORAGE index -- the same index accepted by the
  # update/delete actions below, so the two are always consistent.
  # 4.0: the whole-list get hook runs first, with all items and path [],
  # as on GET /properties/{list_name}. Its answer is what is served. When
  # the hook keeps the order and either only drops items or only changes
  # them in place, an index a client sends back names the item it was shown:
  # the same number of items keeps their storage indices; a different number
  # keeps the storage index of each item equal to one it was given (matched
  # in order) and gives an item the hook made up, or one equal to more than
  # one stored item, "index": null. Matching is by value, so a hook that
  # both drops and changes items, or reorders them, can be given another
  # item's index: give items an id field.
  # None (or anything but a list) is a 404.

  POST /{actor_id}/properties/{list_name}/items
  Content-Type: application/json
  {"action": "add", "item_value": {...}}          # append to end
  {"action": "update", "item_index": N, "item_value": {...}}
  {"action": "delete", "item_index": N}
  # "update"/"delete" on a row that changed since the request read it:
  # 503 with Retry-After, same as PUT ?index=N below -- as of 3.14 these
  # are conditional writes, not unconditional overwrites.
  # 4.0: each action asks the property hook (see "Four ways to address an
  # item" above). "delete" needs the delete grant, as DELETE
  # /properties/{list_name}/{n} does. The body must be a JSON object.

**Bulk update items** (an implementation extension, like ``/items`` above)::

  POST /{actor_id}/properties
  Content-Type: application/json
  {"{list_name}": {"items": [
    {"index": 0, ...item data...},   # update -- any keys besides "index"
    {"index": 3},                    # delete -- ONLY the "index" key
    {"index": 5, ...item data...}    # append -- index == current length
  ]}}
  # Every "index" is interpreted against the list as it stood BEFORE the
  # batch. Updates apply first, in the given order; deletes apply last,
  # in descending index order.
  # 4.0: each entry's put hook (an index-only entry: its delete hook, and
  # the delete grant) runs before anything is written, and the hook's
  # value is what is stored. One refusal answers 403 and applies nothing
  # of this list's batch.

As of 3.14, a batch that concurrently races another writer no longer
silently overwrites or misapplies what it finds -- **each item is
reported individually** rather than failing the whole request: the
response summary counts only the items that actually applied, and a
skipped item is logged, not raised. Two consequences worth knowing before
relying on batch semantics:

- A ``{"index": N, ...}`` update whose row changed since the batch's own
  read is not applied and is not counted -- the other items in the batch
  still are. Retry the batch (or just that item) to see the current
  content and decide again.
- **Same-index update + delete, in one batch, is now well-defined**: for
  an index that existed before the batch, the update applies and the
  delete is reported as skipped ("concurrently modified") rather than
  deleting the row the update just wrote; for an index the batch itself
  creates (index >= the pre-batch length), the pair is a net no-op --
  nothing is appended and nothing is reported skipped. Before 3.14 this
  raced against whatever the positional delete pass found by then, most
  often deleting the updated row -- if your integration relied on that,
  address the same index only once per batch.
- **Duplicate indices in one batch resolve to one write, later entry
  wins**: two updates addressing the same index -- pre-existing or
  batch-created -- store the second value in a single row (the response
  still counts each request entry). Two *deletes* of the same index
  answer 400 with nothing written (4.0; from 3.14 a v2 list removed one
  row and reported the second as skipped, and a v1 list removed the
  neighbouring row too).

**PUT item at index**::

  PUT /{actor_id}/properties/{list_name}?index=0
  Content-Type: application/json
  {...item data...}

  # index == current list length: creates (appends) the item.
  # index > current list length: 404 Not Found (no padding is created).
  # index within range but the row changed since this request read it:
  # 503 with Retry-After (same signal a contended list metadata write
  # already used) -- as of 3.14 this replace is a conditional write, not
  # an unconditional overwrite of whatever it finds.

``DELETE /{actor_id}/properties`` (all properties) deletes the simple
properties only: lists stay, and the clear's one diff names only what it
deleted. Delete a list with its own DELETE.

**DELETE entire list**::

  DELETE /{actor_id}/properties/{list_name}
  # Also with ?index=N: the query parameter is not read on DELETE, and the
  # whole list goes. Delete one item by path, or with the /items action.

**Name collisions over HTTP (409 Conflict)**

A write that would put a property where a list of that name exists, or a
list where a property exists, answers 409 and writes nothing for that name
(4.0; it was 400 or 500 depending on the route). In a ``POST`` of several
keys, the keys applied before the colliding one stay written and reach the
subscribers::

  {"error": "name_taken", "detail": "Cannot create property 'notes': ..."}

Every route answers it the same way: ``PUT /properties/{name}``, a nested
``PUT /properties/{name}/{key}``, a key of a ``POST /properties`` body or
form, and list creation in a ``POST``. The ``put`` or ``post`` hook has run
when the 409 is answered (the collision is found by the write). In the
library the same condition raises ``ListNameTakenError``, a ``ValueError``.

**GET/PUT metadata**::

  GET /{actor_id}/properties/{list_name}/metadata
  PUT /{actor_id}/properties/{list_name}/metadata
  Content-Type: application/json
  {"description": "...", "explanation": "..."}

The metadata ``PUT`` asks the list's ``put`` hook (4.0) with a dict of the
fields sent and the path ``[name, "metadata"]``. The ``description`` and
``explanation`` of the dict it returns are stored, as text; a field it
leaves out, or answers ``None`` for, is not changed. ``None``, a raise or anything but a dict answers
400 ``Metadata rejected by hooks`` and changes nothing. A ``_type: list``
``POST`` carrying a description or an explanation asks the same hook with
the fields it carries (from a form, only the fields that are not empty),
with the same 400, whether it creates the list or the list already exists;
a refusal for a new list creates nothing. On a list that already exists such a
``POST`` writes only the fields the hook returned: a bare ``{"<list>":
{"_type": "list"}}`` leaves the metadata as it is (before 4.0 it blanked
the description), and a hook that returns ``{}`` changes nothing.

**What subscribers receive.** Each list edit above, and each list form in
the web UI, registers a list diff on the list's own subtarget (4.0; the
HTTP responses are unchanged): ``append`` from the ``/items`` ``add``
action and from ``POST /properties/{list_name}``, ``update`` from ``PUT
?index=N``, ``PUT /properties/{list_name}/{n}`` and the ``update`` action
(with ``old_item`` when the item was read), ``append`` from a PUT at the
length, ``delete`` by index (with ``old_item`` when the item was read) from
the ``delete`` action and ``DELETE /properties/{list_name}/{n}``, ``metadata`` from
the metadata ``PUT``, ``delete_all`` from ``DELETE``, and an empty
``extend`` for a new list. A bulk update sends up to 25 changes in the order
they are applied (a run of appends as one ``extend``) and, beyond that, one
resync after the batch. See :doc:`subscriptions` ("List Operations") for the
fields and what a subscriber's replica does with them.

**Item too large (413 Payload Too Large)**

Every item-writing path above (PUT ``?index=N``, the path forms and the
append, the ``/items`` ``add`` and ``update`` actions, and the bulk update)
answers 413 when an item's
encoded size is over the configured limit. The size checked is that of the
value the property hook returned, when one runs. Nothing is written::

  {"error": "list_item_too_large", "list": "notes", "bytes": 2097154,
   "limit": 2097152, "detail": "...",
   "remedy": "split the item or raise list_item_max_bytes"}

See `Items larger than one row`_ below.

**Corrupted list (409 Conflict)**

Every list-serving path above (GET on the list, ``/items``, ``format=full``
and ``metadata=true`` on the properties root) returns structured 409 if it
finds an item missing from storage within the list's recorded length --
the residue an interrupted delete/insert can leave. That can only happen
on a v1 (dense-integer) list -- see `Storage Format (v1 / v2)`_ above;
a v2 list has no separate stored length for a row to disagree with::

  {"error": "list_corrupted", "list": "notes", "detail": "...", "remedy": "compact"}

A v2 list answers the same 409 for a **broken span** (a spanned item whose
body rows are missing; see `Items larger than one row`_), with its own
``remedy`` and the item's rank in ``detail``. ``format=full`` on the
properties root reports such a list with an ``error`` marker instead of
failing the whole response.

.. note::

   ``verify()`` has two duplicate checks and each is blind to what the other
   catches. ``adjacent_duplicates`` compares raw stored bytes of neighbouring
   rows -- exactly the residue an interrupted shift leaves, but it stops
   finding a duplicate once either copy is edited. Pass
   ``identity_key="id"`` (or whatever field identifies your items) to also
   get ``duplicate_identities``, which compares that field across the whole
   list: it survives later edits, and it does not assume the copies stayed
   neighbours. Duplicates from a different mechanism -- a failed read turning
   an upsert into an append, say -- are under no obligation to be adjacent.
   Both sweep tools take ``--identity-key``. Check
   ``identity_checked_count`` in the report before trusting an empty
   result: rows without the field are excluded from the comparison, so a
   mistyped key produces a report shaped exactly like a clean one having
   compared nothing.

   The tools ship with the library as ``actingweb-verify-property-lists``
   and ``actingweb-migrate-property-lists``, so they are available from an
   installed wheel; ``scripts/`` keeps thin wrappers for repo checkouts.

There is no HTTP repair endpoint. Repair through the library API --
``actor.property_lists.notes.verify()`` to inspect, ``.compact()`` to fix
-- or the operator sweep script, ``scripts/verify_property_lists.py``.
``verify()``/``compact()`` also work on v2 lists, for a different purpose:
detecting and rebalancing rank keys that have grown long from repeated
inserts at the same position, before they approach the internal length
cap, and repairing the key rows of ``append_once()`` items (``compact()``
before it rebalances; ``repair_keys()`` without rebalancing). The script's
``--repair`` uses ``repair_keys()`` for a list whose only repairable
finding is duplicate keyed items.

``--attributes`` (4.0) adds each actor's attribute lists to the sweep: the
replica buckets ``remote:<peer_id>`` of its trusted peers, plus each bucket
named with ``--bucket`` (repeatable). Lists are found by a skip-scan, never
a whole-bucket read::

  actingweb-verify-property-lists --attributes --bucket app_state
  actingweb-verify-property-lists --attributes --repair
  actingweb-verify-property-lists --attributes --repair --delete-damaged-replicas

A dry run writes nothing and reports a list still in the pre-4.0 attribute
layout. ``--repair`` converts a healthy one, as its first change would, and
applies ``repair_keys()``/``compact()`` as for property lists. A list with
rows of both layouts, or an old-layout list that is damaged, stays
unhealthy under ``--repair``. With ``--delete-damaged-replicas`` (which
needs ``--repair``) such a list in a ``remote:`` bucket is deleted, so the
peer's next baseline rebuilds it; in any other bucket nothing would rebuild
it, so it is never deleted and is resolved by hand. ``--repair-reverted``
applies to property lists only. A checkpoint records whether
``--attributes`` was given, and a run refuses a checkpoint written in the
other mode (exit 2).

.. warning::

   ``compact()`` is not crash-safe end to end, in **either** storage format.
   It writes every item to its new location before retiring any old row, so
   an interruption partway leaves a copy at both. Re-running ``compact()``
   does not undo that -- it treats every copy as a genuine item, and under
   v1 it explicitly declines to touch duplicate residue at all. Prefer
   running it when the actor is not taking writes, and re-run ``verify()``
   afterwards rather than assuming success.

   **v1** (dense integers): interrupting the rewrite of a 4-slot list with
   one hole leaves ``[a, c, c, d]`` or ``[a, c, d, d]`` with the length
   still reading 4 -- readable with no error, because nothing is
   structurally inconsistent. ``verify()`` catches it through the adjacent
   byte-identical heuristic, but repair will not remove it: duplicates are
   preserved by design, including the one repair itself created. Resolving
   it is manual.

   **v2** (rank keys): the same window, as a rank rebalance. The deliberate
   trade here is that the alternative -- retiring each old row as its
   replacement is written -- would leave interrupted states silently
   *reordered* instead, which nothing detects at all. Recovery is manual;
   the stale copies are the ones whose rank keys are not part of the evenly
   spaced sequence a fresh rebalance produces.

Concurrency during a whole-list rewrite
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``compact()``, ``migrate_to_v2()`` and the operator sweep scripts rewrite a
whole list. **None of them takes a lock, and nothing excludes an application
write while one runs.** "Run repair when the actor is not taking writes" is
therefore a requirement, not a suggestion: a concurrent write during a
rewrite can be lost.

Two things bound how bad that gets.

*A concurrent write can no longer revert the storage format from a stale
cache.* Every metadata write names the fields it is changing and merges them
into a freshly read metadata row, so an ``append()`` running against a list
that was migrated a moment ago updates a timestamp and nothing else. In
``3.13.0rc6`` and earlier it wrote a whole *cached* dictionary back, restoring
``format: 1`` over a completed migration and leaving metadata claiming v1
while every item lived in v2 rows nothing read.

Be precise about what that buys, because the difference matters
operationally. The old window was **unbounded in time**: a ``ListProperty``
instance an application held on to kept its cached metadata until something
explicitly invalidated it, so a write minutes or hours after a migration could
still revert it. As of 3.14, that window is closed rather than merely
narrowed: every metadata write conditions on the exact bytes it read, via a
bounded compare-and-swap retry loop built on a per-row compare-and-set
primitive (added in 3.14 for exactly this). A migration that completes in
the gap between another writer's read and its write no longer gets
overwritten — the write's condition fails, the loop re-reads the row the
migration just produced, and merges onto *that* instead. Sustained
contention (the row keeps changing across every retry) raises
``ListMetadataContentionError`` rather than corrupting the row or retrying
forever; ``PropertiesHandler``, ``PropertyMetadataHandler`` and
``PropertyListItemsHandler`` all map it to **503 with a ``Retry-After``
header**, since a contended row is a retryable condition, not a server
fault. Dispatch (which storage format a mutation writes into) is decided
from the same fresh read, closing the companion gap where a retained
instance wrote into the format a migrated list no longer has — see
``verify()``'s ``foreign_format_rows`` field.

This closes the metadata read-modify-write window specifically. It does
**not** make ``compact()``/``migrate_to_v2()``'s bulk item-row copying
crash-atomic — an interruption mid-rewrite can still leave duplicate or
reordered item rows, tracked separately in
``thoughts/todo/whole-list-rewrite-atomicity.md``. Quiescing writes during a
migration remains the operational recommendation for that part.

*Two concurrent migrations resolve to last-writer-wins at whole-list
granularity, and this is accepted rather than prevented.* Each migration
clears the v2 range before writing, so the loser's snapshot never mixes with
the winner's — you get one coherent list, not an interleaving. What is not
guaranteed is that the winner is the *newer* snapshot: a migration that read
the list first can finish last, and items added in between are then absent
from the migrated list. Mutual exclusion would close this, and was designed
and rejected for 3.13 (the designs are recorded in
``thoughts/plans/2026-08-15-property-list-metadata-integrity.md``). Run one
migration at a time, against a quiesced actor, and the question does not
arise.

Interrupted format changes clean themselves up on the next run: leftover
rows from the format the list is no longer in are swept when the migration
or downgrade is re-run, and by ``clear()`` and ``delete()``. ``verify()``
reports them as ``foreign_format_rows`` — informational only, because they
are inert to every reader of the current format.

See the ActingWeb specification and Properties handler documentation for complete API details.

Web UI
------

The UI detects list properties and provides dedicated list pages with item and metadata editing. See :doc:`web-ui` for template customization.

History of an element (4.1)
---------------------------

With ``with_versioning()``, an element's earlier values are kept under a
key the application passes, not in the list:
``actor.versions.list_element(key)`` for property lists and
``actor.versions.attribute_list_element(bucket, key)`` for attribute lists.
Nothing about the list changes: its storage, its diffs and its handles are
the same, and deleting or clearing the list keeps every history. Take the
value a handle read before ``update_by_handle()``, and write a version back
with the list's own calls. See :doc:`version-history` ("List elements").
