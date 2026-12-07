# The version purge pays two batch writes and a range read per item

**Filed:** 2026-12-07, by the triage of a consumer's run of 4.1.0rc1 on
real DynamoDB
(`thoughts/research/2026-12-07-emm-4-1-0rc1-throttled-dynamodb-run.md`,
finding 3; the consumer was the Emm AI repository, `actingweb_mcp` at
`c715003d`).

An actor delete purges `{actor_id}$ver`. `VersionStore._purge_scope`
(`actingweb/versions.py`) walks the markers and, for each item with
history, makes one range read of its rows, one `batch_delete` of those rows
and one `batch_delete` of the marker alone. Nothing is shared between
items.

Measured: 500 list elements with one version each took 69 s to purge on
real DynamoDB with no throttle (1,000 `BatchWriteItem`, 530 `Query`), about
138 ms an item. An account with several hundred small histories therefore
needs repeated `DELETE` calls behind a 29-second gateway, and more than
about 850 do not fit a 120-second request. The delete is resumable; the
cost is the repeats.

Wanted: delete across items. One range read of the scope's rows (paged)
and batches of 25 names that mix items, with each marker deleted no earlier
than its item's rows (the marker is how an interrupted purge finds what is
left; the leftover pass after the loop already covers rows whose marker
went first). For 500 one-version items that is on the order of 60 batch
writes in place of 1,000.

Keep: the refusal to purge when an actor with the partition's id exists,
the count returned (heads removed), and the pacing of `batch_delete`.

No API change: a patch.
