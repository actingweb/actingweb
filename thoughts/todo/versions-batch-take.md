# A batch take for version history

**Filed:** 2026-11-27, by the triage of the Emm AI repository's review of
the version-history plan
(`thoughts/research/2026-11-27-emm-review-of-version-history-plan.md`,
finding 6; the consumer was `actingweb_mcp` at `4fd6fdc1`).

A consumer that keeps deleted items recoverable takes a version of each
element before a bulk delete (a whole list of several hundred). An
element take is 6 store calls on DynamoDB (2 `GetItem`, 2 `PutItem`, 1
`Query`, 1 `UpdateItem`), 7 for the first through a store and 9 at
`max_versions=20` with a version to trim; 500 elements are 3,000 to 4,500
calls in one request. Measured on DynamoDB Local
(`thoughts/research/2026-12-04-emm-version-history-feedback.md`, finding 3;
`tests/test_versions_store.py::TestCost::test_take_cost_per_kind` pins the
counts).

Wanted: `take_many` over a list of `(key, content, metadata)` that shares
the reads (one range read of the markers under a prefix in place of a read
per key). It still writes a head and a marker per element, so the saving
is the reads.

Measured on real DynamoDB on 2026-12-07, a consumer's run of 4.1.0rc1
(`thoughts/research/2026-12-07-emm-4-1-0rc1-throttled-dynamodb-run.md`):
500 elements, one take each in a loop, took 150.6 s with no throttle
(median 298 ms a take, p95 325 ms). That is past a 29-second gateway at
about 100 elements and past a 120-second request at about 400. The time is
round trips, not throttling, so sharing the reads saves at most the read
share of it: the run counted 2 `Query`, 2 `GetItem`, 2 `PutItem` and 1
`UpdateItem` an element. Decide on this with that number in hand: a batch
take that only shares reads leaves the three writes an element.

The run counted 7 calls an element with `max_versions` set; since
4.1.0rc2 (`thoughts/plans/2026-12-07-4-1-0rc2-fixes.md`) a take below its
limit makes the 6 of an unlimited take
(`tests/test_versions_store.py::TestCost::test_take_cost_under_a_configured_limit`),
and one at the limit with a version to trim 8.

Additive: a minor or a patch (a new method with defaults).
