# Research: the advisory metadata touch in a consumer's production, an interim count triaged

**Date:** 2026-12-08
**Todo:** [`../todo/dynamodb-throttle-pacing-gaps.md`](../todo/dynamodb-throttle-pacing-gaps.md)
(the list metadata touch), step 2 of the plan of record in
[`../todo/INDEX.md`](../todo/INDEX.md)
**Source:** `thoughts/inbound/advisory-metadata-touch-count-in-production.md`,
filed 2026-12-08 by the Emm AI (`actingweb_mcp`) session with the owner's
go. It is the count this repository asked for on 2026-12-07 in place of a
staged run on real DynamoDB (cancelled the same day), as input to the
decision on 4.1.0. The report calls itself interim and offers a recount
after a full working day on rc2.
**Checked against:** `master` at `13b0e8c` and the tags `v3.15.1`,
`v4.0.0rc1` to `v4.0.0rc6`, `v4.0.0`, `v4.1.0rc1` and `v4.1.0rc2`, by
reading only. The consumer's logs and its logging configuration were not
read here: what this note says of them is the reporting session's answer
of 2026-12-08 to two questions the triage raised.

**State:** the report is deleted; this note is the record. The count is
interim. Whether the metadata touch is paced for 4.1.0 or later is the
owner's decision and is not made here.

## What was counted

The consumer's production (AWS Lambda, DynamoDB on-demand, `eu-central-1`),
CloudWatch Logs Insights over its three Lambda log groups (the application,
its cleanup function and its WebSocket function), filter
`@message like /advisory metadata touch/`.

| Window (UTC) | ActingWeb | Write requests (PUT, POST, DELETE, PATCH) | Warnings |
| --- | --- | --- | --- |
| 2026-12-06 14:39 to 2026-12-07 21:13 | 4.1.0rc1 | 1,051 | 0 |
| 2026-12-07 21:13 to 2026-12-08 07:04 | 4.1.0rc2 | 209 | 0 |
| Since 2026-11-20 | 4.0.x, then the release candidates | not counted | 0 |

The windows are the corrected ones (finding 3); the report as filed had
rc1 from 2026-12-07 06:05 with "about 1,240" requests. The version store
kept 39 versions and coalesced 6 over the rc windows as filed.

The report's own limits:

- rc2 had run about ten hours, mostly overnight, at low traffic.
- The tables are on-demand and showed no throttling, so the backend-fault
  path was not exercised under load.
- The base is requests to the application, not list mutations: a write
  request touches zero or more lists.

## Findings

### 1. The filter matches both warnings in every release since 3.15.1 — confirmed

`_save_metadata` logs "advisory metadata touch (updated_at/count_hint)
exhausted %d compare-and-swap attempts" and `_v2_touch_metadata` logs
"advisory metadata touch hit a backend fault after the item write
committed" (`actingweb/list_core.py`). Both strings are in
`actingweb/list_core.py` at every tag from `v4.0.0rc1` (2026-11-20) to
`v4.1.0rc2`, and in `actingweb/property_list.py` at `v3.15.1`
(`git grep -c "advisory metadata touch" <tag>`). Whatever release the
consumer ran on a given day since 2026-11-20, a zero over the filter is a
zero of both warnings.

### 2. The proof that the warnings reach the logs was for another logger — corrected, and it holds

The report showed that library warnings reach the log groups with a
cold-start line from `actingweb.interface.app` (the async-callbacks
notice), in the format `[WARNING]\t<logger>\t…`. The two warnings are
emitted on `actingweb.property_list` (`actingweb/list_core.py`, `logger =
logging.getLogger("actingweb.property_list")`), which is not under
`actingweb.interface`.

- **Checked here.** `configure_actingweb_logging` sets `actingweb` and
  five named sub-loggers (`db.dynamodb`, `handlers`, `interface`,
  `oauth2_server`, `mcp`); `actingweb.property_list` is none of them and
  inherits `actingweb`. Of the helpers built on it, only
  `configure_testing_logging` puts `actingweb` above WARNING.
- **The consumer's answer.** One root handler at DEBUG;
  `actingweb.property_list` is set to INFO explicitly and its parent
  `actingweb` to DEBUG; nothing stops propagation, and the handler's one
  filter (`RequestContextFilter`) passes every record. Other `actingweb.*`
  loggers reach the same groups (DEBUG from
  `actingweb.permission_evaluator`, WARNING from
  `actingweb.interface.app`).
- **What is left.** There is no `actingweb.property_list` line at any
  level in those groups since 2026-11-20, so the path is shown by
  configuration, not by a sample. That is expected: at INFO the logger
  has, besides the two warnings, almost nothing to say in normal
  operation.

### 3. rc1 went live a day earlier than the report said — corrected by the reporter

The report put rc1 live at 2026-12-07 06:05 UTC; `todo/INDEX.md` says
2026-12-06. The index is right: the deploy succeeded on 2026-12-06 14:39
UTC and the run of 2026-12-07 06:05 redeployed the same tag. The filed
"about 1,240" counted from 2026-12-06 00:00, before rc1; the rc1 window
holds 1,051 write requests.

### 4. What the zero says about the decision — less than it looks, as the report says

The warning that motivated pacing was the backend-fault one: six of 66
throttled touches in the run of rc1 on real DynamoDB on 2026-12-07
([`2026-12-07-emm-4-1-0rc1-throttled-dynamodb-run.md`](2026-12-07-emm-4-1-0rc1-throttled-dynamodb-run.md)),
all during 20 updates of a 4 MB list item. Production saw no throttling
in the windows counted, so the zero shows that ordinary traffic at this
size does not throttle the touch; it does not show what a throttled touch
does in production. That matches what the staged run was cancelled for:
the count answers "how often does it happen to a real user", and so far
the answer is "not in 1,260 write requests on the release candidates and
not since 2026-11-20".

A recount would be worth more with a base of list mutations (or of
`UpdateItem` calls on actor partitions) than of write requests.

## What the triage changed

- The report's evidence that the zero is real was for
  `actingweb.interface.app`; the warnings come from
  `actingweb.property_list`. The consumer's configuration passes that
  logger too (finding 2).
- The rc1 window started on 2026-12-06 14:39, not 2026-12-07 06:05, and
  holds 1,051 write requests, not about 1,240 (finding 3).
- The filter was checked back to `v3.15.1`, so the "since 2026-11-20" row
  stands whichever release ran (finding 1).
- Nothing in the code changed and nothing new is filed. The todo and the
  index carry the interim count and point here; step 2 of the plan of
  record stays open.
