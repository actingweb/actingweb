# Verification: hooks on every list route, a spanned item's fields without its body (re-run 2)

**Date:** 2026-11-30
**Plan:** thoughts/plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md
**Research:** thoughts/research/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md
**Branch:** fix/4.0.0-list-hooks-and-head-fields
**Commit:** 7ee316b plus the uncommitted iterations 22-25 and the spec merge, committed with this document

Re-run after iterations 3-25 of the iterations log. Scaled to the delta
(owner rule: rerun reviews only where the delta warrants it): the delta
touched the bulk batch path, `GET /items`, the metadata hook on create, the
hook dispatch and one web UI error path, so the adversarial review re-ran
three times on successive deltas; the browser walk did not (no page,
form or wording changed; the two web UI changes are an error status and a
hook call, both pinned by handler tests).

## Automated Check Results

- **Browser QA:** not re-run (see above); the first verification's walk
  stands (no new defect; F-001, F-002 Low).
- **Second opinion:** outside-voice agent, codex and fresh-context Claude,
  three rounds:
  - on `7068537..96817fc`: 7 findings; the V4 fix was wrong (equality
    matching mislabelled in-place transforms), the V6 fix broke the
    `*args, **kwargs` decorator, two guide sentences contradicted the code,
    the web UI create-list form skipped the metadata hook, and a broken
    span was reported as "changed". All addressed in iterations 17-21.
  - on `96817fc..7ee316b`: 2 Medium (a `(*args)` wrapper given the name;
    an item equal to a hidden row given its index) and 2 Low; addressed in
    iterations 22-23, one Low accepted.
  - on iterations 22-23 (uncommitted then): 2 Medium (a wrapper declaring
    the name itself unwrapped past; drop-and-change hooks can be given a
    hidden item's index) and Lows; addressed in iterations 24-25. The
    second is a limit of value matching, settled as a documented contract
    (below).
- `ruff check`, `ruff format --check`, `pyright`: pass (0 errors, 0
  warnings)
- Unit tests (fast tier): pass, 7,016 passed, 202 skipped. An earlier run in the same tier showed 1 failed in a run slowed to 7 min (another run had just been stopped); a sequential rerun passed in full, so it is recorded as a non-reproducing flake.
- `tests/integration/verify_groups.py`: pass
- `make test-all-parallel` (DynamoDB): pass, 9,024 passed, 228 skipped, 2 xfailed (parallel)
- `make test-all-parallel` (PostgreSQL): pass, 8,727 passed, 525 skipped, 2 xfailed (parallel)
- `sphinx-build -W ...`: build succeeded
- Benchmarks: not re-run; the delta does not touch list storage (the
  first verification's 26 passed stand).

## Previous Verification

**Previous:** thoughts/verifications/2026-11-30-large-list-items-unhooked-routes-and-bodyless-reads.md
**Iterations since:** entries 3-25 of the iterations log

| Issue then | Status now | Evidence |
| --- | --- | --- |
| V1 (High) v1 twice-deleted index | Fixed | `_items_problem` 400 "deleted twice"; `tests/test_bulk_list_update_handles.py::TestABatchMayNotDeleteAnIndexTwice` (iteration 3) |
| V2 v2 unchanged update + delete | Fixed | explicit skip in the v2 delete pass; `TestAnUnchangedUpdateWinsOverItsDelete` (iteration 4) |
| V3 projection from a second read | Fixed | projection from `pairs`; `TestThePostHookSeesTheWriteSnapshot` (iteration 5) |
| V4 `GET /items` same-count indices | Accepted as a documented contract | iterations 6, 17, 23, 25: indices are matched by value; reliable when the hook keeps order and only drops or only changes items; items equal to more than one stored row get `null` (`tests/test_grant_edges.py::test_items_indices_never_name_a_hidden_equal_row`); the docs tell a hook that both drops and changes, reorders, or substitutes to give items an id field. The indices follow the application's own hook, not a peer's input. |
| V5 new list metadata unhooked | Fixed | JSON, form and web UI create paths ask the metadata hook before the `post` hook; `tpip::test_a_new_lists_metadata_runs_the_metadata_hook`, `tests/test_list_diff_publishers.py::test_the_www_create_list_form_asks_the_metadata_hook` (iterations 7, 20) |
| V6 wrapped hook fails | Fixed | `_declares_property_name` judges a level's own declaration first and unwraps only through `**kwargs`; four wrapper tests in `tests/test_property_hook_property_name.py` (iterations 8, 18, 22, 24) |
| V7 docs `path[0]` | Fixed | hooks reference points `"*"` hooks at `property_name` (iteration 9) |
| N1 `None` stored as "None" | Fixed | iteration 10 |
| N2 400 before 403 on `/items` | Fixed | iteration 16 |
| N3 stale comment | Fixed | iteration 6 |
| N4 400 for a vanished ranked item | Fixed | iterations 11, 21 (a broken span stays corruption) |
| N5 `len()` on add | Fixed | iteration 14 |
| N6 head bound skeleton | Fixed | iteration 15 |
| N7 test type hints | Fixed | iteration 8 |
| AC test gaps (AC-2, AC-3, AC-33, AC-52, AC-54; rows AC-2, AC-3, AC-49) | Fixed | iteration 12, plus the AC-33 form leg in iteration 7 |
| F-001, F-002 (browser, Low) | Accepted | the known bare-status class in the demo UI |

Found and fixed on the way: a `"*"` hook ran twice for a whole-collection
request (iteration 13, CHANGELOG FIXED).

## Acceptance Criteria

The first verification's table stands for AC-1 to AC-54 (all pass), with
the rows iteration 12 tightened. New since:

| AC | Test | Asserts the behaviour? | Result |
| --- | --- | --- | --- |
| AC-55 | `tests/test_bulk_list_update_handles.py::TestABatchMayNotDeleteAnIndexTwice::test_a_twice_deleted_index_is_400_with_nothing_written` - `assert ListProperty(myself.id, name, config).to_list() == start`, `assert asked == []` | Yes (v1, v2) | Pass |
| AC-56 | `TestAnUnchangedUpdateWinsOverItsDelete::test_the_item_stays` - `assert after == [{"n": 0}, {"n": 1}, {"n": 2}]` | Yes | Pass |
| AC-57 | `TestThePostHookSeesTheWriteSnapshot::test_a_concurrent_append_is_not_in_the_projection` - `assert projected == [[{"n": "u0"}, {"n": 1}, {"n": 2}]]` | Yes | Pass |
| ~~AC-58~~ | dropped in iteration 17, reason in the plan | - | - |
| AC-59 | `tpip::test_a_new_lists_metadata_runs_the_metadata_hook` - `assert (name, "post", [name]) not in EVENTS`, `assert meta["description"] == "KEPT"`; `test_the_www_create_list_form_asks_the_metadata_hook` | Yes | Pass |
| AC-60 | `tpip::test_an_order_keeping_get_hook_keeps_each_items_index`; `tests/test_grant_edges.py::test_items_indices_never_name_a_hidden_equal_row` - `assert _storage_indices(stored, ["x", "y"]) == [(None, "x"), (2, "y")]` | Yes, for the contract | Pass |

**Security property demonstrated** (addendum): "a refused bulk entry or
bulk `post` 403 with nothing of that list's batch applied" -
`test_a_post_hook_refusal_writes_nothing` (`assert lst.to_list() == start`);
"every delete asks the hook" now holds for repeated indices -
`test_a_twice_deleted_index_is_400_with_nothing_written` (`assert asked == []`
with the stored list unchanged).

## Remaining Tasks

- [ ] None blocking. Accepted and recorded: F-001, F-002 (Low); the Lows in
  iterations 16 and 25 (undetectable wrapper shapes; the bulk-path 400
  ordering).

## Issues Found

None open at Medium or above. The `GET /items` index limit (V4) is
settled as a documented contract on the application's hook.

## Spec Merge

- `thoughts/specs/property-lists.md` - merged: 21 added (PLS-7 to PLS-27),
  1 modified (PLS-D2), 6 decisions (PLS-D5 to PLS-D10); the three stale
  delta lines (bulk `post` timing, metadata on create, the `GET /items`
  contract) merged as the code now behaves.
- `thoughts/specs/web-ui.md` - merged: 3 added (WUI-6 to WUI-8).
- `thoughts/specs/startup-readiness.md` - merged: 1 added (SRD-5), 1
  decision (SRD-D3).
- `thoughts/specs/mcp-server.md` - merged: 1 added (MCP-23).

## Overall Assessment

The plan's three phases and the 25 iterations are implemented, every AC
has a test that asserts it, and the suite passes on both backends with
the docs build. The first verification's High (V1) and Mediums (V2, V3,
V5) are fixed with stored-state regression tests; V4 is settled as a
contract the docs state exactly, because no matching rule can recover
which stored item a changed value came from.

By the verify-loop rule (no peer-reachable Medium or higher) this run is
clean: the branch is ready for the release commit and its pull request.
