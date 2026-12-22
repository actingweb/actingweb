# Spec: Account deletion

**Status:** partial (covers: behaviour added by plans/2026-12-21-deferred-deletion-and-version-cutoff.md)
**Reviewed:** 2026-12-21 by Greger Wedel (with the plan)
**Last changed:** 2026-12-22 by thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md
**ID prefix:** ADL

## Summary

An account is deleted through HTTP `DELETE` or the library's calls. With
`with_deferred_deletion()` the deletion is split: begin closes the account
in the request (marker, `actor_deleted`, park of the creator, token
revocation, `actor_deletion_begun`) and answers success; finish, by account
id in the application's own worker, wipes the data and runs
`actor_deleted_complete`. From the park on, the account refuses every
caller and its email is free for a new account. Only the strict reads and
`actor_delete_requested` can refuse a deletion. Without the setting a
deletion runs in one call, as in 4.1. This partial spec covers what the
2026-12-21 plan added. Tests: `tests/test_deletion_*.py`,
`tests/test_closed_account_*.py`, `tests/test_parked_creator.py`,
`tests/integration/test_deferred_deletion_http.py`,
`tests/integration/test_closed_account_*.py`.

## Beginning

- **ADL-1** — With `with_deferred_deletion()`, HTTP `DELETE` and
  `begin_deletion` run, in order: the strict reads; the
  `actor_delete_requested` hook, which refuses by returning `False` or
  raising `DeletionRefused`; the marker; `actor_deleted`; the park of the
  creator; the token revocation; the `actor_deletion_begun` hook. Only the
  first two can refuse; after the marker the caller is answered success,
  and a step that faults stops begin there. [plan+test]
  `tests/test_deletion_begin.py` (`TestRefuse`, `TestBegin`, `TestApp::test_no_begun_hook_logs_one_warning`),
  `tests/integration/test_deferred_deletion_http.py` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-13 to AC-18, AC-21 to AC-23, AC-87, AC-97, AC-101)
- **ADL-2** — A repeated begin by account id completes the steps the marker
  does not record and does not ask `actor_delete_requested` again;
  `actor_deleted` and `actor_deletion_begun` run at least once when hooks
  are registered and never after the marker records them; on a complete
  begin whose row, read then, is not parked, it parks again. [plan+test]
  `tests/test_deletion_begin.py::TestRepeat`, `::TestBegin::test_a_marker_of_an_earlier_finished_deletion_runs_every_step`, `tests/test_deletion_claims.py::TestRepeat` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-19, AC-20, AC-75, AC-103, AC-111; iterations 5, 16)
- **ADL-3** — Without the setting, `begin_deletion` raises, and HTTP
  `DELETE` and `finish_deletion(actor, ...)` behave as in 4.1 except that
  `actor_delete_requested` is asked before an HTTP `DELETE`. [plan+test]
  `tests/integration/test_deletion_resume_http.py`, `tests/test_root_delete_refusal.py`,
  `tests/test_deletion_finish.py`, `tests/test_deletion_begin.py::TestApp::test_begin_with_the_setting_off_raises_and_changes_nothing` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-24, AC-25, AC-76, AC-100)

## Finishing

- **ADL-4** — Finish by account id completes a half-begun deletion,
  repeats the token revocation, calls `before_wipe`, wipes, records the
  finish and runs `actor_deleted_complete` once (at least once when the
  store faults on recording the finish; AD-20); it never calls a hook of
  begin's; it works with the row gone, with the marker gone under a parked
  row, and with the setting off; on a finished deletion it writes nothing;
  on an account that is not being deleted it raises. [plan+test]
  `tests/test_deletion_finish_by_id.py` (`TestFinish`, `TestById`, `test_a_finish_removes_expired_markers_on_postgresql`) (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-26 to AC-28, AC-31, AC-32, AC-74, AC-85, AC-86, AC-88, AC-91, AC-92, AC-102)
- **ADL-5** — Finish calls the caller's progress hook during the wipe (on
  DynamoDB inside the paced deletes and between attribute rows, on
  PostgreSQL between steps); the hook's exception stops the finish and
  reaches the caller as raised; a later finish completes. [plan+test]
  `tests/test_deletion_finish_by_id.py::TestFinish`, `::TestAttributeLoops` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-29, AC-30, AC-80, AC-98)
- **ADL-6** — The one-call finisher never wipes a deferred, unfinished
  deletion. [plan+test] `tests/test_deletion_finish.py::TestDeferred` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-93)

## A closed account

- **ADL-7** — From the park on, the account's email finds no account and
  can be used for a new one; the account refuses trust secrets, the creator
  and trustee credentials, tokens, consents, trust requests, anonymous
  webhooks, `/meta` and every path opened without a credential, and sends
  no callbacks; it is in no lookup by property or creator; its passphrase
  is new; its creator cannot be changed; its data reads by id in-process
  until the wipe. [plan+test] `tests/test_closed_account_auth.py`,
  `tests/test_closed_account_refusals.py`, `tests/test_closed_account_lookups.py`,
  `tests/test_parked_creator.py`, `tests/test_mcp_per_request_actor.py::test_a_cached_token_is_refused_for_a_parked_account`,
  `tests/test_deletion_begin.py::TestBegin::test_the_marker_holds_no_email_after_the_park`,
  `tests/integration/test_closed_account_sign_in.py`, `tests/integration/test_closed_account_release.py`,
  `tests/integration/test_deferred_deletion_http.py` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-33 to AC-45, AC-56 to AC-64, AC-77, AC-78, AC-83, AC-89, AC-94 to AC-96, AC-99, AC-104, AC-105)
- **ADL-8** — A new account's indexed property takes the reverse-lookup row
  from a parked owner, and the owner's wipe leaves it. [plan+test]
  `tests/test_property_lookup_closed_owner.py` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-39, AC-79)
- **ADL-12** — A sign-in's successor and the MCP bridge's race winner are
  checked for a park after their load; `create(delete=True)` leaves a
  closed account to its finish. [plan+test]
  `tests/test_oauth2_adoption.py::TestIterationOneFindings::test_a_successor_closed_after_its_listing_is_not_signed_into`,
  `tests/test_deletion_in_progress_answers.py::TestMcpBridge::test_a_race_winner_closed_after_the_check_is_not_handed_out`,
  `tests/test_parked_creator.py::TestCreateWithDelete` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-115, AC-116; iteration 1)

## The record

- **ADL-9** — `get_deletion_record` answers live, pending, in progress,
  gone or unknown, by the account row first. [plan+test]
  `tests/test_deletion_record.py::TestStates`, `tests/test_deletion_finish_by_id.py::TestById::test_a_parked_row_without_a_marker_is_finished` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-47, AC-70 to AC-73, AC-91)

## Claims

- **ADL-10** — A begin or finish that took the claim gives it back when its
  next write faults and when it meets a complete begin; a begin renews it
  after `actor_deleted`, and a finish checks it after `before_wipe`; a
  write under begin's claim that is not confirmed, and a fault reading the
  account in a finish, leave it free. [plan+test]
  `tests/test_deletion_claims.py` (`TestClaimReleased`, `TestClaimRenewed`, `TestSnapshotsAndFaults`) (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-108 to AC-110, AC-120; iteration 1)
- **ADL-14** — A caller refused by the claim of a deferred begin past its
  token sweep (only `actor_deletion_begun` and the completion write left)
  gets a `retry_after` of at most 2 s; otherwise the lease's remainder.
  [plan+test] `tests/test_deletion_begin.py::TestBegin::test_a_finish_from_the_begun_hook_is_told_to_retry_soon`
  (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-122;
  iterations log entry 28, AD-23)

## Stalled begins

- **ADL-11** — Once the account is parked, a stopped begin is completed
  only by the application: `complete_stalled_deletions` begins again each
  deferred deletion with an incomplete begin, no claim, a row, and an age
  of at least `min_age_seconds`, as the marker reads when it acts on it;
  one account that raises does not stop it for the rest, and one whose row
  is gone is logged for `finish_deletion` or `resume`. [plan+test]
  `tests/test_deletion_claims.py` (`TestCompleteStalled`, `TestSnapshotsAndFaults`),
  `tests/test_deletions_command.py::TestWaiting::test_resume_skips_deferred_ones_unless_named` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-113, AC-114, AC-119, AC-121; iteration 1, AD-17, AD-22)

## HTTP

- **ADL-13** — `DELETE /<id>/www` deletes the account as `DELETE /<id>`
  does and is never redirected to sign-in; an unexpected exception after
  the marker answers the framework's 500; a hook's fault before the marker
  answers that the deletion was not begun, also when the marker read
  faults too. [plan+test]
  `tests/test_root_delete_refusal.py`, `tests/test_web_ui_basic_challenge.py::test_a_web_ui_delete_without_a_session_is_401_not_a_redirect` (plans/2026-12-21-deferred-deletion-and-version-cutoff.md, AC-117, AC-118; iterations 9, 19, 20, AD-18)

## Decisions in force

- **ADL-D1** — The safe sequence turns the setting on in a second deploy,
  after every process (operator commands included) runs 4.2: a 4.1 process
  wipes a waiting deletion in a repeated `DELETE`, a sign-in or the
  operator command. A single deploy accepts that window; nothing stored
  enforces either (owner, 2026-12-21). (plans/2026-12-21-deferred-deletion-and-version-cutoff.md)
- **ADL-D2** — R2 of 2026-11-02 stands for a deletion not begun under the
  setting: its address is released with the row. (plans/2026-12-21-deferred-deletion-and-version-cutoff.md)
- **ADL-D3** — The parked creator is the only refusal signal; no request
  reads the marker to authenticate (as R3). A path that answers from a
  token row alone answers until the sweep removed the row. (plans/2026-12-21-deferred-deletion-and-version-cutoff.md)
- **ADL-D4** — Refusals use the path's status for a credential that does
  not match, and 403 where there is none; never 404. (plans/2026-12-21-deferred-deletion-and-version-cutoff.md)
- **ADL-D5** — No value passes from `actor_deleted` to
  `actor_deleted_complete`. (plans/2026-12-21-deferred-deletion-and-version-cutoff.md)
- **ADL-D6** — `actor_deletion_begun` and a re-run `actor_deleted` see the
  parked creator; the email is not kept for them. (plans/2026-12-21-deferred-deletion-and-version-cutoff.md)

## Untested

- None named by the plan's Spec Delta.
