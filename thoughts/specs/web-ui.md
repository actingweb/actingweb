# Spec: Web UI

**Status:** partial (covers: behaviour changed since 2026-11-17)
**Reviewed:** 2026-11-17 by Greger Wedel (with the plan)
**Last changed:** 2026-11-30 by thoughts/plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md
**ID prefix:** WUI

## Summary

`/<actor_id>/www` is the actor's server-rendered web UI, on the Flask and
the FastAPI integration. This partial spec covers signing in to it, logout
and the property hook on its list pages.

## Signing in

- **WUI-1** — When no OAuth provider is configured, an unauthenticated
  request for an actor's web UI is answered 401 with a `Basic` challenge in
  the application's realm, on both integrations, and the creator and
  passphrase sign in; with a provider configured it is redirected to
  sign-in, and a provider whose redirect cannot be built gets no `Basic`
  challenge. [plan+test] `tests/test_web_ui_basic_challenge.py` (Flask,
  FastAPI, configured provider, failing redirect, sign-in); manual browser
  walk 2026-11-17 (plans/2026-11-17-3-16-pre-rc1-fixes.md, AC-13 to AC-16, AC-20, AC-21)
- **WUI-2** — When a wrong creator or passphrase is sent to an actor's web
  UI, the answer is 403 with a text body saying to close the browser to try
  again; a 403 of another cause (an actor with no passphrase) does not say
  so. [plan+test] `tests/test_web_ui_basic_challenge.py::test_the_creator_signs_in_and_a_wrong_passphrase_is_refused`,
  `::test_a_403_that_is_not_a_wrong_passphrase_gets_no_retry_text` (plans/2026-11-17-3-16-pre-rc1-fixes.md, AC-22, AC-24; iterations entry 3)
- **WUI-3** — When no provider is configured, a web UI request for an actor
  that does not exist is answered 404, on both integrations. [plan+test]
  `tests/test_email_verification_legacy_route.py::TestLegacyRouteNoLongerRegistered` (plans/2026-11-17-3-16-pre-rc1-fixes.md, AC-23)

## SPA sign-in

- **WUI-4** — When a browser requests `GET /oauth/spa/session/<id>`, both
  integrations serve the pending session. [plan+test]
  `tests/test_spa_session_retrieve.py` (both integrations) (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-35)

## Logout

- **WUI-5** — When `/oauth/logout` answers 503 for a fault, it carries
  `X-ActingWeb-Error` and `code`. [plan+test]
  `tests/test_oauth2_logout_mcp_tokens.py` (plans/2026-11-19-emm-4-0-adoption-findings.md, AC-6)

## Lists

- **WUI-6** — When a list item is added, updated or deleted, or a list's
  metadata is updated, from the web UI, the property hook runs with the
  value written, after the read-only probe; a refusal shows an error with a
  Back link and stores nothing. [plan+test]
  `tests/test_list_item_limits.py::test_www_add_and_update_pass_the_item_to_the_hook`, `::test_www_a_rank_addressed_update_passes_the_position`, `::test_www_a_refused_item_is_not_read_only`, `::test_www_delete_runs_the_delete_hook`, `::test_www_metadata_update_runs_the_hook` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-10 to AC-12)
- **WUI-7** — When the create-list form carries a description or
  explanation, the metadata hook is asked with `[name, "metadata"]` before
  the `post` hook; its answer is what is stored, and a refusal creates
  nothing. [plan+test]
  `tests/test_list_diff_publishers.py::test_the_www_create_list_form_asks_the_metadata_hook` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, AC-59; iteration 20)
- **WUI-8** — When a rank-addressed delete names a spanned item that has
  since been removed, the answer is 409 (changed), not 400; a broken span
  is reported as corruption. [plan+test]
  `tests/test_list_item_limits.py::test_www_a_vanished_ranked_item_is_409_not_out_of_range`, `::test_www_a_broken_span_on_a_ranked_delete_is_logged_as_corruption` (plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md, iterations 11, 21)

## Decisions in force

- **WUI-D1** — Only the web UI routes challenge with `Basic`; the actor root
  and `/properties*` do not, so a script's request opens no credential
  dialog. [test] `tests/test_web_ui_basic_challenge.py::test_flask_properties_keeps_its_bearer_401` (plans/2026-11-17-3-16-pre-rc1-fixes.md, AC-18)

## Not supported

- Signing out of a `Basic` session: "Logout" leaves the browser signed in
  until it is closed (walk of 2026-11-17).

## Untested

- None known.
