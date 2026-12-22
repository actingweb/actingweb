========================
Actor Deletion Semantics
========================

**Audience**: Applications that do external cleanup when an account is deleted —
cancelling a payment subscription, revoking an IdP grant, deleting remote files.

This page states the contract you may rely on: what deletion does, in what
order, what ``get_by_id()`` reports while it happens, and how to write a guard
that suppresses late writes for an actor that is gone.

.. contents:: On this page
   :local:
   :depth: 2

The short version
=================

.. list-table::
   :header-rows: 1
   :widths: 45 55

   * - Question
     - Answer
   * - Does ``get_by_id()`` return ``None`` during deletion?
     - **No.** The actor row is removed last, so it resolves throughout.
   * - Does ``get_by_id()`` return ``None`` on a failed read?
     - **Yes** — indistinguishable from "does not exist".
   * - How do I check "was this actor deleted?"
     - :meth:`~actingweb.interface.ActorInterface.get_deletion_status`
   * - Where do I put external cleanup?
     - The ``actor_deleted_complete`` hook, not ``actor_deleted``.
   * - Do attribute/property writes check the actor exists?
     - **No.** See :ref:`no-referential-integrity`.
   * - Can the account be closed at once and wiped later?
     - **Yes, from 4.2**, with ``with_deferred_deletion()``. See
       :ref:`deferred-deletion`.
   * - Can the application refuse a deletion?
     - **Yes, from 4.2**: the ``actor_delete_requested`` hook, asked before
       every HTTP ``DELETE`` (setting on or off) and every
       :meth:`~actingweb.interface.ActingWebApp.begin_deletion`.

Do not write a guard of the form ``if ActorInterface.get_by_id(actor_id,
config) is None: return``. The two rows above explain why: it fails open during
the window it exists for, and closed on an unrelated infrastructure fault.

.. _deletion-ordering:

What deletion does, in order
============================

``DELETE /<actor_id>`` (and every other path through the deletion finisher: a
sign-in's replacement, a sign-in that finishes a stalled wipe,
``actingweb-deletions resume``) runs these steps in this order. A programmatic
:meth:`actingweb.interface.ActorInterface.delete` runs the reads, the
tombstone write and the wipe (steps 1, 2 and 5-10) and no hooks, token revoke
or client cleanup:

#. Read the actor's trusts and subscriptions, strictly: a fault answers 503
   with nothing written.
#. **Write a deletion tombstone.** On the HTTP path, and when a sign-in
   replaces an unvouched actor, this happens *before the* ``actor_deleted``
   *hook runs* — so an external call made from that hook, and any provider
   callback racing it, already sees ``DELETED``.
#. Run the ``actor_deleted`` lifecycle hook (HTTP path, and a sign-in that
   replaces an unvouched actor; see :doc:`hooks-reference`).
#. Revoke the actor's MCP and SPA tokens and remove its OAuth2 clients'
   index rows (4.0; the HTTP path, a sign-in and the operator command).
#. Delete peer-trustee relationships.
#. Delete properties and property lists, then the actor's property-list
   side partition (``{actor_id}$aux``: spanned items' body rows and key
   rows), swept until empty, at most three passes.
#. Delete subscriptions.
#. Delete trust relationships, including reciprocal ones on peers.
#. Delete all attribute buckets: every attribute row under the actor's id,
   so peers' replicas (``remote:<peer_id>``) and attribute lists with their
   ``<bucket>$aux`` side buckets go with them. Then (4.1) every version of
   the actor's history (``{actor_id}$ver``), with versioning on or off; a
   fault stops the delete with the row in place, as any step's fault does.
   A version taken after this step leaves rows that a later create of the
   id, or ``actingweb-versions purge``, removes.
#. **Delete the actor row** — last.
#. Run the ``actor_deleted_complete`` lifecycle hook (HTTP path, and a sign-in that
   replaces an unvouched actor; see :doc:`hooks-reference`).

Two consequences follow from the row going last, and both are contract:

- The actor **remains resolvable for the whole of steps 1–7**.
  ``ActorInterface.get_by_id()`` returns an actor, and reading its properties
  returns progressively less data as the wipe proceeds.
- Deletion is **retriable**. If a step fails, the actor row is still there and
  ``DELETE`` can be issued again. Removing the row first would strand the
  remaining rows with nothing pointing at them.

Resuming a stalled wipe (4.0)
------------------------------

The tombstone written by 4.0 records why it was written (``deleted`` or
``replaced_at_adoption``), whether peers are notified, the ``actor_deleted``
keyword arguments, the actor's OAuth2 client ids and whether
``actor_deleted`` has run. It carries no retention TTL until the actor row is
gone, so a stalled wipe never ages out. One finisher at a time holds its
two-minute lease, renewed after the hook; another one that meets a live lease
answers 503 with ``Retry-After`` (``DeletionInProgress``), and a lapsed lease
(a crashed finisher) is taken over.

Who finishes a stalled wipe:

- a repeated ``DELETE /<id>``;
- a sign-in completion on that actor, which then creates a new actor for the
  creator (a tombstone without a recorded reason, written before 4.0, leaves
  a vouched actor as it is);
- ``actingweb-deletions resume`` (see :doc:`../guides/database-maintenance`),
  which runs no application hooks;
- a re-call of ``Actor.delete()``, which runs no hooks either.

``Actor.delete``'s own tombstone write only moves ``deleted_at`` to the start
of the wipe; it never changes what the first write recorded, so a replacement
victim's peers, whose URLs a squatter chose, are never notified, also when the
wipe is resumed.

The window is not narrow, and it is not hypothetical: it is seconds wide for an
actor with a real property set, and the documented cleanup pattern *enters it
deliberately*. ``actor_deleted`` is where an application cancels an external
subscription; cancelling triggers an asynchronous provider webhook that arrives
back into the window and writes rows that outlive the actor.

Checking whether an actor is gone
=================================

.. code-block:: python

    from actingweb.interface import ActorInterface, DeletionStatus

    def on_provider_webhook(actor_id, payload):
        status = ActorInterface.get_deletion_status(actor_id, config)
        if status == DeletionStatus.DELETED:
            return  # account is gone; drop this late callback
        # NOT_DELETED and UNKNOWN both proceed
        write_entitlement(actor_id, payload)

:meth:`~actingweb.interface.ActorInterface.get_deletion_status` reads a
tombstone written before the wipe begins, and answers with three values:

``DeletionStatus.DELETED``
   A tombstone was found. The actor has been deleted. Suppress the write.

``DeletionStatus.NOT_DELETED``
   The store was read and holds no tombstone. Proceed.

``DeletionStatus.UNKNOWN``
   The store could not be read (throttle, timeout, missing table, credentials).
   **Proceed.**

Cost is one strongly-consistent point read: a single DynamoDB ``GetItem``, or one
primary-key ``SELECT`` on PostgreSQL. Cheap enough for a webhook path.

Why ``UNKNOWN`` means proceed
-----------------------------

This is the part worth internalising, because it is what makes the check
correct rather than merely available.

The two error directions are not symmetric. Treating an unreadable store as
"deleted" **drops real work**: for a payment webhook that is a customer who
paid, an HTTP 200 back to the provider so it never retries, no entitlement, and
nothing logged. Treating it as "proceed" costs at most **one orphan row**, which
an operator sweep can find and remove later.

A tombstone is *positive* evidence, so it has a safe failure direction. An
absence check has none — that asymmetry is precisely what it cannot express, and
why a guard built on ``get_by_id() is None`` cannot be made correct.

Retention
---------

Tombstones live for 30 days
(:data:`actingweb.constants.DELETION_TOMBSTONE_TTL`), comfortably past every
provider's webhook retry window — Stripe retries a failed webhook for up to 3
days, and others are comparable. A tombstone that expired in an hour would
reopen the hole it exists to close.

They are stored under a reserved id that is never itself an actor, so no
deletion can destroy them. A marker kept inside the deleted actor's own
attribute bucket does not survive the wipe it is meant to describe.

On DynamoDB, expiry is native TTL on ``ttl_timestamp``; on PostgreSQL, rows are
reclaimed by an explicit ``delete_expired()`` sweep (see
:doc:`../guides/database-maintenance`), so tombstones accumulate there until one
runs. Either way an expired tombstone is filtered at read time, so TTL means the
same thing on both backends and stale rows never keep suppressing writes.

.. note::

   Re-creating an actor clears its tombstone. Generated actor ids are never
   reused, but ``create(actor_id=...)`` accepts a caller-supplied id.

What ``get_by_id()`` returning ``None`` actually means
======================================================

.. warning::

   ``ActorInterface.get_by_id()`` returns ``None`` for **both** "no such actor"
   and "the read failed". A throttled DynamoDB read, an expired credential and a
   missing table all present as a non-existent actor.

This is deliberate for backward compatibility: raising instead would turn every
transient throttle across authentication, OAuth2 and MCP into an HTTP 500. It is
documented here rather than changed.

What did change: the DynamoDB backend now **logs the swallowed exception at
ERROR** (``Failed to read actor <id> ...``) where it previously returned ``None``
with no log line at any level. That ERROR is your only signal that an existence
check answered "no" for an infrastructure reason — alert on it. A genuine
absence logs nothing.

If you need the distinction programmatically, use ``get_deletion_status()``,
which reports ``UNKNOWN`` rather than guessing.

Lifecycle hooks
===============

Two hooks bracket the wipe, and which one you use matters.

``actor_deleted`` — before, with data
-------------------------------------

Fires **before any data is removed**. The actor is fully readable, so this is
where you *read* what you will need. It receives an ``ActorInterface``.

``actor_deleted_complete`` — after, without
-------------------------------------------

Fires **after the wipe completes**. Receives ``actor=None`` and
``actor_id=<id>``: there is deliberately no ``ActorInterface``, because the
actor no longer exists. This is where external side effects belong.

.. code-block:: python

    @app.lifecycle_hook("actor_deleted")
    def read_what_we_need(actor, **kwargs):
        # Only place the data is still readable.
        _pending[actor.id] = actor.properties.stripe_subscription_id

    @app.lifecycle_hook("actor_deleted_complete")
    def do_external_cleanup(actor, actor_id=None, **kwargs):
        # The actor is definitely gone. A provider callback triggered from
        # here cannot race the wipe.
        subscription_id = _pending.pop(actor_id, None)
        if kwargs.get("reason") == "replaced_at_adoption":
            # A sign-in replaced an actor nobody vouched for (created through
            # POST /). Whatever it held was set up by whoever squatted the
            # address; decide here whether that billing is real.
            return
        if subscription_id:
            stripe.Subscription.delete(subscription_id)

Splitting the work this way removes the race at its source: the callback arrives
after the wipe rather than during it, and the tombstone is there to suppress it.

Both hooks are fire-and-forget — an exception is logged and ``DELETE`` still
returns 204. (``actor_delete_requested``, 4.2, is the one deletion hook that
can stop a ``DELETE``; see :ref:`deferred-deletion`.) Neither fires for
:meth:`actingweb.interface.ActorInterface.delete`; only the HTTP path and the
replacement of an unvouched actor at sign-in (``reason="replaced_at_adoption"``,
``replaced_by_identifier``) run lifecycle hooks, so an application deleting an
actor programmatically owns its own cleanup. A replacement that stops part-way
is re-run by the next sign-in, so the hooks can fire more than once for one old
actor. A tombstone is written on every path.

.. _deferred-deletion:

Deferred deletion (4.2)
=======================

A wipe of a large account can take longer than a gateway lets a request
run. ``with_deferred_deletion()`` splits it: the request **begins** the
deletion, which is quick and closes the account, and the application's own
worker **finishes** it later.

.. code-block:: python

    app = ActingWebApp(...).with_deferred_deletion()

    @app.lifecycle_hook("actor_deletion_begun")
    def queue_the_wipe(actor, **kwargs):
        my_queue.put(actor.id)          # the worker below reads it

    def worker():
        for actor_id in my_queue:
            app.finish_deletion(actor_id)   # idempotent: retry it freely

Begin
-----

HTTP ``DELETE /<actor_id>`` with the setting on, and
:meth:`~actingweb.interface.ActingWebApp.begin_deletion`, run in order:

1. The strict reads of the account's trusts, subscriptions and clients.
2. The ``actor_delete_requested`` hooks. A refusal raises
   ``DeletionRefused``; nothing is written.
3. The deletion marker, with ``deferred`` and ``begun_at``, under a claim.
4. ``actor_deleted``, with the account fully readable.
5. **The park**: the creator is renamed to a reserved value of the form
   ``#closed-<32 hex>`` (it holds no email and no id), the passphrase is
   rotated, and the old creator is released: **the same address can sign up
   again at once** and gets a new account.
6. The token sweep: OAuth2, SPA and MCP tokens of the account are revoked.
7. ``actor_deletion_begun``.
8. One write records the begin complete and releases the claim.

Nothing is wiped. From step 5 on the account is **closed**: every
credential is refused (Basic auth, OAuth2 and SPA tokens, MCP tokens, peer
trust secrets, the open methods and anonymous webhooks answer 403), lookups
by creator and by indexed property no longer find it, and no subscription
callback is sent from it. Every 4.2 process refuses a closed account,
whether the setting is on there or not. A closed account's row is still
there until the wipe: code that took "``get_by_id`` returns ``None``" to
mean "gone" must also check ``ActorInterface.closed`` (or the deletion
record).

A begin cut off after step 3 leaves the deletion **stalled**. A repeated
begin (:meth:`~actingweb.interface.ActingWebApp.begin_deletion`) or a
finish completes it, without asking ``actor_delete_requested`` again and
without running a hook a write recorded as run; before the park (step 5) a
sign-in with the address completes it too. ``actor_deletion_begun`` that
raises leaves the begin incomplete the same way, and a repeated begin calls
it again: start the worker idempotently.

Once the account is closed, nothing a caller sends reaches it: a repeated
``DELETE`` is refused and a sign-in creates a new account. So a begin that
stopped after the park, for example because the hook that queues the
worker raised, waits until the application completes it. Call
:meth:`~actingweb.interface.ActingWebApp.complete_stalled_deletions` on a
schedule (every few minutes): it begins again each deferred deletion whose
begin is not complete, that holds no claim and that began at least
``min_age_seconds`` (default 300) ago, so ``actor_deletion_begun`` runs
once more, and returns the ids whose begin is complete afterwards.
``actingweb-deletions report`` lists such deletions as ``stalled``.

Accepted by ``actor_delete_requested`` is not yet
begun: a hook that records the request should not treat it as done.

Finish
------

:meth:`~actingweb.interface.ActingWebApp.finish_deletion` completes what
begin left (never one of begin's hooks), sweeps the tokens once more, calls
``before_wipe(actor_id)`` under the claim, wipes the account with its row
last, records the finish and runs ``actor_deleted_complete``. It works with
the setting off, with the row already gone, and on a closed account whose
marker is gone; a finished deletion is left as it is. It raises
``DeletionNotBegun`` for a live account no deletion began, and
``DeletionInProgress`` (``retry_after``) while another begin or finish holds
the claim. The begin holds it through ``actor_deletion_begun`` until its
last write, so a worker the hook starts inline is refused; while only that
tail is left, ``retry_after`` is at most 2 seconds, not the whole claim.

``actor_deleted_complete`` runs once per finish. When the store faults on
recording the finish, the row is already gone and the hook has run; a later
finish records it and runs the hook again, so on that fault it runs at
least once. ``before_wipe`` should return within the claim (120 s): when it
takes longer and another finisher takes the claim meanwhile, this finish
stops before the wipe with ``DeletionInProgress``. Make calls to outside
providers, whose timeouts and retries can exceed that, before
``finish_deletion`` rather than in ``before_wipe``.

``progress`` is called during the wipe at most once a second: on DynamoDB
inside the paced deletes and between attribute rows, on PostgreSQL between
the wipe's steps. Use it to renew your worker's own claim (a queue
message's visibility, a job lease). **Raise from it, or from**
``before_wipe``, **to stop**: the exception reaches the caller as raised,
the claim is released and a later call continues.

The smallest finisher, retrying while a claim is held:

.. code-block:: python

    from actingweb.interface import DeletionInProgress

    def finish(actor_id):
        while True:
            try:
                return app.finish_deletion(actor_id)
            except DeletionInProgress as e:
                time.sleep(e.retry_after)

Where a deletion stands
-----------------------

:meth:`~actingweb.interface.ActingWebApp.get_deletion_record` (and
``ActorInterface.get_deletion_record(actor_id, config)``) returns a
``DeletionRecord``: ``state``, ``row_exists``, ``deferred``,
``begin_complete``, ``begun_at``, ``finished_at`` and ``lease_seconds``. It
is decided by the account row first, and is for in-process use: never serve
it to a caller not authenticated for the account.

.. list-table::
   :header-rows: 1
   :widths: 30 22 22 26

   * - The account
     - ``DeletionState``
     - ``get_deletion_status()``
     - ``actingweb-deletions``
   * - Live, no deletion
     - ``LIVE``
     - ``NOT_DELETED``
     - not listed
   * - Closed (begun), waiting for the worker; ``closed`` is true
     - ``PENDING``
     - ``DELETED``
     - ``waiting``
   * - Marked, begin not complete
     - ``PENDING``
     - ``DELETED``
     - ``stalled``
   * - A begin or finish holds the claim
     - ``IN_PROGRESS``
     - ``DELETED``
     - ``in progress``
   * - Row gone. ``finished_at`` is ``None`` while a finish is owed, and
       also when no marker is left (30 days after the finish) or the id
       never had one; ``deferred`` is then false, and a finish returns
       without a write
     - ``GONE``
     - ``DELETED``
     - ``unfinished`` until recorded
   * - The store could not be read
     - ``UNKNOWN``
     - ``UNKNOWN``
     - exit 2

What a client sees
------------------

``DELETE`` answers 204 once the begin returns. A repeat with the same
credentials is refused (401 or 403): the account is closed, so **a 401 or
403 on a repeated** ``DELETE`` **means the deletion began**. A refusal by
``actor_delete_requested`` answers 403 with the ``X-ActingWeb-Error``
header and a JSON body whose ``error`` and ``code`` are
``deletion_refused``, with ``reason`` only when a ``DeletionRefused`` gave
one (an admin peer can read it). A hook that raises anything else answers
500 with a fixed text, and nothing has changed. Two begins that race: the
second answers 503 with ``Retry-After``.

Hooks and the parked creator
----------------------------

``actor_delete_requested(actor) -> bool | None`` sees the live account:
return ``False`` or raise ``DeletionRefused(reason)`` to refuse; a
``DbError`` propagates, and any other exception propagates too (it is no
refusal) and nothing changes. With the setting off the HTTP ``DELETE`` asks
it as well before wiping. ``actor_deleted`` runs before the park and sees
the real creator. ``actor_deletion_begun(actor)``, ``before_wipe`` and
``actor_deleted_complete`` run after it: the actor they see has the parked
creator. Only the creator is parked: the account's properties (an email
property among them) stay readable until the wipe, in
``actor_deletion_begun`` and ``before_wipe``. Read the creator itself in
``actor_deleted``.

Calls that do not wait
----------------------

The one-call finisher behind a sign-in's replacement, a programmatic
``actingweb.deletion_finish.finish_deletion(actor, ...)`` and the operator
command's resume never wipe a deferred deletion silently: the one-call
finisher completes its begin and raises ``DeletionDeferred``; a sign-in with
the address then creates the new account. ``actingweb-deletions resume``
skips deferred deletions unless their id is named. A direct
:meth:`~actingweb.interface.ActorInterface.delete` of a waiting account
still wipes it, without hooks.

Deploying it
------------

A 4.1 process ignores a deferred deletion and wipes it when it meets one (a
repeated ``DELETE``, a sign-in, the operator command), without the
application's ``before_wipe``. **The safe sequence is two deploys**: 4.2
everywhere with the setting off, then the setting on. One deploy that does
both accepts that window for as long as 4.1 processes remain. Nothing
stored enforces either order. With the setting on and no
``actor_deletion_begun`` hook registered, start-up logs one WARNING: no
worker would ever finish a deletion.

.. _no-referential-integrity:

Actor-scoped writes have no referential integrity
=================================================

.. warning::

   Attribute and property writes do **not** validate that the actor exists. An
   unknown or deleted ``actor_id`` creates rows that nothing will ever clean up.

``actor_id`` is a key prefix, not a foreign key. This holds on both backends:
PostgreSQL declares ``ON DELETE CASCADE`` only on ``property_lookup``, so the
wipe steps in :ref:`deletion-ordering` are what actually removes an actor's
data — not the database.

Two ways this bites:

- **Test fixtures.** Generating ``test-actor-<n>`` ids without creating actors,
  then passing them to code that writes attributes, leaves permanent rows. This
  accumulates silently — one such fixture produced 228 orphan rows under 114
  ids, unnoticed for five months.
- **Late writes.** A webhook for an actor deleted an hour ago succeeds and
  creates rows, unless guarded as above.

If you write actor-scoped data from a path that is not already inside a
request for that actor, guard it. ``get_deletion_status()`` covers deleted
actors; ids that never existed need your own check.

Finding orphaned rows
=====================

``actingweb-verify-orphans`` (also ``python scripts/verify_orphans.py``,
:mod:`actingweb.maintenance.verify_orphans`) sweeps property, attribute and
trust rows across the WHOLE table — not one actor's partition — for rows
whose ``actor_id`` is absent from the actor table::

    poetry run python scripts/verify_orphans.py
    poetry run python scripts/verify_orphans.py --rps 200 \
        --checkpoint-file .verify_orphans.checkpoint.json

Run it under the SAME environment as the application (``DATABASE_BACKEND``
and its connection settings), but under an **operator credential**, not the
application's runtime role: the full-table scans need ``Scan``/``Query``
read permission on the actor, property, attribute and trust tables, which a
locked-down serving-path role deliberately lacks. It is a long-running,
checkpointed CLI for a persistent shell — do not invoke it from a
lambda-like runtime. It classifies orphans only; it does not replace
:doc:`../guides/database-maintenance` (TTL cleanup) or
``actingweb-verify-property-lists`` (per-actor list index integrity; with
``--attributes``, the attribute lists too).

A property row whose actor id ends in ``$aux`` belongs to that actor's
property-list side partition. It is reported only when the actor itself is
gone, and under the raw ``{actor_id}$aux`` key, which is the partition key
to delete it by. Such rows are left by a pre-4.0 process deleting an actor
during a rolling deploy, by a spanned write landing after an actor delete's
last sweep pass, or by a crash between the two partitions' deletes; actor
deletion assumes the actor is quiescent, as before. Remove them as any
orphan property row. An attribute list's side rows (4.0) are not in a
separate partition: they sit in the bucket ``<bucket>$aux`` under the
actor's own id, are removed with the actor's attribute buckets, and are
reported, when orphaned, under that actor id like any attribute row.

Four edge cases drove its design, and each is a way to delete live data if
gotten wrong:

#. **An empty or failed actor-table read must never be read as "zero
   orphans."** "Every row is orphaned" is the catastrophic misreading of an
   actor-table read that failed or came back empty — a clean-looking report
   from a broken read is worse than an error, because nothing about it looks
   wrong. The tool fails closed instead: it refuses to sweep and exits with
   status 2, which is deliberately distinct from "orphans found" (status 1)
   and "clean" (status 0).
#. **Exclude reserved ids unconditionally.** Ids prefixed ``_actingweb_`` hold
   live system data — some are real actors (``ACTINGWEB_SYSTEM_ACTOR``,
   ``OAUTH2_SYSTEM_ACTOR``), some (``DELETED_ACTORS_STORE``, a consumer's own
   registries) deliberately are not in the actors table at all. The tool
   matches on the prefix, not the closed list of known names, and reports
   them in a separate section — never as orphans.
#. **Use consistent reads.** An eventually-consistent scan can show a
   seconds-old actor as absent. Every read this tool issues — the actor-id
   enumeration and all three row sweeps — asks for a consistent read.
#. **Never automate it.** ``create()`` writes the actor row first and
   ``delete()`` removes it last, so an actor mid-create or mid-delete always
   still has its row — that ordering is what makes classification safe at all.
   It is still a point-in-time judgement about rows another process may be
   writing. There is no ``--delete`` flag and no code path in the tool
   deletes a row. Run it deliberately, review the output, then delete
   reviewed rows with your own tooling.

One consequence of checkpointing to know about: when orphans are found,
the checkpoint file is **kept** (so an interrupted review can resume), and
a re-run against a checkpoint in which every table is already complete
scans nothing — it would just replay the earlier findings. The tool
detects this, warns ``REPLAYED FROM CHECKPOINT``, and exits with status 3
(distinct from 0/1/2) instead of passing the stale report off as current.
After you have removed the reported rows, **delete the checkpoint file**,
then re-run for a fresh scan.

See also
========

- :doc:`hooks-reference` — all lifecycle events
- :doc:`../guides/hooks` — hook patterns
- :doc:`database-backends` — required tables and schema
- :doc:`../guides/database-maintenance` — TTL sweeps on PostgreSQL, and the
  orphan scan's operational envelope
