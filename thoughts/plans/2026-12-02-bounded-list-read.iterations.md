# Iterations: A bounded read of a list

Plan: `thoughts/plans/2026-12-02-bounded-list-read.md`

## 2026-12-02, following verification `thoughts/verifications/2026-12-02-bounded-list-read.md`

1. **[Decision changed] A capped bounded version read raises** — past the pass cap `all(limit=)` and `get(-x)` raise `VersionHeadsUnreadable` (exported) instead of answering short; `_sync_marker` still never deletes on a capped read (`actingweb/versions.py`, `actingweb/__init__.py`, `tests/test_versions_store.py`, `tests/test_init_docstring.py`, version-history guide, changelog). Why: a short answer reads as the end of the history. Owner's choice over "read every head" (unbounded) and "document only". Replaces the Phase 2 note "answers short (logged)". Source: thoughts/verifications/2026-12-02-bounded-list-read.md, Issue 1. AC: AC-38 added. Spec: VHS-19 added.
2. **[Verification fix] AC-28's page half tested** — `test_a_capped_page_is_marked_truncated` asserts `truncated` true under the pass cap and false for a page read to its limit or the end (`tests/test_list_page.py`). Why: no test asserted it. Source: thoughts/verifications/2026-12-02-bounded-list-read.md, Issue 2. AC: AC-28 covered. Spec: PLS-37 gains its test.
3. **[Correction] The truncated-page remedy** — the `page()` docstring now names migrating or deleting the other `{name}-#…` v1 lists, which this list's `compact()` never touches (`actingweb/list_core.py`). Why: the old text named `compact()`/`verify()`, which cannot help. Source: thoughts/verifications/2026-12-02-bounded-list-read.md, Issue 3. AC: none. Spec: none.
4. **[Correction] Stale plan text** — the AC-20 traceability cell and the Phase 1 cap note (`thoughts/plans/2026-12-02-bounded-list-read.md`). Source: thoughts/verifications/2026-12-02-bounded-list-read.md, Issue 4. AC: none. Spec: none.
5. **[Verification fix] The benchmark counts rows** — on DynamoDB `test_page_of_a_long_list` prints and asserts the rows `page(20)` scans on 10,000 items (21, ≤ 22) (`tests/performance/test_backend_performance.py`). Source: thoughts/verifications/2026-12-02-bounded-list-read.md, Issue 5. AC: none. Spec: none.

## 2026-12-02, following verification `thoughts/verifications/2026-12-02-bounded-list-read-2.md`

6. **[Verification fix] The new error's public surface** — `VersionHeadsUnreadable` added to `versions.__all__` and the API reference's members; the `get()` docstring names it and says why it is not a `LookupError` (`actingweb/versions.py`, `docs/reference/interface-api.rst`). Source: verification -2, Issue A. AC: none. Spec: none.
7. **[Correction] "At least about 1,000"** — the cap grows with `limit` (`actingweb/versions.py`, version-history guide, changelog). Source: verification -2, Issue B. AC: none. Spec: none.
8. **[Verification fix] Tighter tests** — the truncated test gets a control (the same v1 blocks under the real cap give a full page); `test_minus_x_past_the_history_is_still_not_found` (`tests/test_list_page.py`, `tests/test_versions_store.py`). Source: verification -2, Issues C, D. AC: AC-28, AC-38 tests tightened. Spec: none.

## 2026-12-02, following the PR #197 Claude review

9. **[Correction] Two doc notes** — the property-lists guide says a `None` flag means unknown, not `False`; the `get()` docstring says `-x` reads about `x` heads, so a caller caps an outside `x` (`docs/guides/property-lists.rst`, `actingweb/versions.py`). Source: PR #197 review, points 2 and 4. AC: none. Spec: none. Point 3 was already in the protocol docstring; point 1 (private helpers shared across backend modules) accepted as-is: a refactor outside the plan, no behaviour.
