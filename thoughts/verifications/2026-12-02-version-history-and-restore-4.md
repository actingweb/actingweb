# Verification: Version history — the index required on every PostgreSQL deployment

**Date:** 2026-12-02
**Plan:** thoughts/plans/2026-11-26-version-history-and-restore.md
**Branch:** release/4.1.0-version-history (PR #194)
**Commit:** 204f658

Scope: a delta verification of iterations entry 17 (commit 204f658, AC-97),
the readiness commit that `thoughts/plans/2026-12-02-bounded-list-read.md`
("Prerequisite") put on #194. The rest of the plan stands on
`2026-12-01-version-history-and-restore-3.md`; together they cover the plan.

## Automated Check Results

- **Browser QA:** N/A — the commit changes start-up checks, an operator
  command, a migration and docs; nothing a browser reaches.
- **End to end:** run for real on a local PostgreSQL (below).
- **Second opinion:** outside voice ran codex (`exec -s read-only`) and a
  fresh-context Claude review of `git show 204f658`; findings below. Code and
  security reviews not repeated: the delta adds no peer-reachable path or
  input handling.
- **CI on 204f658 (the Full tier for an open PR):** Tests 3.11/3.14 ×
  DynamoDB/PostgreSQL pass, type-check pass, Documentation Build pass,
  codecov pass.
- **Local:** ruff, ruff format, pyright 0/0/0; unit suite 7,408 passed;
  `tests/integration/test_versions_pg_index.py` + `tests/test_versions_config.py`
  on PostgreSQL 18 passed; sphinx `-W` clean.

## End-to-End Testing

| Entry point | Who meets it | Exercised by | Baseline | Result |
| --- | --- | --- | --- | --- |
| Migration `b8c9d0e1f2a3` | operator | `alembic upgrade head` on a fresh schema; `--sql` output; `test_the_build_outlasts_a_role_lock_timeout` (open writer, `lock_timeout=200`) | before the fix the same test failed (exit 1) | pass; offline script sets both timeouts before `CREATE INDEX CONCURRENTLY` |
| `actingweb-check-ready` | operator | real run, index present then dropped | 4.1 before: no gate without `--versioning` | "properties: ready" / "REFUSED -- … Run 'alembic upgrade head'", as intended |
| `check_ready()` start-up, versioning off | application | real `ActingWebApp.check_ready()` with the index dropped | 4.1 before: started | `PropertySchemaNotReady`, intended behaviour change |
| Fix line at head | operator | `alembic upgrade head` again after the index was dropped | — | **no-op; still refused** (Issue 1) |

## Phase Verification

### Iterations entry 17 — ISSUES FOUND (no High)

**Changes verified:** `interface/app.py` `_check_property_store_ready`,
`PropertySchemaNotReady` (exported, `interface/__init__.py`), `check_ready()`
and `StoreNotReady` docstrings; `db/postgresql/property.py`
`name_index_problems()`; migration `b8c9d0e1f2a3:55-58`; `schema.py:77`;
`maintenance/check_ready.py` "properties" gate; docs (v4.1 guide, database
backends, PostgreSQL migration, version history, configuration) and the
CHANGED entry in `CHANGELOG.rst`. Matches the Prerequisite section.

**Deviation (accepted):** two unit tests that isolate the start-up gates
(`tests/test_unique_creator_default.py`, `tests/test_startup_check_retry.py`)
also patch the new gate; it now runs without versioning.

## Acceptance Criteria

| AC | Test | Asserts the behaviour? | Result |
| --- | --- | --- | --- |
| AC-97 refusal, versioning on/off | `test_versions_pg_index.py` `test_start_is_refused_without_the_index`, `test_start_without_versioning_is_refused_without_the_index` — `pytest.raises(PropertySchemaNotReady)`, `not isinstance(..., VersioningNotReady)` | Yes | Pass |
| AC-97 INVALID / other definition | `test_an_invalid_index_is_refused` ("still running"), `test_an_index_with_another_definition_is_refused` | Yes | Pass |
| AC-97 lock timeout | `test_the_build_outlasts_a_role_lock_timeout` — `code == 0`, `waited >= 2.0` | Partly: `statement_timeout` untested (Issue 4) | Pass |
| AC-97 gate | `test_check_ready_reports_the_index_gate`, `test_check_ready_command.py::test_the_properties_gate` | Yes | Pass |
| AC-97 DynamoDB reads nothing | `test_versions_config.py::test_the_index_gate_runs_with_versioning_off` — `calls == []` on DynamoDB | Yes | Pass |
| ~~AC-66~~ | replaced by AC-97, reason recorded | — | — |

## Previous Verification

**Previous:** thoughts/verifications/2026-12-01-version-history-and-restore-3.md
**Iterations since:** entry 17. The previous run closed clean; nothing open
carried over.

## Issues Found

### 1. The fix line does nothing when the revision is already recorded
**Severity:** Medium (operator-only)
**Description:** with `b8c9d0e1f2a3` stamped, a dropped index or one with
another definition stays refused after `alembic upgrade head` (no-op,
verified end to end). The other-definition message says "drop it, then run
'alembic upgrade head' again", which cannot rebuild it.
**Location:** `actingweb/db/postgresql/property.py` (missing and
other-definition messages); `interface/app.py` refusal text.
**Recommendation:** name a fix that works at head: the index's `CREATE INDEX
CONCURRENTLY` statement, or `alembic downgrade a7b8c9d0e1f2 && alembic
upgrade head`.

### 2. The definition is compared as rendered text, and the table is not checked
**Severity:** Medium (operator-only; false refusal blocks start-up)
**Description:** `definition.endswith(f"USING btree {NAME_INDEX_COLUMNS}")`
refuses a working index carrying `WITH (fillfactor=…)` (tuning, pg_repack);
the query matches the name in the schema on any table.
**Location:** `db/postgresql/property.py:30`, `:51`.
**Recommendation:** compare catalog fields (`indrelid` = `properties`,
`indkey`, `indcollation` of `name` = C, `indpred IS NULL`), ignoring storage
options.

### 3. The `SET`s outlive the build on the migration connection
**Severity:** Low (latent: no later revision exists)
**Location:** migration `b8c9d0e1f2a3:55-56`.
**Recommendation:** `RESET statement_timeout; RESET lock_timeout` after the
build (emitted offline too).

### 4. `statement_timeout = 0` has no test
**Severity:** Low
**Location:** `test_versions_pg_index.py` `test_the_build_outlasts_a_role_lock_timeout`.
**Recommendation:** also pass `-c statement_timeout=500` with the 2 s writer.

### 5. Offline scripts and concurrent migrators (pre-existing in #194)
**Severity:** Low
**Description:** the `--sql` script contains `CREATE INDEX CONCURRENTLY`,
which fails under `psql -1`; two migrators can race the drop-then-create.
Both existed before entry 17.
**Recommendation:** one sentence in `postgresql-migration.rst` (run the
script outside a transaction, one migrator at a time).

Not taken: "nothing tells an operator to migrate before 4.1 starts" — the
4.1 guide's step 1 and the refusal text both say so.

## Spec Merge

- `thoughts/specs/startup-readiness.md` SRD-6 and
  `thoughts/specs/operator-commands.md` OPC-9 were edited with entry 17
  (`spec_merged:` already set); both match the code. Nothing further merged.

## Overall Assessment

Entry 17 does what the bounded read plan's Prerequisite asked: every
PostgreSQL 4.1 deployment is refused without a valid byte-order index, with
versioning on or off, through one exception and one operator gate, and the
migration no longer dies on a role's lock timeout. CI is green on both
backends. No finding is peer-reachable; all five are operator-facing, and
Issues 1 and 2 (Medium) can refuse or keep refusing start-up on a
deployment that is actually fixable or fine. Under the verify-loop stop rule
these are owner calls: fix 1 and 2 (small, in the check and its messages)
before #194 merges, or accept them.
