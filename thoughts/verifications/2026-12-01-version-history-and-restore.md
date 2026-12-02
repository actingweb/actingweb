# Verification: Version history for properties, attributes and list elements

**Date:** 2026-12-01
**Feature:** thoughts/features/2026-11-26-version-history-and-restore.md
**Plan:** thoughts/plans/2026-11-26-version-history-and-restore.md
**Research:** thoughts/research/2026-11-26-version-history-and-restore.md
**Branch:** release/4.1.0-version-history
**Commit:** 3f64da5

## Automated Check Results

- **Browser QA:** N/A (no phase touches a page; the HTTP surface is covered
  by `tests/integration/test_versions_http.py`).
- **Second opinion:** outside-voice agent (codex `exec -s read-only`, run
  outside the sandbox, and a fresh-context Claude reviewer); the built-in
  code review (high, `d37e2bc..HEAD`, no fix); the built-in security review.
  Findings below.
- `ruff check actingweb tests`: pass. `ruff format --check`: pass (668
  files). `pyright actingweb tests`: 0 errors, 0 warnings.
- `python tests/integration/verify_groups.py`: pass (44 groups).
- `make test-all-parallel`, DynamoDB: **9401 passed**, 237 skipped, 2
  xfailed (commit 3f64da5's tree, before the commit).
- `make test-all-parallel`, PostgreSQL: **9109 passed**, 529 skipped, 2
  xfailed (same tree).
- `sphinx-build -E -W ...`: pass (a fresh build; a first build caught a
  heading level in `hooks-reference.rst`, fixed before the commit).
- Benchmarks: not run; the plan touches no list storage path
  (`list_core.py` changed only by the extracted `join_parts`, a refactor the
  list suites cover).
- Security review: no high-confidence vulnerability. The version calls and
  the conditional writes are reachable from application code only (no
  handler, MCP or peer/client view exposes them:
  `interface/authenticated_views.py:146`, `:903`); `$` ids cannot be
  created, so no actor can be `{victim}$ver`; conditional writes refuse
  indexed names (`property.py` `check_conditional_write`), so they cannot
  take another actor's reverse-lookup row; all new SQL is parameterised.

## Phase Verification

### Phase 1: Index, version store, removal and operator tooling - ISSUES FOUND

**Changes verified:** every file of the phase's Changes list is in the diff
(`versions.py`, `property.py`, `interface/property_store.py`, `db/utils.py`
and both backends, `constants.py` and the three OAuth modules,
`config.py`, `interface/app.py`, `interface/actor_interface.py`,
`actor.py`, `attribute.py`, `oauth2.py`, `maintenance/{versions,deletions,
verify_orphans,property_lookup,check_ready}.py`, `pyproject.toml`,
`__init__.py`, the migration, `thoughts/todo/bounded-list-read.md`, the
helpers and the harness).

**Tests verified:** every Phase 1 row of the Traceability table names a test
that exists (table below) and passed on both backends. Red-first evidence is
in the plan's Phase 1 notes (`S` and `K` were written after the store).

**Deviations:** as listed in the plan's Implementation Summary; acceptable.
The failure scenarios the plan promised tests for are tested
(`test_versions_store.py`: fault in take, trim fault, concurrent takes at
the limit, pin racing a remove, contention; `test_versions_removal.py`:
interrupted purge, resume, create fault). Two scenarios it called handled
are not: concurrent takes of one item can mint the same id (Issue 1), and
`remove_all` can delete an in-flight take's bodies (Issue 2).

### Phase 2: List-element history by key - ISSUES FOUND

`rename`, element listings and removal by prefix are as planned; 31 `E`
tests pass on both backends. `rename` can lose a version whose take was
in flight (Issue 2), and its empty-target check races a take (Issue 5).

### Phase 3: Documentation - ISSUES FOUND

The guide, migration guide, changelog and reference pages exist and build.
Stated costs are low (Issue 7), the hook example blocks HTTP writes on a
take error (Issue 8), and the property loop fails after a write of an
object through the same store (Issue 9). The changelog lacks a `CHANGED`
/ **Breaking:** entry for the three method names and the encoding change
(Issue 12).

## Acceptance Criteria

Every test the Traceability table names exists (the third column lists
names not found: none), and every one passed in both Full-tier runs. Read
for whether it asserts the AC: all assert the observable result with a
control where the plan asked for one, except AC-12's HTTP half, which
accepts a peer's 200, 403 or 404 and so checks only that a body it gets
carries no version (Issue 13).

| AC | Tests (file:line) | Missing names |
| --- | --- | --- |
| AC-1 | tests/test_versions_config.py:56 | - |
| AC-2 | tests/test_versions_config.py:81 | - |
| AC-3 | tests/test_versions_config.py:133 | - |
| AC-4 | tests/test_versions_store.py:102 | - |
| AC-5 | tests/test_versions_store.py:117 | - |
| AC-6 | tests/test_versions_store.py:279 | - |
| AC-7 | tests/test_versions_store.py:289 | - |
| AC-8 | tests/test_versions_store.py:125 | - |
| AC-9 | tests/test_versions_store.py:231; tests/test_versions_store.py:250 | - |
| AC-10 | tests/test_versions_invisibility.py:59 | - |
| AC-11 | tests/integration/test_versions_http.py:40 | - |
| AC-12 | tests/integration/test_versions_http.py:60; tests/test_versions_invisibility.py:81 | - |
| AC-13 | tests/test_versions_invisibility.py:94 | - |
| AC-14 | tests/test_versions_invisibility.py:109; tests/test_versions_invisibility.py:129 | - |
| AC-15 | tests/test_versions_invisibility.py:147 | - |
| AC-16 | tests/test_versions_invisibility.py:182; tests/test_versions_invisibility.py:209 | - |
| AC-17 | tests/test_versions_store.py:586 | - |
| AC-18 | tests/test_versions_store.py:608; tests/test_versions_store.py:616 | - |
| AC-19 | tests/test_versions_store.py:624 | - |
| AC-20 | tests/test_versions_store.py:631 | - |
| AC-21 | tests/test_versions_store.py:639 | - |
| AC-22 | tests/test_versions_store.py:646 | - |
| AC-29 | tests/test_versions_elements.py:66 | - |
| AC-32 | tests/test_versions_elements.py:75 | - |
| AC-33 | tests/test_versions_removal.py:84; tests/test_versions_removal.py:92; tests/integration/test_versions_http.py:78 | - |
| AC-35 | tests/test_versions_store.py:874 | - |
| AC-36 | tests/test_versions_store.py:882 | - |
| AC-37 | tests/test_versions_removal.py:107 | - |
| AC-38 | tests/test_versions_removal.py:165 | - |
| AC-39 | tests/test_versions_removal.py:176; tests/test_versions_removal.py:186; tests/test_versions_elements.py:234 | - |
| AC-40 | tests/test_versions_removal.py:239; tests/test_versions_removal.py:259 | - |
| AC-43 | tests/test_versions_invisibility.py:224 | - |
| AC-44 | tests/test_versions_config.py:51 | - |
| AC-45 | tests/test_versions_store.py:768; tests/test_versions_elements.py:192 | - |
| AC-49 | tests/test_versions_store.py:661; tests/test_versions_store.py:673 | - |
| AC-50 | tests/test_versions_store.py:703; tests/test_versions_store.py:715 | - |
| AC-51 | tests/test_versions_config.py:145 | - |
| AC-52 | tests/test_versions_store.py:316 | - |
| AC-53 | tests/test_versions_store.py:654 | - |
| AC-55 | tests/test_versions_elements.py:216 | - |
| AC-56 | tests/test_versions_store.py:893; tests/test_versions_store.py:901 | - |
| AC-58 | tests/test_verify_orphans.py:370; tests/test_verify_orphans.py:384 | - |
| AC-60 | tests/test_versions_store.py:687 | - |
| AC-61 | tests/test_versions_elements.py:160 | - |
| AC-63 | tests/test_versions_elements.py:274; tests/test_versions_elements.py:317; tests/test_versions_elements.py:304 | - |
| AC-64 | tests/test_versions_removal.py:325 | - |
| AC-65 | tests/test_versions_command.py:64; tests/test_versions_command.py:72; tests/test_versions_command.py:86 | - |
| AC-66 | tests/integration/test_versions_pg_index.py:128; tests/integration/test_versions_pg_index.py:139; tests/integration/test_versions_pg_index.py:153; tests/integration/test_versions_pg_index.py:172 | - |
| AC-68 | tests/test_versions_store.py:139; tests/test_versions_store.py:152 | - |
| AC-69 | tests/test_versions_store.py:779; tests/test_versions_store.py:807; tests/test_versions_elements.py:201 | - |
| AC-70 | tests/test_versions_elements.py:251; tests/test_versions_elements.py:265 | - |
| AC-71 | tests/test_versions_removal.py:416 | - |
| AC-72 | tests/test_versions_store.py:301 | - |
| AC-73 | tests/test_versions_removal.py:361; tests/test_versions_removal.py:386 | - |
| AC-74 | tests/test_versions_store.py:819; tests/test_versions_store.py:840; tests/test_versions_store.py:861 | - |
| AC-75 | tests/test_versions_store.py:328; tests/test_versions_store.py:349; tests/test_versions_store.py:363; tests/test_versions_elements.py:110 | - |
| AC-76 | tests/test_versions_store.py:1058; tests/test_versions_store.py:1092; tests/test_versions_store.py:1106 | - |
| AC-77 | tests/test_property_conditional_writes.py:57 | - |
| AC-78 | tests/test_property_conditional_writes.py:84; tests/test_property_conditional_writes.py:94 | - |
| AC-79 | tests/test_property_conditional_writes.py:105 | - |
| AC-80 | tests/test_property_conditional_writes.py:132; tests/test_property_conditional_writes.py:152; tests/test_property_conditional_writes.py:168 | - |
| AC-81 | tests/test_property_conditional_writes.py:202; tests/test_property_conditional_writes.py:217; tests/test_property_conditional_writes.py:236 | - |
| AC-82 | tests/test_versions_store.py:983; tests/test_versions_store.py:991; tests/test_versions_store.py:1000; tests/test_versions_elements.py:120 | - |
| AC-83 | tests/test_versions_store.py:1013; tests/test_versions_store.py:1030; tests/test_versions_elements.py:126 | - |
| AC-84 | tests/test_versions_store.py:430; tests/test_versions_elements.py:134 | - |
| AC-85 | tests/test_versions_store.py:441; tests/test_versions_store.py:451; tests/test_versions_store.py:464 | - |
| AC-86 | tests/test_versions_store.py:1233 | - |
| AC-87 | tests/test_property_conditional_writes.py:247 | - |
| AC-88 | tests/test_versions_codec.py:77; tests/test_versions_codec.py:85; tests/test_versions_codec.py:99; tests/test_versions_codec.py:121; tests/test_versions_codec.py:153 | - |
| AC-89 | tests/test_versions_store.py:474; tests/test_versions_store.py:503; tests/test_versions_elements.py:432 | - |
| AC-90 | tests/test_versions_store.py:945; tests/test_versions_store.py:962 | - |

Struck-through ACs (AC-23 to AC-28, AC-30, AC-31, AC-34, AC-41, AC-42,
AC-46 to AC-48, AC-54, AC-57, AC-59, AC-62, AC-67) carry reasons in the
plan; no code claims a restore call or automatic versioning.

## Success Measures

| Measure | Target | Observable? | Evidence | Status |
| --- | --- | --- | --- | --- |
| The consumer's hand-rolled audit list | deleted | Yes, in the consumer | the consumer's repository | Post-ship (baseline: the list exists) |
| Item types with history in the consumer | memories, documents, instructions | Yes, manual | the consumer's code | Post-ship (baseline: instructions only) |
| Cost of history on ordinary reads | none | Yes | `tests/test_versions_invisibility.py` `test_reads_cost_the_same_with_a_thousand_versions` - `assert dict(counts) == without` | Met |
| Storage per account with history on | known, bounded by the limit | Yes (new) | `actingweb-versions report` prints items, versions, bytes per actor (`maintenance/versions.py` `cmd_report`) | Met |
| Next lost-work incident | restored without help | Manual | - | Post-ship |
| Deployments that do not opt in | no upgrade step | Partly | `docs/migration/v4.1.rst` "Start here": no step without opting in; the changelog carries Behavior change sentences for the delete reads | Met, with Issue 7's cost correction |

**User experience walk-through:** main path steps 1-4 and 6 exist (turn on,
take with metadata, invisible to ordinary calls, list newest first and read
by id or `-x`, remove one or all). Step 5 (restore) is the write-back the
plan chose instead of a library restore; the guide shows it per kind. Edge
paths: deleted item (history kept, written back), limit reached (oldest
unpinned goes), bad reference (`VersionNotFound`/`ValueError`, nothing
changed), store fault (a failed take raises), not configured
(`VersioningNotConfigured`) all end as described. "A failed version is
never skipped" does not hold under Issues 1 and 2.

## Remaining Tasks

- [ ] Fix Issues 1 to 12 in `/iterate_plan` (owner rule: plan findings are
  fixed in the plan, not filed).

## Issues Found

### 1. Two takes of one item can get the same id; one overwrites the other
**Severity:** High
**Description:** `next_id_above` returns `newest+1` with no random part
when the fresh id does not sort above the newest stored one (a clock ahead
on another host, or one millisecond), and the head is written with a plain
`set`. Two concurrent takes then write one head; for spanned content the
bodies mix and both are lost. Both return success.
**Location:** `actingweb/versions.py` `next_id_above`, `_take` (`db.set(` of the head)
**Recommendation:** fresh random bits above the newest id; create the head
with `create_if_not_exists` and mint again when it loses.

### 2. `remove_all` and `rename` delete an in-flight take's body rows
**Severity:** High
**Description:** both sweep body rows no head names. A take writes bodies
before its head, so a concurrent sweep deletes them; the take then reports
success with a head `get()` cannot read. In `rename` the version is then
counted as moved and its head deleted: lost under both keys.
**Location:** `versions.py` `_remove_all`, `_remove_copied`, `_copy_to`
**Recommendation:** sweep only orphan bodies older than a grace period;
count a version as moved only when copied.

### 3. A trim can delete a version `pin()` has just pinned
**Severity:** High
**Description:** the trim reads the head unpinned, `pin()` rewrites it,
and the trim's unconditional delete removes it; `pin()` reported success.
**Location:** `versions.py` `_trim` / `_delete_version`
**Recommendation:** the trim deletes the head only if it still holds the
bytes it read (`delete_if_value_equals`).

### 4. A create with a supplied id can purge a concurrent creator's history
**Severity:** Medium
**Description:** the id-free read and the purge are two steps; another
process can create the id and take versions in between.
**Location:** `actingweb/actor.py` the supplied-id purge before `handle.create`
**Recommendation:** purge after this create's row is written (the id is
then this create's), rolling the row back on a fault, as the tombstone
clear does.

### 5. `rename`'s empty-target check races a take on the target
**Severity:** Medium
**Location:** `versions.py` `rename`, `target._head_ids` before the record
**Recommendation:** check the target again after the record is written.

### 6. `remove_all` of a key being renamed leaves the copies under the target
**Severity:** Medium
**Location:** `versions.py` `ElementVersions` (inherits `remove_all`)
**Recommendation:** refuse with `VersionRenamePending`.

### 7. The migration guide understates the cost on paths that do not opt in
**Severity:** Medium
**Description:** an actor delete does four extra range reads (bucket purge
and actor purge, two each), a supplied-id create an actor read and two
range reads; the new index adds a second b-tree to every PostgreSQL
property write.
**Location:** `docs/migration/v4.1.rst` "What applies without opting in"
**Recommendation:** state the counts and the index's write cost.

### 8. The guide's hook example blocks HTTP writes when a take fails
**Severity:** Medium
**Location:** `docs/guides/version-history.rst` "Automatic versioning in a
hook" catches only `NothingToVersion`; `interface/hooks.py` turns another
exception into a rejection.
**Recommendation:** catch `VersioningError`, log, and say why.

### 9. The guide's property loop fails after this store wrote an object
**Severity:** Low
**Description:** the core store caches the value as written; after a
conditional write of an object, `props[name]` returns the object and
`replace_if_equal` refuses it as `expected`.
**Location:** `actingweb/property.py` `_after_conditional`
**Recommendation:** cache the stored string after a conditional write;
the guide says where `expected` comes from after a plain write.

### 10. Cache and method-name collisions on the core store
**Severity:** Low
**Description:** a `_`-prefixed name is never cached or dropped after a
conditional write (stale reads); a property named like a store method
caches over the method; `check_conditional_write` is a fourth public name.
**Location:** `actingweb/property.py`
**Recommendation:** skip only the store's own slots; never cache a name
the class defines; make the check private.

### 11. `actingweb-versions purge --ids-file` and orphan-report ids
**Severity:** Low
**Description:** an indented `#` line is read as an id; an id copied from
the orphan report (`abc$ver`) purges nothing and exits 0.
**Location:** `actingweb/maintenance/versions.py` `_ids`
**Recommendation:** strip before the comment test; accept `{id}$ver` as
its actor's id.

### 12. Changelog and harness hygiene
**Severity:** Low
**Description:** the three method names and the shared encoding are API
changes with no `CHANGED`/**Breaking:** entry; the harness hook lacks type
hints; an unparseable head can never be removed through the item API.
**Location:** `CHANGELOG.rst`, `tests/integration/test_harness.py`,
`versions.py` `_read_head`
**Recommendation:** add the entry and the hints; let `remove` delete an
unparseable head by id.

### 13. AC-12's HTTP test accepts a refused peer read
**Severity:** Low
**Location:** `tests/integration/test_versions_http.py`
`test_a_peer_never_receives_versions`
**Recommendation:** assert the peer's read succeeds, so the body check is
not vacuous.

## Spec Merge

Not merged: High issues are open. A later verification merges the Spec
Delta.

## Overall Assessment

The feature is built as planned and the suite is green on both backends:
explicit versions of every kind, invisible to every ordinary path, removed
with the actor and the bucket, with a working operator command and docs. It
is not ready to merge. Concurrency review found three ways to lose a version
while the call reports success (Issues 1 to 3), all local to
`versions.py`, and a create-time purge race (Issue 4). They need fixes with
concurrent-take tests, plus the medium documentation corrections, before the
PR.
