# Iterations: hooks on every list route, a spanned item's fields without its body

**Plan:** thoughts/plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md

## 2026-11-29, after implementation (commit `0a32a06`)

Both items come from a consumer's report (a live rc4 bulk POST that wrote
and then answered 403); owner decisions 2026-11-29.

1. **[Bug fix] The bulk `post` hook ran after the batch was written** — `_finish_bulk_list_update` became `_bulk_post_hook_allows`, asked before the first write with `project_bulk_batch` (the list as the batch will leave it, mirroring the v1 and v2 write rules, including v2's update-wins-delete) and `[name]` (`actingweb/handlers/properties.py`; tests in `tests/test_bulk_list_update_handles.py`, `tests/test_list_diff_publishers.py`, `tests/test_grant_edges.py`; CHANGELOG SECURITY, `docs/reference/hooks-reference.rst`, `docs/guides/property-lists.rst`, `docs/migration/v4.0.rst`). Why: a hook refusing only `post` got 403 with the batch stored, so a client believed nothing was written. AC: AC-53 added. Spec: delta amended.
2. **[New functionality] An opt-in `property_name` for property hooks** — a hook declaring a keyword-only `property_name` (or one after the four positional parameters) is given the addressed name on the sync and async dispatch paths; detected once at registration (`actingweb/interface/hooks.py`; tests `tests/test_property_hook_property_name.py`, `tests/test_bulk_list_update_handles.py::TestWildcardHookIsToldTheName`; `docs/reference/hooks-reference.rst`, CHANGELOG ADDED). Why: routes passing `path=[]` left a `"*"` hook unable to tell which property it guarded, and `path` must keep its pre-4.0 shape. AC: AC-54 added. Spec: delta amended.
