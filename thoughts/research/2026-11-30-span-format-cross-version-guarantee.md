# Research: a consumer's request for a cross-version guard on the span format, triaged for 4.0.0

**Date:** 2026-11-30
**Source:** `thoughts/inbound/span-format-cross-version-guarantee.md`, filed
2026-11-30 by the `actingweb_mcp` (Emm AI) consumer, from Phase 9 (gate 2)
of its larger-documents plan
(`actingweb_mcp/thoughts/plans/2026-11-27-larger-documents-and-memories.md`),
while moving to 4.0.0rc5. The report is deleted; this note is the record.
**Checked against:** `master` at `9654437`, which is the `v4.0.0rc5` tag.
Everything below was read in the tree and in the consumer's script; nothing
was run.
**Owner, 2026-11-30:** a rollback from the final to a release candidate
is not promised. In the final, as one plan: the codec literals of item 1
(a head with fields, a cut head, the escaped form) and item 4's Spec Delta
and guide sentence. Left out: rows on the real backends (inserting them
through the library pins nothing more, and property lists store the text
verbatim), the cross-version job (item 2: between two tags with the same
storage code it compares the code with itself; a plan that changes the
stored format carries its own check, and the consumer keeps its script as
its gate) and the digest mode (item 3: `--spans` before and after an
upgrade covers it). The plan grew during its review (the async bridge,
two subscriber log lines) and ships as 4.0.0rc6 before the final; the
escaped-form literal was dropped there as no shape of ours. The same plan takes three todos:
`conditional-update-fault-log-names-the-row`,
`oauth-redirect-uri-registration-checks` and
`sync-mcp-handler-does-not-await-async-tool-hooks`; the comparison
`subscriber-gap-timeout-logged-while-in-step` asks for is run beside it.
**Earlier answer:** the rc4 form of the confirmation was given on
2026-11-29 (`thoughts/research/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md`,
"3. Will 4.0.0 read spans written on rc4?": yes, by PLS-D1), and that note
already said no test reads a whole spanned item from rows stored as a
release candidate wrote them. Its plan added that test for the rc4 shape
(AC-23). This report is the same question one release later.

## Reported, not checkable here

Emm turns on spanning (threshold 390,000, ceiling 4 MiB) and head fields
(`with_list_head_fields`, `output_*`, at most 2,048 bytes) with rc5.
Its own check (`actingweb_mcp/scripts/aw4/span_compat.sh` and
`span_compat.py`) writes six cases with rc5 into a throwaway actor: about
1 MB with images, near 4 MB, edited after creation (a second body
generation), head fields cut for size, written without the declaration,
and one small item. Each reader release, in its own venv, then compares
content digests, the `spanned`, `bytes`, `head_fields` and
`head_fields_cut` of `items_with_handles(resolve=False)`, and
`verify(spans=True)`; a newer reader also edits one item. Result on
2026-11-30, writer 4.0.0rc5:

| Reader | PostgreSQL | DynamoDB Local |
| --- | --- | --- |
| 4.0.0rc4 (rollback) | pass (no head fields to compare) | pass |
| `../actingweb` at rc5 + master | pass, edit round-trips | pass, edit round-trips |

The script was read and does what the report says. Its second row compares
rc5 with itself: `master` is the rc5 tag.

## Summary

| Claim or ask | Verdict | What the check changed |
| --- | --- | --- |
| The library has no check that a later release reads an earlier one's rows | Partly wrong | The rc4 head is pinned as a literal and read from hand-written rows; nothing rc5 added is, and no pin runs on a real backend |
| 1. Golden rows test | Valid, narrower | Three of the report's shapes are missing, not all of them |
| 2. Cross-version job in CI | Valid | Absent; the consumer's script ports with two changes |
| 3. Read-only digest mode for `actingweb-verify-property-lists` | Valid, two sizes | Absent. A listing of the stored digests is cheap but only shows changed rows; a digest of what the release decodes costs a read of every body |
| 4. A written format rule | Wrong | Written in the migration guide and the spec; what is missing is its scope across release candidates |
| Confirmation that 4.0.0 reads rc5's spans and heads | The owner's to give | True by identity today; a decision, not yet a test |

## 1. Golden rows: the rc4 shape is pinned, rc5's additions are not

Only a test that reads rows written down as literals guards a cross-version
read. A round-trip has the current code on both sides and passes whatever
the format becomes.

Pinned today:

- The rc4 head (a span with no head fields), byte for byte:
  `tests/test_property_list_span_codec.py:360`
  (`test_wrap_without_a_head_is_the_rc4_literal`).
- Hand-written rc4 rows (a head and three body rows) read, updated and
  deleted through `ListProperty` on an in-memory fake:
  `tests/test_property_list_span_codec.py:306`
  (`test_an_rc4_span_reads_updates_and_deletes`).
- A list with no declaration still writes that head:
  `tests/test_list_head_fields.py:202`.

Not pinned:

- A head with fields, and a cut head. `TestSpanHead.test_round_trip`
  (`tests/test_property_list_span_codec.py:377`) asserts the parsed shape
  of `span.head` (`f`, `no`, `cut`) after `wrap()`; it never reads a
  literal row. A change to both `wrap()` and `parse()` passes it.
- The DynamoDB attribute backend's escaped head. The only mention is a
  docstring in `tests/test_attribute_list_head_fields.py:100`, on a test
  that runs against the in-memory attribute store.
- Either real backend. `tests/integration/test_property_list_spans.py`
  writes and reads spans with the same code. One test there seeds rows by
  hand through `db.set` (`:380`, a v1 list, to migrate it); it is the
  fixture pattern to reuse, and it seeds no span.
- The attribute backends store a head differently, and neither is read
  from a literal: DynamoDB keeps a row's data in a `JSONAttribute`
  (`actingweb/db/dynamodb/attribute.py:80`), which re-encodes the head's
  text with ASCII escapes; PostgreSQL keeps it in `jsonb`
  (`actingweb/db/postgresql/attribute.py:468`).

Key rows (`list:{name}-$key-...`) are written by hand in
`tests/test_property_list_spans.py:438` and `:774`, so their name is
pinned; their content is `{}` there.

Of the report's six cases: "written without the declaration" is covered;
"head with fields" and "cut head" are not; size (1 MB, 4 MB), the second
generation and the small item are not format cases and belong to item 2.

The home the report names is right for the codec literals. Rows read
through a real backend belong in `tests/integration/`, where the backend
fixtures are.

## 2. Cross-version job: absent, and the script ports

`.github/workflows/tests.yml` has the test matrix, the wire recordings,
type-check and docs. Nothing installs another release.

The consumer's script imports only `actingweb` and the standard library in
`check`; `write` takes the application's limits from Emm's
`helpers.list_limits`. To move here it needs its own limits and
declaration, and a source for the other release. The script installs the
reader from TestPyPI with PyPI as the extra index, which worked for the
consumer with `[postgresql]`; a checkout of the previous tag (`git
worktree`, installed into a second venv) needs no index at all and works
for release candidates and stable tags alike.

Constraints the plan inherits:

- Step-level gating only, as the `changes` job does it; filters never move
  up to `on:`, and the four required contexts keep their names. A new job
  is not required until branch protection lists it.
- Both directions: previous tag writes and HEAD reads and edits; HEAD
  writes and the previous tag reads (the rollback).
- "Previous" needs a rule: the last tag reachable from HEAD covers a
  release candidate now and the last stable release after 4.0.0.

## 3. Digest mode: absent, in two sizes

`actingweb-verify-property-lists` has `--repair`, `--repair-reverted`,
`--spans`, `--sweep-spans`, `--attributes`, `--bucket`,
`--delete-damaged-replicas`, `--identity-key`, `--rps` and
`--checkpoint-file` (`actingweb/maintenance/verify_property_lists.py:710`).
Its report is counts per list (`:312`); nothing is printed per item.

The parts exist. `value_digest` (`actingweb/property_list_span.py:167`) is
the digest a spanned head stores as `span.sha256` (`list_core.py:1020`),
and the web UI computes the same digest per item
(`actingweb/handlers/www.py:204`). `sha256` is optional in the envelope
(`property_list_span.py:216`).

There are two things such a mode could print, and they answer different
questions:

- **The stored digest** (the head's `span.sha256`, or a digest of an
  unspanned row), with bytes, spanned and the head fields. It reads no
  body row. A digest copied from the head cannot show a body the new
  release misreads; a before-and-after diff shows only that rows changed.
  It has to be run with `--spans`, whose content check reads every body
  and compares it with the head's digest (`list_core.py:4734`, through
  `_read_span`, `:1302`). Together: no row changed, and every body still
  matches its head.
- **A digest of the item as this release decodes it**, which is what the
  consumer's script compares. It reads every body of every list, at the
  command's `--rps`, on a production store.

The report asks for the second ("`value_digest` plus head fields ...
snapshot ... and diff"). The first, with `--spans`, covers a format
change that rewrites or drops rows; only the second covers a release that
decodes unchanged rows differently.

Open: head field values are application data, so the snapshot either
prints them or prints a digest of them. A digest keeps the file safe to
keep and still diffs.

## 4. The format rule is written; its scope is what is missing

The report asks for "a written format rule (CHANGELOG or
`docs/migration`): a stored format change either adds only fields older
readers ignore, or is named in the envelope's `need` list so older readers
refuse it (`NewerFormatError`) instead of misreading. The golden test
enforces it." It is in
`docs/migration/v4.0.rst:465` ("Other versions beside this one"), restated
for backend authors at `:3855`, and in `thoughts/specs/property-lists.md`
as PLS-3, PLS-4, PLS-D2, PLS-D3 and PLS-D6. It is enforced for the refusal
side: `tests/test_property_list_newer_format.py`,
`tests/test_list_newer_format_http.py` and `TestNeed`.

The rule differs from the report's wording in one place. A new field
inside `span` is not "a field older readers ignore": every 4.0 process
rebuilds `span` on a body write and drops members it does not know
(PLS-D2). That is why head fields carry no `need` (PLS-D6) and why rc4
reads rc5's rows: it ignores `head`, and its next value write drops it.

What nothing says:

- PLS-D1 promises that 4.0.0 reads every shape **rc1** writes. The
  2026-11-29 answer for rc4 rested on it because rc4 wrote rc1's shapes.
  Head fields arrived in rc5: PLS-19 to PLS-25 say how they behave today,
  and PLS-21 keeps a head without them readable, but no statement says the
  final reads a head **with** fields as rc5 wrote it.
- No statement covers a rollback between release candidates. PLS-D6 is
  the design that makes it work (a process that does not know head fields
  drops them on a value write); the consumer's rc4 run is the only
  evidence, and it is outside this repository. The store-layout marker
  (`StoreLayoutNewer`) is the rollback guard for a later re-laid store,
  not for this.
- From 4.0.0 on, the guide's rule covers both directions (a later 4.x is
  read by 4.0.0 or refused without damage).

That is a Spec Delta (PLS-D1 extended to every shape a 4.0.0 release
candidate writes, with the golden rows as its source), not a new document.

## The confirmation

`master` is the rc5 commit, so 4.0.0 as it stands reads rc5's spans and
heads by identity. Whether the final will is a decision the owner makes,
then PLS-D1 as extended, then a test once item 1 lands. Until item 1
lands, a change between rc5 and the final that altered the head shape
would fail no test here.

## Recommendation

All four survive in some form, and the consumer is adopting now, so they
go into 4.0.0 as one plan, not into `todo/`:

1. Golden rows: literals for a head with fields, a cut head, and the
   DynamoDB attribute backend's escaped head in the codec tests; the same
   rows inserted and read on both real backends.
2. The cross-version job, ported from the consumer's script, both
   directions, not a required context at first.
3. A read-only digest listing on the verify command, in the size the
   owner picks (decision 3).
4. The Spec Delta for PLS-D1, and one sentence in the migration guide that
   the rule holds from rc1's shapes on.

**Release shape:** items 1, 2 and 4 change no code path. Item 3 adds a
flag to an operator command. None needs a migration note; a release
candidate carries them.

## Decisions for the owner

1. Give the confirmation now (true by identity, enforced by item 1 before
   the final), or after item 1 lands.
2. Is a rollback from the final to a release candidate promised, or only
   4.0.0 and later among themselves? The cross-version job tests whatever
   the previous tag is either way.
3. Item 3: the stored digests (cheap, run with `--spans`), the decoded
   digests (a read of every body), or both behind one flag; and in the
   final or after it. It is the only item that is not a test, and the
   consumer's gate does not wait for it.
4. The cross-version job required on `master` from the start, or after a
   few green runs.
5. The digest report prints head field values, or a digest of them.
