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

The counts in the first paragraph are without a version limit. With
`max_versions` set, every take also makes the trim's range read of the
item's heads (`_trim` > `_head_ids`), with or without a version to trim:
7 calls an element, as that run counted (the note's finding 5). Two things
follow. The cost test has no case for a configured limit below the limit.
And that read is the cheapest saving on offer, for a single take too, if
the take can know the item is under its limit without it.

One way, read from the code on 2026-12-07 and not built: `_take` already
reads the item's newest head name (`get_last_in_range`) to mint the next
id. Under a limit, the keys-only read of all the item's head names
(`_head_ids`) answers that and the count, so the take reads the heads once
and trims from that list. No stored row changes. The cost: the trim then
works from a list read before the head was written, so a take that lands
in between is trimmed by the next take, not by this one.

Additive: a minor or a patch (a new method with defaults).
