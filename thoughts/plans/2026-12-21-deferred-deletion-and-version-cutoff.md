---
status: done
approved: 2026-12-21 by Greger Wedel
verified: thoughts/verifications/2026-12-21-deferred-deletion-and-version-cutoff-2.md
spec_merged: 2026-12-21
iterations: thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.iterations.md
---

# Implementation Plan: Deletions an application can finish after the answer

**Date:** 2026-12-21
**Feature:** thoughts/features/2026-12-20-deferred-deletion-and-version-cutoff.md
**Research:** thoughts/research/2026-12-20-deferred-deletion-and-version-cutoff.md
**Branch:** master (the work goes on `release/4.2.0-deferred-deletion`)

## Overview

An application can answer an account `DELETE` or a history removal at once
and let a worker of its own remove the data afterwards. From the answer on
the account is closed to every caller and its email is free; the worker can
stop and continue without stranding rows or removing anything made after
the request. The headline measure is the feature's: the `DELETE` and the
removal request are answered inside the gateway's limit, and the data is
gone within the worker's retries. Release: 4.2.0, a minor, with a release
candidate first.

The plan is longer than the 600-line guide: the owner chose one plan and
one PR for the whole feature (below), and the review added fifty findings.

## Decisions Made

All by the owner on 2026-12-21 unless marked.

**Scope and shape**

- **Release shape (research Decision 1)**: the address release and the
  refusals happen only for a deletion begun under the new setting. For
  those two an unchanged application behaves as on 4.1: a minor. Two things
  do change for every application and are named in the changelog as
  behaviour changes: a version take makes one more read and fails when that
  read faults, and `actor_delete_requested` runs before an HTTP `DELETE`.
- **Three phases, one PR, a commit per phase.** Asked again after the
  outside voice showed that a candidate cannot be tagged before Phase 2
  merges; the owner kept one PR.
- **The batch take and attribute batching are not in this plan** (research
  Decisions 8 and 9). The consumer's worker runs for minutes and uses
  neither; checked against its code and confirmed by the session
  implementing its plan. The two todos stay as they are.
- **Three items the consumer's session raised on 2026-12-21 are in this
  plan**, as far as they hold (Phase 3, with the triage).
- **Success-measure target reworded**: the `DELETE` and the removal request
  are answered inside the gateway's limit; the data is gone within the
  worker's retries. Not "everything under 30 s".
- **No `/create_spec` first**: the delta starts a partial
  `specs/account-deletion.md` at merge.

**A deferred deletion**

- **Waiting (Decision 2)**: the deletion marker carries `deferred`, set in
  the write that creates it. The operator scan, a repeated `DELETE`, the
  one-call finisher and sign-in respect it.
- **Fleet rule**: a 4.1 process ignores `deferred` and wipes, and its takes
  read no floor. The rule is two deploys: 4.2 everywhere with the setting
  off and no mint, then the setting and the mints. It is stated in the
  migration guide, the setting's and the mints' docstrings and a start-up
  warning; nothing stored enforces it.
  **Changed by the owner, 2026-12-21 (CLI, during implementation):** the
  two-deploy order stays the documented safe sequence; the docs add a plain
  note on what a single deploy risks (while 4.1 processes remain, a repeated
  `DELETE`, a sign-in or the operator command can wipe a waiting deletion,
  and a 4.1 take reads no floor). There is no start-up warning about the
  fleet, and the two Spec Delta DECISIONs say "safe sequence" instead of
  "rule".
- **Order of begin**: strict reads; the hook that can refuse; the marker;
  `actor_deleted`; the park (with a new passphrase); the token sweep; the
  begin-complete hook; completion recorded together with the release of
  begin's claim. A step that faults stops begin, so "begin complete"
  implies parked and swept.
- **The begin-complete hook runs at least once**: a hook that raises leaves
  begin incomplete; the caller still gets success; the deletion reads as
  stalled; a repeated begin fires the hook again. Finish never fires it.
- **A half-begun deletion and finish**: finish completes the steps begin
  left (never a hook of begin's), repeats the token sweep, then wipes.
- **The application's step before the wipe**: `finish_deletion` takes a
  `before_wipe` callable, run under the claim once begin is complete and
  before anything is removed.
- **The operator and a deferred deletion**: `report` lists a begun one as
  `waiting` and exits 0 for it unless it is older than `--max-wait`;
  `resume --apply` skips every deferred deletion unless its id is named;
  `clear` refuses one.
- **Hooks (Decision 7)**: the guarantees are stated as they are; no value
  is handed from `actor_deleted` to `actor_deleted_complete`.
- **Deletion record (Decision 7)**: a public call returns a record defined
  by the account row, without the reason and without hook kwargs.
- **Setting and refusal are separate** (plan's design, shown to the owner):
  the setting decides who may begin; every 4.2 process refuses a parked
  account and can finish or read one, setting on or off.

**A closed account**

- **Address release (Decision 4), reversing R2 of 2026-11-02 for deferred
  deletions**: begin renames the row's creator to a new reserved form and
  releases the old record. R2's reason (two actors holding one creator)
  does not apply after a rename. A repeated HTTP `DELETE` can then no
  longer authenticate with the old email; the repeat is in-process.
- **Refusal (Decision 3)**: the row's parked creator is the signal, matched
  exactly against the new form, never through `is_reserved`. No read is
  added to any request. The refusal holds from the rename, not from the
  marker.
- **What a refused caller gets**: what the path answers today for a
  credential that does not match (403 for a trust secret and Basic, 401 for
  a bearer token). A request with no credential answers 403 (plan's choice,
  shown to the owner: 404 makes a 4.1 peer drop its trust).
- **Paths that refuse**: every authenticated path, and also unauthenticated
  trust requests, anonymous application webhooks, `GET /<id>/meta`, any
  other path the access rows open without a credential, and outbound
  subscription callbacks.
- **Lookups never return a parked account**: by property and by creator,
  on both backends. The account stays loadable by id.
- **Reverse-lookup row (Decision 5)**: a new account's indexed property
  takes the row from a parked owner at once.
- **The passphrase is rotated at the park.**

**Version cut-offs**

- **Cut-off guarantee (Decision 6)**: a stored floor that every take reads.
  Plan's design, shown to the owner: one floor row per actor, not one per
  prefix; a mint raises it and every take mints above it.
- **A floor row that cannot be parsed makes the take raise.**
- **Removal by prefix takes the cut-off too.**
- **A take racing a cut-off removal** is accepted and documented, as VHS-21
  does for a purge.
- **The floor row's name is inside the range a 4.1 purge deletes** (plan's
  choice after the outside voice: a 4.1 wipe must not leave it).
- **Confirmed with the approval**: the owner approved the plan after being
  shown, as choices of the plan's, the per-actor floor row, its name, the
  refusal of a cut-off when no floor exists, the reworded release shape,
  403 for a request with no credential, the reworded success measure and
  Phase 3's three outcomes.

## Autonomous Decisions

The plan has no `## Decisions Deferred` section; this one follows the
decisions it made.

- **AD-1** (2026-12-21, phase 1) — `actingweb-versions report` prints the
  floor count as a last tab column (`floor`), and `VersionStore.report()`
  returns it under a `floor` key. Why: the plan says "printed apart", and a
  column keeps the output one line per actor for scripts that split it.
  Instead of: a separate line per actor. Where:
  `actingweb/maintenance/versions.py`,
  `tests/test_versions_command.py::test_the_floor_row_is_not_counted_and_is_purged`.
- **AD-2** (2026-12-21, phase 2) — Phase 2 is built in slices, each red then
  green with its Traceability rows updated as it lands, and committed once
  when the phase is complete. The order: the finisher's shared steps (a
  refactor the pins prove), the parked creator, the refusals and lookups,
  begin/finish/record/hooks/app calls, HTTP `DELETE` and sign-in, the
  operator command and the attribute loops, then the demo and the docs.
  Why: about ninety criteria over some thirty files; a slice that holds on
  its own keeps a failure local. Instead of: writing every test first and
  the code after. Where: this plan's Phase 2 notes.
- **AD-3** (2026-12-21, phase 1, outside voice) — `VersionStore.purge()`
  gains the keyword-only `keep_floor`. A sign-in's adoption,
  `actingweb-versions purge --live` and `Actor.create`'s clean-up of a
  reused id pass it; the account wipe and a gone actor's purge do not. A
  floor row that does not parse is removed even then. Why: after a live
  purge removed the floor, any later mint made an older stored cut-off
  valid again, over takes made while no floor was stored. Instead of: the
  plan's "a purge of the whole actor removes the floor" for every purge,
  or an epoch in the floor that a cut-off must match. Where:
  `actingweb/versions.py`, `actingweb/oauth2.py`, `actingweb/actor.py`,
  `actingweb/maintenance/versions.py`,
  `tests/test_versions_cutoff.py::TestMint::test_a_live_purge_keeps_the_floor`,
  `tests/test_versions_command.py::test_a_live_purge_keeps_the_floor`.
- **AD-4** (2026-12-21, phase 1, outside voice) — accepted without a fix:
  `next_id_above` gives a 14-digit id when the newest id is at
  `9999999999999` (the year 2286). Why: ids are minted by the library from
  the clock, and a mint refuses a stored id more than a day ahead of it; only
  a row written by hand gets there. Low.
- **AD-5** (2026-12-21, phase 1, outside voice) — documented, not changed:
  a key renamed *into* a prefix after a prefix mint has its versions at or
  below the cut-off removed by the prefix removal; a take in flight on an
  item with nothing stored and no floor can land at or below a cut-off
  taken from the minting clock (the Phase 1 text that said such a take
  stays above was wrong for that case); the highest of several mints also
  removes what a key took between its own mint and the highest. Why: each
  is a race or a use the guide can name, and fixing them needs a per-key
  mint epoch the plan did not ask for. Where:
  `docs/guides/version-history.rst`, "Removing up to a cut-off".
- **AD-6** (2026-12-21, phase 2) — The refusal criteria AC-43, AC-58 to
  AC-61 and AC-99 are tested through the handlers in process
  (`AWWebObj`) on real rows, both backends and uniqueness on and off, in
  `tests/test_closed_account_refusals.py`, instead of over HTTP with
  `wire_pair` in `tests/integration/`. Why: the park is in process either
  way (the wire apps have the setting off), the integrations pass a
  handler's status through unchanged, and an access row that opens a
  method (AC-99) is added to the test's own config, which the wire apps'
  shared config does not allow. The HTTP layer is covered by
  `tests/integration/test_deferred_deletion_http.py`. Instead of: the
  wire-pair file the Traceability named. Where: that test file.
- **AD-7** (2026-12-21, phase 2) — Every refusal of a closed account
  tests `is_parked(creator)` on the row the path already loaded (in `Auth`
  the result is kept as `closed`, which the handlers read with `is True`, so
  a test double's attribute is never taken for a refusal), not a marker
  read. Why: the park is the one write that closes the account, it is on
  the row every path loads, and a marker read per request would cost one
  point read on every authenticated call. Instead of: reading the deletion
  marker. Where: `actingweb/auth.py`, `actingweb/handlers/base_handler.py`,
  `actingweb/handlers/trust.py`, `actingweb/handlers/callbacks.py`.
- **AD-8** (2026-12-21, phase 2) — An OAuth2 consent for a closed account
  is denied in `_complete` too (not only at the authorise form), and the
  OAuth callback treats a state that names a closed actor as one whose
  actor is not found. Why: a consent paused before the begin is completed
  after it, and the callback would otherwise mint a session for the parked
  row. Instead of: the authorise form alone. Where:
  `actingweb/oauth2_server/oauth2_server.py`,
  `actingweb/handlers/oauth2_callback.py`,
  `tests/test_closed_account_auth.py::test_a_consent_for_a_parked_account_is_denied`.
- **AD-9** (2026-12-21, phase 2) — The one-call finisher, when it completes
  a half-done deferred begin, also fires `actor_deletion_begun`, and a
  non-deferred stalled marker that meets `begin` is made deferred from then
  on. Why: without the hook no worker is ever queued for a begin a sign-in
  completed; and a 4.1 stall that a 4.2 begin meets would otherwise be
  finished by no one. Instead of: leaving the hook to the next begin.
  Where: `actingweb/deletion_finish.py`,
  `tests/test_deletion_finish.py::TestDeferred`,
  `tests/test_deletion_begin.py`.
- **AD-10** (2026-12-21, phase 2) — The `# closed:` markers mean: `checked`,
  the load is followed by a closed check on that path; `internal`, the
  library's own load by id that must see a closed account (the finisher,
  the hooks' wrapper, the operator command, a test). The AST guard
  (`tests/test_closed_account_paths_guard.py`) fails on an `Actor(...)` load
  or a creator lookup in `actingweb/` that carries neither. Why: the plan's
  "a test per path and the AST guard" needed a rule the guard can check.
  Where: that guard test.
- **AD-11** (2026-12-21, phase 2, environment) — The deferred HTTP test app
  runs on port 5755, outside every worker's ten-port block from 5555, not
  on the plan's 5565, which is worker 1's block. Where:
  `tests/integration/conftest.py` (`BASE_DEFERRED_PORT`).
- **AD-12** (2026-12-21, phase 2) — `DeletionRefused` raised for a hook's
  `False` carries the reason `""`, so the 403 has no `reason` field. Why:
  the plan says the reason is sent "only when a `DeletionRefused` gave
  one"; `False` gives none. Where: `actingweb/interface/hooks.py`,
  `tests/test_deletion_begin.py::TestRefuse::test_false_refuses_as_a_refusal_does`.
- **AD-13** (2026-12-21, phase 2) — With the setting off, `DELETE /<id>`
  still reads the marker first, and begins (does not wipe) when the marker
  says `deferred`. Why: a deletion begun while the setting was on must not
  be wiped in a request after it was turned off (AC-77, AC-92). The
  setting-off `DELETE` (AC-24, AC-100) is tested through the handler with
  Basic auth (`tests/test_root_delete_refusal.py`), since the shared wire
  apps cannot register a refusing hook per test. Where:
  `actingweb/handlers/root.py`.
- **AD-14** (2026-12-21, phase 2, deviation from red-before-green) — Code
  in this phase was drafted before parts of its tests (the begin/finish
  core and the record came from a draft written while the plan was
  reviewed). The red evidence for those tests is a **mutation** run: each
  behaviour was disabled in turn (the refusal, the park, the sweep, the
  begun-hook report, the claim release, `before_wipe`, the second sweep,
  progress chaining, the row-gone resume, the INFO line, the expired-marker
  purge, the record's states, the operator command's new states as a
  whole, the release of the creator record, the sign-in's catch of
  `DeletionDeferred`), its tests were run and seen failing, and the file
  restored. One record mutation was equivalent (no test can tell it).
  Where code came after its test (the refusal handlers, the lookups, the
  attribute loops, root `DELETE`, the sign-in), the test was run against
  the HEAD file instead.
- **AD-15** (2026-12-21, phase 2) — Test placements that differ from the
  plan's list: the backfill and report of a parked owner are in
  `tests/test_property_lookup_closed_owner.py`, not
  `tests/test_property_lookup_command.py`; the uniqueness report's closed
  label is `tests/integration/test_unique_creators_record.py::test_report_labels_a_closed_account`,
  not `tests/test_unique_creators_command.py`; AC-34 and AC-35 are in
  `tests/test_closed_account_auth.py::TestSignInAfterBegin`, not the
  integration sign-in file; the deferred HTTP tests run on FastAPI only (the
  Flask integration answers through the same `root.py` handler and the
  shared `_errors.py` answer). The Traceability table names the tests as
  they are. Why: each sits with the fixture it needs. Where: the
  Traceability table.
- **AD-16** (2026-12-21, phase 2) — Existing unit tests whose fakes stand
  in for an actor (`Actor.__new__` objects, `FakeCoreActor`, `_Actor`)
  gain a `creator` attribute, which every real `Actor` has from
  `__init__`. No assertion changed. Why: the closed checks read the
  creator, and the fakes lacked it. Where: eleven files under `tests/`,
  `tests/test_mcp_trust_cache_key.py`,
  `tests/test_client_registration_trust.py`.

- **AD-17** (2026-12-21, iteration 1, owner) — A begin that stopped after
  the park (its begun hook raised, its sweep faulted) is completed by a new
  call, `ActingWebApp.complete_stalled_deletions(*, min_age_seconds=300)`,
  that the application runs on a schedule. It begins again each deferred
  deletion that has an incomplete begin, holds no claim, still has its row
  and began at least `min_age_seconds` ago. Asked of the owner (the
  verification's Issue 1); options were the call, docs and the report only,
  or the begun hook fired again by any begin or finish. The owner chose the
  call. The minimum age keeps the sweep off a begin still in flight and off
  another test's fresh stall in the shared store. Where:
  `deletion_finish.complete_stalled_begins`, `tests/test_deletion_claims.py::TestCompleteStalled`.
- **AD-18** (2026-12-21, iteration 1, owner) — The web UI deletes through
  `DELETE /<id>/www` (`WwwHandler.delete`, the root `DELETE` behind the web
  UI's cross-site refusal), not through a changed challenge on
  `/<id>`. The browser QA's F-001: the browser sends basic credentials only
  below the page's path. Asked of the owner, who chose the web UI fix. The
  demo's button calls it. Where: `actingweb/handlers/www.py`,
  `tests/test_root_delete_refusal.py`.
- **AD-19** (2026-12-21, iteration 1) — Accepted without a code change:
  a removal up to a cut-off still removes young body rows that no head
  names (the verification's Issue 12, from the code review). AC-2 asks for
  exactly that, so that a faulted take's body at or below the cut-off does
  not stay. The effect the review named, a take that started before the
  mint landing its head without content, was already in the guide's limits
  ("A take that started before the mint"); the guide now adds that a
  repeated removal removes the head.
- **AD-20** (2026-12-21, iteration 1) — `actor_deleted_complete` is
  documented as once per finish and at least once when the store faults
  on recording the finish (the verification's Issue 10), not changed: on
  that fault the row is gone and the marker unwritten, and a second write
  to record an announcement would meet the same fault. The Spec Delta's
  "at most once" is corrected. Where: `docs/reference/actor-deletion.rst`
  ("Finish"), `CHANGELOG.rst`.
- **AD-21** (2026-12-21, iteration 1) — The verification's Issue 8 (a
  client registered while begin runs outlives the finish) did not
  reproduce: with the client registered from `actor_delete_requested`,
  after begin read the ids, the finish removes its index row. The test
  stays as a guard (AC-112) and nothing changed.
- **AD-22** (2026-12-21, iteration 1, outside voice) — Kept the MCP
  bridge's second read after the tombstone check, against the outside
  voice's finding 9 ("redundant"). A begin writes its marker after that
  read and parks after the marker, so a park in that gap shows only on the
  second read. It now also checks that the row loaded. The sweep logs a
  stalled begin whose row is gone and leaves it to `finish_deletion` or
  `resume` rather than finishing it (finding 5, the narrower change).
  Turning the setting off with stalls is documented, not changed (finding
  7). Where: `handlers/mcp.py`, `deletion_finish.complete_stalled_begins`,
  `docs/migration/v4.2.rst`.
- **AD-23** (2026-12-22, iteration 2, consumer feedback) — Kept the begin's
  order (claim held through `actor_deletion_begun`, completion and release
  in one write; the owner's decision on review finding 6, AC-87, AC-88)
  against the consumer's option (a), release before the hook, and took its
  option (b): while a deferred begin past its token sweep holds the claim,
  a refused caller's `retry_after` is at most 2 s instead of the lease's
  remainder. Trade: a hook that runs long is polled every 2 s rather than
  waited out. Where: `deletion.retry_hint`, `DELETION_BEGIN_TAIL_RETRY`,
  `docs/reference/actor-deletion.rst` ("Finish").

## What We're NOT Doing

- A batch take (`todo/versions-batch-take.md`) - the consumer takes one
  version per save and removes history in a worker; nothing needs it now.
- Batched and paced attribute deletes (`todo/dynamodb-throttle-pacing-gaps.md`,
  `todo/dynamodb-known-next.md` item 1) - the finish is resumable under the
  worker's retries; only the progress call is added.
- A value handed from `actor_deleted` to `actor_deleted_complete` - the
  hook that can refuse is where an application records its follow-up; the
  reporter's three limits made the field buy nothing.
- A job, queue or worker in the library - the application owns scheduling.
- `actingweb-deletions resume` running application hooks, and a listing of
  waiting deletions - the feature's 10x version; no report asks for them.
- A marker read on authenticated requests - declined as R3 was; the row
  carries the signal.
- A read of the actor row on the token-only paths (SPA refresh, the SPA
  session read) - the park is followed by the sweep, which removes the
  tokens those paths answer from; until the sweep ends they still answer.
- A stored fleet marker that enforces "every process runs 4.2" - the owner
  took the two-deploy order as the documented safe sequence, with a note on
  what one deploy risks (owner, 2026-12-21).
- Release and refusals for a deletion not begun under the setting - a
  default would change for an unchanged application: a major.
- A change to the 15-minute grace of the unbounded `remove_all` - the
  report says it can stay.
- A mint over a set of keys - the highest of several mints is valid for
  all of them, since each is at or above its own key's versions; the guide
  says so.
- Bounding a peer that trickles bytes during the wipe's per-peer call - the
  lease survives one dead peer (5 s connect, 10 s read); not reproduced.
- Enabling TTL on a DynamoDB table the library creates, and a bucket read
  that hides expired rows - see Phase 3's triage.
- A worker recipe in the deployment guide - follows the consumer's phases;
  the demo gets a minimal finisher.

## What Already Exists

- `actingweb/versions.py` `_rows_to_sweep` - dooms a row by version id,
  head or body; reused, fed a set built from the rows read.
- `actingweb/versions.py` `_sync_marker` - deletes a marker with no heads
  and repoints one with heads; reused for AC-5 and AC-6.
- `actingweb/versions.py` `_delete_rows_heads_first`, `_delete_in_chunks` -
  heads and bodies in separate calls, 1,000 names a call; reused.
- `actingweb/versions.py` `_markers`, `_remove_by_prefix` - the prefix
  listing; reused by the prefix mint and the prefix removal.
- `db.get_last_in_range` - the newest head name of one item in one read;
  the take uses it and the mint reuses it.
- `actingweb/deletion.py` - strict marker reads, the lease (claim, renew,
  release), `mark_finished`, compare-and-swap merges that keep unknown
  fields; reused. `create_leased_tombstone` gains one keyword.
- `actingweb/deletion_finish.py` `finish_deletion` - the one-call
  finisher; three of its steps become functions that begin and finish
  share; its signature and its answers for a deletion that is not deferred
  do not change.
- `actingweb/maintenance/deletions.py` - the by-id finish without the row;
  its core moves to `deletion_finish.py`; the re-scan and the confirmation
  stay in the command.
- `actingweb/actor.py` `_evict_for_handback` - renames to a reserved
  creator under a config copy with uniqueness off, then releases the stale
  record; the park follows it.
- `release_stale_creator` on both backends - idempotent release; reused
  where a record exists (DynamoDB with uniqueness on).
- `actingweb/interface/hooks.py` `decide_oauth2_trust` - a fail-closed
  dispatcher that treats `False`, an exception and two hooks as a refusal;
  the pattern for both new hooks.
- `actingweb/pacing.py` - the one progress slot; reused, and made to hand a
  caller's exception back as raised.
- `tests/test_db_fault_guard.py` - a guard test keyed on an inline marker;
  the pattern for the closed-account guard.

## Acceptance Criteria

Both databases for every criterion unless it names one. "Begun" means begin completed for a
deferred deletion; "parked" means the row's creator has the parked form.
Changed criteria say so; the feature document has the original wording.

**Version removal up to a cut-off**

- **AC-1** — When an item's versions are removed up to a cut-off, no
  version at or below it is listed or readable.
- **AC-2** — After that removal, no stored row of a version at or below the
  cut-off remains.
- **AC-3** — After that removal, every version above the cut-off is listed
  and reads back with its content.
- **AC-4** — When the removal is called without a cut-off, it behaves as
  VHS-9 says today.
- **AC-5** — When no version of the item remains after a cut-off removal,
  the item is no longer listed among the names or keys that have versions.
- **AC-6** — When newer versions remain, the item is listed with its newest
  remaining version.
- **AC-7** — When a cut-off removal is stopped after the versions stop
  being listed and repeated within one minute, no row at or below the
  cut-off remains.
- **AC-8** (changed in plan: the racing take is accepted) — When a take of
  the same item starts after the cut-off was minted and lands while the
  removal runs, the version it reports reads back afterwards.
- **AC-9** — When the key has a pending rename, a cut-off removal is
  refused as `remove_all` is today (VHS-12).
- **AC-10** — When a cut-off is minted for a key, it is at or above every
  version stored under the key at that moment, also when the item's listed
  newest version lags what is stored.
- **AC-11** — When a cut-off is minted for a prefix, one value is at or
  above every version stored under every key with that prefix at that
  moment.
- **AC-12** — When a take is made after a cut-off was minted, on a process
  whose clock is behind the minting one, its version is above the cut-off.

**Beginning an account deletion**

- **AC-13** — When the application's hook that can refuse raises, the
  caller is refused and nothing has changed: no marker, tokens valid, email
  unchanged, `get_deletion_status` is `NOT_DELETED`.
- **AC-14** — When the strict reads fault, the caller gets the fault and
  nothing is written, as today.
- **AC-15** — When begin completes, `get_deletion_status` is `DELETED`.
- **AC-16** — When begin completes, the account's MCP and SPA tokens are
  refused.
- **AC-17** — After begin and before finish, the account's data still reads
  by account id.
- **AC-18** — When a step after the marker faults, the caller is answered
  success.
- **AC-19** (changed in plan: the rename removes the old email) — When
  begin is repeated by account id on a marked account, by any process, the
  steps left are completed and no hook that can refuse runs.
- **AC-20** — When begin is repeated after the marker records that
  `actor_deleted` ran, `actor_deleted` does not run again.
- **AC-21** — When begin is complete, the application's begin-complete hook
  has been called, with the account already closed.
- **AC-22** — When finish is called right after begin returns, it is not
  answered `DeletionInProgress` because of begin's own claim.
- **AC-23** — With the setting on, HTTP `DELETE` answers success once the
  account is marked, and the wipe has not run.
- **AC-24** — With the setting off, HTTP `DELETE` answers after the wipe,
  as today.
- **AC-25** — `finish_deletion`, called as existing callers call it, runs
  the whole deletion in one call and returns what it returns in 4.1.

**Finishing it**

- **AC-26** (changed in plan: finish completes begin first) — When finish
  is called on a marked account whose begin is not complete, it completes
  begin's remaining steps before it removes anything, and fires neither the
  hook that can refuse nor the begin-complete hook.
- **AC-27** — When finish completes, nothing of the account remains in the
  store.
- **AC-28** — When finish completes with hooks, `actor_deleted_complete`
  has run.
- **AC-29** (changed in plan: PostgreSQL) — During the wipe, finish calls
  the caller's progress hook: on DynamoDB inside the paced deletes, on
  PostgreSQL between the wipe's steps.
- **AC-30** — When the caller's progress hook stops the finish, a later
  finish continues and completes.
- **AC-31** — When finish is called by account id after the account row is
  gone but before the deletion is recorded finished, it completes the
  deletion.
- **AC-32** — When finish is called on a deletion recorded finished whose
  row is gone, nothing is written and no hook runs.

**The email is free at begin**

- **AC-33** — After begin, an OAuth sign-in with the email does not reach
  the old account.
- **AC-34** — After begin, a password sign-in with the email does not reach
  the old account.
- **AC-35** — After begin, an email-code sign-in does not reach the old
  account.
- **AC-36** — After begin, a token refresh for the old account is refused.
- **AC-37** — After begin and before finish, a new account is created for
  the same email, through sign-in and through the factory.
- **AC-38** — That new account signs in.
- **AC-39** — That new account is found by a reverse lookup of its email.
- **AC-40** — When the release is interrupted, a repeated begin completes
  it.
- **AC-41** — No lookup by the parked value reaches the old account.
- **AC-42** — The parked value is neither a deliverable address nor
  derivable from the account id or the email.

**A parked account refuses every caller**

- **AC-43** (changed in plan: the signal is the rename) — From the rename
  on, a request with a peer's trust secret for the account is refused.
- **AC-44** (changed in plan) — From the rename on, the creator and
  passphrase by account id are refused, with the old email and with the
  parked value.
- **AC-45** (changed in plan) — From the rename on, an MCP token accepted
  and cached before it is refused, also in a process that did not revoke.
- ~~**AC-46**~~ — dropped: no value is handed between the hooks (owner,
  2026-12-21).
- **AC-47** — Through a documented call, by account id, an application can
  tell an account whose data is still to be removed from one whose data is
  gone.
- ~~**AC-48** to **AC-53**~~ — dropped: attribute batching and the batch
  take are not in this plan (owner, 2026-12-21); the todos stay.

**Added in plan**

- **AC-54** (added in plan: waiting) — `actingweb-deletions report` lists a
  begun deferred deletion as `waiting` with its age and does not exit 1
  because of it.
- **AC-55** (added in plan: waiting) — `resume --apply` leaves a deferred
  deletion alone, waiting or half-begun, unless its actor id is named;
  named, it wipes it and prints that no hooks ran; the skipped ones do not
  make it exit 1.
- **AC-56** (added in plan: the rename) — A repeated HTTP `DELETE` with the
  old email on a begun deletion is answered 403 and wipes nothing.
- **AC-57** (added in plan: waiting) — When a sign-in meets an account that
  is marked deferred and not yet parked, it completes the begin and creates
  a new account; it does not wipe.
- **AC-58** (added in plan: path list) — An unauthenticated trust request
  to a parked account is answered 403 and no trust is stored.
- **AC-59** (added in plan: path list) — An anonymous application webhook
  for a parked account is answered 403 and its hook is not called.
- **AC-60** (added in plan: path list) — `GET /<id>/meta` of a parked
  account is answered 403.
- **AC-61** (added in plan: path list) — A write to a parked account sends
  no subscription callback.
- **AC-62** (added in plan: path list) — The trustee passphrase as bearer
  for a parked account is refused.
- **AC-63** (added in plan: exact form) — A live account whose creator is a
  `#dup-` value is not refused.
- **AC-64** (added in plan: exempt creators) — An account whose creator is
  `creator` or `trustee` is parked and refused like any other when its
  deletion begins.
- **AC-65** (added in plan: prefix removal) — When histories are removed by
  prefix up to a cut-off, every key under the prefix has no version at or
  below it and keeps every version above it.
- **AC-66** (added in plan: floor) — When a take is made on a key that had
  no rows when a prefix cut-off was minted, its version is above the
  cut-off.
- **AC-67** (added in plan: floor) — When a cut-off is minted with nothing
  stored, a removal with it removes nothing and a later take is above it.
- **AC-68** (added in plan: floor) — `actingweb-versions report` does not
  count the floor row as a version row or an orphan, and `purge` removes
  it.
- **AC-69** (added in plan: floor) — A take makes the store calls of a 4.1
  take and one point read.
- **AC-70** (added in plan: record) — When the account row is gone, the
  record says the data is gone, whether the marker is finished,
  unfinished, expired or was never written.
- **AC-71** (added in plan: record) — A live account with a reason-less
  marker, or with a finished marker left by an earlier account of the same
  id, reads as live.
- **AC-72** (added in plan: record) — The record says whether begin is
  complete, when the deletion began and finished, and how many seconds
  another finisher's claim has left; it carries no reason and no hook
  kwargs.
- **AC-73** (added in plan: record) — When the marker store cannot be read,
  the record's state is unknown.
- **AC-74** (added in plan: observability) — When a finish completes, one
  INFO line gives the seconds since the deletion began.
- **AC-75** (added in plan: hooks) — When begin is repeated after the
  marker records that the begin-complete hook ran, that hook does not run
  again.
- **AC-76** (added in plan: setting) — When `begin_deletion` is called with
  the setting off, it raises and nothing has changed.
- **AC-77** (added in plan: setting) — A process with the setting off
  refuses a parked account as one with the setting on does.
- **AC-78** (added in plan: consumer's sign-in paths) — A loaded account
  says, without a store read, whether it is closed (its creator is parked).
- **AC-80** (added in plan: the consumer's worker renews a 5-minute claim
  from the hook) — While the wipe deletes attribute rows one by one on
  DynamoDB, the progress hook is called between rows.
- **AC-79** (added in plan: lookup) — When the old account's properties are
  wiped at finish, the new account's reverse-lookup row for the same value
  stays.

**Added after the evaluation**

- **AC-81** (added in plan: finding 18) — A removal with a cut-off above
  the stored floor, or with no stored floor, is refused and removes
  nothing.
- **AC-82** (added in plan: owner, unparseable floor) — When the floor row
  cannot be parsed, a take raises and stores nothing.
- **AC-83** (added in plan: owner, passphrase) — After the park, the
  passphrase the account had no longer matches the stored one.
- **AC-84** (added in plan: owner, `--max-wait`) — `report --max-wait N`
  exits 1 when a deletion has waited longer than N seconds.
- **AC-85** (added in plan: owner, PostgreSQL markers) — On PostgreSQL a
  finish removes deletion markers whose retention has ended.
- **AC-86** (added in plan: owner, `before_wipe`) — Finish calls
  `before_wipe` after begin is complete and before anything is removed;
  when it raises, nothing is removed and a later finish calls it again.
- **AC-87** (added in plan: owner, begin-complete hook) — When the
  begin-complete hook raises, the caller is still answered success, the
  deletion reads as stalled, and a repeated begin calls the hook again.
- **AC-88** (added in plan: owner, begin-complete hook) — Finish never
  calls the begin-complete hook.
- **AC-89** (added in plan: owner, lookups) — A lookup by an indexed
  property or by creator returns no account for a parked one, by the old
  value and by the parked value.
- **AC-90** (added in plan: outside voice 1) — `actingweb-deletions clear`
  refuses an account that is parked or whose marker is deferred.
- **AC-91** (added in plan: outside voice 1) — A parked account with no
  marker reads as pending, and a finish completes its deletion.
- **AC-92** (added in plan: outside voice 5) — With the setting off,
  finish by account id and the deletion record work as with it on.
- **AC-93** (added in plan: finding 11) — The one-call finisher never
  wipes a deferred, unfinished deletion: a sign-in that replaces or
  resumes the account, and a resume with no id named, leave its data.
- **AC-94** (added in plan: finding 1) — A request to a parked account
  with a provider token for the old email, or with an SPA token still in
  the store, is refused and is not answered 404.
- **AC-95** (added in plan: finding 2) — An MCP consent that completes for
  a parked account is denied: no code and no trust are written.
- **AC-96** (added in plan: finding 28) — A parked account's creator
  cannot be changed through `modify_creator` or `Actor.modify`.
- **AC-97** (added in plan: finding 33) — With the setting on and no
  begin-complete hook registered, start-up logs one WARNING that says so.
- **AC-98** (added in plan: finding 14) — An exception the caller's
  progress hook raises reaches the caller of finish, and of a removal, as
  the exception raised, on both databases.
- **AC-99** (added in plan: finding 3) — A request with no credential to a
  path the access rows open (a method, an action) is answered 403 for a
  parked account, and its hook is not called.
- **AC-100** (added in plan: finding 9) — With the setting off, a hook that
  refuses an HTTP `DELETE` gets 403 answered and nothing is written.
- **AC-101** (added in plan: finding 9) — When the hook that can refuse
  returns `False`, the deletion is refused as when it raises
  `DeletionRefused`.
- **AC-102** (added in plan: finding 26) — Finish by account id on an
  account that is live and not being deleted raises and removes nothing.
- **AC-103** (added in plan: finding 12) — A deletion begun on an id whose
  marker was left by an earlier, finished deletion runs every step again.
- **AC-104** (added in plan: finding 27) — When the park faults in a
  sign-in that met a half-begun deletion, the sign-in is answered as a
  store fault and no second account is created.
- **AC-105** (added in plan: finding 32) — No answer to a caller and no
  finished marker contains the parked value's account email.
- **AC-106** (added in plan: consumer item 1) — `conditional_update_attr`
  on an attribute bucket takes `clear_ttl=True` and the row then never
  expires.
- **AC-107** (added in plan: consumer item 2) — When the library creates
  the attributes table on DynamoDB, it logs one WARNING that TTL is not
  enabled on it and names the attribute to enable it on.

- **AC-108** (added in iteration 1) — A begin that meets a complete
  begin of the same account (two begins race) leaves no claim held.
- **AC-109** (added in iteration 1) — A fault in the first write after a
  begin or a finish takes the claim leaves the claim free.
- **AC-110** (added in iteration 1) — A begin renews its claim after the
  application's `actor_deleted` hook; a finish whose claim was taken while
  `before_wipe` ran stops before the wipe.
- **AC-111** (added in iteration 1) — A repeated begin on a complete begin
  whose row is not parked parks it again.
- **AC-112** (added in iteration 1) — A client registered after begin read
  the account's client ids is removed by the deletion (held before the
  iteration; AD-21).
- **AC-113** (added in iteration 1) — `complete_stalled_deletions` begins
  again a deferred deletion whose begin stopped at least
  `min_age_seconds` ago, so `actor_deletion_begun` runs once more, and
  returns its id; the operator's `resume` names the call for it.
- **AC-114** (added in iteration 1) — `complete_stalled_deletions` leaves
  a stall younger than `min_age_seconds` and a complete begin alone, and
  raises with the setting off.
- **AC-115** (added in iteration 1) — A sign-in, and the MCP bridge's race
  check, do not land on an account closed after it was listed or checked.
- **AC-116** (added in iteration 1) — `create(delete=True)` for an address
  whose record still names a closed account releases the record and leaves
  the closed account to its finish.
- **AC-117** (added in iteration 1) — With the setting on, an exception
  that is not a store fault and comes after the marker is not answered as
  "the deletion could not be started"; the refusing hook's own fault still
  is.
- **AC-118** (added in iteration 1) — `DELETE /<id>/www` deletes the
  account as `DELETE /<id>` does and refuses a cross-site request; without
  a session it answers 401, never a sign-in redirect.
- **AC-119** (added in iteration 1) — The stalled-begin sweep acts only on
  a marker that, read when it acts, is still deferred, unfinished and
  incomplete; a complete begin decides its early return on the row read
  then, not on the caller's copy.
- **AC-120** (added in iteration 1) — A write under begin's claim that is
  not confirmed, and a fault reading the account in a finish, leave the
  claim free.
- **AC-121** (added in iteration 1) — One account that raises does not stop
  the sweep for the accounts after it.
- **AC-122** (added in iteration 2) — A finish refused by the begin's claim
  while only `actor_deletion_begun` and its completion are left is told to
  retry within 2 seconds.

## Traceability

| AC | Phase | Test | Status |
| --- | --- | --- | --- |
| AC-1 | 1 | `tests/test_versions_cutoff.py::TestRemoval::test_versions_at_or_below_are_not_listed_or_readable` | Passing |
| AC-2 | 1 | `tests/test_versions_cutoff.py::TestRemoval::test_no_row_at_or_below_remains` | Passing |
| AC-3 | 1 | `tests/test_versions_cutoff.py::TestRemoval::test_versions_above_read_back` | Passing |
| AC-4 | 1 | `tests/test_versions_store.py::TestRemove` (existing, unchanged) and `tests/test_versions_cutoff.py::TestRemoval::test_without_a_cutoff_the_grace_still_applies` | Passing |
| AC-5 | 1 | `tests/test_versions_cutoff.py::TestRemoval::test_an_emptied_item_is_not_listed` | Passing |
| AC-6 | 1 | `tests/test_versions_cutoff.py::TestRemoval::test_the_listing_names_the_newest_remaining` | Passing |
| AC-7 | 1 | `tests/test_versions_cutoff.py::TestRemoval::test_a_repeat_right_after_a_stop_leaves_no_body_row` | Passing |
| AC-8 | 1 | `tests/test_versions_cutoff.py::TestRaces::test_a_take_started_after_the_mint_reads_back` | Passing |
| AC-9 | 1 | `tests/test_versions_cutoff.py::TestRemoval::test_a_pending_rename_refuses` | Passing |
| AC-10 | 1 | `tests/test_versions_cutoff.py::TestMint::test_a_key_cutoff_covers_a_head_the_marker_lags` | Passing |
| AC-11 | 1 | `tests/test_versions_cutoff.py::TestMint::test_a_prefix_cutoff_covers_every_key` | Passing |
| AC-12 | 1 | `tests/test_versions_cutoff.py::TestMint::test_a_take_on_a_slow_clock_is_above` | Passing |
| AC-13 | 2 | `tests/test_deletion_begin.py::TestRefuse::test_a_hook_exception_refuses_and_changes_nothing` | Passing |
| AC-14 | 2 | `tests/test_deletion_begin.py::TestRefuse::test_a_strict_read_fault_writes_nothing` | Passing |
| AC-15 | 2 | `tests/test_deletion_begin.py::TestBegin::test_begin_marks_parks_and_wipes_nothing` | Passing |
| AC-16 | 2 | `tests/test_deletion_begin.py::TestBegin::test_the_accounts_mcp_and_spa_tokens_are_revoked` | Passing |
| AC-17 | 2 | `tests/test_deletion_begin.py::TestBegin::test_begin_marks_parks_and_wipes_nothing` | Passing |
| AC-18 | 2 | `tests/test_deletion_begin.py::TestBegin::test_a_fault_after_the_marker_answers_success` | Passing |
| AC-19 | 2 | `tests/test_deletion_begin.py::TestRepeat::test_a_repeat_completes_without_the_refusing_hook` | Passing |
| AC-20 | 2 | `tests/test_deletion_begin.py::TestRepeat::test_actor_deleted_runs_once` | Passing |
| AC-21 | 2 | `tests/test_deletion_begin.py::TestBegin::test_the_begun_hook_sees_the_account_closed` | Passing |
| AC-22 | 2 | `tests/test_deletion_begin.py::TestBegin::test_a_finish_right_after_begin_is_not_in_progress` | Passing |
| AC-23 | 2 | `tests/integration/test_deferred_deletion_http.py::test_delete_begins_and_wipes_nothing` | Passing |
| AC-24 | 2 | `tests/integration/test_deletion_resume_http.py` (existing, unchanged) and `tests/test_root_delete_refusal.py::test_delete_wipes_in_the_request` | Passing |
| AC-25 | 2 | `tests/test_deletion_finish.py` (existing tests unchanged; `TestDeferred` appended) | Passing |
| AC-26 | 2 | `tests/test_deletion_finish_by_id.py::TestFinish::test_a_half_begun_deletion_is_completed_first` | Passing |
| AC-27 | 2 | `tests/test_deletion_finish_by_id.py::TestFinish::test_nothing_remains_and_complete_has_run` | Passing |
| AC-28 | 2 | `tests/test_deletion_finish_by_id.py::TestFinish::test_nothing_remains_and_complete_has_run` | Passing |
| AC-29 | 2 | `tests/test_deletion_finish_by_id.py::TestFinish::test_progress_is_called_during_the_wipe` | Passing |
| AC-30 | 2 | `tests/test_deletion_finish_by_id.py::TestFinish::test_a_stop_from_progress_is_raised_and_a_later_finish_completes` | Passing |
| AC-31 | 2 | `tests/test_deletion_finish_by_id.py::TestById::test_a_gone_row_with_an_unfinished_marker_is_completed` | Passing |
| AC-32 | 2 | `tests/test_deletion_finish_by_id.py::TestById::test_a_finished_deletion_writes_nothing` | Passing |
| AC-33 | 2 | `tests/integration/test_closed_account_sign_in.py::test_a_sign_in_after_begin_creates_a_new_account` | Passing |
| AC-34 | 2 | `tests/test_closed_account_auth.py::TestSignInAfterBegin` and `tests/test_closed_account_auth.py::TestSignInAfterBegin::test_a_password_sign_in_does_not_reach_it` | Passing |
| AC-35 | 2 | `tests/test_closed_account_auth.py::TestSignInAfterBegin` and `tests/test_closed_account_auth.py::TestSignInAfterBegin::test_an_email_code_does_not_reach_it` | Passing |
| AC-36 | 2 | `tests/integration/test_closed_account_sign_in.py::test_a_sign_in_after_begin_creates_a_new_account` | Passing |
| AC-37 | 2 | `tests/integration/test_closed_account_release.py::test_the_factory_creates_a_new_account_after_begin` and `tests/integration/test_closed_account_sign_in.py::test_a_sign_in_after_begin_creates_a_new_account` | Passing |
| AC-38 | 2 | `tests/integration/test_closed_account_sign_in.py::test_a_sign_in_after_begin_creates_a_new_account` | Passing |
| AC-39 | 2 | `tests/test_property_lookup_closed_owner.py::test_the_new_account_is_found_by_its_email` | Passing |
| AC-40 | 2 | `tests/test_deletion_begin.py::TestRepeat::test_a_stop_after_the_releasing_write_is_completed` and `tests/integration/test_closed_account_release.py::test_an_interrupted_release_is_completed_by_a_repeat` | Passing |
| AC-41 | 2 | `tests/test_closed_account_lookups.py::test_the_parked_value_is_refused_before_any_read` and `tests/integration/test_closed_account_release.py::test_no_lookup_by_the_parked_value` | Passing |
| AC-42 | 2 | `tests/test_parked_creator.py::TestPark::test_two_parks_give_different_values_without_email_or_id` | Passing |
| AC-43 | 2 | `tests/test_closed_account_refusals.py::test_a_trust_secret_is_refused` | Passing |
| AC-44 | 2 | `tests/test_closed_account_auth.py::TestBasic::test_basic_is_refused_with_either_username` | Passing |
| AC-45 | 2 | `tests/test_mcp_per_request_actor.py::test_a_cached_token_is_refused_for_a_parked_account` | Passing |
| AC-47 | 2 | `tests/test_deletion_record.py::TestStates::test_pending_then_gone` | Passing |
| AC-54 | 2 | `tests/test_deletions_command.py::TestWaiting::test_a_begun_deletion_is_waiting_and_not_an_error` | Passing |
| AC-55 | 2 | `tests/test_deletions_command.py::TestWaiting::test_resume_skips_deferred_ones_unless_named` | Passing |
| AC-56 | 2 | `tests/integration/test_deferred_deletion_http.py::test_delete_begins_and_wipes_nothing` | Passing |
| AC-57 | 2 | `tests/integration/test_closed_account_sign_in.py::test_a_half_begun_deletion_is_completed_by_the_sign_in` | Passing |
| AC-58 | 2 | `tests/test_closed_account_refusals.py::test_a_trust_request_is_refused` | Passing |
| AC-59 | 2 | `tests/test_closed_account_refusals.py::test_an_anonymous_webhook_is_refused` | Passing |
| AC-60 | 2 | `tests/test_closed_account_refusals.py::test_meta_is_refused` | Passing |
| AC-61 | 2 | `tests/test_closed_account_refusals.py::test_a_write_sends_no_callback` | Passing |
| AC-62 | 2 | `tests/test_closed_account_auth.py::TestBearer::test_the_trustee_bearer_is_refused` | Passing |
| AC-63 | 2 | `tests/test_closed_account_auth.py::TestBasic::test_a_dup_creator_is_not_refused` | Passing |
| AC-64 | 2 | `tests/test_parked_creator.py::TestPark::test_an_exempt_creator_is_parked` and `tests/integration/test_closed_account_release.py::test_an_exempt_creator_is_parked_and_refused` | Passing |
| AC-65 | 1 | `tests/test_versions_cutoff.py::TestPrefix::test_removal_by_prefix_up_to_a_cutoff` | Passing |
| AC-66 | 1 | `tests/test_versions_cutoff.py::TestMint::test_a_key_made_after_a_prefix_mint_is_above` | Passing |
| AC-67 | 1 | `tests/test_versions_cutoff.py::TestMint::test_a_mint_with_nothing_stored` | Passing |
| AC-68 | 1 | `tests/test_versions_command.py::test_the_floor_row_is_not_counted_and_is_purged` | Passing |
| AC-69 | 1 | `tests/test_versions_store.py::TestCost` (`test_take_cost_per_kind`, `test_take_cost_under_a_configured_limit`, `test_take_cost_at_the_limit`, updated) and `tests/test_versions_store.py::test_a_take_reads_the_floor_once` (both backends) | Passing |
| AC-70 | 2 | `tests/test_deletion_record.py::TestStates::test_a_gone_row_reads_gone_whatever_the_marker` and `tests/test_deletion_record.py::TestStates::test_an_expired_marker_and_a_gone_row_read_gone` | Passing |
| AC-71 | 2 | `tests/test_deletion_record.py::TestStates::test_a_reasonless_marker_reads_live` and `tests/test_deletion_record.py::TestStates::test_a_finished_marker_of_an_earlier_account_reads_live` | Passing |
| AC-72 | 2 | `tests/test_deletion_record.py::TestStates::test_the_fields_and_no_reason` | Passing |
| AC-73 | 2 | `tests/test_deletion_record.py::TestStates::test_an_unreadable_marker_store_is_unknown` | Passing |
| AC-74 | 2 | `tests/test_deletion_finish_by_id.py::TestFinish::test_one_info_line_gives_the_seconds` | Passing |
| AC-75 | 2 | `tests/test_deletion_begin.py::TestRepeat::test_the_begun_hook_runs_once` | Passing |
| AC-76 | 2 | `tests/test_deletion_begin.py::TestApp::test_begin_with_the_setting_off_raises_and_changes_nothing` | Passing |
| AC-77 | 2 | `tests/test_closed_account_auth.py::TestBasic::test_refused_with_the_setting_off` | Passing |
| AC-78 | 2 | `tests/test_parked_creator.py::TestPark::test_closed_after_the_park_without_a_read` | Passing |
| AC-79 | 2 | `tests/test_property_lookup_closed_owner.py::test_the_wipe_keeps_the_new_owners_row` | Passing |
| AC-80 | 2 | `tests/test_deletion_finish_by_id.py::TestAttributeLoops::test_progress_between_attribute_rows` | Passing |
| AC-81 | 1 | `tests/test_versions_cutoff.py::TestRemoval::test_a_cutoff_above_the_floor_is_refused` and `::test_a_cutoff_with_no_floor_is_refused` | Passing |
| AC-82 | 1 | `tests/test_versions_cutoff.py::TestMint::test_an_unparseable_floor_stops_the_take` | Passing |
| AC-83 | 2 | `tests/test_parked_creator.py::TestPark::test_the_old_passphrase_no_longer_matches` | Passing |
| AC-84 | 2 | `tests/test_deletions_command.py::TestWaiting::test_max_wait_makes_an_old_one_an_error` | Passing |
| AC-85 | 2 | `tests/test_deletion_finish_by_id.py::test_a_finish_removes_expired_markers_on_postgresql` | Passing |
| AC-86 | 2 | `tests/test_deletion_finish_by_id.py::TestFinish::test_before_wipe_runs_once_begin_is_complete` | Passing |
| AC-87 | 2 | `tests/test_deletion_begin.py::TestBegin::test_a_begun_hook_that_raises_leaves_it_stalled` | Passing |
| AC-88 | 2 | `tests/test_deletion_finish_by_id.py::TestFinish::test_a_half_begun_deletion_is_completed_first` | Passing |
| AC-89 | 2 | `tests/test_closed_account_lookups.py::test_no_lookup_returns_a_parked_account` | Passing |
| AC-90 | 2 | `tests/test_deletions_command.py::TestWaiting::test_clear_refuses_a_deferred_marker` and `tests/test_deletions_command.py::TestWaiting::test_clear_refuses_a_parked_row` | Passing |
| AC-91 | 2 | `tests/test_deletion_finish_by_id.py::TestById::test_a_parked_row_without_a_marker_is_finished` and `tests/test_deletion_record.py::TestStates::test_a_parked_row_without_a_marker_is_pending` | Passing |
| AC-92 | 2 | `tests/test_deletion_finish_by_id.py::TestById::test_with_the_setting_off_finish_works` | Passing |
| AC-93 | 2 | `tests/test_deletion_finish.py::TestDeferred` | Passing |
| AC-94 | 2 | `tests/test_closed_account_auth.py::TestBearer::test_a_provider_token_and_an_spa_token_are_refused_not_404` | Passing |
| AC-95 | 2 | `tests/test_closed_account_auth.py::test_a_consent_for_a_parked_account_is_denied` | Passing |
| AC-96 | 2 | `tests/test_parked_creator.py::TestChangeRefused::test_modify_creator_refuses` | Passing |
| AC-97 | 2 | `tests/test_deletion_begin.py::TestApp::test_no_begun_hook_logs_one_warning` | Passing |
| AC-98 | 2 | `tests/test_deletion_finish_by_id.py::TestFinish::test_a_stop_from_progress_is_raised_and_a_later_finish_completes` and `tests/test_deletion_finish_by_id.py::TestAttributeLoops::test_a_stop_inside_an_attribute_loop_reaches_the_caller` | Passing |
| AC-99 | 2 | `tests/test_closed_account_refusals.py::test_an_open_method_is_refused` | Passing |
| AC-100 | 2 | `tests/test_root_delete_refusal.py::test_a_refusal_writes_nothing` | Passing |
| AC-101 | 2 | `tests/test_deletion_begin.py::TestRefuse::test_false_refuses_as_a_refusal_does` and `tests/integration/test_deferred_deletion_http.py::test_false_answers_403_without_a_reason` | Passing |
| AC-102 | 2 | `tests/test_deletion_finish_by_id.py::TestById::test_a_live_account_raises_and_nothing_is_removed` | Passing |
| AC-103 | 2 | `tests/test_deletion_begin.py::TestBegin::test_a_marker_of_an_earlier_finished_deletion_runs_every_step` | Passing |
| AC-104 | 2 | `tests/integration/test_closed_account_sign_in.py::test_a_park_that_faults_in_the_sign_in_creates_nothing` | Passing |
| AC-105 | 2 | `tests/test_deletion_begin.py::TestBegin::test_the_marker_holds_no_email_after_the_park` and `tests/test_closed_account_auth.py::test_no_answer_names_a_creator` | Passing |
| AC-106 | 3 | `tests/test_conditional_update_attr.py::TestClearTtl::test_the_wrapper_clears_a_ttl` | Passing |
| AC-107 | 3 | `tests/test_ensure_table.py::TestTtlWarning::test_creating_the_attributes_table_warns_about_ttl` (DynamoDB) | Passing |
| AC-108 | it. 1 | `tests/test_deletion_claims.py::TestClaimReleased::test_a_begin_that_meets_a_complete_begin_leaves_no_claim` | Passing |
| AC-109 | it. 1 | `tests/test_deletion_claims.py::TestClaimReleased::test_a_fault_right_after_the_claim_leaves_no_claim` and `tests/test_deletion_claims.py::TestClaimReleased::test_a_fault_right_after_a_finish_claims_leaves_no_claim` | Passing |
| AC-110 | it. 1 | `tests/test_deletion_claims.py::TestClaimRenewed` | Passing |
| AC-111 | it. 1 | `tests/test_deletion_claims.py::TestRepeat::test_a_complete_begin_parks_again_when_the_row_is_not_parked` | Passing |
| AC-112 | it. 1 | `tests/test_deletion_claims.py::TestClients::test_a_client_registered_while_begin_runs_goes_with_the_account` | Passing (held before; AD-21) |
| AC-113 | it. 1 | `tests/test_deletion_claims.py::TestCompleteStalled::test_a_stalled_begin_is_completed_and_its_hook_runs_again` and `tests/test_deletions_command.py::TestWaiting::test_resume_skips_deferred_ones_unless_named` | Passing |
| AC-114 | it. 1 | `tests/test_deletion_claims.py::TestCompleteStalled::test_a_recent_stall_and_a_complete_begin_are_left_alone` and `tests/test_deletion_claims.py::TestCompleteStalled::test_with_the_setting_off_it_raises` | Passing |
| AC-115 | it. 1 | `tests/test_oauth2_adoption.py::TestIterationOneFindings::test_a_successor_closed_after_its_listing_is_not_signed_into` and `tests/test_deletion_in_progress_answers.py::TestMcpBridge::test_a_race_winner_closed_after_the_check_is_not_handed_out` | Passing |
| AC-116 | it. 1 | `tests/test_parked_creator.py::TestCreateWithDelete::test_create_with_delete_leaves_a_closed_account_to_its_finish` | Passing |
| AC-117 | it. 1 | `tests/test_root_delete_refusal.py::test_an_unexpected_fault_after_begin_marked_is_not_answered_as_not_begun` and `tests/test_root_delete_refusal.py::test_a_hook_that_raises_is_still_answered_as_not_begun` | Passing |
| AC-118 | it. 1 | `tests/test_root_delete_refusal.py::test_the_web_ui_deletes_the_account_below_its_own_path`, `tests/test_root_delete_refusal.py::test_the_web_ui_delete_refuses_a_cross_site_request` and `tests/test_web_ui_basic_challenge.py::test_a_web_ui_delete_without_a_session_is_401_not_a_redirect` | Passing |
| AC-119 | it. 1 | `tests/test_deletion_claims.py::TestSnapshotsAndFaults::test_the_sweeps_begin_leaves_a_deletion_finished_meanwhile` and `tests/test_deletion_claims.py::TestSnapshotsAndFaults::test_a_complete_begin_with_a_stale_copy_takes_no_claim` | Passing |
| AC-120 | it. 1 | `tests/test_deletion_claims.py::TestSnapshotsAndFaults::test_an_unconfirmed_write_in_begin_leaves_no_claim` and `tests/test_deletion_claims.py::TestSnapshotsAndFaults::test_a_fault_loading_the_account_in_a_finish_leaves_no_claim` | Passing |
| AC-121 | it. 1 | `tests/test_deletion_claims.py::TestSnapshotsAndFaults::test_one_account_that_raises_does_not_stop_the_sweep` | Passing |
| AC-122 | it. 2 | `tests/test_deletion_begin.py::TestBegin::test_a_finish_from_the_begun_hook_is_told_to_retry_soon` | Passing |

## Spec Delta

### `thoughts/specs/version-history.md`

- **ADDED** (Removal) — `remove_all(up_to=cutoff)` removes every row of the
  item whose version id is at or below the cut-off, with or without a head,
  whatever its age, heads before bodies in separate calls; versions above
  stay; the marker goes when no head remains and otherwise names the newest
  one; a repeat at any delay finishes a stopped one; a pinned version at or
  below the cut-off goes too. (AC-1 to AC-7)
- **ADDED** (Removal) — A cut-off above the actor's floor, or one given
  when the actor has no floor, is refused; a cut-off is a value a mint
  returned. (AC-81)
- **ADDED** (Removal) — A take that started after the mint returned and
  completes during the removal reads back whole. (AC-8)
- **ADDED** (Removal) — Removal by prefix takes the same cut-off and
  applies it to every key the listing shows under the prefix. (AC-65)
- **ADDED** (Cut-offs) — A cut-off minted for a key or a prefix is at or
  above every version stored there, and every take that starts after the
  mint returned gets an id above it, whatever its process clock, on a fleet
  where every process runs 4.2. (AC-10 to AC-12, AC-66, AC-67)
- **ADDED** (Cut-offs) — A take reads the floor once; a floor read that
  faults or a floor row that cannot be parsed makes the take raise and
  store nothing. (AC-69, AC-82)
- **ADDED** (Stored format) — The floor row is pinned as a literal beside
  the 4.1 rows; it is written by a mint only. (AC-68)
- **MODIFIED VHS-9** — "`remove_all` and `rename` leave body rows no head
  names for 15 minutes (a take in flight)" → "`remove_all` without a
  cut-off and `rename` leave body rows no head names for 15 minutes (a take
  in flight); with a cut-off, `remove_all` removes them by id". (AC-2, AC-4)
- **MODIFIED VHS-20** — "(on DynamoDB 2 `GetItem`, 2 `PutItem`, 1 `Query`,
  1 `UpdateItem`)" → "(on DynamoDB 3 `GetItem`, 2 `PutItem`, 1 `Query`,
  1 `UpdateItem`: one read is the floor)". (AC-69)
- **MODIFIED VHS-12** — add "a cut-off removal" to the calls refused while
  a rename is pending. (AC-9)
- **DECISION** — One floor row per actor; a mint raises it and never lowers
  it; it stays until a purge of the whole actor or the account's wipe.
- **DECISION** — The safe sequence mints cut-offs only once every process
  runs 4.2: a 4.1 take reads no floor. A single deploy accepts that window
  (owner, 2026-12-21).
- **DECISION** — A take that minted its id before a cut-off was minted and
  writes its head after the removal can list a version without content
  (Untested list; owner, 2026-12-21). A key renamed between a mint and the
  removal keeps its versions under the new key (Untested list).

### `thoughts/specs/account-deletion.md`   (new spec, partial)

- **ADDED** (Beginning) — With `with_deferred_deletion()`, HTTP `DELETE`
  and `begin_deletion` run, in order: the strict reads; the
  `actor_delete_requested` hook, which refuses by returning `False` or
  raising `DeletionRefused`; the marker; `actor_deleted`; the park of the
  creator; the token revocation; the `actor_deletion_begun` hook. Only the
  first two can refuse; after the marker the caller is answered success,
  and a step that faults stops begin there. (AC-13 to AC-18, AC-21 to AC-23,
  AC-87, AC-97, AC-101)
- **ADDED** (Beginning) — A repeated begin by account id completes the
  steps the marker does not record and does not ask
  `actor_delete_requested` again; `actor_deleted` and
  `actor_deletion_begun` run at least once when hooks are registered and
  never after the marker records them. (AC-19, AC-20, AC-75, AC-103)
- **ADDED** (Beginning) — Without the setting, `begin_deletion` raises, and
  HTTP `DELETE` and `finish_deletion(actor, ...)` behave as in 4.1 except
  that `actor_delete_requested` is asked before an HTTP `DELETE`. (AC-24,
  AC-25, AC-76, AC-100)
- **ADDED** (Finishing) — Finish by account id completes a half-begun
  deletion, repeats the token revocation, calls `before_wipe`, wipes,
  records the finish and runs `actor_deleted_complete` once (at least once
  when the store faults on recording the finish; AD-20); it
  never calls a hook of begin's; it works with the row gone, with the
  marker gone under a parked row, and with the setting off; on a finished
  deletion it writes nothing; on an account that is not being deleted it
  raises. (AC-26 to AC-28, AC-31, AC-32, AC-74, AC-85, AC-86, AC-88, AC-91, AC-92,
  AC-102)
- **ADDED** (Finishing) — Finish calls the caller's progress hook during
  the wipe (on DynamoDB inside the paced deletes and between attribute
  rows, on PostgreSQL between steps); the hook's exception stops the finish
  and reaches the caller as raised; a later finish completes. (AC-29,
  AC-30, AC-80, AC-98)
- **ADDED** (Finishing) — The one-call finisher never wipes a deferred,
  unfinished deletion. (AC-93)
- **ADDED** (A closed account) — From the park on, the account's email
  finds no account and can be used for a new one; the account refuses
  trust secrets, the creator and trustee credentials, tokens, consents,
  trust requests, anonymous webhooks, `/meta` and every path opened
  without a credential, and sends no callbacks; it is in no lookup by
  property or creator; its passphrase is new; its creator cannot be
  changed; its data reads by id in-process until the wipe. (AC-33 to
  AC-45, AC-56 to AC-64, AC-77, AC-78, AC-83, AC-89, AC-94 to AC-96,
  AC-99, AC-104, AC-105)
- **ADDED** (A closed account) — A new account's indexed property takes the
  reverse-lookup row from a parked owner, and the owner's wipe leaves it.
  (AC-39, AC-79)
- **ADDED** (The record) — `get_deletion_record` answers live, pending, in
  progress, gone or unknown, by the account row first. (AC-47, AC-70 to
  AC-73, AC-91)
- **ADDED** (Claims) — A begin or finish that took the claim gives it back
  when its next write faults and when it meets a complete begin; a begin
  renews it after `actor_deleted`, and a finish checks it after
  `before_wipe`; a write under begin's claim that is not confirmed, and a
  fault reading the account in a finish, leave it free. (AC-108 to AC-110,
  AC-120; iteration 1)
- **ADDED** (Stalled begins) — Once the account is parked, a stopped begin
  is completed only by the application: `complete_stalled_deletions`
  begins again each deferred deletion with an incomplete begin, no claim,
  a row, and an age of at least `min_age_seconds`, as the marker reads
  when it acts on it; one account that raises does not stop it for the
  rest, and one whose row is gone is logged for `finish_deletion` or
  `resume`. (AC-113, AC-114, AC-119, AC-121; iteration 1, AD-17, AD-22)
- **ADDED** (A closed account) — A sign-in's successor and the MCP bridge's
  race winner are checked for a park after their load; `create(delete=True)`
  leaves a closed account to its finish. (AC-115, AC-116; iteration 1)
- **ADDED** (HTTP) — `DELETE /<id>/www` deletes the account as `DELETE
  /<id>` does and is never redirected to sign-in; an unexpected exception
  after the marker answers the framework's 500. (AC-117, AC-118; iteration
  1, AD-18)
- **DECISION** — The safe sequence turns the setting on in a second deploy,
  after every process (operator commands included) runs 4.2: a 4.1 process
  wipes a waiting deletion in a repeated `DELETE`, a sign-in or the operator
  command. A single deploy accepts that window; nothing stored enforces
  either (owner, 2026-12-21).
- **DECISION** — R2 of 2026-11-02 stands for a deletion not begun under the
  setting: its address is released with the row.
- **DECISION** — The parked creator is the only refusal signal; no request
  reads the marker to authenticate (as R3). A path that answers from a
  token row alone answers until the sweep removed the row.
- **DECISION** — Refusals use the path's status for a credential that does
  not match, and 403 where there is none; never 404.
- **DECISION** — No value passes from `actor_deleted` to
  `actor_deleted_complete`.
- **DECISION** — `actor_deletion_begun` and a re-run `actor_deleted` see
  the parked creator; the email is not kept for them.

### `thoughts/specs/operator-commands.md`

- **ADDED** (Deletions) — `actingweb-deletions report` lists a begun
  deferred deletion as `waiting` with `begun_at` and exits 0 for it, or 1
  when it is older than `--max-wait`; `resume --apply` wipes a deferred
  deletion only when its id is named, and says no hooks ran; `clear`
  refuses a parked account or a deferred marker. (AC-54, AC-55, AC-84,
  AC-90)
- **ADDED** (Creator uniqueness) — `actingweb-unique-creators report`
  labels a parked creator as closed and waiting for its finish.
- **ADDED** (Reverse lookup) — `actingweb-property-lookup backfill` and
  `report` skip an account whose creator is parked.
- **MODIFIED OPC-13** — add: "`report` prints the floor row apart from the
  version rows; `purge` of an actor removes it". (AC-68)

### `thoughts/specs/actor-creation.md`

- **ADDED** (Factory) — A creator of the parked form is refused from every
  caller-facing write, as other reserved values are. (AC-41)

### `thoughts/specs/store-faults.md`

- **MODIFIED SFT-23** — "a `DbError` the hook raises stops the call as
  itself" → "what the hook raises stops the call and reaches the caller of
  `progress_hook`'s block as raised, a `DbError` or not"; add "the two
  attribute delete loops of an account wipe report progress after each
  row". (AC-80, AC-98)
- **ADDED** (Attributes) — `Attributes.conditional_update_attr` takes
  `clear_ttl`. (AC-106)
- **ADDED** (Attributes) — Creating the attributes table on DynamoDB logs
  one WARNING that TTL is not enabled on it. (AC-107)

## Phase 1: Version cut-off

### Changes

- `actingweb/versions.py` - **the floor row**. Name and value:

  ```
  name:  v/f/floor              (partition {actor_id}$ver)
  value: {"floor": "<version id>"}
  ```

  The name is inside `v/`..`v0` and outside every item scope (`p/`, `l/`,
  `b/`). Checked against 4.1's code: a whole-actor purge reads that range
  keys-only and deletes every name in it, head or not
  (`versions.py:917-918,954-966`, `_delete_rows_heads_first` `:595-601`),
  also when the floor is the only row (the probe at `:929-939` finds it);
  `purge_bucket` and `purge_buckets` read `v/b/...` only; every item read
  is under `v/<scope>/`. One wrinkle: 4.1's `report` counts any name in the
  range that is no head as an orphan body (`:1009-1013`), so a 4.1 process
  reports one orphan body for an actor with a floor; the migration guide
  says so. A take reads it once, through a fresh backend
  handle, before its mint loop, and mints above the higher of the floor and
  the item's newest head. A missing row is no floor. A read fault or a row
  that does not parse raises `DbError` and nothing is stored.
- `actingweb/versions.py` - **minting**.

  ```python
  ItemVersions.mint_cutoff() -> str
  ElementVersions.mint_cutoff() -> str
  VersionStore.mint_list_elements_cutoff(prefix: str) -> str
  VersionStore.mint_attribute_list_elements_cutoff(bucket: str, prefix: str) -> str
  ```

  For one item: the newest head name by `get_last_in_range` (one read, as
  the take; a malformed last name falls back to `_newest_heads_bounded`).
  For a prefix: `_markers` for the keys, then one `get_last_in_range` per
  key; the cut-off is the highest. That is one read per key whatever the
  histories weigh; the guide gives the bound (about 300 keys in 3 to 13 s).
  Then the floor: read it fresh; when it is at or above the value, write
  nothing; otherwise compare-and-swap it up, retrying only the floor read
  and compare (five tries, then `DbContention`), under
  `pacing.impatient()` so a throttled partition answers at once. With
  nothing stored the cut-off is the current floor, or an id from the clock
  when there is none. A mint raises `VersioningError` when the highest
  stored id is more than a day ahead of its clock, naming the item, and
  when the actor's row is gone. Bodies with no head are not counted: for a
  key mint a take in flight stays above the cut-off; for a prefix mint one
  on a slow clock may not (the accepted race). (Corrected 2026-12-21, AD-5:
  with nothing stored and no floor a key mint's take in flight may not
  either.)
- `actingweb/versions.py` - **removal up to a cut-off**.

  ```python
  remove_all(*, up_to: str | None = None) -> int
  VersionStore.remove_list_elements(prefix: str, *, up_to: str | None = None) -> int
  VersionStore.remove_attribute_list_elements(bucket: str, prefix: str, *, up_to: str | None = None) -> int
  ```

  With `up_to`: it is validated as a version id and refused
  (`ValueError`) when above the stored floor, read once per call, and when
  there is no floor row (never minted, or dropped by a live purge): the
  message says to mint again. The
  rows read are the item's head names up to `head_name(up_to)` and its body
  names up to the end of `body_prefix(up_to)`, keys-only, so rows that stay
  are not read. Every id found is doomed, head or body, with no grace;
  heads and bodies go in separate calls in chunks
  (`_delete_rows_heads_first`); the marker is then synced
  (`_sync_marker`), not deleted. The return is the heads removed. The
  rename refusal is unchanged. Without `up_to` nothing changes.
  `_remove_by_prefix` passes `up_to` on and calls
  `pacing.report_progress()` after each key.
- `actingweb/pacing.py` - `progress_hook` hands a caller's exception back
  as raised: a hook's exception that is no `DbError` is kept, the call is
  stopped with a private `DbError` subclass (so every backend fold lets it
  through), and the block re-raises the kept exception on exit. A
  `DbError` passes as today.
- `actingweb/versions.py` `purge`, `report`;
  `actingweb/maintenance/versions.py` - a purge of the whole actor removes
  the floor (it is in the range read; the early return no longer applies
  when it is the only row); `purge_bucket` and `purge_buckets` leave it.
  `report` gains a `floor` count, printed apart; a floor-only partition of
  a gone actor makes the dry run exit 1 and `--apply` removes it.
- Mint and removal with versioning off raise `VersioningNotConfigured`, as
  every version call but `purge`.
- `tests/test_versions_codec.py` - the floor row's literal, added beside
  the 4.1 ones (VHS-13); the 4.1 literals stay.
- `tests/test_versions_store.py` - pinned first as they are, then changed
  with the floor read: `TestCost::test_take_cost_per_kind` (four literals,
  `:1339-1345`), `::test_take_cost_under_a_configured_limit` (`:1372`),
  `::test_take_cost_at_the_limit` and `AT_LIMIT_COST` (`:53`).
- `tests/_versions_helpers.py` - `slow_clock(minutes)`, a context manager
  around one take (`new_gen` is a module global, so it is patched for the
  block, not for a store).
- `docs/guides/version-history.rst` - a section on cut-offs: mint, store it
  with the job, remove up to it, by prefix; the guarantee and its limits
  (every process on 4.2; the racing take; a rename in between; pins go;
  rows with no marker under a prefix; a cut-off is a minted value and no
  other id; the highest of several mints serves all their keys; a live
  purge drops the floor); what a mint costs and that it can raise
  `DbContention`; stopping a removal with `actingweb.pacing.progress_hook`;
  the floor read in the cost table. Lines 105-108, 307-309, 421-448.
- `docs/reference/database-backends.rst:539-551` - still "no new method for
  a custom backend": the floor uses the existing property calls.
- `docs/migration/v4.2.rst` (new) and its rows in `docs/migration/index.rst`;
  `actingweb/migration_guide.py` gets its 4.2 entry. This phase writes the
  cut-off part: the extra read and the new fault of a take, the two-deploy
  safe sequence for mints and what one deploy risks, what a rollback to 4.1 leaves (the floor row, which a
  4.1 purge removes and a 4.1 `report` counts as one orphan body).
- `docs/reference/interface-api.rst:26-28` - the member list, if an error
  is added.
- `CHANGELOG.rst` - `ADDED` entries, and a `CHANGED` entry with a bold
  **Behavior change:** for the take's extra read and fault.

### New Tests (written first: `/implement_plan` sees them fail before coding)

- `tests/test_versions_cutoff.py::TestRemoval` (ten tests) — AC-1 to AC-7,
  AC-9, AC-81, on property, attribute and element histories; AC-7 patches
  `batch_delete` to remove the heads and raise, repeats at once and asserts
  no row at or below the cut-off by a raw range read; a second case
  applies half a batch. `::test_a_pinned_version_at_or_below_goes`.
  `::test_rows_above_the_cutoff_are_not_read` counts the names returned.
- `tests/test_versions_cutoff.py::TestMint` — AC-10 to AC-12, AC-66, AC-67,
  AC-82. Each slow-clock test first removes up to the cut-off (or uses an
  empty key), takes under `slow_clock`, and has a control: with the floor
  row deleted the same take lands at or below the cut-off. Also:
  `::test_a_lower_mint_never_lowers_the_floor`,
  `::test_a_mint_at_or_below_the_floor_writes_nothing`,
  `::test_a_faulted_floor_write_returns_no_cutoff`,
  `::test_a_take_whose_floor_read_faults_stores_nothing`,
  `::test_a_prefix_cutoff_covers_a_key_filed_under_its_digest`,
  `::test_a_far_future_head_refuses_the_mint`,
  `::test_a_mint_for_a_wiped_actor_writes_nothing`,
  `::test_a_wipe_removes_a_lone_floor_row`,
  `::test_mint_and_removal_with_versioning_off_raise`.
- `tests/test_versions_cutoff.py::TestPrefix` — AC-65 on both backends, a
  pending rename under the prefix (stops as today, earlier keys done),
  progress reported once per key, and AC-98's removal case.
- `tests/test_versions_cutoff.py::TestRaces::test_a_take_started_after_the_mint_reads_back`
  — AC-8: a spanned take on a slow clock, paused after its bodies as
  `tests/test_versions_races.py:186-189` does, while the removal runs.
- `tests/test_versions_cutoff.py::TestRaces::test_a_key_renamed_after_the_mint_keeps_its_versions`
  — documents the limit.
- `tests/test_versions_store.py::test_a_take_reads_the_floor_once` — AC-69
  on both backends, counting reads of the floor name, also when the mint
  loop retries.
- `tests/test_versions_command.py::test_the_floor_row_is_not_counted_and_is_purged`
  — AC-68: the printed floor line, a floor-only gone actor (dry run exits
  1, `--apply` leaves an empty partition), `purge_bucket` leaves the floor.
- `tests/test_versions_codec.py::test_the_floor_row_literal` — VHS-13; and
  two tests that keep the checked facts about the name true (purged by the
  whole-actor read, returned by no item read).
- `tests/test_dynamodb_batch_delete_pacing.py::test_a_callers_exception_leaves_the_block_as_raised`
  — the pacing change, inside a paced batch and a range read.

### Failure Scenarios

- Cut-off removal - stopped between the heads and the bodies - covered by
  `TestRemoval::test_a_repeat_right_after_a_stop_leaves_no_body_row`; the
  repeat selects bodies by id.
- Cut-off removal - a DynamoDB bulk delete applies in part - heads and
  bodies go in separate calls, so a part-applied request never leaves a
  head whose content is gone; a repeat finishes (same test, half applied).
- Cut-off removal - a cut-off that was never minted - refused when above
  the floor (AC-81); one at or below the floor that is not a mint's value
  is the caller's error and removes what it names.
- Mint - the floor's compare-and-swap loses five times - `DbContention`,
  nothing returned; the caller repeats (one read per key again).
- Mint - the floor write faults after the heads were read - `DbError`, no
  cut-off returned; covered.
- Mint - inside a request while a worker's delete saturates the partition
  - the floor write is impatient: it raises at once, the request fails
  and is repeated; stated in the guide.
- Take - the floor read faults or the row does not parse - the take raises
  and stores nothing; covered. An unparseable row stops every take of the
  actor until `actingweb-versions purge` or a repaired row; the guide says
  so.
- Take - a 4.1 process in the fleet - reads no floor; the two-deploy safe
  sequence avoids it, a single deploy accepts it; not handled in code.
- Prefix removal - a pending rename under the prefix - stops there with
  earlier keys done, as today; covered.
- Prefix removal - rows of a key with no marker - not reached, as today;
  the per-item removal reaches them.
- Floor - a mint racing an account wipe - the mint refuses a gone actor;
  one that lands just before the row goes leaves a row the wipe's purge
  removes, or `actingweb-versions purge` reports and removes.

### Verification

- [x] Run the contract's `### Checks` fast tier verbatim (7706 passed, 208
  skipped)
- [x] Full tier, both backends, before the phase's commit (DynamoDB 9735
  passed, 258 skipped; PostgreSQL 9382 passed, 611 skipped; docs build and
  group check clean)
- [x] `poetry run pytest tests/test_versions_codec.py -p no:rerunfailures`:
  the 4.1 literals are unchanged

### Implementation Status: Complete

**Notes (2026-12-21):**

- Red first: the 45 tests of `tests/test_versions_cutoff.py`, the floor
  literal, the four pinned cost literals, `test_a_take_reads_the_floor_once`,
  the floor command test and the pacing test were run and failed on the
  missing behaviour before any library line changed. The two "facts about
  the name" tests in `tests/test_versions_codec.py` passed on the untouched
  tree, as the plan needs them to.
- Found while implementing: on PostgreSQL the marker range read returns
  rows in no fixed order, so a removal by prefix stopped by a pending rename
  could leave a later key done and an earlier one not.
  `_remove_by_prefix` now goes through the keys in row order on both
  backends (`TestPrefix::test_a_pending_rename_under_the_prefix_stops_there`
  failed on PostgreSQL in the suite and passed alone before the fix).
- `progress_hook` keeps the caller's exception and raises it when the block
  ends whatever happened inside it (a fold of the private `DbError` included);
  `tests/test_dynamodb_batch_delete_pacing.py::test_a_callers_exception_leaves_the_block_as_raised`
  has the folded case.
- `report()` returns a `floor` key and the command prints it as a last
  column; the dry-run purge line names "the floor row".
- Outside voice (codex and a fresh-context reviewer, 2026-12-21): two
  Medium findings fixed. `progress_hook` no longer replaces an exception the
  block raises that does not come from the stop, and a stop is sticky
  (`tests/test_pacing_progress_hook.py`). A live purge keeps the floor
  (AD-3). Lows: the mint's fallback reads every head name instead of the
  newest parseable head
  (`TestMint::test_a_mint_over_a_head_whose_last_name_is_malformed`); docs
  precision (AD-5); AD-4 accepted. Each fix was seen failing on the code
  before it.
- `docs/migration/v4.2.rst` names the errors a cut-off raises: the release
  notes check (`test_release_notes_name_only_what_exists`) wants more than
  fifteen names in the newest guide.

---

## Phase 2: Deferred deletion

```mermaid
stateDiagram-v2
    [*] --> Live
    Live --> Live: actor_delete_requested refuses
    Live --> Marked: marker written (deferred)
    Marked --> Parked: actor_deleted, creator parked, passphrase rotated
    Parked --> Swept: generation bump, tokens and clients removed
    Swept --> Waiting: actor_deletion_begun ran, completion and release in one write
    Marked --> Swept: a repeated begin, a finish or a sign-in completes
    Swept --> Swept: actor_deletion_begun raised (stalled, repeat begin)
    Waiting --> Wiping: finish claims, repeats the sweep, before_wipe
    Wiping --> Waiting: progress hook or before_wipe raises, or a fault
    Wiping --> Gone: row removed, finish recorded, actor_deleted_complete
    Gone --> [*]
```

The account refuses callers and its email is free from Parked on.

### Changes

**Pins first** (tests of today's behaviour that constrain this phase,
listed before any code): the resume retry over HTTP
(`tests/integration/test_deletion_resume_http.py:79-93`, stays true with
the setting off); the one-call finisher's private patch points, which the
refactor keeps (`tests/test_versions_removal.py:664` `_lease_keeper`
called positionally and `:671` one purge per wipe;
`tests/test_deletion_finish.py:814` `_pre_read` through the module;
`tests/test_dynamodb_batch_delete_pacing.py:772`); the operator's re-scan
and by-id branch (`tests/test_deletions_command.py:198,227,250,350-373`);
the warm MCP request's read count
(`tests/test_mcp_per_request_actor.py:129-157`, must not change); the mock
based auth suites, which must stay green without an edit.

**Test harness**

- `tests/_adoption_helpers.py` or a new `tests/_deletion_helpers.py` - an
  `env` fixture built on the run's backend (as
  `tests/_versions_helpers.py:33`) and parametrized on `unique_creator`;
  every new unit file of this phase uses it.
- `tests/integration/test_harness.py` - `create_test_app(...,
  deferred_deletion=False)`; `tests/integration/conftest.py` - a
  `deferred_app` fixture on port 5565 in its own xdist group
  (`XDIST_GROUPS.md`). Flask is covered through `flask_app.test_client()`
  as `tests/integration/test_flask_items_route_parity.py:48-52` does.
  Tests on `wire_pair` park in-process through the internal step, since
  those apps have the setting off.

**The parked creator**

- `actingweb/db/creator_rules.py` - the form and its test:

  ```
  #closed-<32 lowercase hex from secrets.token_hex(16)>
  ```

  `parked_value()` mints one; `is_parked(creator)` matches the whole value
  and is False for anything that is not a `str`. It is reserved already
  (`#` prefix), so the factory, the trustee route and the email link refuse
  or skip it without a change.
- `actingweb/actor.py` - `Actor._park_creator() -> None`: renames the row
  to a parked value under a config copy with uniqueness off (as
  `_evict_for_handback`), sets a new random passphrase in the same call
  where the backend allows and in a second write otherwise, updates the
  loaded object (`creator`, `passphrase`), and calls
  `release_stale_creator` for the old value only where a record exists
  (DynamoDB, uniqueness on, a creator that is not exempt). It writes no
  marker. `Actor.closed` is `is_parked(self.creator)`.
  `Actor.modify(creator=)`, `modify_creator` and
  `modify_creator_unvouched` refuse when the current creator is parked.
- `actingweb/interface/actor_interface.py` - `ActorInterface.closed`.

**Refusals** (each tests `is_parked(actor.creator)` on the row it already
loaded; none adds a read)

- `actingweb/auth.py` - `Auth` keeps the actor and sets `self.closed`. The
  flag is tested at the top of every credential check
  (`__check_basic_auth_creator`, `check_token_auth`, `_check_oauth2_token`,
  `_check_spa_token`, `_check_oauth2_token_async`,
  `check_token_auth_async`) and after the reload at `:450`, each answering
  what it answers for a credential that does not match;
  `check_authorisation` is False for a closed account; one DEBUG line per
  refusal names the actor id and "closed: deletion begun".
- `actingweb/handlers/base_handler.py` - `_authenticate_internal` answers
  403 for a closed account when no credential was presented, so a path the
  access rows open (methods, actions, `oauth`, the trust `DELETE` probe at
  `handlers/trust.py:1321`) never reaches its handler or hook; and
  `get_actor_allow_unauthenticated` (used by `/meta`) answers 403.
- `actingweb/handlers/trust.py` - an unauthenticated trust request: 403,
  nothing stored.
- `actingweb/handlers/callbacks.py` - the anonymous application webhook:
  403, hook not called.
- `actingweb/handlers/mcp.py` - the actor load (`_load_actor` and its
  callers at `:2609-2687`): closed is tested before the row-exists branch,
  on the cached and the validated path, and answers as a token that is not
  valid; it never falls into the create branch. The cached token entry is
  dropped.
- `actingweb/oauth2_server/oauth2_server.py:1254-1257` (consent
  completion), `actingweb/oauth2_server/client_registry.py:843,945` - deny
  for a closed account.
- `actingweb/handlers/oauth2_callback.py:585-604` - closed is tested before
  the texts, and the creator is taken out of both messages;
  `actingweb/handlers/oauth_email.py:536-560` - a closed check after the
  load, before the already-verified answer.
- `actingweb/handlers/oauth2_spa.py`, `oauth2_endpoints.py` - no row is
  loaded on refresh, exchange or the session read; they are closed by the
  sweep (the tokens go) and the generation guard. The devtest grant and
  the logout loads test closed.
- `actingweb/actor.py` - `register_diffs`, `callback_subscription` (sync
  and async) and the resync senders (`resume_subscriptions`,
  `_send_resync_callbacks`, `_callback_subscription_resync`): a closed
  account registers no diff and sends nothing.
- `actingweb/actor.py`, `actingweb/interface/actor_interface.py` -
  `get_from_creator`, `get_by_creator`, `get_from_property`,
  `get_by_property`: a parked value is refused before any read, and a row
  found whose creator is parked is not returned.
- `tests/test_closed_account_paths_guard.py` - an AST guard over
  `actingweb/` (not `db/`): every `Actor(...)`, `.get_from_creator(` and
  `_load_actor(` site carries `# closed: checked` or `# closed: internal`
  (the pattern of `tests/test_db_fault_guard.py`). It proves a site was
  reviewed; the per-path tests prove it refuses.

**Reverse lookup**

- `actingweb/db/dynamodb/property_lookup.py`,
  `actingweb/db/postgresql/property_lookup.py` - on the collision path the
  owner's actor row is read already (`:213`; the PostgreSQL select gains
  `a.creator`): an owner whose creator is parked does not hold. The
  takeover then needs its own write: on DynamoDB the transaction's
  condition at `:258` is replaced, for this case, by one on the owner's
  creator being parked; on PostgreSQL the row is updated in the same
  transaction. A property delete removes a lookup row only when it still
  names that actor (checked on both backends; made conditional where it is
  not).
- `actingweb/maintenance/property_lookup.py:519,610` - `backfill` and
  `report` skip an actor whose creator is parked.
- `actingweb/maintenance/unique_creators.py:526-530` - `report` labels a
  parked creator "closed, waiting for its finish" and no longer says to
  rename or delete it.

**Begin and finish**

- `actingweb/interface/app.py` - `with_deferred_deletion(enable=True)`,
  applied in `_apply_runtime_changes_to_config` and `get_config()`;
  `Config.deferred_deletion`. Its docstring carries the two-deploy safe sequence and what one deploy
  risks.
  `check_ready()` logs one WARNING when the setting is on and no
  `actor_deletion_begun` hook is registered. Public calls:

  ```python
  ActingWebApp.begin_deletion(actor_id: str) -> DeletionRecord
  ActingWebApp.finish_deletion(
      actor_id: str,
      *,
      progress: Callable[[], None] | None = None,
      before_wipe: Callable[[str], None] | None = None,
  ) -> DeletionRecord
  ActingWebApp.get_deletion_record(actor_id: str) -> DeletionRecord
  ActorInterface.get_deletion_record(actor_id: str, config: Config) -> DeletionRecord  # classmethod
  ```

  `begin_deletion`: on an account with no deletion in flight it begins one
  (and may raise `DeletionRefused`); on a marked one it completes begin; on
  a complete begin or a gone row it changes nothing; it returns the record
  as it is afterwards. It raises `DeferredDeletionNotConfigured` with the
  setting off, `DeletionInProgress`, `DbError`. `finish_deletion` returns
  the record (state `GONE`); it raises `DeletionNotBegun` (the account is
  live and not being deleted), `DeletionInProgress` (with `retry_after`),
  `DbError` (also when the backend did not confirm the row removal), and
  whatever `progress` or `before_wipe` raises. Both docstrings say how the
  app method differs from `actingweb.deletion_finish.finish_deletion`.
- `actingweb/db/exceptions.py`, `actingweb/deletion.py` - `DeletionRefused`
  (`reason: str`), `DeferredDeletionNotConfigured` (its message names
  `with_deferred_deletion()`), `DeletionNotBegun`: none is a `DbError`.
  `DeletionDeferred(DbError)`: the one-call finisher met a deferred,
  unfinished deletion; test for it before `DbError`, as
  `DeletionInProgress`. Exported from `actingweb.interface` with
  `DeletionInProgress`, `DeletionRecord` and `DeletionState`.
- `actingweb/deletion_finish.py` - three shared steps (`_fire_deleted`,
  `_sweep_tokens`, `_wipe_and_complete`); the strict reads stay where
  `_pre_read` is patched today. `finish_deletion(actor, ...)`:
  - keeps its signature, return and writes for a deletion that is not
    deferred;
  - for `origin == "delete"` with no resumable, unfinished marker, asks
    `actor_delete_requested` after the strict reads;
  - on a deferred, unfinished marker it completes begin, wipes nothing and
    raises `DeletionDeferred`;
  - in its "new deletion on an old marker" branch (`:147-174`) also resets
    `deferred`, `begun_at`, `swept`, `releasing`, `parked`,
    `begin_complete`.

  New:
  - `begin(actor, config, hooks)`, in the order of the Decisions. The
    marker is created with `deferred: true` and `begun_at` in its first
    write. `_park` (a step here, not on `Actor`) writes `releasing` where a
    record will be released, calls `Actor._park_creator`, then writes
    `parked: true` and drops `releasing`; every marker write goes through
    `_update`, so the lease compare holds. A repeat parks again when the
    row is not parked, whatever the marker says. After the sweep:
    `swept: true`. `actor_deletion_begun` runs under the lease through a
    dispatcher that reports failure; on success one write sets
    `begin_complete: true` and releases the lease. A step that faults is
    logged at ERROR with its name, begin stops, the lease is released, and
    the caller is answered success. A `DbError` from `actor_deleted` is
    such a fault.
  - `finish_by_id(actor_id, config, hooks, progress, before_wipe)`:
    1. Strict marker read and row read. Finished marker and no row: return,
       no write. No marker and no row: return. Live row that is not parked
       with no resumable unfinished marker (none, reason-less, or finished
       over a re-created id): `DeletionNotBegun`. Parked row with no
       marker: a leased marker is written (`deferred`, `parked`,
       `hook_fired`) and the finish goes on.
    2. Lease claim.
    3. Deferred: begin's remaining steps (`actor_deleted` if unrecorded,
       the park, the sweep), `begin_complete` recorded without the hook;
       then the sweep once more. Not deferred: no park; the 4.1 resume.
    4. `before_wipe(actor_id)`; its exception releases the lease and
       reaches the caller.
    5. The wipe, with the caller's `progress` chained after the lease
       keeper and gated to once a second, in the pacing slot and as
       `_between_steps` (PostgreSQL has no other call point); or the
       row-gone core moved from the operator command.
    6. `mark_finished`, which also drops `releasing`; on PostgreSQL the
       expired marker rows are purged; `actor_deleted_complete`; one INFO
       line with the seconds since `begun_at`.
  - Marker fields added (all carried by a 4.1 process's merges):

    ```
    deferred: true          begun_at: <iso>         swept: true
    releasing: <creator>    parked: true            begin_complete: true
    ```

- `actingweb/deletion.py` - `create_leased_tombstone(..., extra=None)`;
  `restamp` leaves `begun_at`; `DeletionRecord` and
  `read_record(actor_id, config)`:

  ```python
  class DeletionState(StrEnum): LIVE, PENDING, IN_PROGRESS, GONE, UNKNOWN
  @dataclass(frozen=True)
  class DeletionRecord:
      state: DeletionState
      row_exists: bool | None      # None when unknown
      deferred: bool
      begin_complete: bool
      begun_at: datetime | None
      finished_at: datetime | None # None with GONE: a finish is still owed
      lease_seconds: int           # a live claim's remainder; 0 when none
  ```

  Row gone: `GONE`. Row parked, or live with an unfinished resumable
  marker: `PENDING`, or `IN_PROGRESS` under a live claim (begin's own
  included). Row live otherwise: `LIVE`. A fault reading the marker or the
  row: `UNKNOWN`. The docs say the record is for in-process use and must
  not be served to an unauthenticated caller.
- `actingweb/interface/hooks.py` - `decide_actor_delete_requested` (after
  `decide_oauth2_trust`: `False`, `DeletionRefused` or two hooks refuse; a
  `DbError` propagates; any other exception is not a refusal: it
  propagates, is logged, and nothing has changed) and
  `fire_actor_deletion_begun` (returns whether every hook returned; a
  `DbError` or any other exception is a failure). Signatures:
  `actor_delete_requested(actor) -> bool | None`,
  `actor_deletion_begun(actor) -> None`.
- `actingweb/handlers/root.py` - `DELETE`: with the setting on, or on a
  marker that says `deferred`, it runs `begin` and answers 204;
  `DeletionRefused` (and `False`) answers 403 with a JSON body carrying the
  code `deletion_refused` and the reason only when a `DeletionRefused`
  gave one; any other hook exception answers 500 with a fixed text. With
  the setting off and no deferred marker it calls the one-call finisher as
  today.
- `actingweb/interface/integrations/` (Flask, FastAPI, `_errors.py`) - the
  `deletion_refused` body and header code.
- `actingweb/oauth2.py` (`:2094` replacement, `:2487-2514` vouched,
  `:2870-2900` unvouched), `actingweb/handlers/oauth_email.py` - each
  catches `DeletionDeferred` from the one-call finisher, re-reads the row,
  and continues as if no account was found only when it is parked;
  otherwise the sign-in is answered as a store fault.
- `actingweb/maintenance/deletions.py` - states: `waiting` (deferred,
  begin complete, row live, no live lease), printed with `begun_at=`; a
  deferred deletion whose begin is not complete is `stalled`. `report
  --max-wait SECONDS` adds waiting deletions older than that to the exit
  code. `resume --apply` skips every deferred deletion unless the
  positional `actor_id` names it, prints "skipping … (deferred: the
  application's worker finishes it through `finish_deletion`; name the id
  to wipe it without hooks)", and its exit code ignores them. Its by-id
  branch calls the moved core. `clear` refuses a parked row or a deferred
  marker. An unfinished deferred marker skips the second marker read.
- `actingweb/db/dynamodb/attribute.py` - the two per-row delete loops an
  account wipe reaches (`delete_bucket`, `DbAttributeBucketList.delete`)
  call `pacing.report_progress()` after each row and gain `except DbError:
  raise`, so the keeper's and the caller's stops are not folded. No
  batching and no pacing.
- `examples/demo/` - `DEMO_DEFERRED_DELETION=true` turns the setting on and
  registers a begin-complete hook that finishes in a background thread,
  retrying on `DeletionInProgress`; `README.md` says so; the web UI's
  delete handles a 403.

**Docs** (consumer-generic)

- `docs/reference/actor-deletion.rst` - begin and finish; who finishes
  what; `before_wipe` and `progress` with the stop rule; the record; one
  table mapping `DeletionStatus`, `DeletionState`, the operator's words and
  `closed`; the hook guarantees, and which hooks see the parked creator;
  "accepted by `actor_delete_requested` is not yet begun"; a five-line
  smallest finisher; what a client sees after a `DELETE` (a 401 or 403 on
  a repeat means the deletion began). Lines 45-149, 216-261.
- `docs/reference/hooks-reference.rst:433,446,486-512,590-641`,
  `docs/guides/hooks.rst:220` - the two events, the faults table.
- `docs/quickstart/configuration.rst:40-72,46` - the setting.
- `docs/quickstart/deployment.rst:128-152,348-375` - the deferred `DELETE`
  behind a gateway; the two-deploy safe sequence and the one-deploy window.
- `docs/guides/database-maintenance.rst:95-138` - `waiting`, `--max-wait`,
  the scan's cost with many waiting deletions, parked creators in the
  uniqueness report.
- `docs/reference/security.rst:96-132`, `docs/guides/caching.rst:59-73` -
  what a closed account refuses; the token-only paths until the sweep; the
  cache helper does not see a parked account; an admin peer can read a
  refusal's reason.
- `docs/reference/database-backends.rst:661-678` - the parked value in the
  unique index.
- `docs/guides/version-history.rst:421` - "finished by a repeated `DELETE`"
  is false under the setting.
- `docs/reference/interface-api.rst:26-28` - the new names.
- `docs/migration/v4.2.rst` - extended: the setting, its two-deploy safe sequence and what one deploy risks,
  the hook before every HTTP `DELETE`, a rollback with deletions waiting
  (finish them first; what 4.1 does with one), the operator command's new
  output. `CHANGELOG.rst` under `Unreleased`, with a `.. note::` to the
  guide.

### New Tests (written first: `/implement_plan` sees them fail before coding)

Every unit file uses the two-backend fixture; a criterion about one
backend says so in the Traceability table.

- `tests/test_parked_creator.py` — AC-42 (two parks of one account give
  different values; the value holds no email and no id), AC-78, AC-83,
  AC-96; `is_parked` is False for a non-string, a `#dup-` value and a
  longer string that contains the form; a park with uniqueness off renames
  and does not raise; `closed` is true on the same object after the park;
  the factory and the trustee route refuse the form.
- `tests/test_closed_account_auth.py` — AC-44, AC-62, AC-63, AC-77, AC-94,
  AC-95, AC-105, on real rows: each credential authenticates before the
  park and is refused after.
- `tests/test_mcp_per_request_actor.py::test_a_cached_token_is_refused_for_a_parked_account`
  — AC-45, with the cache seeded as another process would have it and the
  token still in the store; the create branch is not reached; the existing
  read-count test stays green.
- `tests/integration/test_closed_account_refusals.py` — AC-43, AC-58 to
  AC-61, AC-99, with `wire_pair`; the peer keeps its trust after the 403;
  the resync sender sends nothing.
- `tests/test_closed_account_lookups.py` — AC-89, every lookup call, both
  backends, uniqueness on and off.
- `tests/integration/test_closed_account_release.py` — AC-40, AC-41, AC-64.
- `tests/integration/test_closed_account_sign_in.py` — AC-33 to AC-38,
  AC-57 (vouched and unvouched), AC-104. Each asserts the old row still
  exists, its marker is unfinished and `actor_deleted_complete` has not
  run, so it fails on 4.1's wipe-and-create.
- `tests/test_property_lookup_closed_owner.py` — AC-39, AC-79; a backfill
  between begin and finish leaves the new account's row and reports no
  collision.
- `tests/test_deletion_begin.py` — AC-13 to AC-15, AC-17 (read after
  asserting parked and swept), AC-19 to AC-22, AC-75, AC-76, AC-87, AC-97,
  AC-101, AC-103. `TestRepeat` stops after each step, after the
  `releasing` write included, and has
  `::test_the_generation_is_bumped_once`,
  `::test_a_repeat_parks_again_when_the_row_is_not_parked`,
  `::test_a_finish_that_claims_while_begin_runs_is_in_progress`.
  `TestBegin::test_the_first_marker_write_is_deferred` (the next write is
  made to raise), `::test_the_marker_holds_no_email_after_the_park`.
  `TestRefuse::test_an_exception_that_is_no_refusal_propagates_and_changes_nothing`,
  `::test_a_db_error_from_the_hook_propagates`.
- `tests/test_deletion_finish_by_id.py` — AC-26, AC-28 to AC-32, AC-74,
  AC-80, AC-85, AC-86, AC-88, AC-91, AC-92, AC-98, AC-102. AC-29 asserts
  more hook calls than step boundaries with over 25 property rows on
  DynamoDB. Also `::test_a_non_deferred_marker_is_finished_without_a_park`,
  `::test_a_lost_lease_inside_an_attribute_loop_is_deletion_in_progress`,
  `::test_a_throttled_attribute_delete_raises_at_once` (the throttle fake
  of `tests/test_dynamodb_batch_delete_pacing.py:38` on the attribute
  model), `::test_the_sweep_is_repeated_before_the_wipe`.
- `tests/test_deletion_finish.py::TestDeferred` — AC-93; and the existing
  942 lines green without an edit (AC-25).
- `tests/test_deletion_record.py` — AC-47, AC-70 to AC-73, AC-91.
- `tests/test_deletions_command.py::TestWaiting` — AC-54, AC-55, AC-84,
  AC-90.
- `tests/test_property_lookup_command.py::test_backfill_and_report_skip_a_parked_owner`,
  `tests/test_unique_creators_command.py::test_report_labels_a_parked_creator`.
- `tests/integration/test_deferred_deletion_http.py` — AC-16, AC-18, AC-23,
  AC-24, AC-27, AC-56, AC-100, on FastAPI and through the Flask test
  client; `::test_a_repeat_before_the_park_completes_begin_and_does_not_wipe`,
  `::test_a_setting_off_process_does_not_wipe_a_deferred_marker`.
- `tests/test_closed_account_paths_guard.py` — the guard.
- `tests/test_docs_api_consistency.py::test_public_names_of_the_release_are_in_the_interface_reference`
  — new: the existing test checks the other direction.
- `tests/test_actingweb_app.py::test_deferred_deletion_set_after_get_config`.

### Failure Scenarios

- Begin - cut off by the gateway or a fault between the marker and the
  park - the account is marked, open and its email taken; a repeated
  begin, a finish or a sign-in completes it; `report` shows it `stalled`;
  covered by `TestRepeat` and AC-57's tests.
- Begin - cut off during the sweep - the account is closed and its email
  free; the token-only paths answer until a finish or a repeated begin
  sweeps; stated in the security page.
- Park - dies between the rename and the release (DynamoDB, uniqueness
  on) - the row is parked and refuses, the old record still names it; the
  marker's `releasing` lets a repeat release it, and so does the next
  lookup of the address; covered by AC-40's test.
- Park - the marker write that drops `releasing` faults - the email stays
  in the marker until the repeat or `mark_finished`, which drops it; the
  marker is not logged and not returned by the record; covered.
- Begin - `actor_deletion_begun` raises (the worker could not be started)
  - begin stays incomplete, the caller got success, `report` exits 1 for
  it, a repeated begin calls the hook again; covered by AC-87's test.
- Begin - the write that records completion and releases the claim faults
  - the claim lapses after 120 s; a finish in that time gets
  `DeletionInProgress` with the remainder (AC-22 does not hold for that
  fault); a repeated begin calls the hook once more.
- Begin - two begins race - the second meets the first's lease:
  `DeletionInProgress`; over HTTP 503 with `Retry-After`, and the repeat is
  refused as a closed account.
- Finish - the progress hook or `before_wipe` raises - the lease is
  released, the exception reaches the caller as raised, the marker keeps
  its fields; covered by AC-30, AC-86 and AC-98.
- Finish - the row is gone and `mark_finished` faulted - the record says
  gone with no `finished_at`; a later finish records it and runs the
  complete hook at most once.
- Finish - a parked row whose marker an operator cleared before 4.2's
  `clear` refused it, or whose marker write was lost - read as pending and
  finished (AC-91).
- Finish - the application passes no hooks - cannot happen through
  `ActingWebApp.finish_deletion`; the operator command says no hooks ran.
- One-call finisher - a sign-in, a replacement or a programmatic call
  meets a deferred deletion - completes begin, wipes nothing, raises
  `DeletionDeferred`; covered by AC-93. A direct `Actor.delete()` on a
  waiting account still wipes without hooks; documented.
- Refusal - a path that loads the actor without the check - a parked
  account answers; guarded by a test per path and the AST guard. The new
  passphrase makes Basic auth fail there too.
- Refusal - the finisher, the hooks and the operator load by id - they are
  marked `# closed: internal` and are not refused; covered by AC-17 and
  AC-27.
- Lookup - the old owner's wipe deletes the new owner's row - covered by
  AC-79's test.
- Sign-in - the park faults again inside the sign-in - answered as a store
  fault, no second account; covered by AC-104.
- Setting - turned off with deletions waiting - finish, the record and the
  refusals still work; covered by AC-77 and AC-92.
- Mixed fleet - a 4.1 process wipes a waiting deletion without the
  application's worker and `before_wipe` - the two-deploy safe sequence
  avoids it, a single deploy accepts it; not handled in code.

### Verification

- [x] Run the contract's `### Checks` fast tier verbatim (7915 passed)
- [x] Full tier, both backends, and the docs build with `-W` (DynamoDB
  9964 passed; PostgreSQL green apart from the Phase 3 tests written
  during the run, red as intended; `verify_groups` after documenting the
  `deferred` group; docs build succeeded)
- [ ] Browser QA (at the verification stage, before the PR) of the demo in local QA mode with
  `DEMO_DEFERRED_DELETION=true`: delete the account from `/<id>/www`, the
  page says so, the same creator signs up again, the old id's data is gone
  a moment later
- [ ] The consumer's suite against the branch (owner rule 2026-11-06),
  before the PR: it can show no regression only; the consumer's own phases
  exercise the new calls on the candidate

### Implementation Status: Complete

Notes (2026-12-21):

- Built in the slices of AD-2. Red evidence per AD-14: the test run
  against the HEAD file where the code came after the test, a mutation run
  where it came first. Every Traceability row of the phase names the test
  as written (AD-15).
- **Root cause of 83 unit failures after the refusal slices** (seen in the
  first whole-suite run): the closed checks read `creator` and `closed`,
  and test doubles lacked the one and answered a `Mock` (truthy) for the
  other. The handlers now accept only `closed is True`, and the fakes carry
  `creator` (AD-16). The per-slice runs had covered only the new files; the
  whole fast tier runs after every slice from here on.
- `fire_actor_deletion_begun`'s broad except needed the `# folds DbError:`
  marker on its `except` line (`tests/test_db_fault_guard.py`).
- The sign-in path (`actingweb/oauth2.py`): the vouched branch's one-call
  finisher and the replacement each catch `DeletionDeferred`, re-read the
  row through `_require_parked`, and go on as if no account was found only
  when it is parked (or gone); otherwise `DbError`, so no successor is
  created before the park (AC-57, AC-104). The email-verification link
  cleans in place and never calls the finisher; it refuses a closed account
  itself.
- The operator command's row-gone branch now calls the shared
  `finish_row_gone` instead of its own copy.

---

## Phase 3: The consumer session's three attribute items

Raised by the session implementing the consumer's plan, 2026-12-21, by
message; not in the inbound report. Checked against the tree at `1253563`:

| Item | Verdict | What the check changed |
| --- | --- | --- |
| `Attributes.conditional_update_attr` does not expose `clear_ttl` | Confirmed | `actingweb/attribute.py:499-508` has no such keyword; both backends take it (`db/dynamodb/attribute.py:457`, `db/postgresql/attribute.py:614`, `db/protocols.py:1501`) |
| A DynamoDB table the library creates has TTL disabled | Partly | True (`db/dynamodb/_ensure.py:97` creates and nothing enables TTL), and documented as a one-time setup the library does not do (`docs/reference/database-backends.rst:257-263`). What is missing is any signal at the moment of creation |
| `get_bucket` returns rows past their TTL | Confirmed, documented | Both backends and the wrapper say so (`db/dynamodb/attribute.py:213-214`, `attribute.py:328`), and `docs/sdk/attributes-buckets.rst:195`. A sweep relies on it. No change |

### Changes

- `actingweb/attribute.py` - `conditional_update_attr(..., clear_ttl: bool
  = False)`, keyword-only, passed to the backend only when set (as
  `ttl_seconds` is, so a backend written before the keyword keeps working
  for every other caller); with `ttl_seconds` given, `ttl_seconds` wins, as
  in the backends.
- `actingweb/db/dynamodb/_ensure.py` - after creating the attributes
  table, one WARNING: TTL is not enabled on it, enable it on
  `ttl_timestamp`, with the docs section's name.
- `docs/sdk/attributes-buckets.rst` - `clear_ttl`; `CHANGELOG.rst`.

### New Tests (written first: `/implement_plan` sees them fail before coding)

- `tests/test_conditional_update_attr.py::test_the_wrapper_clears_a_ttl` —
  AC-106, both backends: a row with a TTL, the call, the stored TTL is
  gone and a strict read still finds the row after the old deadline.
- `tests/test_conditional_update_attr.py::test_a_backend_without_the_keyword_is_not_passed_it`
  — failure scenario: a custom backend.
- `tests/test_ensure_table.py::test_creating_the_attributes_table_warns_about_ttl`
  — AC-107; and no warning when the table existed or creation is disabled.

### Failure Scenarios

- `clear_ttl` - a custom backend whose method lacks the keyword - a
  `TypeError` that says what to add, as `strict` does today; covered.
- The warning - a role with no `DescribeTable` - the path is only reached
  when the library itself created the table, so no extra call is made.

### Verification

- [ ] Run the contract's `### Checks` fast tier verbatim
- [ ] Full tier, both backends, before the phase's commit

### Implementation Status: Complete

Notes (2026-12-21): red first on both items (the wrapper raised
`TypeError` for `clear_ttl`; the warning test failed on its count once
`_is_attributes_table` existed as a stub). The warning tests patch
`_is_attributes_table` around a fake model, and one more test checks that
the real `Attribute` model is the one it names. The failure scenario's
custom backend is
`tests/test_conditional_update_attr.py::TestClearTtl::test_a_backend_without_the_keyword_is_not_passed_it`.

---

## Evaluation Notes

**Outside voice:** Codex (`codex exec -s read-only`, outside the sandbox), with a fresh-context read of the plan, the consumer's plan and both backends by the outside-voice agent

Findings of the five evaluators, merged where two made the same one.
Rows 37 to 50 are the outside voice's.

| # | From | Finding (`file:line` quoted) | Disposition |
| --- | --- | --- | --- |
| 1 | Architecture, Security | `handlers/base_handler.py:248` "if not hasattr(auth_obj, "actor") or not auth_obj.actor:" answers 404; `auth.py:397` "if not self.actor:" authenticates a provider token; `auth.py:447` reloads the actor from an SPA token — a refusal that clears the actor in `Auth.__init__` gives 404 and two bypasses | Folded into Phase 2 (Refusals: `Auth` keeps the actor; AC-94) |
| 2 | Security, Architecture | `oauth2_server/oauth2_server.py:1255` "actor_obj.get(actor_id=str(record["actor_id"]))" (consent completion), `auth.py:450`, `oauth2_server/client_registry.py:843,945` — actor loads outside `handlers/` and outside the plan's list; the guard test watches handlers only | Folded into Phase 2 (consent completion, registry loads, AST guard over `actingweb/`; AC-95) |
| 3 | Security | `handlers/methods.py:103` "and auth_result.auth_obj.response["code"] != 401" (and the same in actions and the async twins); `handlers/trust.py:1321` "relationships = auth_result.actor.get_trust_relationships(" after failed auth; `config.py:391` `("", "oauth", "", "a")` — unauthenticated paths beyond the three named | Folded into Phase 2 (one rule in `_authenticate_internal`; AC-99) |
| 4 | Scalability, Security | `oauth_session.py:980` "access_tokens = access_bucket.get_bucket(strict=False)" — begin's token sweep reads system-wide buckets inside the request and sits before the park; what is minted between `swept` and the park is never swept | User decided: park first, then sweep; finish repeats the sweep |
| 5 | Security | `handlers/oauth2_spa.py:1072` "if not session_generation.guard(" and `:1947` ""identifier": identifier," — the refresh and session paths load no row to test; the plan's "direct actor loads" names the wrong mechanism | Folded: the plan names the mechanism (sweep and generation); no row read, listed under What We're NOT Doing |
| 6 | Usability, Architecture, Tests | `deletion_finish.py:321-324` "raise DeletionInProgress(actor_id, 1)" — the lease is released before `actor_deletion_begun`, so a worker started from the hook fires it again and begin's last write loses its compare | User decided: claim held through the hook, completion and release in one write, finish never fires it (AC-87, AC-88) |
| 7 | Usability | consumer plan `:1190-1192` "the rest of begin if the marker shows it incomplete (tokens, the address); Stripe cancel and Apple revoke" — no call completes begin without starting one, and nothing runs under the lease between begin and the wipe | User decided: `before_wipe` on finish (AC-86); `begin_deletion` by id states its four cases and returns the record |
| 8 | Usability, Tests | `deletion_finish.py:51` "def finish_deletion(" returns `int | None` — the new app method shares the name with a bool; "no marker with a live row raises" names no exception | Folded into Phase 2: both calls return the record; `DeletionNotBegun` named (AC-102); the shared name is kept and explained in both docstrings |
| 9 | Usability, Architecture, Security | `docs/reference/hooks-reference.rst:433` "it fails closed: any ``False``, an exception, two hooks"; `deletion_finish.py:125-126` strict reads are inside the finisher; `interface/hooks.py:702-703` "except DbError: raise" — the refusing hook ignores `False`, has no place with the setting off, and its other-exception and `DbError` answers are unstated | Folded into Phase 2 (`False` refuses, other exceptions are no refusal, `DbError` propagates, the hook's place with the setting off; AC-100, AC-101) |
| 10 | Usability, Tests | `maintenance/deletions.py:410` `res.add_argument("actor_id", nargs="?", default=None)` — no `--actor` flag; `:351` skipped rows make `resume` exit 1; a half-begun deferred deletion is wiped by a bulk resume; a deletion that waits for ever is never flagged | Folded into Phase 2 (positional id, exit code, skip text, every deferred deletion needs its id); User decided: `--max-wait` (AC-84) |
| 11 | Architecture, Security, Tests | `oauth2.py:2094` "revoked = finish_deletion(" (replacement), `oauth2.py:2870` "unfinished_wipe = deletion_status == DeletionStatus.DELETED" (unvouched branch), `maintenance/deletions.py:257` — more doors run the one-call finisher on a deferred marker | Folded into Phase 2: the guard is inside `finish_deletion` (`DeletionDeferred`; AC-93) |
| 12 | Architecture | `deletion_finish.py:147` "if not deletion.is_resumable(data) or data.get("finished_at"):" resets six fields; `deletion.py:338` "new = {**current, **changes}" keeps the rest — a marker on a re-created or legacy id keeps `swept`, `parked`, `begin_complete` | Folded into Phase 2 (the six fields are reset; AC-103) |
| 13 | Architecture, Tests | `db/dynamodb/actor.py:694-695` "raise ValueError("release_stale_creator needs unique_creator")"; `db/postgresql/actor.py:384` "Always False."; `deletion.py:347` "old_data=current," — the park raises with uniqueness off, marker writes inside an `Actor` method break the lease compare, the loaded object stays unparked | Folded into Phase 2 (`_park` step owns the marker writes; release only where a record exists; the object is updated) |
| 14 | Usability, Scalability, Architecture, Tests | `pacing.py:64` "What it raises stops the call, as itself when it is a"; `db/dynamodb/property.py:798`; `db/dynamodb/attribute.py:966,1127` "raise DbError(...) from e"; `deletion_finish.py:221` "_between_steps=keep_lease," — a caller's exception arrives as `DbError`, the attribute loops fold the keeper's stop, PostgreSQL never calls the hook unless it is chained into `_between_steps`, and removals have no documented hook | Folded into Phase 1 (`pacing.progress_hook` re-raises as raised; progress per key) and Phase 2 (attribute loops, `_between_steps`, clock gate; AC-98) |
| 15 | Architecture, Tests | `versions.py:938-939` "return 0  # the common case: two range reads, nothing to do"; `maintenance/versions.py:126` — a lone floor row survives `purge` and an account wipe, and the dry run calls the partition clean | Folded into Phase 1 (the floor is inside the purged range; `floor` count; AC-68 extended) |
| 16 | Security, Architecture, Tests | `interface/actor_interface.py:301` "core_actor.get_from_property(name=property_name, value=property_value)"; `db/dynamodb/property_lookup.py:258` "condition=Property.value.does_not_exist() | (Property.value != value),"; `maintenance/property_lookup.py:519` "if owner_holds(owner, name, value):"; `actor.py:954` "holder = db.get_creator_holder(lookup_creator)" — lookups still return the parked account, the takeover's condition fails while the old property row holds the value, the backfill can take the row back | User decided: lookups never return a parked account (AC-89); takeover write and backfill skip folded into Phase 2 |
| 17 | Architecture, Tests | `versions.py:762` `db.get_range(actor_id=partition, lower=base + "~", upper=base + "~g")` — a keys-only head read cannot filter digest-filed keys by prefix; the plan's "a take in flight stays above the cut-off" is wrong for a prefix | Folded into Phase 1 (the prefix mint goes through the markers; the sentence corrected; digest-key test) |
| 18 | Architecture, Security | `versions.py:575` "if not GEN_RE.match(version_id):" is all `up_to` gets; `versions.py:372` `return f"{int(newest[:13]) + 1:013d}-{rand}"` — an unminted or far-future cut-off, a floor at the maximum, a malformed floor read as "no floor" | Folded into Phase 1 (AC-81; a far-future head refuses the mint); User decided: an unparseable floor raises (AC-82) |
| 19 | Scalability | `versions.py:329` `return f"v/{scope}/c/{version_id}/"`; `db/dynamodb/property.py:782` — a keys-only range read is billed and paged by item size: one key with 20 versions of 4 MB is about 84 pages, inside the request | Folded into Phase 1: one `get_last_in_range` per key instead of the range read; the bound is in the guide |
| 20 | Scalability | `db/dynamodb/property.py:298` "self.handle.refresh()"; `pacing.py:26` "THROTTLE_BUDGET_DEFAULT = 20.0" — a re-read on one handle is not consistent; the floor write is paced and can stand 20 s in a request | Folded into Phase 1 (fresh handle, no write when the floor is high enough, retry of the floor only, impatient write) |
| 21 | Scalability | `versions.py:1654-1655` "lower=prefix," "upper=upper_of(prefix)," — a cut-off removal reads the rows it keeps on every call and repeat | Folded into Phase 1 (bounded ranges; `test_rows_above_the_cutoff_are_not_read`) |
| 22 | Scalability, Tests | `tests/test_versions_store.py:1372` `expected = {"GetItem": 2, "PutItem": 2, "Query": 1, "UpdateItem": 1}`, `:1339-1345`, `:53`, `:1315` "@dynamodb_only" — four pinned counts change, one is named; AC-69 has no PostgreSQL test | Folded into Phase 1 (all pinned counts named; a two-backend floor-read test) |
| 23 | Tests | `tests/test_auth.py:24` "mock_actor = Mock()" — `Mock().closed` is truthy: a `closed` attribute refuses every mock-based suite and makes `TestParked` circular | Folded into Phase 2 (`is_parked(actor.creator)`, False for a non-string; auth criteria tested on real rows) |
| 24 | Tests | `tests/_adoption_helpers.py:30` `def make_config(hooks: Any = None, *, database: str = "dynamodb") -> Config:` and `:41` "unique_creator=False," — the Phase 2 unit tests would run on DynamoDB with uniqueness off only | Folded into Phase 2 (a two-backend `env` fixture, parametrized on uniqueness) |
| 25 | Tests | `versions.py:1323` "version_id = next_id_above(newest, new_gen())"; `oauth2.py:2508` — the named tests for AC-8, AC-12, AC-17, AC-29, AC-33 to AC-37, AC-42, AC-66 to AC-68 pass with the behaviour missing; `new_gen` is patched process-wide | Folded into both phases (controls and preconditions written into each named test; `slow_clock` is a block) |
| 26 | Tests | `maintenance/deletions.py:163` "if not resumable or finished:"; `:224` "if now[0].state != UNFINISHED:" — `finish_by_id` is undefined for a finished marker over a live row, a reason-less marker, and a non-deferred resumable marker | Folded into Phase 2 (`finish_by_id` step 1; AC-102; a non-deferred marker is finished without a park) |
| 27 | Tests | plan "runs `begin` again and continues as if no account was found" — if the park faults again the sign-in creates beside an unparked row | Folded into Phase 2 (AC-104) |
| 28 | Tests | `interface/actor_interface.py:499` "if is_reserved(new_creator):" checks the new value only — a parked account can be renamed back in-process while the marker says `parked` | Folded into Phase 2 (AC-96; a repeat trusts the row) |
| 29 | Tests | `deletion.py:396-404` `create_leased_tombstone` has no `deferred` — a second write leaves a window in which the marker reads as stalled | Folded into Phase 2 (`create_leased_tombstone(..., extra=)`; `test_the_first_marker_write_is_deferred`) |
| 30 | Architecture | `interface/app.py:308-311` "Must be re-applied here because `__init__` builds the Config eagerly"; `interface/actor_interface.py:204` — the setting must go through `_apply_runtime_changes_to_config`; the record has a different home from `get_deletion_status` | Folded into Phase 2 (`_apply_runtime_changes_to_config`; the record on the app and on `ActorInterface`) |
| 31 | Architecture | `actor.py:5166` "waited = callback_sender.deliver(" (resync senders); `handlers/mcp.py:2636` "elif not create:" — a closed check that reads as "missing" bridge-creates the id | Folded into Phase 2 (resync senders; closed tested before the row-exists branch) |
| 32 | Security, Tests | `handlers/oauth2_callback.py:597` "but this actor belongs to '{actor_instance.creator}'."; `handlers/oauth_email.py:550`; `deletion.py:82` ""read_tombstone","; `config.py:650` uuid5 is deterministic; `auth.py:189` — the parked value and the old email are shown; `releasing` can outlive the deletion; the random source is unnamed; the old passphrase stays | Folded into Phase 2 (texts, `releasing` dropped at finish, `secrets.token_hex`; AC-105); User decided: the passphrase is rotated (AC-83) |
| 33 | Usability | plan "A job, queue or worker in the library - the application owns scheduling."; `interface/__init__.py:10` — the setting can be on with nothing that finishes; the demo has no finisher for the browser check; exports and exception bases are open; four vocabularies for one lifecycle; AC-78 says "begun" and means parked | Folded into Phase 2 (start-up warning AC-97, demo finisher, exports and bases, the vocabulary table, AC-78 reworded). `DeletionState` keeps its name |
| 34 | Usability | consumer plan `:1032` "either a list of keys with one cut-off, a prefix with one"; `docs/guides/version-history.rst:46` — no mint over a set of keys, mint and removal with versioning off unstated, the guide's pitfalls and the mint's cost missing; migration notes incomplete | Folded into Phase 1 (guide and migration notes; versioning off). Rejected: a mint over a set of keys - the highest of several mints serves them all |
| 35 | Tests | `tests/integration/test_harness.py:24-42` `create_test_app(...)`; `tests/test_docs_api_consistency.py:288-291`; `tests/test_versions_removal.py:664`; `tests/test_deletions_command.py:198,227,350-373` — the harness has no deferred app and no Flask app fixture; the docs test checks the reverse direction; pinned tests the refactor must keep are unlisted | Folded into Phase 2 (harness, pins list, a new docs test) |
| 36 | Scalability | `maintenance/deletions.py:142,147` — two point reads per waiting deletion in every scan | Folded into Phase 2 (the second read is skipped for a deferred marker; the cost is in the guide) |
| 37 | Outside voice | `maintenance/deletions.py:383` "deletion.clear_actor_tombstone(args.actor_id, config, strict=True)" — a parked row can lose its marker, and then nothing can finish or find it | Folded into Phase 2 (AC-90, AC-91) |
| 38 | Outside voice | consumer plan `:1177-1178` "the library's begin-only setting is switched on" in the deploy that brings the pin — the fleet rule is unenforced and the first consumer does not follow it | User decided: a two-deploy rule, documented and warned; passed to the consumer's session |
| 39 | Outside voice | `interface/hooks.py:1041-1042` "except Exception as e:" / "logger.error(f"Error in lifecycle hook for {event}: {e}")" — a failed `actor_deletion_begun` is recorded as run | User decided: at least once, a failure leaves begin incomplete (AC-87) |
| 40 | Outside voice | plan "A fault after the marker is logged at ERROR with the step and not raised" — stop or continue is unstated; later hooks see the parked creator | Folded: a faulted step stops begin; the hooks reference says which hooks see the parked creator (Spec Delta DECISION) |
| 41 | Outside voice | Spec Delta "Without the setting, `begin_deletion` raises and HTTP `DELETE` and `finish_deletion(actor, ...)` behave as in 4.1." — turning the setting off with deletions waiting is unspecified | Folded into Phase 2 (AC-92) |
| 42 | Outside voice | `CLAUDE.md` "Tags on any commit not on `master` fail the release workflow" — one PR delays the consumer's cut-off work behind Phase 2 | User decided: one PR, as before |
| 43 | Outside voice | `versions.py:917-918` `row_base = item_prefix(scope_prefix.rstrip("/")) if scope_prefix else "v/"` — a 4.1 process can never remove `vf/floor` | Folded into Phase 1: the row is `v/f/floor`, inside the range a 4.1 purge deletes; proven by a test before anything is built on it |
| 44 | Outside voice | plan "An unchanged application behaves as on 4.1" against "Every take on 4.2 makes one more point read" — the two decisions conflict as worded | Folded: the release-shape decision is reworded to its scope; the take's read and fault are a named behaviour change |
| 45 | Outside voice | `db/postgresql/actor.py:384` "No separate record: the unique row is the holder." — a lookup by the parked value loads the account on PostgreSQL | Folded into Phase 2 (a parked value is refused before any read; AC-89) |
| 46 | Outside voice | `versions.py:690` "if get_actor(self._config).get(actor_id=partition) is not None:" — a mint writes a floor for an actor already wiped | Folded into Phase 1 (`test_a_mint_for_a_wiped_actor_writes_nothing`) |
| 47 | Outside voice | `maintenance/unique_creators.py:526-530` "(never recorded; nothing can sign in with it; rename or delete it)" — the report tells the operator to rename or delete a waiting account | Folded into Phase 2 |
| 48 | Outside voice | Phase 1 "stated as a rule (Spec Delta, the guide, the migration guide)" — the guide is created in Phase 2 | Folded: the migration guide is created in Phase 1 |
| 49 | Outside voice | `db/postgresql/attribute.py:378-380` "``ttl_timestamp`` is only reclaimed by an explicit ``delete_expired()`` sweep on this backend" — finished markers are reaped only by the operator's resume | User decided: finish reaps them on PostgreSQL (AC-85) |
| 50 | Outside voice | consumer plan `:1178-1180`, `:1185-1187` — the consumer records its job before the marker exists | Rejected: the caller got the fault; the consumer's design to settle. The docs say accepted is not yet begun |

**Unverified notes** (concerns that could not cite a line):
- A key renamed between a mint and the removal keeps its versions at or
  below the cut-off under the new key. (Now a documented limit with a
  test.)
- `purge --live` removes the floor, so a cut-off stored with a job loses
  the slow-clock guarantee. (In the guide.)
- A programmatic `Actor.delete()` on a waiting deferred account ends
  without hooks, like the operator. (Documented.)
- What a 4.1 process does with a `#closed-` creator after a downgrade.
- A 4.1 peer's reaction to a 403 on a callback into a closed account or on
  its own trust `DELETE`.
- Whether a failed peer `DELETE` in the wipe still removes the local trust
  row, so a resumed finish does not wait on the same dead peers.
- A sweep longer than the 120 s lease when finish completes begin.
- Whether a custom backend supplies its own reverse lookup.
- AC-22 does not hold when begin's release faults: the claim lapses after
  120 s. (A failure scenario of Phase 2.)
- The consumer's suite against the branch can only show no regression.
  (Said in Phase 2's verification.)
