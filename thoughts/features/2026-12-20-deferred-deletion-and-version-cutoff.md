# Feature: Deletions an application can finish after the answer (deferred account deletion, version removal up to a cut-off)

**Date:** 2026-12-20
**Author:** Greger Wedel (owner), written with Claude
**From:** `thoughts/inbound/deferred-deletion-and-version-cutoff.md`, filed
2026-12-20 from the `actingweb_mcp` (Emm AI) repository by Greger Wedel with
Claude, out of its plan `2026-12-20-background-jobs-and-fargate` (Phase 1)
and research `2026-12-19-background-jobs-and-fargate`, read against
`actingweb` 4.1.0. Joined by three todos the owner picked on 2026-12-20:
`todo/deletion-cleanup-across-processes.md`, the attribute item of
`todo/dynamodb-throttle-pacing-gaps.md` (with item 1 of
`todo/dynamodb-known-next.md`) and `todo/versions-batch-take.md`.

**Status of the report's claims.** None is checked against the tree yet.
This document carries them as the reporter's, with its own labels
("verified by reading", "inferred"). `/research_codebase` is the triage: it
verifies each claim, and the inbound file is deleted only then.

**No spec for account deletion.** Version history has one
(`specs/version-history.md`, VHS). Account deletion has none; its behaviour
today is in `docs/reference/actor-deletion.rst`, OPC-13, SFT-21 to SFT-24
and the plans behind them; `specs/actor-creation.md` (ACR) covers how an
account comes to hold a creator address, not how it gives one up. The plan
should offer `/create_spec` for it.

## Problem

An application that deletes a large item or a whole account inside the
request cannot finish before its gateway stops waiting. The consumer
measured, on new tables, 88 s to delete a document with 20 versions of
about 4 MB and 216 s to delete an account with about 160 MB of versions;
its gateway gives up at about 30 s. A bulk delete that keeps its elements
recoverable takes a version of each first: 500 takes took 150.6 s
(`research/2026-12-07-emm-4-1-0rc1-throttled-dynamodb-run.md`).

The consumer is moving this work to a worker of its own. The library does
not let it: an account deletion is one call that does everything, with no
documented way to do the part that can refuse now and the long part later;
a version removal takes everything it sees, so run later it can remove
history that was made after the user asked; and a removal that is stopped
on purpose leaves rows a prompt repeat skips. While a deletion waits for
its worker, the account would stay reachable by its email, by a peer's
secret, by a passphrase and by a cached token, and nobody could sign up
again with the same email.

**Demand evidence:** the three measurements above, and the consumer's
plan, whose later phases exercise these interfaces. Its workarounds today: the delete runs in the request and
fails at the gateway on large accounts, and it calls the undocumented
`read_tombstone` to tell a pending deletion from a finished one.

## Users

- **The application developer running long deletes in a worker**:
  primarily the consumer's developer (Greger Wedel, Emm AI), measured on
  shipping the background-jobs phase with every delete answered inside the
  gateway's limit. Needs a start that can refuse and answers at once, a
  remainder any process can run, stop and repeat, and a version removal
  that cannot touch what was made after the request.
- **The end user deleting their account or a document**: gets an answer in
  seconds, is signed out everywhere at once, and can sign up again with the
  same email without waiting for the wipe.
- **Peers and connected clients of a deleted account**: are refused from
  the moment the deletion begins, not minutes later.
- **The operator**: can still see and finish a deletion that no worker
  finished.

## Premises

1. This is the right problem: the library gives a deletion a refusable
   start and a repeatable, stoppable remainder, and the worker and queue
   stay in the application. Making the delete fast enough to fit the
   request does not close 216 s against 30 s; the faster deletes in this
   round shorten the work and do not replace the split. — agreed 2026-12-20
2. Doing nothing costs the consumer its background-jobs phase: deletes of
   large accounts and documents keep failing at the gateway, or the
   consumer deletes version rows and drives the deletion steps through
   undocumented internals of the library. — agreed 2026-12-20

## Desired Outcome

A person who deletes an account or a document gets an answer at once, and
from that answer on the account is closed to everyone and its email is
free; the data is removed afterwards by whatever process the application
chooses, which can stop at its time limit and continue later without
leaving anything behind or removing anything newer than the request. The
application builds this on documented calls of the library, on both
databases, and can always tell a deletion that has begun from one that has
finished.

**The 10x version** (not this round): the operator command finishes
deferred deletions with the application's hooks, the library lists the
deletions waiting for a worker, and the deployment guide carries a worker
recipe. **The smallest version**: cut-off removal, begin and finish with
the `DELETE` setting, and the refusal of a marked account. This round is
between them: the six requests of the report and the three todos.

## User Experience

**Main path: an account.**
1. A user asks to delete their account. The application's `DELETE` (with
   the new setting on) runs the begin: the application's own hook may
   refuse; otherwise the deletion is marked, `actor_deleted` runs, tokens
   are revoked and the email is released. The user gets success.
2. From then on, sign-in by that email does not find the account, a peer's
   secret, the passphrase and a cached token are refused, and the user can
   sign up again with the same email.
3. The application's worker calls the finish with the account id and its
   own progress hook. It renews its claim, stops before its time limit and
   is called again until the wipe is done; `actor_deleted_complete` then
   runs and receives what `actor_deleted` recorded for it.
4. A cleanup job asks the library about the account id and is told that
   its data is gone.

**Main path: an item's history.**
1. A user clears a document's history, or deletes the document. The
   application asks the library for a cut-off for the item (or for a whole
   category, by prefix), stores it with its job, and answers.
2. The worker removes the item's versions up to the cut-off. A version
   taken after the request is still there afterwards.

**Main path: a bulk delete that keeps its elements recoverable.** The
application takes a version of several hundred elements in one call and
the time no longer grows with a set of reads per element.

**Edge paths:**
- **The application refuses** — the begin hook raises; the user is told
  no, and nothing about the account has changed.
- **A fault after the deletion is marked** — the user still gets success;
  a repeated begin, by any process, completes what was left and can no
  longer refuse.
- **The worker is stopped or crashes mid-wipe or mid-removal** — a repeat
  at any delay finishes; nothing is stranded.
- **Finish is called twice, or after the account row is gone** — the
  second call does nothing; the first completes by id.
- **The item was changed or made again after the request** — its newer
  versions survive the removal.
- **The setting is off** — `DELETE` answers after the wipe, and existing
  callers of the one-call finisher get what they got. (Whether the email
  release and the refusals reach such a deletion too is left to research.)

## Acceptance Criteria

Both databases for every criterion, except AC-48 to AC-50 (DynamoDB).
"Marked" means the deletion marker exists. AC-33 to AC-45 are written for
a deletion begun under the new setting; whether they also hold for every
other deletion is the open question on the release shape. How often a
hook may run across a crash is an open question too; the criteria below
say only what a repeat must not do.

**Version removal up to a cut-off**

- **AC-1** (history, step 2) — When an item's versions are removed up to a
  cut-off, no version at or below it is listed or readable.
- **AC-2** (history, step 2) — After that removal, no stored row of a
  version at or below the cut-off remains.
- **AC-3** (history, step 2; edge: changed after the request) — After that
  removal, every version above the cut-off is listed and reads back with
  its content.
- **AC-4** (edge: no argument) — When the removal is called without a
  cut-off, it behaves as VHS-9 says today.
- **AC-5** (history, step 2) — When no version of the item remains after a
  cut-off removal, the item is no longer listed among the names or keys
  that have versions.
- **AC-6** (history, step 2) — When newer versions remain, the item is
  listed with its newest remaining version.
- **AC-7** (edge: worker stopped) — When a cut-off removal is stopped after
  the versions stop being listed and repeated within one minute, no row at
  or below the cut-off remains.
- **AC-8** (edge: made again after the request) — When a take of the same
  item lands while a cut-off removal runs, the version it reports reads
  back afterwards.
- **AC-9** (edge) — When the key has a pending rename, a cut-off removal
  is refused as `remove_all` is today (VHS-12).
- **AC-10** (history, step 1) — When a cut-off is minted for a key, it is
  at or above every version stored under the key at that moment, also when
  the item's listed newest version lags what is stored.
- **AC-11** (history, step 1) — When a cut-off is minted for a prefix, one
  value is at or above every version stored under every key with that
  prefix at that moment.
- **AC-12** (edge: made again after the request) — When a take is made
  after a cut-off was minted, on a process whose clock is behind the
  minting one, its version is above the cut-off.

**Beginning an account deletion**

- **AC-13** (edge: the application refuses) — When the application's begin
  hook raises, the caller is refused and nothing has changed: no marker,
  tokens valid, email unchanged, `get_deletion_status` is `NOT_DELETED`.
- **AC-14** (edge) — When the strict reads fault, the caller gets the fault
  and nothing is written, as today.
- **AC-15** (account, step 1) — When begin completes,
  `get_deletion_status` is `DELETED`.
- **AC-16** (account, step 1) — When begin completes, the account's MCP
  and SPA tokens are refused.
- **AC-17** (account, step 3) — After begin and before finish, the
  account's data still reads by account id.
- **AC-18** (edge: fault after the marker) — When a step after the marker
  faults, the caller is answered success.
- **AC-19** (edge: fault after the marker) — When begin is repeated on a
  marked account, by any process, the steps left are completed and no hook
  that can refuse runs.
- **AC-20** (edge: repeated begin) — When begin is repeated after the
  marker records that `actor_deleted` ran, `actor_deleted` does not run
  again.
- **AC-21** (account, step 1) — When begin is complete, the application's
  begin-complete hook has been called.
- **AC-22** (account, step 3) — When finish is called right after begin
  returns, it is not answered `DeletionInProgress` because of begin's own
  claim.
- **AC-23** (account, step 1) — With the setting on, HTTP `DELETE` answers
  success once the account is marked, and the wipe has not run.
- **AC-24** (edge: setting off) — With the setting off, HTTP `DELETE`
  answers after the wipe, as today.
- **AC-25** (edge: setting off) — `finish_deletion`, called as existing
  callers call it, runs the whole deletion in one call and returns what it
  returns in 4.1.

**Finishing it**

- **AC-26** (account, step 3) — When finish is called before begin is
  complete, it removes nothing.
- **AC-27** (account, step 3) — When finish completes, nothing of the
  account remains in the store.
- **AC-28** (account, step 3) — When finish completes with hooks,
  `actor_deleted_complete` has run.
- **AC-29** (account, step 3) — During the wipe, finish calls the
  caller's progress hook.
- **AC-30** (edge: worker stopped) — When the caller's progress hook stops
  the finish, a later finish continues and completes.
- **AC-31** (edge: row gone) — When finish is called by account id after
  the account row is gone but before the deletion is recorded finished, it
  completes the deletion.
- **AC-32** (edge: finish twice) — When finish is called on a deletion
  recorded finished, nothing is written and no hook runs.

**The email is free at begin**

- **AC-33** (account, step 2) — After begin, an OAuth sign-in with the
  email does not reach the old account.
- **AC-34** (account, step 2) — After begin, a password sign-in with the
  email does not reach the old account.
- **AC-35** (account, step 2) — After begin, an email-code sign-in does
  not reach the old account.
- **AC-36** (account, step 2) — After begin, a token refresh for the old
  account is refused.
- **AC-37** (account, step 2) — After begin and before finish, a new
  account is created for the same email, through sign-in and through the
  factory.
- **AC-38** (account, step 2) — That new account signs in.
- **AC-39** (account, step 2) — That new account is found by a reverse
  lookup of its email.
- **AC-40** (edge: fault after the marker) — When the release is
  interrupted, a repeated begin completes it.
- **AC-41** (account, step 2) — No lookup by whatever stands in for the
  old account's email after the release reaches it.
- **AC-42** (account, step 2) — That stand-in value is neither a
  deliverable address nor derivable from the account id or the email.

**A marked account refuses every caller**

- **AC-43** (account, step 2) — From the marker on, a request with a
  peer's trust secret for the account is refused.
- **AC-44** (account, step 2) — From the marker on, the creator and
  passphrase by account id are refused.
- **AC-45** (account, step 2) — From the marker on, an MCP token accepted
  and cached before it is refused.

**What the two hooks share, and what a cleanup job is told**

- **AC-46** (account, step 3) — When `actor_deleted` records a value for
  the completion, `actor_deleted_complete` receives it, also when another
  process runs the finish with hooks.
- **AC-47** (account, step 4) — Through a documented call, by account id,
  an application can tell an account whose data is still to be removed
  from one whose data is gone. (Which answers exist, and what each means
  when the marker is missing, stray or never closed, is for research: the
  todo's first design was dropped over exactly that.)

**Faster deletes**

- **AC-48** — Deleting an account's attribute rows on DynamoDB makes store
  calls that grow with the rows divided by a batch, not one call per row.
- **AC-49** — When those deletes are throttled, they wait and continue
  within the pacing budget, as property rows do (SFT-21, SFT-24).
- **AC-50** — During those waits the caller's progress hook is called
  (SFT-23).
- **AC-51** (bulk) — A batch take stores one version per element.
- **AC-52** (bulk) — Every version a batch take reports reads back like a
  version from a single take.
- **AC-53** (bulk) — A batch take's read calls do not grow by a fixed
  number per element.

Pass/fail before shipping. Success Measures below tell whether the outcome
happened.

## Success Measures

Proposed here; the owner has not confirmed the targets.

| Measure | Target | How we observe it |
| --- | --- | --- |
| Time to answer an account `DELETE` in the consumer's production | under the gateway's 30 s for every account | the consumer's request logs (duration by route) |
| Version rows left after the consumer's worker finished a removal or a deletion | none | `actingweb-versions report`, `actingweb-verify-orphans` |
| Sign-up with an email right after its account was deleted | succeeds, no 503 | the consumer's sign-in logs |
| Undocumented library calls in the consumer's deletion path | none (`read_tombstone`, private modules) | a grep of the consumer's tree after it adopts the release |
| Gaps the consumer's later phases find in these interfaces | found on the release candidate, none after the final | the consumer's inbound reports between the candidate and the tag |

Not observable today: how long a marked account waits for its finish in
production. See Open Questions.

## Hypothesis (untested)

**Marker-driven steps.** The deletion marker the library already writes
records how far a deletion has got. Begin and finish are two public calls
that any process can make and repeat: begin does everything up to and
including the email release and records each step; finish does the wipe
and the completion hook and is told by the marker that begin is complete.
The paths that authenticate a caller consult the marker. The existing
one-call finisher becomes begin followed by finish. Version removal gains
a cut-off argument on the existing call and selects every row by version
id; a cut-off is minted from what is stored, with whatever floor research
finds is needed to keep later takes above it. If research allows, no new
kind of stored row is added and a 4.1 process can read everything 4.2
writes.

**Alternatives considered:**
- **Minimal: export and parametrise** — document today's finisher, add a
  "stop after revocation" flag and a cut-off argument, record no progress.
  Not chosen: a repeat would redo steps, and nothing says begin is
  complete.
- **Lateral: a "deleting" state on the account row** — every caller
  already loads the row, so the refusals come for free and the wipe
  becomes garbage collection. Not chosen: it changes a stored row every
  process reads, and the marker already exists outside the account.
- **Ideal (the 10x version)** — the library also lists pending deletions
  and its operator command runs hooks. Not chosen for this round: see Not
  In Scope.

## Not In Scope

- A job, queue or worker in the library — the report asks for none; the
  application owns scheduling.
- A stored "cleared up to here" in the marker row — the consumer keeps it
  itself.
- A change to the 15-minute grace of the unbounded `remove_all` — the
  report says it can stay.
- `actingweb-deletions resume` running application hooks, and a listing of
  pending deletions — the 10x version; no report asks for them yet.
- A worker recipe in the deployment guide — follows the consumer's later
  phases, which will show what the recipe is.
- The other candidates of the plan of record (version export and import,
  Client ID Metadata Documents, subscription tables in the orphan sweep,
  write-with-a-version) — not offered to the owner in this round; nothing
  in the report touches them. Not a decision against them.
- Pacing range reads and the list metadata touch — left as decided on
  2026-12-05 and 2026-12-09; no report has reopened them.

## Open Questions

### About the codebase

Triage of the report (every "Today" claim, both backends):

- Does the unbounded removal behave as the report says (heads, then
  bodies, then marker; no cut-off), and does removing versions one by one
  strand body rows when interrupted between head and bodies?
- Is a body row without a head skipped for 15 minutes and the marker then
  deleted, so a prompt repeat leaves rows in no listing?
- How are version ids minted, and is a floor needed so that a take on a
  process with a slow clock cannot get an id at or below a minted cut-off?
  Can a floor be kept without a new stored row kind or a change to the
  pinned literals (VHS-13)?
- What should a prefix cut-off do about an item whose first take has not
  finished, and can a marker lag its heads as claimed?
- Does a removal by prefix also need the cut-off (VHS-11), or only the
  per-item removal? The report asks for a minted prefix value but names
  only the per-item removal.
- What does the one-call finisher do today, in what order, and which of
  its steps can be made repeatable from a recorded position? Is it
  exported or documented anywhere?
- Does the progress hook a caller sets get replaced inside the finisher,
  as claimed?
- What is the per-peer timeout of the calls the wipe makes to peers before
  any data goes, and can a dead peer hold a finish?
- The three proof points on the email release: is it one atomic step or a
  state a repeat completes; does any path still reach the old account by
  email or by the parked value; does a new account's email get its
  reverse-lookup row while the old account still holds the indexed
  property (the report infers that it does not on DynamoDB)?
- What does sign-in do today when it meets a stalled wipe (a 503, a wipe
  inside the sign-in, a new account first), and what should it do when the
  deletion is deferred on purpose?
- Which paths authenticate without reading the marker (trust secret,
  cached MCP token, creator and passphrase), and what does a marker read
  cost on each?
- For `deletion-cleanup-across-processes`: the five design questions in
  that todo (the record defined against the account row, a "pending" that
  can be permanent, "finished" not meaning a hook ran, precedence, whether
  the reason is carried), and how the first hook records its value. The
  reporter of that todo set three limits a design must answer or it buys
  nothing: `resume` runs no hook, the marker expires after 30 days, and a
  value the second hook only receives cannot record that a provider token
  was cleared.
- How often can each hook run for one deletion across a crash or a
  repeat (the refusable hook, `actor_deleted`, begin-complete,
  `actor_deleted_complete`)? Today's documentation says the hooks can fire
  more than once for a replaced account. Which side does each promise: at
  most once or at least once?
- What does `actingweb-deletions resume` do with a deletion that has begun
  and waits for a worker on purpose?
- For attribute rows: which delete loops go row by row, and does batching
  them change what a fault leaves behind?
- For the batch take: what share of a take's time is reads (the todo
  counts 2 `Query`, 2 `GetItem`, 2 `PutItem`, 1 `UpdateItem`), so what
  does sharing them buy against the measured 298 ms a take? What does a
  batch take report when it fails part-way?
- Can the time between a marker and its finish be observed (a log line, a
  field in the deletion record)?

Release shape (the rule in `CLAUDE.md`, "Release"):

- Do the email release at begin and the refusals of a marked account apply
  to every deletion or only under the new setting? What would an unchanged
  application, and a peer on 4.1, see in each case? (Left to research by
  the owner, 2026-12-20; it decides between 4.2.0 and a major.)
- Does anything 4.2 writes (the marker's progress, a floor) stay readable
  by a 4.1 process, and what does a 4.1 process do with an account that a
  4.2 process has begun deleting?

### About users and the outside world

- Does the consumer need the removal up to a cut-off by prefix, or only
  per item with one cut-off shared by a category's items?
- Is one release candidate enough for the consumer's later phases, and
  which of the three todos does its plan depend on (none is in its
  report)?
- Does the refusable begin hook, where the application records its own
  follow-up work before anything changes, remove the consumer's need for
  a value passed from `actor_deleted` to `actor_deleted_complete`
  (AC-46)?
- Does the consumer's own lookup by email ever need to find an account
  whose deletion has begun (support, undo)? The report asks for none.
