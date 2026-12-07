# Emm's suite against the 4.1.0rc2 branch

**Date:** 2026-12-07
**Library:** `release/4.1.0rc2-fixes` at `05875bb`, against the baseline
`a9ee82f` (its `actingweb/` and `pyproject.toml` are identical to
`v4.1.0rc1`, the version Emm pins)
**Consumer:** `../actingweb_mcp` at `c715003d` (its `main`, committed state)
**Plan:** `thoughts/plans/2026-12-07-4-1-0rc2-fixes.md` (Phase 2,
Verification: the consumer's suite before the PR)

Question: does Emm, which runs rc1 in production, see any change in its
suite on the rc2 branch?

## How the run was done

- Library: the existing worktree `.claude/worktrees/emm-lib`, checked out
  `--detach` at `a9ee82f`, later at `05875bb`.
- Emm: `git worktree add -b actingweb-4-1-0rc2-check
  .claude/worktrees/emm-rc2 main` in `../actingweb_mcp`; a copy of `.env`
  and `static/dist`; `pyproject.toml` switched to the path form with the
  absolute library worktree path (`develop = true`), `poetry env use
  python3.14`, `poetry lock && poetry install` (its own virtualenv, not the
  main checkout's). Uncommitted; no Emm production code touched; Emm's main
  checkout not touched.
- PostgreSQL: fresh preview environments 18 (baseline) and 19 (branch),
  `scripts/dev/preview-start.sh N --no-ngrok` (no tunnel), each stopped
  before the library worktree moved; then `scripts/dev/with-preview-env.sh N
  poetry run pytest --timeout=180 -n 4 --dist loadscope
  --max-worker-restart=2 --deselect tests/test_dependency_pin_guard.py`.
- DynamoDB: `scripts/dev/test-backends.sh 8` on the branch (DynamoDB Local
  on :8000, dummy keys; the script exports them over `.env`).
- One run at a time; nothing of this repository's suite ran meanwhile.

## Result

| Lane | rc1 (`a9ee82f`) | branch (`05875bb`) |
| --- | --- | --- |
| pytest, PostgreSQL | 83 failed, 9,293 passed, 36 skipped | 83 failed, 9,293 passed, 36 skipped |
| `scripts/dev/test-backends.sh` (DynamoDB Local) | not run | 125 passed |
| `ruff check .` | not run | clean |
| `pyright` | not run | 0 errors |

The two PostgreSQL failure sets are identical (`comm` of the sorted lists:
nothing new, nothing gone). The 83 are Emm's own store-fault sweeps
(`tests/test_store_fault_tool_sweep.py`, 81;
`tests/test_store_fault_route_sweep.py`, 2), the same set the 2026-12-01
run recorded (`2026-12-01-emm-suite-against-4-1.md`); they are Emm's
adoption items, not this branch's.

## Conclusion

No change for this consumer: no new failure on PostgreSQL, the DynamoDB
lane green, the static lanes clean. Its sign-ins already create with a
normalised creator, so the creator change does not show in its suite.

The worktrees stay in place for the next run: `.claude/worktrees/emm-lib`
here (now at `05875bb`), `.claude/worktrees/emm-rc2` in Emm. The preview
databases `actingweb_mcp_18` and `actingweb_mcp_19` are left in Emm's local
PostgreSQL.
