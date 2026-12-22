===============
Version History
===============

**Audience**: App developers who want earlier values of an actor's
properties, attributes or list elements back.

Version history keeps **explicit snapshots** of an item, taken by the
application: a property, an attribute, or a list element filed under a key
the application chooses. The library stores them, lists them, trims them to
a limit, and removes them with the actor. It never takes one on its own:
nothing here is an automatic audit trail, unless the application builds one
with a hook (`Automatic versioning in a hook`_).

Versions are private to the actor's owner. No listing, HTTP answer, peer
answer, subscription diff or reverse lookup ever sees one, and reading the
current values costs the same with a thousand versions as with none.

New in 4.1.0. See :doc:`../migration/v4.1` before turning it on.

Turning it on
=============

.. code-block:: python

   app = (
       ActingWebApp(aw_type="urn:actingweb:example.com:myapp", ...)
       .with_versioning()                 # keep every version
       # .with_versioning(max_versions=20)  # or keep the newest 20 per item
   )

``max_versions`` is how many versions a take trims its item to, pinned
versions aside (takes that run at the same time below it can leave more
until the item's next take; see "Limits and pins"); ``None`` (the default)
keeps every version. ``max_bytes``
(default 2 MiB) is the largest content a version holds, as JSON text; it
is a ceiling and reserves nothing, and can be at most 3,499,650,000.

On PostgreSQL, ``check_ready()`` refuses to start any 4.1 deployment,
versioning on or off, until ``alembic upgrade head`` has built the index
``ix_properties_name_c`` (revision ``b8c9d0e1f2a3``) that version history
reads through. Turn versioning on only when every process of
the deployment, operator commands included, runs 4.1: a 4.0.x process
deletes an actor without its versions.

Without ``with_versioning()``, every version call raises
``VersioningNotConfigured``. Turned off after use, the versions already
stored are kept and unreachable; turned on again, they are listed again.
``purge()`` and the removal with the actor and the bucket work either way.

Taking, listing, reading
========================

.. code-block:: python

   versions = actor.versions            # ActorInterface.versions

   item = versions.property("profile")
   info = item.take()                   # the current value, read from the store
   info = item.take({"theme": "dark"}, metadata={"by": "settings page"})

   for v in item.all():                 # newest first, without content
       print(v.id, v.timestamp, v.metadata, v.bytes, v.digest, v.pinned)

   page = item.all(limit=20)            # the newest 20, reading about 20 rows
   older = item.all(limit=20, before=page[-1].id)  # the next 20; short = end

   latest = item.get(-1)                # by -x: -1 is the newest, reads one row
   same = item.get(latest.id)           # or by id
   print(latest.content)

   for version in item:                 # newest first, with content,
       ...                              # one content in memory at a time

   attr = versions.attribute("settings", "layout")
   attr.take()

``take()`` without content versions the item's current value, read from the
store (never from a cached instance); an item that does not exist raises
``NothingToVersion``. Passed content is any JSON value, except content the
item's write would store as a delete: ``None`` and ``""`` for a property,
any falsy value for an attribute (``ValueError``). Content over
``max_bytes`` raises ``VersionTooLarge`` at the take. So does a property's
or an attribute's content that is more than the item's own row can hold on
the backend (about 400 KB on DynamoDB): it could not be written back. A list
element's version is not held to a row's size (`List elements`_).

``all(limit=n)`` returns the newest ``n`` versions (1 to 1,000), newest
first, and ``before=`` takes the id of the last version of the previous
page; a page shorter than ``limit`` is the end. A bounded read
(``all(limit=)``, ``get(-x)``) that meets a run of malformed head rows
longer than it covers (at least about 1,000) raises
``VersionHeadsUnreadable`` rather than answer short; ``all()`` without a
limit still lists the history. It is not a ``LookupError``: the version
may exist. A list's ``page()`` pages differently: oldest first within a
page, with opaque markers and ``has_older``/``has_newer`` flags
(:doc:`property-lists`, "Reading a page").

The errors and ``VersionStore`` are exported from ``actingweb``; the
value types (``VersionInfo``, ``Version``, ``NewestVersion``,
``VersionedItem``) and ``CURRENT`` are imported from
``actingweb.versions``. A store fault raises ``DbError``, which is not a
``VersioningError``.

Each version has an id that sorts above every stored one (a version just
taken is always ``-1``), a timestamp, the metadata passed (a JSON object of
at most 4 KB), its size in ``bytes`` and a ``digest``. Order is the order of
the takes, never of the timestamps.

A reference is an id (``str``) or ``-x``. ``0``, a positive number or a
bool raises ``ValueError``; an id that does not exist, or a ``-x`` past the
history, raises ``VersionNotFound``.

Listing what has versions
-------------------------

.. code-block:: python

   for entry in versions.properties(prefix="note"):   # deleted items included
       print(entry.name, entry.newest.id, entry.newest.timestamp, entry.newest.metadata)

   versions.attributes("settings")
   versions.buckets()            # the buckets that hold attribute or element versions

A listing reads one marker row per item, never a version. It reports each
item's newest version, which lags by one read after a take whose marker
write was lost (``item.all()`` repairs it).

Restoring: write a version back
===============================

There is no restore call. Read a version and write its content with the
item's own write. Take a version of the current value first when it should
be kept:

.. code-block:: python

   props = actor.properties
   item = actor.versions.property("profile")

   current = props["profile"]
   if current is not None:
       item.take(current, metadata={"why": "before restore"})
   props["profile"] = item.get(-2).content

The write is the item's normal write: it runs the hooks that write runs,
registers its diff and keeps the reverse lookup in step. The take and the
write are two store calls, not one transaction: a plain write overwrites a
value another writer stored in between, as any second write does. Every
kind has a conditional write that closes that gap:

=================  ==========================================  ==========================
Kind               Conditional write                           Compared by
=================  ==========================================  ==========================
property           ``actor.properties.replace_if_equal()``,    the stored string
                   ``set_if_absent()``, ``delete_if_equal()``
attribute          ``Attributes.conditional_update_attr()``,   JSON value
                   ``create_attr_if_absent()``
list element       ``update_by_handle()``                      the handle's stored bytes
=================  ==========================================  ==========================

The loop on each: take the value you read, write on the condition that the
item still holds it, and on ``False`` remove the version you took (by the
id the take returned), read again and decide again.

.. code-block:: python

   read = props["profile"]                 # the stored string (see below)
   info = item.take(read)
   if not props.replace_if_equal("profile", read, new_value):
       item.remove(info.id)                # someone else wrote meanwhile

   # A deleted property comes back only if nobody wrote it since:
   props.set_if_absent("profile", item.get(info.id).content)

.. code-block:: python

   attrs = Attributes(actor_id=actor.id, bucket="settings", config=config)
   row = attrs.get_attr("layout")
   info = actor.versions.attribute("settings", "layout").take(row["data"])
   if not attrs.conditional_update_attr(
       "layout", old_data=row["data"], new_data=new_layout, strict=True
   ):
       actor.versions.attribute("settings", "layout").remove(info.id)

``expected`` is the stored string. A fresh read returns it, and so does a
read after a conditional write through the same store object; after a
*plain* write through the same object, ``props[name]`` returns the value as
written (an object stays an object), so read through a fresh
``actor.properties`` or keep the string, ``json.dumps(value)``, that the
write stored.

Pass ``strict=True`` to ``conditional_update_attr``: without it a store
fault also answers ``False``, and the loop above would remove a version
whose write never happened. With it a fault raises ``DbError`` and the
version stays.

Two more cases answer ``False`` although nothing else wrote: an SDK that
retried a conditional write whose answer was lost, and (for an attribute)
an expired row. Read the item again before treating ``False`` as a lost
race.

``pin()``, ``unpin()`` and the first write of ``rename()`` are conditional
writes too. Under many concurrent writers of one item they can lose their
compare five times and raise ``DbContention`` (a ``DbError``; the
integrations answer 503); nothing has changed then, and the call is
repeated.

What a written-back value is
----------------------------

- **A property's default take is the stored string.** A property written
  as an object is stored as its JSON text, and ``take()`` without content
  holds that text. Written back as it is, the store holds the same string,
  but the put hook receives a string and subscribers receive a JSON string
  where the original write sent an object. An application that writes
  objects decodes first: ``props["p"] = json.loads(version.content)``.
- **An attribute version holds the data only**, not the row's timestamp
  or TTL: written back with ``set_attr(name, content)`` it has a TTL only if
  you pass one.
- **A put hook that transforms values runs again** on the content written
  back; a hook must be idempotent for a restore through it to give the
  original value.

Which writes run a hook
-----------------------

In Python, only a property's put runs a property hook (``actor.properties[
name] = value``, ``replace_if_equal``, ``set_if_absent``). A Python delete
of a property (``del actor.properties[name]``, ``delete_if_equal``), every
attribute call and every Python list call run none; each registers the diff
the plain call registers. The HTTP routes ask the hooks before they write.
Version calls themselves run no hook and register no diff.

The put hook of a conditional write runs before the compare, so it also
runs for a write that then loses: a hook with side effects of its own must
tolerate that, as it must a write that faults.

Automatic versioning in a hook
------------------------------

A hook can take a version of the value a write is about to replace. A hook
reaches the store with ``VersionStore(actor_id, config)``:

.. code-block:: python

   import logging

   from actingweb.versions import NothingToVersion, VersioningError, VersionStore

   @app.property_hook("profile")
   def keep_history(actor, operation, value, path):
       if operation in ("put", "delete"):
           try:
               VersionStore(actor.id, app.get_config()).property("profile").take()
           except NothingToVersion:
               pass  # the first write: nothing to keep
           except VersioningError as e:
               # A value too large to version, say. Raised from the hook it
               # would refuse every HTTP write of the property (a hook's
               # exception reads as a rejection) while a Python write goes
               # through: decide here, not by accident.
               logging.getLogger(__name__).warning("not versioned: %s", e)
       return value

A ``DbError`` from the take (a store fault) is left to propagate: the write
then answers 503 and is retried, rather than going through unversioned.

A take inside a property's put hook holds the value being replaced, for a
Python write and for an HTTP ``PUT`` or ``DELETE``; a Python delete runs no
hook, so it is not versioned this way.

Limits and pins
===============

With ``max_versions=N`` a take that brings its item over N removes the
unpinned versions older than the newest N of that item, never the version
it just wrote. A take decides from the versions it read before storing its
own: two takes that run at the same time, each reading N - 1 versions,
both store theirs and trim nothing, so the item holds N + 1 until its next
take, which trims it to N. Nothing else trims, and there is no way back
under the limit without a take: a lowered limit takes effect at each
item's next take.

A take can carry its own limit, higher or lower than the app-wide one
(``item.take(value, max_versions=5)``). Nothing is stored per item: a take
without it trims to the app-wide limit again, and the smallest limit seen
decides what is left. Pass it at every take of that kind of item. A take
cannot ask for "unlimited" while an app-wide limit is set.

Hosts with different limits (a rolling deploy) each trim to their own.

Without a limit nothing is ever trimmed. History then grows with every take:
budget the storage, or set a limit.

Pins
----

A pinned version is a checkpoint no limit removes:

.. code-block:: python

   info = item.take(value, pinned=True)
   item.pin(older.id)
   item.unpin(info.id)

Only ``unpin()``, ``remove()``, ``remove_all()``, ``delete_with_versions()``
and the purges remove a pinned version. Each pinned version older than the
newest N costs every limited take of that item one point read.

The digest
==========

``digest`` is the SHA-256 of the content's canonical JSON text (sorted keys,
compact, UTF-8). Two contents that differ only in key order have one digest;
``1`` and ``1.0`` have two. ``content_digest(value)`` computes it for any
JSON value, so a take of unchanged content can be skipped:

.. code-block:: python

   from actingweb import content_digest

   newest = item.all(limit=1)
   if not newest or newest[0].digest != content_digest(value):
       item.take(value)

It is the digest of the content as a JSON value: a property written as an
object and taken by default holds the stored string, which has another
digest than the object. Compare like with like.

One version for a burst of edits
--------------------------------

To keep one version for a run of edits, not one per edit, name the run in
the take's metadata (a session id, or the writer and a time window) and
skip the take while the newest version is of the same run:

.. code-block:: python

   newest = history.all(limit=1)
   same_burst = bool(newest) and (newest[0].metadata or {}).get("session") == session
   if not same_burst:
       history.take(current, metadata={"session": session, "by": writer})
   # ... then write the new value over ``current``

The version of a burst holds the value from before it, which is what a
restore wants; a restore itself takes unconditionally, as above, not
through this check. A skipped take costs the listing's two reads (three on
the first call through a store). Another run's
edit takes a version of its own, which ends this one: the next edit of the
first run takes again. That holds only while every writer of the item takes
through this check; a write that takes no version inside a run is covered by
no version, so compare a stamp on the item itself (who wrote it last) as
well if such writers exist. A version's metadata cannot be changed after the
take, so the comparison cannot rest on what a later, skipped edit wrote.

Importing existing history
==========================

``take(timestamp=...)`` records the time the content is from (a
timezone-aware ``datetime``, kept to the millisecond). Order is still the
order of the takes, so import oldest first, and keep the original author in
the metadata:

.. code-block:: python

   for entry in sorted(old_audit_log, key=lambda e: e["at"]):
       item.take(entry["value"], timestamp=entry["at"], metadata={"by": entry["author"]})

What one take costs
===================

On DynamoDB a take of the current value, the first through a store object
(``actor.versions`` keeps one per interface), costs four point reads (the
partition check, the value, the marker, and the actor's cut-off floor, read
by every take since 4.2), two writes (the marker's
conditional create and the head), one query (the newest id, or under a
limit the item's version ids) and one conditional update (the marker). A later take through the same store skips
the partition check; a take of passed content skips the value read. A list
element's take is always of passed content and reads the marker once more
(a rename may be pending), so it costs what a take of the current value
costs. Content over 4 KB adds one body row per 350,000 bytes. A limited
take below its limit makes the calls an unlimited one makes: its query
returns every version id of the item, which also tells it that nothing is
to be trimmed. A fault in that query fails the take before it stores a
version. A
take that brings the item over the limit reads the version ids once more
after its write and, per version older than the limit, makes one point
read and its deletes. Both of its queries return every version id of the
item, so an item kept at a limit of N reads up to N head names twice per
take (DynamoDB bills such a read by the stored size of the head rows).
Versioning a bulk delete of N elements costs N takes.

A worked example: a list element of 4,000,000 bytes taken with
``max_versions=20`` through a store already used, with one version to
trim, is 12 body rows, so 14 writes, 4 point reads, 2 queries (each of the
item's version ids), 1 conditional
update and the trimmed version's deletes (its head and its own 12 body
rows). The body rows are written one at a time to the actor's one version
partition, about 342 write units each on DynamoDB, and a delete costs what
the row's write cost, so a take at the limit pays for the content twice.
Reading the version back is a range read of its body rows (1 MB per page).

Removing a large history costs the same write units as storing it did, from
one partition, which takes about a megabyte of them a second. A purge (and
so a bucket or an actor delete) first reads the names of every version row
in its scope, then deletes them across items in bulk (25 rows a request on
DynamoDB), the head rows before the content rows, and the items' markers
last; one interrupted during that first
read has deleted nothing, and a repeat reads again. On DynamoDB
``remove_all()``, a purge and an actor delete pace themselves through a
throttled table and run until they are done: an on-demand table removed
80 MB of versions in about a minute and a half. A throttled delete makes
them raise ``DbError`` only when no row got through while the pauses added
up to 20 seconds (the SDK's own retries come on top), after a WARNING with
the number of rows left. The reads between the deletes are not paced: one
the SDK's retries cannot get through raises ``DbError`` at once. What was
removed stays removed, so repeat the call. ``with_throttle_pacing(budget_seconds=...)`` sets the 20 seconds. A take's
own writes wait
for a throttled table the same way, each for up to the same budget, so
a take of large content can take minutes on a table that is throttling. An
actor delete that stops stays unfinished and is finished by a repeated
delete or by ``actingweb-deletions resume`` (:doc:`database-maintenance`).
With ``with_deferred_deletion()`` (4.2) a repeated ``DELETE`` does not
finish it (the account is closed and refuses it): the application's worker
does, through ``finish_deletion``, outside the request
(:ref:`deferred-deletion`).
Plan for the time where accounts hold tens of megabytes of versions: a
request that removes them can outlast a gateway's limit and still finish, so
answer before the delete has finished, or delete in a job.

Removal
=======

.. code-block:: python

   item.remove(info.id)          # one version; -x is refused here
   item.remove_all()             # every version; the current value stays
   item.delete_with_versions()   # the item and its versions
   actor.versions.purge()        # every version of the actor (versioning on or off)

A normal delete of an item (``del actor.properties[name]``,
``delete_attr``, ``clear()``, ``delete_properties()``, an HTTP ``DELETE``)
keeps its history. Versions go with ``remove``, ``remove_all``,
``delete_with_versions``, ``purge``, the bucket (``delete_bucket()`` and
``Buckets.delete()``), the actor, and an adoption that cleans an actor in
place. A create with a caller-supplied id removes version rows an earlier
actor of that id left, once its own row is written.

``remove_all()`` and ``rename()`` remove body rows no head names (a take
that faulted after its bodies) only once their id is 15 minutes old: a take
writes its bodies before its head, so a younger orphan can be a take still
in flight. ``purge()`` removes everything, as an erasure must.

Removing up to a cut-off
------------------------

A job that removes history after the request that asked for it (a user
asking to clear their history, answered at once) must not remove what is
taken after the request. Mint a **cut-off** in the request, store it with
the job, and remove up to it in the job:

.. code-block:: python

   # in the request
   cutoff = actor.versions.property("notes").mint_cutoff()
   enqueue_history_removal(actor.id, "notes", cutoff)

   # in the job (it can stop and be repeated)
   VersionStore(actor_id, config).property("notes").remove_all(up_to=cutoff)

``remove_all(up_to=cutoff)`` removes every version whose id is at or below
the cut-off, pinned ones too, and every body row at or below it whatever
its age (no 15-minute grace: the rows are selected by id). The versions
above it stay and read back; the listing then names the newest of them, or
no longer lists the item when none remains. It reads the names of the
rows at or below the cut-off (not the rows above it) and then the newest
remaining version for the listing, deletes the head rows before the content
rows, and returns how many versions went. A repeat of a removal cut short,
at any delay, finishes it; until then the listing can still name a removed
version as the item's newest, and ``get()`` of it raises
``VersionNotFound``.

For many keys at once, mint and remove by prefix:

.. code-block:: python

   cutoff = actor.versions.mint_list_elements_cutoff("memory:")
   actor.versions.remove_list_elements("memory:", up_to=cutoff)
   # attribute lists: mint_attribute_list_elements_cutoff(bucket, prefix)
   # and remove_attribute_list_elements(bucket, prefix, up_to=cutoff)

**What a cut-off guarantees.** A mint returns a value at or above every
version stored for the item (or under every key with the prefix) at that
moment, also when the listing lags what is stored, and every take that
starts after the mint returned gets an id above it, whatever its process
clock. The second half rests on a stored **floor**: one row per actor
(``v/f/floor``) that a mint raises and never lowers, and that every take
reads once before it mints its id.

Its limits:

- **Every process runs 4.2.** A 4.1 take reads no floor, so a 4.1 process
  whose clock is behind can take a version at or below a cut-off, and the
  removal then removes it. The safe sequence is two deploys: 4.2 everywhere
  first, mints after. A single deploy that also starts minting accepts that
  window for as long as 4.1 processes still run.
- **A take that started before the mint** and lands its head after the
  removal ran can be listed without its content (its bodies were at or
  below the cut-off). This race is accepted, as it is for a purge (``all()``
  shows the version; ``get()`` raises ``VersionNotFound``). Its id is at or
  below the cut-off, so repeating the removal removes the head too.
- **A take in flight with nothing stored.** For an item with no version
  and an actor with no floor, the cut-off comes from the minting process's
  clock; a take already in flight on a process whose clock is behind can
  land at or below it and is then removed.
- **A key renamed between the mint and the removal** keeps its versions
  under the new key: the removal under the old key no longer finds them. A
  key renamed *into* a prefix after a prefix mint brings its versions with
  their ids, and the removal by prefix removes those at or below the
  cut-off.
- **Pins do not protect** a version at or below a cut-off.
- **A removal by prefix** reaches the keys the listing shows (those with a
  marker); rows of a key with no marker are reached by that key's own
  ``remove_all(up_to=)``.
- **A cut-off is a value a mint returned.** ``up_to`` above the actor's
  floor, or given when the actor has no floor (none was minted, or a purge
  removed it), raises ``ValueError`` and removes nothing: mint again. An id
  at or below the floor that no mint returned is the caller's error and
  removes what it names.
- **One cut-off per mint.** The highest of several mints is accepted for
  each of their keys, but it also removes what a key took between its own
  mint and the highest one. Use each key's own cut-off, or mint by prefix;
  there is no mint over a set of keys.
- **Only a wipe removes the floor.** ``purge(keep_floor=True)``, which a
  sign-in's adoption of an actor and ``actingweb-versions purge --live``
  use, keeps it, so a cut-off minted before stays valid and below every
  later take. ``purge()`` without it (the account wipe, a gone actor's
  purge) removes it; a cut-off minted before is then refused.

A floor row that cannot be parsed makes every take of the actor raise
``DbError`` and store nothing, until the row is repaired or removed
(``actingweb-versions purge``; with ``--live`` it removes a floor that does
not parse and keeps one that does).

**What a mint costs.** For one item, the actor check, one read of the
newest version id and the floor's read and conditional write (none when
the floor is already high enough). By prefix, two listing reads (the keys,
and the keys filed under a digest) and one read per key: about 300 keys
take 3 to 13 seconds. The floor's write does not
wait for a throttled table: inside a request while a job's delete
saturates the actor's partition it raises ``DbError`` at once, and the
request is repeated. The compare can lose to another mint five times and
raise ``DbContention``; nothing is returned then, and the call is repeated.
A mint refuses a stored id more than a day ahead of its clock, and an actor
that is gone (``VersioningError``). With versioning off, a mint and a
removal with ``up_to`` raise ``VersioningNotConfigured``.

**Stopping a removal.** A job that must stop (a lease it renews, a time
budget) wraps the removal in ``actingweb.pacing.progress_hook``: the hook is
called while the removal reads and deletes, and after each key of a removal
by prefix (the only call point on PostgreSQL, where a single item's removal
never calls it), and what it raises leaves the block as raised:

.. code-block:: python

   from actingweb import pacing

   with pacing.progress_hook(renew_or_raise):
       actor.versions.remove_list_elements("memory:", up_to=cutoff)

A removal by prefix goes through the keys in the order of their stored
names (a key escaped or filed under a digest sorts apart): one stopped by the hook
or by a pending rename (``VersionRenamePending``) leaves the keys before it
done, and a repeat continues.

``delete_with_versions()`` sends the item's delete only when the store holds
a value, so a repeat after a fault finishes and sends no second delete
diff. A property is deleted through ``actor.properties``, so its diff is
registered as ``del actor.properties[name]`` registers it.

Operators reach the same erasure with ``actingweb-versions purge``
(:doc:`database-maintenance`).

List elements
=============

A list element has no identity of its own across moves, so its history is
filed under a **key the application passes**: actor-wide for property
lists, bucket-wide for attribute lists. The list itself is never touched:
inserts, moves, deletes and a whole-list delete or ``clear()`` leave every
history as it was.

.. code-block:: python

   history = actor.versions.list_element("memory:42")
   history.take(item, position=7, list_name="memories", metadata={"why": "edit"})

   actor.versions.attribute_list_element("docs", "doc:9").take(doc)

   actor.versions.list_elements(prefix="memory:")
   actor.versions.attribute_list_elements("docs")

Choose a key that is never reused (the element's own id, say) and namespace
it by kind (``memory:42``, ``doc:9``): two elements filed under one key
share one history. A key is stored as given, in plain text, unlike the key
``append_once()`` hashes; it follows the same rule (at most 512 characters,
no control characters). Pass what a restore needs (the element as you would
write it, its position and list name), not fields you can derive.

Element content is any JSON value up to ``max_bytes``; a row's size does
not bound it, since a list spans a large element over several rows. Raise
``max_bytes`` to the largest element you version. The application writes a
version back with the list's own calls.

Editing with history
--------------------

.. code-block:: python

   memories = actor.property_lists.memories
   handle, value = memories.item_at(handle)      # resolve a handle read with resolve=False
   info = actor.versions.list_element("memory:42").take(value)
   if not memories.update_by_handle(handle, new_value):
       actor.versions.list_element("memory:42").remove(info.id)

Take the value the handle read: ``items_with_handles(resolve=False)``
leaves a spanned item's slot ``UNRESOLVED``, so read it with ``item_at()``
first. A duplicate version left by a lost write costs a slot at the limit:
an older unpinned version may already be gone, so pin what must not be
trimmed.

Moving an element to another key
--------------------------------

.. code-block:: python

   moved = actor.versions.list_element("memory:42").rename("memory:57")

``rename()`` moves every version with its id, timestamp, digest and pin. It
records the new key in the old key's marker first, so an interrupted rename
is listed (``VersionedItem.renaming_to``) and a repeat of the same call
finishes it. While it is pending, a take, ``pin()``, ``unpin()``,
``remove()`` or ``remove_all()`` under the old key, or a rename to another
key, raises ``VersionRenamePending``. A rename that cannot finish in one call
(versions still arriving, or a marker that keeps changing) raises
``DbContention`` with what it copied kept; repeat it. A new key
that already has versions raises ``VersionKeyExists`` when the old key holds
versions too, also when a take on the new key lands while the rename writes
its record (the record is then taken back). An old key that holds no
versions returns 0 whatever the new key holds, so a repeat of a rename that
finished is not an error; only a pending rename to another key is refused
first.

Re-key in an order that needs no record of a rename owed: rename the history
before you change the element's own id, or after it, in the same request,
and repeat the rename on a retry.

A take that read the old key before the rename started and wrote after its
last read stays under the old key, listed; nothing is lost.

Removing a deleted list's histories
-----------------------------------

.. code-block:: python

   actor.versions.remove_list_elements("memory:")
   actor.versions.remove_attribute_list_elements("docs", "doc:")

A prefix is required; an empty one raises ``ValueError``.

Keeping deleted items for a period
==================================

There is no time-based retention in the library. A sweep built on the
listings keeps deleted items for a period: mark the take before a delete in
its metadata, then remove the histories whose newest version is that mark
and old enough:

.. code-block:: python

   info = item.take(metadata={"deleted": True})
   item.all()                         # repairs the listing if the marker write was lost
   del actor.properties["profile"]

   # Later, per actor (a scheduled job):
   cutoff = datetime.now(UTC) - timedelta(days=30)
   for entry in actor.versions.properties():
       newest = entry.newest
       if (newest.metadata or {}).get("deleted") and newest.timestamp < cutoff:
           actor.versions.property(entry.name).remove_all()

Call ``all()`` after a take that precedes a delete: the listing can lag a
take whose marker write was lost, and a deleted item never takes again to
repair it.

To bring a deleted item back, write its content back and take the mark off
its history: remove the marked version (``item.remove(info.id)``, then
``item.all()`` for the same reason), or take again without the mark. Until
one of the two has happened the sweep still counts the item as deleted.

The sweep reaches the actors the application visits. The deleted content of
an account no job visits stays until one does or the account is deleted.
An operator job can take the ids of every actor with versions from
``actingweb-versions report`` (a table scan and a read of each actor's
version heads, with an operator credential; :doc:`database-maintenance`).
The sweep can also check that the item is still absent before it removes a
history, at one read per candidate.

Storage
=======

Versions live in the hidden partition ``{actor_id}$ver`` of the properties
table, attribute and element versions included. A backup or copy of one
actor must include ``{actor_id}$ver`` (and ``{actor_id}$aux``, the list side
partition); version rows written after the actor's creation are cleared by
a create with that id. A tool that replaces an actor's rows in the store
without creating the actor copies ``{actor_id}$ver`` as well, or clears it
(``actingweb-versions purge --actor <actor_id> --live --apply``, run with
the application's environment); otherwise the earlier rows stay, under the
keys of whatever it wrote. Replica buckets (``remote:``), the library's own
buckets and system actors are refused (``NotVersionable``).

See also
========

- :doc:`property-lists` -- handles, ``update_by_handle`` and ``item_at``
- :doc:`database-maintenance` -- ``actingweb-versions`` and orphan reports
- :doc:`../reference/database-backends` -- the partition and the index
