# DynamoDB scalability: known-next items

Deferred from `thoughts/plans/2026-07-23-dynamodb-scalability.md` — each needs
design work or carries behavioural risk disproportionate to a patch release.
The items below are what is left; the plan and
`thoughts/research/2026-08-20-v2-cost-in-library-callers.md` hold the
measurements and the reasoning for what has already been closed.

**Line references are deliberately not pinned to numbers** for items whose
anchors are stable by name. Pinning them is what made this list go stale in the
first place. Where a number appears it is because the identifier alone is
ambiguous.

## 1. Batched deletes for the remaining delete loops

`batch_delete()` exists on `DbPropertyProtocol` and `ListProperty.clear()` /
`delete()` use it. These still delete serially, one call per row:

- `DbTrustList.delete()`
- `attribute.py`: `delete_bucket`, `DbAttributeBucketList.delete`,
  `delete_by_chain`

`Actor.delete()` cascades through all of them, so actor deletion is where the
cost lands. The attribute loops are also unpaced on a throttled table
(`dynamodb-throttle-pacing-gaps.md`); batching and pacing them is one change.

**Bulk *item* removal has the same shape and no primitive at all.** The handle
mutators (`remove_where`, `update_where`, `delete_by_handle`) are *k* point
writes, not one batch call, because `BatchWriteItem` cannot express conditions
and the mutators are compare-and-swap. Batching is only available where the
delete is unconditional — which is what `clear()`/`delete()` are and the handle
path is not.

## 2. `consistent_read` audit (~36 sites)

Strongly-consistent reads cost 2× RCU and exclude DAX. Candidates for
relaxation: bulk list fetches (property fetch/fetch_all, trust list, attribute
bucket list, subscriptions). **Not** candidates: CAS paths
(`conditional_update_attr`), read-after-write within a request, the post-lookup
property load. Deferred because eventual consistency in list reads is a
behavioural change the test suite and some same-request flows may depend on.

Remaining sites by module: `attribute.py` (8), `property_lookup.py` (4),
`subscription_diff.py` (4), `property.py` (3, excluding `get_range`),
`subscription.py` (3), `trust.py` (3), `actor.py` (8, the creator-uniqueness
reads among them), `peertrustee.py` (3). Recount before relaxing anything;
this list has drifted once already.

`get_range` is out of this list: it takes a per-call `consistent=` parameter,
split by call site — pure reads may relax, the rank cache feeding a positional
write may not, because a stale rank means touching the wrong row. **Apply the
same split to any site this audit relaxes.**

## 3. `SubscriptionDiff` seqnr ordering / unbounded backlog read

`subscription_diff.py`'s `get()` without a seqnr queries the whole `subid:`
prefix and scans in memory for the lowest seqnr — the range key is a
lexicographic string (`"<subid>:<seqnr>"`, unpadded), so numeric order ≠ sort
order and `limit=1` cannot work. Fixing it needs a key-format change
(zero-padded seqnr or a numeric range key), which is a data migration for
existing diff rows. Until then a large diff backlog is re-read entirely on
every fetch.

Judged for the release after 3.15.1 and left out (owner, 2026-11-18,
`thoughts/research/2026-11-18-3-16-release-validation.md`): it needs neither
the key-prefix scheme nor a major. Diff rows are short-lived (cleared when
read), so writing zero-padded keys and reading both forms needs no
conversion of stored rows.

## 5. Import-time freezing of `Meta.table_name` / host

Every DynamoDB model binds `AWS_DB_PREFIX` / `AWS_DB_HOST` /
`AWS_DEFAULT_REGION` at class-definition time, and importing anything under
`actingweb.db.dynamodb` (the package `__init__` imports every model module)
freezes all of them. A consumer that configures env after import silently talks
to the wrong tables or endpoint — it bit the test harness during v3.13
development. Consider deferred resolution (resolve names at first connection,
or a `configure()` entry point that fails loudly on a late change).

## 6. Trust secret-uniqueness check is eventually consistent

`trust.py`'s `is_token_in_db` checks secret uniqueness via the `secret-index`
GSI, and GSIs cannot be strongly consistent, so a just-written duplicate secret
can be missed. Pre-existing; needs a conditional-write uniqueness scheme if it
matters.

## 7. Lookup-table write path amplification

Since 4.0 an indexed property write is one `TransactWriteItems` (the property,
its lookup row and the old value's lookup row), which closes the "property
saved, lookup write failed" window (it raises `DbError` instead) and costs
about twice the write units of a plain put on indexed names only. What
remains is the cost: a value change still pays the transaction's three items,
and the unchanged-value shortcut keeps repeated writes of the same value at
one plain put. Revisit only if a measured workload rewrites indexed values
often.

## Related

- `thoughts/plans/2026-11-06-subs-list-cache-lifetime.md` — the
  subscription-list memo, which cost one strongly-consistent Query per
  property write for actors with no subscribers, keeps an empty list too
  since 4.0. Its fetch is still one of item 2's relaxation candidates.
