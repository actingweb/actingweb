# Emm's suite against the 4.1.0 version-history branch

**Date:** 2026-12-01
**Library:** `release/4.1.0-version-history` at `56a0662` (PR #194), against
the baseline `0235d20` (4.0.0rc6, the version Emm pins)
**Consumer:** `../actingweb_mcp` at `64765397` (its `main`, committed state)

Question: does an application that does not call `with_versioning()` upgrade
from 4.0.0rc6 to this branch without a change in behaviour?

## How the run was done

- Library: `git worktree add --detach .claude/worktrees/emm-lib 0235d20`,
  later `checkout --detach 56a0662` in the same worktree.
- Emm: `git worktree add -b actingweb-4-1-check .claude/worktrees/emm-4-1
  main` in `../actingweb_mcp`; a copy of `.env` and `static/dist`;
  `pyproject.toml` switched to the path form with the absolute library
  worktree path (`develop = true`), `poetry env use python3.14`,
  `poetry lock && poetry install`. Uncommitted; no Emm production code
  touched. Emm's main checkout (with its own uncommitted work) was not
  touched.
- PostgreSQL: fresh environments 16 (baseline) and 17 (branch);
  `scripts/preview-start.sh N --no-ngrok` created and migrated each
  database (17 ran revision `b8c9d0e1f2a3`), then
  `scripts/with-preview-env.sh N poetry run pytest --timeout=180 -n 4
  --dist loadscope --max-worker-restart=2 --deselect
  tests/test_dependency_pin_guard.py` (CI's flags; same for both runs).
- DynamoDB: `scripts/test-backends.sh 8` on the branch.
- One run at a time; nothing of this repository's suite ran meanwhile.

## Result

| Lane | 4.0.0rc6 | branch |
| --- | --- | --- |
| `ruff check .` | clean | clean |
| `pyright` | 0 errors, 0 warnings | 0 errors, 0 warnings |
| pytest, PostgreSQL | 83 failed, 9138 passed, 36 skipped | 83 failed, 9138 passed, 36 skipped |
| `scripts/test-backends.sh` (DynamoDB Local) | not run | 112 passed |

The two failure sets are identical (`comm` of the sorted lists: nothing new,
nothing gone). All 83 are Emm's own store-fault sweeps
(`tests/test_store_fault_tool_sweep.py`, 81;
`tests/test_store_fault_route_sweep.py`, 2): a tool that "made no store call
of its own", and faults Emm's `helpers/trial_emails.py` and
`api/bootstrap.py` catch. Re-run sequentially, they fail the same way. They
are Emm's adoption items, not this branch's.

## Conclusion

For this consumer, the upgrade without versioning is seamless: no new
failure on PostgreSQL, the DynamoDB lane green, the new migration applied
by Emm's own start-up path, the static lanes unchanged (the three new
`actor.properties` method names collide with nothing Emm uses).

The worktrees stay in place for a later run (rebase on `v4.0.0`):
`.claude/worktrees/emm-lib` here, `.claude/worktrees/emm-4-1` in Emm.
