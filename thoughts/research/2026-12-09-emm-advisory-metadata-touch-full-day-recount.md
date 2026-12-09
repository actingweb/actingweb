# Research: the advisory metadata touch in a consumer's production, the full-day recount triaged

**Date:** 2026-12-09
**Todo:** [`../todo/dynamodb-throttle-pacing-gaps.md`](../todo/dynamodb-throttle-pacing-gaps.md)
(the list metadata touch), step 2 of the plan of record in
[`../todo/INDEX.md`](../todo/INDEX.md)
**Source:** `thoughts/inbound/advisory-metadata-touch-full-day-recount.md`,
filed 2026-12-09 09:45 UTC by the Emm AI (`actingweb_mcp`) session, on this
repository's request of the same day at the owner's word. It follows the
interim count of
[`2026-12-08-emm-advisory-metadata-touch-count-in-production.md`](2026-12-08-emm-advisory-metadata-touch-count-in-production.md),
after which the owner chose to wait for a full working day on rc2.
**Checked against:** `master` at `13b0e8c`, by reading only. The consumer's
logs and CloudWatch metrics were not read here.

**State:** the report is deleted; this note is the record. On it the
owner decided, the same day, that the metadata touch stays unpaced in
4.1.0 and that rc2 is released as 4.1.0.

## What was counted

The consumer's production (AWS Lambda, DynamoDB on-demand, `eu-central-1`),
`actingweb==4.1.0rc2` throughout: two deploys cover the window (finished
2026-12-07 21:13 and 2026-12-08 08:33 UTC), both with that pin.

Logs: CloudWatch Logs Insights over the three Lambda log groups (the
application, its cleanup function and its WebSocket function), filter
`@message like /advisory metadata touch/`. Write requests are the
application's access lines with method PUT, POST, DELETE or PATCH.

| Window (UTC) | Log records scanned | Write requests | Warnings |
| --- | --- | --- | --- |
| 2026-12-07 21:13 to 2026-12-09 09:39 (rc2 go-live to the count) | 40,241 | 1,070 (POST 1,067, PUT 3) | 0 |
| 2026-12-08 00:00 to 2026-12-09 00:00 (the full day) | 29,503 | 731 (POST 728, PUT 3) | 0 |

No DELETE or PATCH in either window. Most POSTs are MCP tool calls, a
read-only one included, so the figure is an upper bound on requests that
change anything.

DynamoDB, namespace `AWS/DynamoDB`, the first window, successful calls by
operation (`SuccessfulRequestLatency` sample counts):

| Table | `UpdateItem` | `PutItem` |
| --- | --- | --- |
| properties | 488 | 1,833 |
| attributes | 70 | 1,692 |
| trusts | 33 | 0 |
| rate limits | 3 | 0 |
| every other table | 0 | 0 |

Throttling: `WriteThrottleEvents`, `ReadThrottleEvents` and
`ThrottledRequests` (for `UpdateItem` and `PutItem`) have no datapoints on
any table in the window, which is how CloudWatch reports none.

The report's own limits: the load is small; the base is table-level, not
list mutations and not per actor partition; the logger's level was not
rechecked (the 2026-12-08 note has the consumer's answer); the version
store's kept and coalesced counts were not recounted.

## Findings

### 1. The `UpdateItem` count on the properties table bounds the touches — checked, a usable base

The request asked for a base of list mutations or of `UpdateItem` calls on
actor partitions; the report gives `UpdateItem` per table and says the
metrics cannot split further.

- **Checked.** `actingweb/db/dynamodb/property.py` issues `UpdateItem` in
  one place only, `set_if_value_equals` (the one `item.update(...)` of
  the file); every other write there is a `PutItem`, a `DeleteItem` or a
  batch. Its callers are the metadata compare-and-swap
  (`_replace_metadata`, `actingweb/list_core.py`), the list head and
  handle writes of the same file, a property's own conditional write
  (`actingweb/property.py`) and the version store's swaps
  (`actingweb/versions.py`).
- **Result.** At most 488 metadata touches of property-backed lists
  succeeded on rc2 in the window, in fact fewer by the head writes and
  version swaps among them; none logged a warning. A touch of an
  attribute-backed list is among the 70 on the attributes table, which
  it shares with every `conditional_update_attr` (tokens, callback
  state, sign-in). A throttled attempt is not in these counts, and there
  were none.

### 2. No throttling at all in the window — the zero is of the unthrottled case

The staged run of rc1 on real DynamoDB on 2026-12-07
([`2026-12-07-emm-4-1-0rc1-throttled-dynamodb-run.md`](2026-12-07-emm-4-1-0rc1-throttled-dynamodb-run.md))
produced its six warnings from 66 throttled touches during 20 updates of
a 4 MB list item. Production threw no throttle on any table over 36
hours, a full working day included. The recount therefore shows what the
interim count suggested: at this consumer's real load and item sizes the
touch is not throttled, so the warning does not occur. It still says
nothing about what a throttled touch does in production; that is known
only from the staged run and from the code (a missed touch leaves
`updated_at` or the advisory `count_hint` stale until a later mutation).

### 3. The compare-and-swap exhaustion did not fire either — confirmed by the same filter

The filter matches both warnings (the 2026-12-08 note, finding 1). Zero
lines is also zero exhaustions of the touch's compare-and-swap loop under
contention, over at most 488 touches.

## What the triage changed

- The report's table-level `UpdateItem` count is a tighter base than it
  claims: on the properties table every `UpdateItem` is a compare-and-swap
  from `set_if_value_equals`, so 488 bounds the property-list touches from
  above (finding 1).
- Nothing in the code changed and nothing new is filed. The todo and the
  index carry the recount and the owner's decision, and point here.
