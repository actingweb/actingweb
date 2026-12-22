# Research: Deletions an application can finish after the answer

**Date:** 2026-12-20
**Feature:** thoughts/features/2026-12-20-deferred-deletion-and-version-cutoff.md
**Branch:** master
**Commit:** 1253563

**This note is the triage record of an inbound report.**
`thoughts/inbound/deferred-deletion-and-version-cutoff.md` was filed on
2026-12-20 from the `actingweb_mcp` (Emm AI) repository by Greger Wedel
with Claude, out of that repository's plan
`2026-12-20-background-jobs-and-fargate` (Phase 1) and research
`2026-12-19-background-jobs-and-fargate`, read against `actingweb` 4.1.0.
Every claim in it was checked against the tree at `1253563`; the table
under "Triage of the report" says what each check changed. The report is
deleted with this note; this is the surviving record.

**How it was done.** Code was read, not run. Six read-only agents each
took one area; the claims the decisions rest on were then re-read by hand
(R2's text, the marker codec, the operator scan, the reverse-lookup
collision). "Inferred" and "not verified" mark what nobody reproduced.
The owner asked for the research to proceed without questions, so every
recommendation below is **deduced, not confirmed**.

## Research Questions

1. **Does version removal behave as the report says, and can it take a
   cut-off?** — Mostly yes; stranding is DynamoDB-only for `remove_all`,
   and the grace is measured from the version id's clock, not from the
   interruption. The by-id selection already exists. See "Version removal".
2. **Is a floor needed for a minted cut-off, and where can it live?** —
   Yes, by the minting code. Nothing stored is read by takes of every key
   under a prefix, and a 4.1 process drops an unknown marker field at its
   next rewrite. See "Minting a cut-off".
3. **What does the one-call finisher do, and can it become begin and
   finish?** — The order is confirmed with four corrections. The marker
   records two things today (`hook_fired`, `finished_at`); the rest is
   redone on a repeat. See "The finisher".
4. **Can a deletion wait for a worker?** — Not today: with begin's lease
   released, a 4.1 `DELETE`, a 4.1 provider sign-in and
   `actingweb-deletions resume` all read the account as stalled and wipe
   it. See "Waiting is indistinguishable from stalled".
5. **Can the creator address be released at begin?** — Only as a rename
   on PostgreSQL. It reverses the owner's recorded decision R2 of
   2026-11-02. The existing parked form contains the email. See "The
   creator address".
6. **Does a new account's email get its reverse-lookup row (proof point
   3)?** — No, on both backends, and it stays unindexed after the wipe.
   See "The indexed email property".
7. **Which callers does a marked account still admit?** — All of them
   while the row loads: no authenticating path reads the marker, and
   there is no single choke point. More paths than the report names. See
   "Who a marked account admits".
8. **What does a refusal do to a peer on 4.1?** — A 404 makes it drop its
   trust on the next poll and read a single-property baseline as deleted;
   a 403 or 503 keeps the trust. See "What a peer does with a refusal".
9. **Which attribute delete loops does an account deletion reach?** — Two,
   both unconditional. The paced loop is bound to the property model. See
   "Attribute rows".
10. **What can a batch take share?** — The two marker reads at once; the
    per-item Query is the read AC-53 turns on. Timing is known by call
    count only. See "A batch take".
11. **Hook counts across a crash** — `actor_deleted` zero or more,
    `actor_deleted_complete` at most once with one narrow double. See
    "Hooks".
12. **What a 4.1 process does with what 4.2 would write** — Tombstone
    fields are carried; marker fields are dropped; a waiting deletion is
    wiped. See "Release shape".
13. **Per-peer timeout in the wipe** — 5 s connect, 10 s read, one try,
    sequential; the lease survives one dead peer.
14. **Can the time between marker and finish be observed?** — Not today:
    `restamp` moves `deleted_at` to the wipe's start, so the begin time is
    not kept. Unanswered as a design; a field is needed.
15. **Consumer questions** (prefix removal needed? one candidate enough?
    does the refusable hook replace the handed value?) — unanswered: they
    need the consumer.

## Summary

The hypothesis holds in outline and fails in four places. It holds where
the code already has the pieces: every version row carries its id in its
name and the by-id sweep branch exists; the tombstone's writes are
compare-and-swap merges that carry unknown fields; every wipe step is
idempotent with the row last; the steps of a begin already precede the
wipe in one block. It fails where the report assumed more than is there.
First, **a deletion cannot wait**: nothing tells a marked account whose
lease was released on purpose from a stalled one, and three existing
actors (a repeated `DELETE`, a provider sign-in, the operator command)
finish any stalled deletion they meet, the last without hooks. Second,
**a prefix cut-off has nowhere to live**: a take reads only its own
item's heads before minting, so "below every version taken later" needs
either a stored floor that every take under the prefix reads (a new row
kind and a read per take) or a weaker promise. Third, **the address
release reverses a recorded owner decision** (R2) and, as a rename, makes
the documented HTTP retry of a `DELETE` unable to authenticate. Fourth,
**proof point 3 fails on both backends** and is not fixed by dropping
lookup rows at begin.

The user experience passes through more code than the feature's three
refusal criteria cover. Refusing a marked account means either a strict
read of the marker on every authenticated request (a per-use read of this
kind was offered and declined on 2026-11-02, decision R3) or reading a
state the row already carries. Begin rewrites the row's creator anyway,
which makes the parked creator a candidate signal at no extra read.

Of the success measures, the answer time, the orphan count and the
consumer's grep are observable today. The time a marked account waits is
not. Size: about 1,500 to 2,400 library lines lean and 1,900 to 3,500 as
written, against 2,950 for the version-history PR (#194); the floor has
no precedent and leaves the upper bound open.

## Triage of the report

Verdicts: **C** confirmed, **P** partly, **W** wrong.

| # | Claim | Verdict | What the check changed |
| --- | --- | --- | --- |
| 1 | `remove_all` deletes heads, bodies, then the marker; no cut-off | C | `versions.py:1639-1672`. One `batch_delete` of heads then bodies, not separate calls |
| 1 | `_rows_to_sweep` takes a set of versions | C | `:1674`; two callers (`:1662`, `:2081`) |
| 1 | One-by-one `remove` strands bodies; a repeat raises `VersionNotFound` | C | Both backends (`:1499-1509`, `:1617-1621`). The same gap is in `_trim` and a faulted take |
| 1 | No public call deletes stranded bodies | P | `remove_all` sweeps them once their ids are 15 minutes old; `purge` at once. Missing: by-id removal of one version's bodies |
| 2 | A headless body is swept only past the grace | C | `:1690`, `:580-584` |
| 2 | "A repeat within 15 minutes skips them" | P | The age is the id's clock part on the sweeper's clock, not time since the stop. Only versions *taken* in the last 15 minutes are skipped |
| 2 | Heads go first, so a stop leaves bodies | P | DynamoDB only (25 names a request, in order; a request may apply in part). PostgreSQL is one statement. A deliberate stop has a seam on DynamoDB only |
| 2 | Afterwards the rows are in no listing | P | In no application listing; `actingweb-versions report` counts them as orphan bodies, and a later `remove_all` reaches them. Removal by prefix does not |
| 3 | Ids are minted above the highest stored head (`property_list_span.py:362-372`) | P | Right behaviour, wrong file: `next_id_above` is `versions.py:362-372`. Per item only |
| 3 | No floor after a full removal; only the clock orders ids | C | `:367-368`, `:1667-1670` |
| 3 | A marker can lag its heads | C | `:1367-1403`, `:1341-1350`; docstring at `:1523-1524` |
| 3 | An unfinished first take has no listed version | C | Marker `newest: null`, skipped at `:788-789` |
| 3 | `MAX_ROW_BYTES = 409_600` | C | DynamoDB; `None` on PostgreSQL |
| 3 | A floor is needed (inferred) | C | Four sequences in which a later take lands at or below a cut-off; see below |
| 4 | `finish_deletion` does everything in one call, 120 s lease | C | `deletion_finish.py:51-250`, `constants.py:301` |
| 3 | The listing carries each item's newest version | C | From the marker (`versions.py:219-232`, `:783-802`), which is why it can lag |
| 4 | HTTP `DELETE` calls the finisher in the request (`root.py:138`) | C | `handlers/root.py:138-148` |
| 4 | Session-generation bump, revocation and client removal at `:204-210` | C | None of the three records its completion; each is redone on a repeat |
| 4 | Order "wipe, address release, `actor_deleted_complete`" | P | `mark_finished` sits before the hook; the release is a side effect of the row delete, not a finisher step |
| 4 | Not exported or documented | P | In the module's `__all__`; in no package export and no docs page |
| 4 | `resume` runs no hooks | C | `maintenance/deletions.py:260` |
| 4 | `progress_hook` replaces the caller's; finish sets its own | C | `pacing.py:66`, `deletion_finish.py:216` |
| 4 | "A worker can neither renew its own lease nor stop" | P | The finisher renews its own lease. The caller cannot get its callable invoked or stop the wipe |
| 4 | One call per peer relationship before any data goes | P | Properties and subscriptions are deleted first; only the trustee calls precede data. Timeout (5, 10), one try |
| 5 | The creator record is released last | C | DynamoDB: after the row delete, a fault only logged. PostgreSQL has no record: the row is the holder |
| 5 | No release without a successor | P | Three exist (a rename to an exempt value, `release_stale_creator`, the handback eviction); none tied to a deletion |
| 5 | `modify_creator` can rename in one step | P | It refuses reserved values, so it cannot write a parked one |
| 5 | Sign-in on a stalled wipe: 503, a wipe in the sign-in, or a new account first | C | Which one depends on whether the `_internal` bucket survives. On the swap path the successor may exist before the 503 (inferred) |
| 5 | New account's `email` stored without a lookup row on DynamoDB (inferred) | C | Wrong cite (collision at `db/dynamodb/property.py:601-640`). PostgreSQL does the same |
| 6 | Trust secret, cached MCP token, passphrase: no marker check | C | And five more paths: trustee bearer, provider-token bearer, anonymous webhook, unauthenticated trust request, `/meta` |
| 6 | Trusts removed late (`actor.py:1724`) | C | |
| 6 | Cached MCP token accepted up to 300 s | C | Only in processes other than the one that revoked |

**The three proof points of request 5** (the consumer's owner decides
between a library fix and a fallback on these):

1. *One atomic step, or a state a repeat completes* — partly. A rename is
   one transaction on PostgreSQL. On DynamoDB the old record's release is
   a second step; a repeated rename does not redo it, the idempotent
   `release_stale_creator` does. Met if begin calls that on a repeat.
2. *No path reaches the old account by email or the parked value* — not
   met by the release alone. By email: met after a rename. By the parked
   value: Basic auth with it and the old passphrase still matches, and
   `GET /<id>` shows it. Needs Decision 3.
3. *A new account's email lookup works* — fails on both backends, and
   stays failed after the wipe. Needs Decision 5.

**What survives:** all six requests are real needs against 4.1.0. None
is a bug in 4.1.0 as documented: each describes behaviour the 4.1 docs
state or a capability that does not exist.

## Detailed Findings

### Version removal

- `_remove_all` (`actingweb/versions.py:1647-1672`) reads the marker,
  range-reads every row name of the item keys-only, builds the set of
  versions **from head names only** (`:1661-1664`), sends one
  `batch_delete` of heads then bodies, and then deletes the marker if it
  still holds the bytes read at the start. It returns the heads seen.
- `_rows_to_sweep` (`:1674-1695`) already dooms any row whose id is in
  the set, head or body, with or without a head (`:1688-1689`). The grace
  branch (`:1690`) applies only to bodies whose id is not in the set.
- So a cut-off removal is: build the set from **every** row name whose id
  is at or below the cut-off, not from heads. `_sync_marker`
  (`:1405-1463`) already deletes a marker with no heads and otherwise
  points it at the newest head, which is AC-5 and AC-6.
- `purge` deletes heads and bodies in separate calls because a DynamoDB
  request may apply in part (rc2 iterations 1 and 6). That discipline was
  not applied to `_remove_all`.
- The rename refusal sits in the public wrapper (`:1926-1935`), so a new
  argument passes through it unchanged (AC-9).
- **Selecting bodies by id removes the in-flight take's protection.** The
  grace exists for a take that has written bodies and not yet its head
  (`:90-93`; iteration 2, AC-92). A take that minted an id at or below a
  cut-off and is still writing loses its bodies and then writes a head: a
  listed version without content. This bears on AC-8.
- Removal by prefix (`_remove_by_prefix`, `:857-865`) loops over markers
  and calls `remove_all` per key; a cut-off would pass through at `:864`.
  It exists for elements only, stops at the first pending rename with
  earlier keys already removed, and misses rows that have no marker.

### Minting a cut-off

- An id is `{unix_ms:013d}-{16 hex}` (`property_list_span.py:533-536`).
  A take reads the last head name of **its own item** and mints above it
  (`versions.py:1309-1323`, `:362-372`). Bodies, the marker and other
  items are not consulted.
- Sequences in which a later take gets an id at or below a cut-off:
  1. Heads at or below it were removed, then a take on a slow clock:
     nothing is stored, the id is that process's clock.
  2. A prefix cut-off, then a take on a key that had no rows at mint time.
  3. A prefix cut-off is the highest id across keys; key K's own newest
     head is lower and still stored: K's next take is just above K's
     newest, below the cut-off.
  4. A take read its newest before the mint and creates its head after.
- No floor is needed in one case only: the cut-off equals the item's own
  highest stored head and that head is still stored when the take reads.
- Where a floor could live:
  - **The item's marker.** Per item only; today deleted when no head
    remains. Element takes read it before minting (`:1271`); property and
    attribute takes do not.
  - **A row per scope or prefix.** Nothing like it exists. Every take
    under it would read it: one more read per take, which changes the
    pinned call counts (`tests/test_versions_store.py:1339-1345`, VHS-20).
- **A 4.1 process and a marker field.** `parse_marker` ignores unknown
  keys; `Marker` has no place for them and `encode_marker` writes three
  fields (`:490-515`, re-read by hand). A 4.1 process drops the field at
  every take and deletes a headless marker. A 4.1 take reads no floor in
  any case.
- **Pinned literals** (`tests/test_versions_codec.py`). A field written
  only when set leaves them unchanged, as `renaming_to` does. A new row
  in the `v`..`w` range written by a default take changes
  `test_a_take_writes_the_pinned_rows`.

### The finisher

`finish_deletion(actor, ...)` (`actingweb/deletion_finish.py:51-250`), in
order: strict tombstone read and lease claim; strict reads of trusts,
subscriptions and client ids; the leased tombstone; `actor_deleted` and
then `hook_fired: True`; lease renewal; session-generation bump; token
revocation; client-index removal; the wipe under
`pacing.progress_hook(keep_lease)`; `mark_finished`; and
`actor_deleted_complete`.

- **Recorded on the tombstone:** `hook_fired` (after the hook returns)
  and `finished_at`. **Redone on a repeat:** the bump (a new generation
  each time), the revocation, the client removal, every wipe step.
- **It takes a loaded `Actor`** and refuses one without an id
  (`:102-104`), so it cannot be called by id once the row is gone. The
  by-id, hook-less finish exists only inside the operator command
  (`maintenance/deletions.py:203-251`).
- **A finished deletion is not a no-op:** it makes two lease writes and
  needs an `Actor` loaded before the row went (`:112-124`). AC-32 says
  "nothing is written".
- **Lease:** 120 s, "deliberately not configurable" (decision D-a),
  renewed after 40 s by the keeper, released on failure only. Begin
  releasing it on success is new (AC-22).
- **The caller's progress hook:** `pacing._progress` is one slot; the
  finisher's block replaces whatever the caller set. `report_progress`
  has call sites only in the DynamoDB property backend. On PostgreSQL the
  keeper runs only between wipe steps, so **AC-29 and AC-30 hold on
  PostgreSQL only at step boundaries**: a single statement cannot be
  stopped.
- **Per-peer calls:** sequential `requests.delete`, `timeout=(5, 10)`,
  one try, faults folded (`actor.py:1703`, `:1713-1723`, `:3334-3350`).
  The keeper runs before each. A peer that trickles bytes is not bounded
  by 15 s (`requests` behaviour, not verified here).
- **The begin time is not kept:** `restamp` moves `deleted_at` to the
  wipe's start (`deletion.py:504-509`).

### Waiting is indistinguishable from stalled

The operator scan (`maintenance/deletions.py:148-176`, re-read by hand)
classifies a resumable, unfinished tombstone with a live row and no live
lease as `stalled`. `report` exits 1 and `resume --apply` wipes it with
no hooks. A later finish with hooks then meets a finished deletion and
fires nothing. A 4.1 process does the same through two more doors: a
repeated `DELETE /<id>` runs the whole finisher in the request, and a
provider sign-in for a vouched account runs the whole wipe inside the
sign-in and creates a new account (`oauth2.py:2487-2514`). No tombstone
field says "waiting on purpose".

### Hooks

- **`actor_deleted`: zero or more.** The flag is written after the hook
  returns. A `DbError` from a hook propagates and the next finisher runs
  all of them again; a crash between the hook and the flag does too. Zero
  when the finisher has `hooks=None`.
- **`actor_deleted_complete`: at most once on the normal paths**, nothing
  recorded; a crash between `mark_finished` and the hook loses it. One
  path can announce twice (`mark_finished` folds a fault and returns
  True, `deletion.py:596-601`).
- The code matches `docs/reference/hooks-reference.rst:510-512,605-641`
  and `CHANGELOG.rst:1822-1827`. `docs/reference/actor-deletion.rst:259-261`
  says "the hooks can fire more than once" without the distinction.
- **No lifecycle hook can refuse before anything changes.** The generic
  dispatcher logs a non-`DbError` exception and goes on. Nearest
  analogues that do refuse: `oauth2_trust_requested` (its own fail-closed
  dispatcher, `interface/hooks.py:678-690`) and `oauth_success` (False or
  an exception rejects, `handlers/oauth2_callback.py:672-689`).
- **A value from the first hook to the second:** the carrier exists
  (`hook_kwargs`, stored on the tombstone and splatted into both hooks);
  nothing lets a hook write it, and hook return values are dropped
  (`oauth2.py:2049`). Recorded: "not done, needs a design for the
  operator command first" (owner, 2026-11-23,
  `plans/2026-11-23-emm-4-0-rc2-production-observations.md:119-121`).
- **AC-47 today:** `finished_at` plus the actor row's presence, reachable
  only through the undocumented `read_tombstone` and an actor read. The
  five design questions of the todo are all confirmed in the code.

### The creator address

- **How it is held.** DynamoDB: a `creators` record `creator → actor_id`
  beside the row. PostgreSQL: the row itself, under the partial unique
  index `ux_actors_creator`. With uniqueness off, lookups read the row's
  own field on both.
- **So the release can only be a rename of the row's creator** on
  PostgreSQL, and with uniqueness off on either backend. Deleting the
  DynamoDB record and keeping the row's creator leaves the old row
  passing every "creator equals this email" comparison (the
  state-selected callback, a provider token as bearer or cookie, the
  email code and verification link).
- **R2 (owner, 2026-11-02)**, re-read by hand
  (`plans/2026-11-02-3-16-adoption-fault-followups.md:65,98`): "The
  record is not released at tombstone time", because "two actors would
  hold one creator for the wipe's duration". After a rename the old row
  no longer holds the address, which is the stated reason; whether R2
  had further reasons is not recorded in the plan or in
  `research/2026-10-28-tombstone-wipes-and-strict-creator-listing.md`
  (searched, nothing found). Reversing it is the owner's.
- **Live accounts already hold reserved creators.** `#dup-` values are
  written to accounts that stay in use: the holder a trustee handback
  evicts (`actor.py:1487`) and the duplicates the operator's `resolve`
  renames (`maintenance/unique_creators.py:1019`); the PostgreSQL holder
  swap writes one to a replaced account (`db/postgresql/actor.py:358`).
  So "the creator is reserved" does not mean "being deleted".
- **Exempt creators** (`creator`, `trustee`, empty) hold no record and
  are outside the unique index; such an account has nothing to release,
  and sign-in by email does not find it by that value.
- **The existing parked form** is `<creator>#dup-<sha256(actor_id)[:8]>`
  (`db/creator_rules.py:89-92`): it contains the email and a hash of the
  id, which AC-42 rules out. Values starting with `#` are already
  reserved (`:73-78`), refused from every caller-facing write, skipped
  by the email link and the operator sweeps, and never recorded.
  Constraints on a new form: unique (it is inside the index), at most 255
  characters, non-empty on DynamoDB.
- **Only `Actor.modify` or `DbActor.rename_creator` can write a reserved
  value.** The nearest analogue is `Actor._evict_for_handback`
  (`actor.py:1422-1499`): it renames under a config copy with uniqueness
  off, so no record is written for the parked value, then releases the
  stale record.
- **Atomicity.** PostgreSQL: one transaction. DynamoDB: the rename is one
  transaction and the old record's release a separate step whose fault
  is only logged. A repeated rename does **not** redo the release; the
  idempotent `release_stale_creator` does, and so does the next lookup
  of the old address. A JSON factory post does no lookup and answers 403
  until one of them runs. AC-40 therefore needs begin to call
  `release_stale_creator` on a repeat.
- **The parked value is visible and usable:** `GET /<id>` returns it, the
  state-selected callback's 403 text contains it, and **Basic auth with
  the parked value and the old passphrase matches** (`auth.py:189-194`).
  AC-41 therefore depends on the refusals, or on the passphrase being
  rotated at begin.
- **The HTTP retry.** A repeated `DELETE /<id>` authenticates with
  creator and passphrase before it reaches the finisher (`root.py:98`).
  After the rename the old email no longer matches.
  `tests/integration/test_deletion_resume_http.py:79-93` asserts that
  retry. With a deferred begin, AC-19 holds for in-process callers only.

### The indexed email property

Proof point 3 fails on both backends. The new account's write finds the
lookup row owned by an actor that still holds the value, logs a
collision and stores the property unindexed (`db/dynamodb/property.py:601-640`;
`db/postgresql/property_lookup.py:74-83`). Dropping the old lookup rows
at begin does not help: the next claim calls `owner_holds`, which is true
while the old property row holds the value and the old actor row exists
(`db/dynamodb/property_lookup.py:191-206`, re-read by hand). After the
wipe the new account's value **stays unindexed** until it is written
again or backfilled. The old account's properties are the first data
step of the wipe.

### Who a marked account admits

No request-authenticating path reads the marker while the row loads. The
marker is read by the finisher, by sign-in completions, by the email-code
sign-in and by the MCP bridge when the row is missing.

- **Untouched by token revocation:** trust secrets, the creator
  passphrase, the trustee passphrase as bearer, a provider token whose
  email equals the row's creator, anonymous webhooks, unauthenticated
  trust requests, `/meta`.
- **Removed by it:** MCP and SPA tokens, in the store; a refresh in
  flight mints and then deletes what it minted (the session-generation
  fence). AC-36 holds today.
- **Caches:** the MCP token cache (`handlers/mcp.py:116,130`, 300 s) is
  evicted only in the process that revoked. SPA tokens and trust secrets
  have no cache.
- **No choke point.** `Auth.__init__` covers the REST handlers and the
  custom routes; the MCP handler, the SPA and OAuth endpoints and the
  anonymous webhook load the actor on their own. Nothing on `Actor`
  separates an authenticating load from an internal one, and the
  finisher, the hooks and the operator command rely on loading by id.
- **Outbound too:** a write to a marked account still fans out
  subscription callbacks, and peers' callbacks and writes are accepted,
  until the wipe removes subscriptions and trusts.
- **Cost of a marker read:** one strongly consistent point read
  (`deletion.py:242-265`). The warm MCP request is pinned at one read
  (`tests/test_mcp_per_request_actor.py:129`). The marker lives outside
  the actor, so no existing load returns it.
- **Recorded precedent:** decision R3 of 2026-11-02 declined "checking
  the generation on every token use: one extra consistent read per
  authenticated request" (same plan, `:66,99`). A consumer's request to
  remove the per-request actor read is open
  (`todo/mcp-cache-lifecycle-and-revocation.md:102-107`).
- **A check keyed on "a marker exists" is wrong in three states:** a
  reason-less tombstone on a live vouched actor (R4: left usable on
  purpose), a finished tombstone over a re-created id, and `UNKNOWN`
  (documented as "proceed" for application guards, while the library's
  own fail-closed callers answer 503).

### What a peer does with a refusal

| Status from the marked account | A 4.1 peer |
| --- | --- |
| 404 | What it sees today once the row is gone, only earlier: if all its subscriptions fail with 404 it probes its trust, reads "revoked", deletes its local trust without notifying and fires `trust_deleted`. A single-property baseline fetch is read as "the property is gone" |
| 403 | What it sees today for a secret that no longer matches: sync fails, trust kept. Its row goes when the finish sends the wipe's own `DELETE` |
| 503 | "Unknown: the trust is kept" |

Not traced: a 4.1 peer's callback processor when a low-granularity fetch
back to the marked account is refused.

### Attribute rows

- `Actor.delete` reaches two per-row loops on DynamoDB:
  `DbAttributeBucketList.delete` (always, `db/dynamodb/attribute.py:1119-1128`)
  and `delete_bucket` once or twice per trust relationship (`:942-967`).
  Neither has a server-side condition. It also makes single-row deletes
  per relationship. `delete_attrs` and `delete_by_chain` are not reached.
- `delete_attrs` carries the bucket condition that guards the
  composite-key collision; `BatchWriteItem` cannot express it.
  `delete_by_chain` has an ordering and count contract.
- `actingweb/pacing.py` is backend-neutral and the lease-keeper block
  already encloses the attribute deletes. `_paced_batch_delete` is bound
  to the `Property` model in four places (`db/dynamodb/property.py:119,123,132,141`).
- The protocol methods exist already, so batching inside them adds no
  method for a custom backend.
- **Deployment fact:** `docs/quickstart/configuration.rst:245` lists
  `BatchWriteItem` for the properties table only. Batched attribute
  deletes need it on the attributes table.

### A batch take

An element take makes 6 DynamoDB calls today (2 `GetItem`, 2 conditional
`PutItem`, 1 `Query`, 1 conditional `UpdateItem`). The 298 ms was
measured on rc1 with 7.

- **Marker reads (2):** one range read of markers under a prefix exists
  (`VersionStore._markers`, `versions.py:743-781`) and returns what both
  reads need.
- **The per-item Query:** supplies the id base and, under a limit, the
  count. Replacing it means the marker (which can lag, and carries no
  count) or one keys-only range read across keys (every head and body
  name under the prefix).
- **Writes:** all three are conditional, so they cannot be batched. The
  marker create fails its condition on every take after an item's first.
- **Arithmetic, by call count only** (no per-operation timing exists):
  298 / 7 ≈ 43 ms a call. Sharing both marker reads leaves 4 calls
  (about 170 ms, 85 s per 500, about 170 elements inside 29 s); sharing
  all reads leaves 3 (128 ms, 64 s, about 227); also skipping the marker
  create where the marker exists leaves 2 (85 ms, 43 s, about 340).
- Nothing in `versions.py` returns a per-item result list; the nearest
  multi-key call raises at the first fault with no partial report.

### Release shape

Against the rule in `CLAUDE.md` ("Release") and `CONTRIBUTING.rst:183-205`:

- **New names** (a setting, two hooks, begin, finish, a mint call, a
  batch take, a deletion record): a minor.
- **If the refusals and the release apply to every deletion:** an
  unchanged application sees sign-in during a stalled wipe create a new
  account at once instead of resuming; a `DELETE` retry over HTTP fail
  to authenticate; a JSON factory post answer 201 instead of 403; a new
  read on every authenticated request; and requests refused during the
  in-request window. That is "a default changes what an unchanged
  application does": a major.
- **If only under the setting:** an application with the setting off
  sees none of it, provided the one-call finisher keeps releasing with
  the row.
- **Mixed fleet:** a 4.1 process wipes a waiting deletion (above) and
  drops a marker floor. VHS-D5 is the precedent: "turned on only when
  every process runs 4.1". Tombstone fields survive a 4.1 process.
- **IAM:** `BatchWriteItem` on the attributes table is needed by an
  unchanged deployment if attribute batching is unconditional.
- **The protocol:** `docs/protocol/actingweb-spec.rst:1041-1057` requires
  204 and sets no deadline for the data; the actor "SHOULD ... stop
  responding to requests". A 204 after begin conforms if the account
  refuses from then on.

## Acceptance Criteria Testability

Harness that exists: `tests/_versions_helpers.py`, `tests/_read_counters.py`
(`count_dynamodb_operations`), the `env` fixture of
`tests/test_deletion_finish.py:40-63`, `_stalled` in
`tests/integration/test_deletion_resume_http.py:56-75` and
`tests/test_deletions_command.py:43-54`, the throttle fakes of
`tests/test_dynamodb_batch_delete_pacing.py`, `wire_pair` and
`trust_helper` in `tests/integration/conftest.py`. Faults are injected
with `patch.object` on the failing call; there is no dedicated helper.

| AC | Code path | Test level and harness |
| --- | --- | --- |
| AC-1 to AC-3 | `versions.py:1647-1695` | unit, `tests/test_versions_store.py::TestRemove`, raw rows via `_ver_rows` |
| AC-4 | unchanged path | existing tests are the baseline (`test_versions_store.py:904-951`) |
| AC-5, AC-6 | `_sync_marker` | unit, `TestListings` |
| AC-7 | stop after heads | no seam: patch `batch_delete` to delete non-body names and raise (`tests/test_versions_removal.py:395-401`). On PostgreSQL the patch makes a gap one statement would not |
| AC-8 | take racing the removal | unit, `tests/test_versions_races.py:175-195`. At risk by design (see "Version removal") |
| AC-9 | `_refuse_pending_rename` | unit, `test_versions_races.py:331-344` |
| AC-10, AC-11 | mint (no code yet) | unit; lagging-marker setup at `test_versions_store.py:953-968` |
| AC-12 | `_take` minting | unit; a slow clock is `patch.object(versions_module, "new_gen", ...)`. No per-process clock: two stores in one process stand in |
| AC-13, AC-21 | no refusable or begin-complete hook exists | unit, `env` fixture; new |
| AC-14 | `deletion_finish.py:125-130` | exists for the one-call form (`test_deletion_finish.py:82`) |
| AC-15 to AC-17 | begin (no code yet) | unit; no test today stops between revocation and the wipe |
| AC-18 | today a fault after the marker raises | integration; `test_deletion_resume_http.py:79-93` asserts the opposite answer for the setting-off case |
| AC-19, AC-20 | resume path | unit, `TestResume` (`:126,162,221`) |
| AC-22 | lease released on failure only | unit, `TestLease`; new for success |
| AC-23, AC-24 | `handlers/root.py:138-148` | integration, `test_deletion_resume_http.py` |
| AC-25 | `finish_deletion` | all of `tests/test_deletion_finish.py` (942 lines) is the regression suite |
| AC-26 | no "begin complete" state | new |
| AC-27, AC-28 | `actor.py:1698-1747`, `deletion_finish.py:236-245` | exist for one-call |
| AC-29 | `deletion_finish.py:216` | `tests/test_versions_removal.py:644-675` **pins the keeper as the hook**; it changes |
| AC-30 | a hook's raise stops | DynamoDB inside deletes (`test_dynamodb_batch_delete_pacing.py:411,733`); PostgreSQL between steps only |
| AC-31 | operator's by-id branch, no hooks | `tests/test_deletions_command.py:125-229`; with hooks is new |
| AC-32 | `deletion_finish.py:112-124` | today two lease writes occur; the tests assert hook counts, not "nothing written" |
| AC-33 to AC-35 | `oauth2.py:1121-1280`, `handlers/oauth_email.py:251-398`, `auth.py:152-204` | integration, `enforced_store`, `test_unique_creator_adoption.py`; no test where the tombstoned account is not found |
| AC-36 | `handlers/oauth2_spa.py:1011-1080`, `token_manager.py:620-655` | holds today; no test refreshes against a marked, unwiped account |
| AC-37, AC-38 | `handlers/factory.py:176-298` | integration, `test_unique_creator_http.py`; create while the old row exists is new |
| AC-39 | `db/*/property_lookup.py` | unit, `tests/test_property_lookup_sync.py`; **fails today on both backends** |
| AC-40 | `rename_creator`, `release_stale_creator` | integration, `test_rename_creator.py:377-424` |
| AC-41 | `get_creator_holder`, `get_by_creator` | integration, `test_unique_creator_states.py:715-730`; depends on the refusals |
| AC-42 | `db/creator_rules.py:89-92` | none today: nothing asserts the form |
| AC-43 | `auth.py:309-331`, async twin `:641-663`, `handlers/callbacks.py:161-190` | integration, `wire_pair`; no tombstoned case; the peer's reaction untested |
| AC-44 | `auth.py:152-204` | unit, `tests/test_auth.py:121-275`; the resume-retry test is the one a refusal touches |
| AC-45 | `handlers/mcp.py:2444-2497` | unit, `tests/test_mcp_per_request_actor.py`; **the read-count test at `:129` changes with any added read**; cross-process staleness only by seeding the cache |
| AC-46 | `hook_kwargs` | unit, `TestResume::test_a_resumed_hook_gets_the_recorded_kwargs` |
| AC-47 | `read_tombstone` plus an actor read | unit, `test_deletions_command.py`; no public call |
| AC-48 | `db/dynamodb/attribute.py:942-967,1119-1128` | DynamoDB integration, `count_dynamodb_operations` |
| AC-49, AC-50 | paced loop | DynamoDB integration; the throttle fakes are table-agnostic, the `pauses` and `partition` fixtures are bound to the property module |
| AC-51 to AC-53 | `versions.py:1250-1362` | `tests/test_versions_store.py::TestCost` |

## Documentation Impact

### Version removal, minting, batch take

- `docs/guides/version-history.rst:427-448` - the removal calls and the
  15-minute grace; needs a section for the cut-off form, the mint call
  and storing the cut-off with the job.
- `version-history.rst:105-108` - "sorts above every stored one"; stays,
  gains the AC-12 guarantee.
- `version-history.rst:307-309` - which calls remove a pinned version;
  needs the cut-off removal (AC-1 implies it removes pinned ones).
- `version-history.rst:391` - "Versioning a bulk delete of N elements
  costs N takes"; false after.
- `version-history.rst:423-425` - "answer before the delete has finished,
  or delete in a job"; already vague, should point at begin and finish.
- `docs/reference/database-backends.rst:539-551` - "a custom backend
  needs no new method"; stays only if no option below adds one.
- `docs/reference/interface-api.rst:26-28` - explicit member list; needs
  any new public class or error.

### Begin, finish, the setting, the hooks

- `docs/reference/actor-deletion.rst:45-77` - the eleven steps of
  `DELETE`; false with the setting on, needs splitting.
- `actor-deletion.rst:79-86` - "resolvable for the whole of steps 1-7" is
  already wrong against the code (the row goes at step 10); "`DELETE` can
  be issued again" is false with the setting on.
- `actor-deletion.rst:100-108` - who finishes a stalled wipe; needs the
  public finish, and the sign-in entry changes.
- `actor-deletion.rst:115-119` - "seconds wide"; false for a deferred
  deletion.
- `actor-deletion.rst:216,254-261` - "Two hooks bracket the wipe", "Both
  hooks are fire-and-forget"; false after.
- `docs/reference/hooks-reference.rst:446,486-512,590-641` and
  `docs/guides/hooks.rst:220` - event lists and the "Faults and hooks"
  table; need the new hooks and rows.
- `docs/quickstart/configuration.rst:40-72` - needs the setting's entry.
- `docs/quickstart/deployment.rst:128-152,348-375` - the gateway section
  covers callbacks only; needs the deferred `DELETE` and a
  rolling-deploy note. Line 365 becomes vague.
- `docs/guides/database-maintenance.rst:95-133` - "The next `DELETE` or
  sign-in to it finishes it"; false after; the report categories need a
  "waiting" one.
- `docs/protocol/actingweb-spec.rst:1041-1057` - stays.
- The progress hook: none; no page mentions it.

### The creator address

- `docs/quickstart/configuration.rst:46`,
  `docs/reference/database-backends.rst:661-678` - "releases after a
  delete"; false after; the index needs a note on the parked value.
- `docs/reference/security.rst:96-97` - needs the "free at begin"
  statement.
- `docs/guides/database-maintenance.rst:136-138` - needs updating.

### Refusals

- `docs/reference/security.rst:120` - "may honour a revoked access token
  for up to 300 seconds"; false after for a begun deletion.
- `docs/guides/caching.rst:59-73` - same.
- `security.rst:127-132` - needs a bullet for trust secrets and the
  passphrase.

### The handed value and the deletion record

- `actor-deletion.rst:121-149` - `DELETED` "The actor has been deleted";
  now true from begin with the data still there; needs the new call.
- `actor-deletion.rst:233-249` - the example passes the value through an
  in-process dict; false as advice once another process finishes.

### Attribute rows

- `docs/quickstart/configuration.rst:71,245` - what is paced, and the
  IAM list; false after.
- `docs/guides/version-history.rst:410-417` - already vague for an actor
  delete.

### Historical, and the convention

`docs/migration/v4.1.rst`, `v4.0.rst` and every released `CHANGELOG.rst`
section stay. A 4.2 minor adds `docs/migration/v4.2.rst` and two rows in
`docs/migration/index.rst`.

## Reuse and New Patterns

**Nearest analogues:** for the removal, `_rows_to_sweep`'s by-id branch
with `purge`'s delete discipline; for the address release,
`Actor._evict_for_handback`; for a refusing hook,
`decide_oauth2_trust`; for the setting, `with_unique_creator`; for
attribute batching, `DbPropertyList.delete`; for the shared take read,
`VersionStore._markers`.

| Need | Existing piece | State | Evidence |
| --- | --- | --- | --- |
| Select rows by version id | `_rows_to_sweep` first branch | reusable as-is | `versions.py:1688-1689` |
| Marker kept in step after removal | `_sync_marker` | reusable as-is | `:1405-1463` |
| Heads before bodies in separate calls | `_delete_rows_heads_first` | reusable as-is | `:595-601` |
| Version set built from all rows | built from heads only | embedded | `:1663` |
| A mint call, a stored floor | none | nothing exists | |
| Strict reads, leased marker, claim, renew, release | `deletion.py` | reusable as-is | `:359-471,535-550` |
| "`actor_deleted` ran" recorded | `hook_fired` | reusable as-is | `deletion_finish.py:185` |
| Bump, revoke, client removal as a step | inside `finish_deletion` | embedded | `:194-211` |
| A hook that refuses before the marker | none for lifecycle events | nothing exists | `interface/hooks.py:1024-1043` |
| Finish by id with the row gone | operator's branch, no hooks | embedded | `maintenance/deletions.py:203-251` |
| Caller's progress hook during the wipe | one slot, set by the finisher | nothing exists | `pacing.py:60-70` |
| "Waiting" told from "stalled" | none | nothing exists | `maintenance/deletions.py:148-176` |
| Rename to a reserved creator, no record | handback eviction | embedded | `actor.py:1462-1493` |
| Idempotent release of the old record | `release_stale_creator` | reusable as-is | `db/dynamodb/actor.py:687-697` |
| A parked value free of email and id | none | nothing exists | `db/creator_rules.py:89-92` |
| Marker read, strict, tri-state | `read_tombstone`, `is_resumable` | reusable as-is | `deletion.py:242-302` |
| One choke point for authenticating loads | none | nothing exists | |
| Cross-process MCP cache invalidation | none | nothing exists | `todo/mcp-cache-lifecycle-and-revocation.md:26-40` |
| Pacing context and lease keeper | `pacing.py`, `_lease_keeper` | reusable as-is | |
| Paced batch delete loop | bound to `Property` | embedded | `db/dynamodb/property.py:96-172` |
| Markers of a prefix in one read | `_markers` | reusable as-is | `versions.py:743-781` |
| The take's steps | one method on a single-scope object | embedded | `:1250-1362` |
| A per-item result of a multi-item call | none | nothing exists | |

For the embedded paced loop: generalising `_paced_batch_delete` over
model and key shape touches the property backend's tested loop (about
800 lines of tests patch its module attributes); a second loop in
`attribute.py` duplicates about 77 lines and leaves it alone.

**New paradigms on offer** (each named again in its decision): a strict
read on every authenticated request; a new stored row kind for a floor;
a new reserved creator form; a lifecycle hook that can veto; a public
by-id finisher.

**Simplifications that change an AC or the scope** (owner's call):

- S1. The parked creator on the row is the refusal signal — avoids a
  read per authenticated request; changes **AC-43 to AC-45** to hold
  from the rename, not from the marker (a fault between them leaves a
  gap a repeated begin closes).
- S2. A floor per item in its marker, written by the removal, and no
  promise for keys that had no rows when a prefix cut-off was minted —
  avoids a new row kind and a read per take; weakens **AC-11** and
  **AC-12** to items that existed at the mint.
- S3. Keep the per-item Query in the batch take — avoids a cross-key
  read; changes **AC-53** to "one Query per element, no marker reads".
- S4. Batch only the two loops an account deletion reaches — leaves
  `delete_attrs` and `delete_by_chain`; **AC-48** already reads that way.
- S5. No value handed between the hooks; the refusable begin hook is
  where the application records its own follow-up — drops **AC-46**;
  needs the consumer's answer.
- S6. AC-39 by documentation: the application rewrites the indexed
  property after the old account's wipe — changes **AC-39** to "after
  finish".

## Size Estimate

**Method:** calibrated against the merged PRs below (`git diff
--shortstat <merge>^1 <merge>`, with `-- actingweb` and `-- tests`);
library lines and calendar days only.

| PR | Shape | Library | Tests | Total | Calendar |
| --- | --- | --- | --- | --- | --- |
| #194 version history | one new capability | ~2,950 | ~4,530 | ~12,940 | 6 days, 15 commits |
| #197 bounded list read | one new primitive, both backends | ~850 | ~1,710 | ~5,150 | 1 day, 14 commits |
| #191 attribute compare-and-delete | one primitive, both backends | ~390 | ~980 | ~2,950 | 1 day, 4 commits |
| #201 4.1.0rc2 fixes | fixes inside one module | ~115 | ~640 | ~1,560 | 1 day, 10 commits |
| #169 adoption fault follow-ups (the finisher) | cross-cutting, deletion and sign-in | ~3,870 | ~4,310 | ~11,540 | 2 days, 11 commits |
| #161 creator uniqueness | cross-cutting, both backends | ~2,740 | ~2,840 | ~9,550 | 1 day, 5 commits |

Tests run at about 1.1 to 2.5 times the library lines for this shape,
and the total at about 3 to 6 times (plans, verifications and docs
included).

| Part | Unit of comparison | Library | Note |
| --- | --- | --- | --- |
| Cut-off removal, bodies by id | ≈ 1 × #201 | 100-200 | the branch exists |
| Mint call and floor | ≈ 0.5-1 × #191 | 150-400+ | no precedent for the floor; upper bound open |
| Begin and finish, marker progress, setting, hooks, progress hook, by-id finish | ≈ 0.15-0.25 × #169 | 500-900 | the largest part; touches the 942-line regression suite |
| "Waiting" in the operator command and report | ≈ 1 × #201 | 80-150 | |
| Address release at begin | ≈ 0.1-0.2 × #161 | 250-500 | both backends, a new reserved form |
| Refusals | ≈ 0.5-1 × #191 | 150-450 | by signal: low end; by marker read on every path: high end |
| Reverse-lookup row for the new account | ≈ 0.5 × #201 | 50-150 | |
| Deletion record and handed value | ≈ 0.5 × #191 | 150-300 | five open design questions |
| Attribute batching and pacing | ≈ 0.5-0.75 × #191 | 150-300 | |
| Batch take | ≈ 0.5-1 × #191 | 200-400 | |

| Scope | Contents | Library | Tests | Total | Phases | Calendar |
| --- | --- | --- | --- | --- | --- | --- |
| Lean | S1 to S6 taken (no handed value, no code for AC-39, low end of the floor, the refusals and the batch take); refusals and release under the setting only | 1,500-2,400 | 2,500-4,500 | 7,000-11,000 | 4 | 5-8 days |
| As written | the feature document as it stands | 1,900-3,500+ | 3,500-7,000 | 10,000-17,000 | 5 | 8-14 days |

**Not counted:** the consumer's adoption and its later phases, the
release candidate round, a spec backfill for account deletion, the check
tiers, a second plan's overhead if the work is split.
**Confidence:** medium for the lean scope. Low for "as written": a
prefix floor and a marker read on every authenticating path have no
precedent here, and the first was not designed.

## Decisions Needed

All recommendations are deduced, not confirmed. Each **Size** is the
change to the lean scope.

### Decision 1: Do the address release and the refusals apply to every deletion?

1. **Only under the new setting** - an unchanged application sees 4.1
   exactly; a minor. The one-call finisher keeps releasing with the row.
   - **Size:** baseline.
2. **Every deletion** - one behaviour for all; changes sign-in on a
   stalled wipe, the HTTP retry, the factory's answer and every
   authenticated request for an unchanged application: a major by the
   release rule.
   - **Size:** +100-250 library lines, plus rewrites of the resume and
     retry tests; changes the release number.

**Recommendation:** option 1; the release rule decides it.

### Decision 2: How does a deletion wait without being finished by someone else?

1. **A field on the tombstone ("deferred", set by begin) that the
   operator scan, the repeated `DELETE` and sign-in respect** - tombstone
   fields survive a 4.1 process, but a 4.1 process ignores the field and
   wipes. Needs the rule "turn the setting on only when every process
   runs 4.2" (VHS-D5 is the precedent).
   - **Size:** baseline.
2. **Begin keeps its lease alive until a worker claims** - no new field;
   a lease is 120 s and "deliberately not configurable" (D-a), so
   something would have to renew it.
   - **Size:** +50-100; new mechanism.

Sub-question: what `resume` does with a waiting deletion (skip unless
named, or finish after an age).

**Recommendation:** option 1.

### Decision 3: How does a marked account refuse?

1. **The row's parked creator is the signal** (S1) - every path already
   loads the row; no extra read; no cross-process cache problem for MCP
   (the warm request reads the row). Misses a deletion whose rename has
   not happened yet, and does nothing for a deletion not begun under the
   setting. Needs a check in `Auth.__init__`, the MCP actor load and the
   direct loads. The signal must be a form of its own, matched exactly
   and never through `is_reserved`: live accounts hold `#dup-` creators
   today. An account with an exempt creator (`creator`, `trustee`) must
   be renamed too, though it has no address to release. The parked value
   then carries meaning in two places (uniqueness and refusal).
   - **Size:** baseline.
2. **A strict marker read on every authenticating path** - holds "from
   the marker on" as AC-43 to AC-45 are written. **New paradigm:** a
   read per authenticated request, of the kind R3 declined; changes the
   pinned MCP read count; needs a rule for `UNKNOWN` (fail open keeps a
   gap, fail closed turns a marker-store outage into a 503 for every
   request) and must exclude legacy and finished tombstones.
   - **Size:** +150-300.
3. **Remove the credentials at begin** (rotate the passphrase, delete
   the trusts) - no check at all for those two; moves the peer calls of
   the wipe into the request, and leaves the cached token and the
   unauthenticated paths.
   - **Size:** +100-200; undoes part of the split.

Sub-questions for any option: which of the unguarded paths beyond the
three criteria are in scope (trustee bearer, provider token, anonymous
webhook, unauthenticated trust request, `/meta`, outbound callbacks);
and **the status a peer gets**: 404 makes a 4.1 peer drop its trust
early, 403 or 503 keeps it until the finish notifies it.

**Recommendation:** option 1 over option 2, on size and on R3, provided
the form is exact; with 403 or 503 for peers, since a 404 makes a peer
on 4.1 drop its trust before the finish notifies it. The owner decides
the path list.

### Decision 4: The shape of the address release, and reversing R2

1. **Rename the row's creator to a new reserved form** (`#` prefix, a
   random part, no email, no id), under a config copy with uniqueness
   off, then `release_stale_creator`; a repeated begin calls the release
   again - the only shape that works on PostgreSQL and with uniqueness
   off. **New paradigm:** a new reserved creator form. Reverses R2.
   - **Size:** baseline.
2. **Delete the DynamoDB record, keep the creator** - DynamoDB with
   uniqueness on only; the old row still passes every creator comparison.
   - **Size:** -100; fails AC-33 to AC-35 on PostgreSQL.
3. **Keep R2** - no release at begin; the email stays taken until the
   worker finishes. Fails AC-33 to AC-42; the consumer's fallback
   applies.
   - **Size:** -250-500.

Consequence of option 1 to accept or design around: a repeated HTTP
`DELETE` cannot authenticate with the old email, so AC-19 is met
in-process only.

**Recommendation:** none; reversing R2 is the owner's.

### Decision 5: The new account's reverse-lookup row (AC-39)

1. **A collision check that treats a marked owner as not holding**, read
   on the collision path only - the new account is indexed at once; the
   old property rows stay for the finish.
   - **Size:** +50-150.
2. **Delete the old account's indexed properties at begin** - simple;
   moves data removal before the worker and before
   `actor_deleted_complete`.
   - **Size:** +50-100.
3. **Document it** (S6) - the value stays unindexed until rewritten.
   - **Size:** baseline.

**Recommendation:** none; the report found no use of this lookup in the
consumer.

### Decision 6: What a minted cut-off guarantees

1. **A floor in the item's marker, written by the removal; the marker is
   kept while it carries one** (S2) - covers "removed, then a slow
   take" for items that existed. Property and attribute takes gain a
   marker read before minting (changes `TestCost`). A 4.1 process drops
   it: same mixed-fleet rule as Decision 2.
   - **Size:** baseline.
2. **A floor row per scope or prefix that every take reads** - covers
   keys created later. **New paradigm:** a new stored row kind, a read
   per take, a new pinned literal.
   - **Size:** +150-300; upper bound open.
3. **No floor: the cut-off is a clock value plus a stated skew margin** -
   nothing stored; the guarantee becomes an assumption about clocks.
   - **Size:** -100.

Sub-questions: whether removal by prefix takes the cut-off (the report
names only the per-item removal), and what happens to a take in flight
with an id at or below the cut-off (accept and document, as VHS-21's
racing take is, or keep the grace for ids younger than it).

**Recommendation:** none; it turns on whether the consumer needs keys
created after the mint protected.

### Decision 7: Hook guarantees, the handed value, the deletion record

1. **State the guarantees as they are** (`actor_deleted` at least once
   when hooks are passed, never after `hook_fired`; completion at most
   once), add the refusable hook with its own fail-closed dispatcher,
   and **no handed value** (S5).
   - **Size:** baseline.
2. **Also a value the first hook returns, stored in `hook_kwargs`** with
   a size limit - small, but the reporter's three limits stay open
   (`resume` runs no hook, 30-day expiry, no write-back).
   - **Size:** +80-150.
3. **Also a public deletion record** defined against the actor row,
   answering the todo's five questions - AC-47.
   - **Size:** +100-200.

**Recommendation:** none; option 3 is needed for AC-47 in some form.

### Decision 8: Attribute batching

1. **The two loops an account deletion reaches** (S4), with a second
   paced loop in `attribute.py`.
   - **Size:** baseline.
2. **Also `delete_attrs`**, dropping its per-row bucket condition on the
   recorded ground that callers pass only names a bucket-filtered read
   returned.
   - **Size:** +50-100.
3. **Generalise the property loop** over model and key shape.
   - **Size:** about the same lines; touches tested code.

Either way: say in the migration guide that `BatchWriteItem` is needed
on the attributes table, or fall back to row-by-row when it is denied.

**Recommendation:** option 1.

### Decision 9: What a batch take shares, and what it returns

1. **Share the marker reads, keep the per-item Query** (S3) - about 4
   calls an element.
   - **Size:** baseline.
2. **One cross-key range read replaces the Queries** - meets AC-53 as
   written; reads every head and body name under the prefix.
   - **Size:** +80-150.
3. **Also skip the marker create where the marker exists** - 2 to 3
   calls an element.
   - **Size:** +30-60.

Also to decide: the return shape and what a partial failure reports.
By call count, 500 elements still take 43 to 85 s under any of these:
**no sequential option brings a 500-element bulk take inside a 29 s
request.** Writing several elements concurrently was not examined.

**Recommendation:** none.

### Decision 10: One plan or two

1. **One plan, one PR** - as the feature document frames it.
   - **Size:** baseline.
2. **Two plans**: version removal with the batch take and attribute
   batching (no release-shape question), then deferred deletion - the
   first could reach a release candidate while Decisions 1 to 5 are
   settled.
   - **Size:** same code; +1-2 days of plan and verification overhead.

**Recommendation:** none.

## Release shape of each combination

By the rule in `CLAUDE.md` ("Release"); the owner's choices decide which
row applies.

- **Decision 1 option 1, Decision 2 option 1, Decision 3 option 1 with
  403 or 503 for peers, Decision 8 with a fallback or a start-up
  message for the missing permission:** a minor, 4.2.0, with
  `docs/migration/v4.2.rst` and a release candidate first. New names
  only; an application that upgrades unread keeps working; tombstones
  stay readable by 4.1. The guide states "turn the setting on only when
  every process runs 4.2".
- **Decision 1 option 2** (every deletion): a major. A default changes
  what an unchanged application does.
- **Decision 3 with 404 for peers:** a peer on 4.1 drops its trust
  early. Under the setting only, that is the application's choice; for
  every deletion it is "a peer on the previous release loses a flow".
- **Decision 6 option 2** (a floor row): still a minor if written only
  by the new calls; a 4.1 process does not read it, so the guarantee
  holds only on a 4.2 fleet.
- **Decision 8 with no fallback:** an unchanged deployment whose role
  lacks `BatchWriteItem` on the attributes table fails its account
  deletes after upgrading. That breaks "upgrades unread keeps working"
  unless start-up says what to do.
- **Decision 10 option 2:** the first plan (version removal, the batch
  take, attribute batching) is a minor on its own; nothing in it changes
  a default.

## Code References

- `actingweb/versions.py:362-372` - `next_id_above`
- `actingweb/versions.py:490-515` - marker codec; unknown fields dropped
- `actingweb/versions.py:1250-1362` - `_take`
- `actingweb/versions.py:1647-1695` - `_remove_all`, `_rows_to_sweep`
- `actingweb/versions.py:743-781,857-865` - `_markers`, `_remove_by_prefix`
- `actingweb/deletion_finish.py:51-250` - `finish_deletion`
- `actingweb/deletion.py:242-302,359-471,553-621` - tombstone reads, lease, finish marks
- `actingweb/maintenance/deletions.py:108-270` - operator scan and resume
- `actingweb/pacing.py:60-94` - the one progress slot
- `actingweb/actor.py:1627-1747` - the wipe
- `actingweb/actor.py:1422-1499` - handback eviction
- `actingweb/handlers/root.py:96-149` - HTTP `DELETE`
- `actingweb/auth.py:120-204,309-331` - actor load, Basic, trust secret
- `actingweb/handlers/mcp.py:116-130,2444-2701` - MCP token cache and actor load
- `actingweb/db/creator_rules.py:24-92` - exempt and reserved creators
- `actingweb/db/dynamodb/actor.py:622-697,699-776` - holder swap, release
- `actingweb/db/postgresql/actor.py:332-413,499-739` - the row as holder
- `actingweb/db/dynamodb/property_lookup.py:191-206` - `owner_holds`
- `actingweb/db/dynamodb/attribute.py:901-967,1119-1128` - per-row delete loops
- `actingweb/db/dynamodb/property.py:96-172` - paced batch delete
- `actingweb/interface/subscription_manager.py:1173-1192,2181-2282` - a peer's reaction to 404
- `thoughts/plans/2026-11-02-3-16-adoption-fault-followups.md:64-67,97-99` - R1 to R4

## Not verified

- PynamoDB's `BatchWrite.commit()` with no `Meta.max_retry_attempts` on
  the attribute model.
- Whether attribute writes enforce `MAX_ROW_BYTES`.
- FastAPI parity for some Flask lines; the client-facing answer of the
  email-code path under a tombstone.
- A 4.1 peer's callback processor when a fetch back is refused.
- Four older deletion research notes were not opened
  (`research/2026-07-26-actor-deletion-*`,
  `2026-10-28-tombstone-wipes-and-strict-creator-listing`,
  `2026-11-22-emm-4-0-rc2-production-observations`).

## External References

None. Every question was about this tree.
