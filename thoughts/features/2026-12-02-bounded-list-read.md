# Feature: A bounded read of a list (pages, newest first, before and after a marker)

**Date:** 2026-12-02
**Author:** Greger Wedel (owner), written with Claude
**From:** `thoughts/todo/bounded-list-read.md` (the consumer's V1 in
`thoughts/research/2026-11-19-emm-4-0-adoption-findings.md`, cut from
`plans/2026-11-19-emm-4-0-adoption-findings.md`)

## Problem

An application that shows part of a long list (the comments on a shared
document, a version history, a feed) has to read the whole list to show
its newest few items. The cost and latency of opening a thread grow with
the thread, not with what is shown.

The immediate case is a consumer's (`actingweb_mcp`'s) document sharing.
Sharing is not being adopted, because it has no comments, and comments are
not worth shipping if a thread is sluggish to open. The library is on that
feature's critical path. Typical comment threads are short, but the owner
needs the same read for other lists that are not; the capability is
generic, and comments are its first user, not its design target.

**Demand evidence:** functional. The consumer's document sharing is not
adopted without comments, and comments need a read that does not slow down
as a thread grows. No measured slow read exists yet; the cost is argued
from the shape of the whole-list read (hypothesis).

## Users

- **Application developers building on ActingWeb lists**: primarily the
  consumer's developer adding comments to document sharing, measured on
  shipping a comments feature that stays responsive. Needs: the newest page
  of a list, older pages on demand and newer items since the last look, each
  at a page's cost, through the Python API.
- **End users of those applications**: a person opening a shared document
  and its thread. Affected indirectly: a thread opens as fast at 10,000
  comments as at 10.
- **Peers reading through a trust**: see a page filtered to what their
  grants allow, as for any other read.

## Premises

1. This is the right problem: a bounded, newest-first page read of a list,
   with markers to page back and to ask for newer items, is the library
   capability comments and the other long lists need. The other framing (the
   application keeps its own copy of the newest items) puts the cost on every
   consumer and drifts from the list. — agreed 2026-12-02
2. Doing nothing costs the consumer's comments feature: it either ships slow
   on long lists or does not ship, and document sharing stays unadopted. —
   agreed 2026-12-02

## Desired Outcome

An application can show the newest part of any list and let a person page
back through older items, and pick up newer ones, with each page costing and
taking the same however long the list has grown. A developer gets this from
the library on both databases, for property lists and attribute lists alike,
with no copy of the list to maintain.

## User Experience

**Main path** (from the developer's side):

1. A person opens a shared document. The application asks the library for
   the newest 20 items of its comment list, shows them, and gets with the
   page a marker for its first item and one for its last.
2. The person scrolls back. The application, which kept the marker in the
   browser, sends it back in a later request and asks for the 20 items
   before it; it gets them and a new marker, until the library says nothing
   is older.
3. While the thread is open, the application asks now and then for
   anything after the newest marker and gets only what was added since, or
   nothing.
4. Each of these requests costs and takes about the same whether the list
   has 10 items or 10,000.

**Edge paths:**

- **Empty or missing list**: the newest page is empty and says nothing is
  before it; no error.
- **The marked item was deleted between requests**: paging goes on from
  where it was, with nothing skipped or repeated.
- **An item inserted behind the marker while paging**: not promised to
  appear; a page shows what is stored when it is read.
- **A marker for another list or another actor, or a tampered one**:
  refused clearly; nothing is read.
- **A large (spanned) item on a page**: returned whole, as other reads
  return it; on request, a body-free page gives its head fields only.
- **A list in the old (v1) format**: the same calls give the same pages, at
  whole-list cost.
- **A peer reading through the authenticated store**: sees only the items
  its grants allow.

## Acceptance Criteria

- **AC-1** (main path, step 1) — When an application asks for the newest N
  items of a list, it gets at most N items, in list order, ending with the
  newest.
- **AC-2** (main path, step 1) — With every page the application gets a
  marker for the page's first item and one for its last.
- **AC-3** (main path, step 2) — When an application asks for N items before
  a marker, it gets the at most N items that precede the marked item in list
  order, none of them repeated from the page the marker came from.
- **AC-4** (main path, step 2) — When nothing precedes the returned page,
  the result says so.
- **AC-5** (main path, step 3) — When an application asks for items after a
  marker, it gets at most N items that follow the marked item in list order,
  and only those.
- **AC-6** (main path, step 4) — Reading a page of N items reads about N
  items' rows from the store, whatever the list's length, on DynamoDB and on
  PostgreSQL.
- **AC-7** (main path) — AC-1 to AC-6 hold for attribute lists through the
  same interface.
- **AC-8** (edge: empty or missing list) — The newest page of an empty or
  missing list is empty and says nothing is before it; no error is raised.
- **AC-9** (edge: marked item deleted) — Paging before or after a marker
  whose item has since been deleted continues from that item's position, with
  no error, no skipped item and no repeated item.
- **AC-10** (edge: marker from an earlier request) — A marker sent back as a
  string in a later request or another process gives the same page it would
  have given in the process that issued it.
- **AC-11** (edge: foreign or tampered marker) — A marker that was not
  issued for this actor's list is refused with a clear error, and no item is
  read.
- **AC-12** (edge: insert behind the marker) — An item inserted before the
  marker after a page was read is not promised to appear on later pages; each
  page shows what is stored when it is read. (Records a limit.)
- **AC-13** (edge: spanned item) — A spanned item on a page is returned whole,
  as other reads return it.
- **AC-14** (edge: body-free page) — When the caller asks for a body-free
  page, a spanned item comes back with its head fields only, and no body row
  is read.
- **AC-15** (edge: v1 list) — On a v1 list the same calls return the same
  pages, without AC-6's cost bound.
- **AC-16** (edge: authenticated store) — Through the peer-facing
  (authenticated) store, a page holds only the items the caller is allowed to
  read.

## Success Measures

| Measure | Target | How we observe it |
| --- | --- | --- |
| The consumer ships comments on document sharing | Comments live, built on the bounded read | The consumer's release |
| Rows read for a 20-item page | About 20 (plus a small constant) on a 10,000-item list, both databases | A benchmark in `tests/performance/` that counts rows read |
| Page latency against list length | Flat: a page on a 10,000-item list within about 1.5× of one on a 20-item list | The same benchmark |
| Document sharing adoption | Grows after comments ship | The consumer's own usage numbers; not observable from the library |

Rows read per call in production are, as far as is known, not observable
today (open question 9).

## Hypothesis (untested)

**A: a range read on the order the store already keeps.** A v2 list's items
are stored in rank order (DynamoDB's sort key), so a page is a range read
from a marker's rank, backward or forward, limited to N. PostgreSQL gets an
index that sorts names byte by byte, so the same read is bounded there. A
marker is an encoded value of (actor, list, rank), checked against the call
when it comes back; it is not signed, because a rank only names a position
in the caller's own list and the authenticated store filters what a peer
sees. The library keeps no state between requests. The method is added to
each of the four wrapper layers (`ListProperty`, `NotifyingListProperty`,
`interface/property_store.py`, `AuthenticatedPropertyListStore`, the last
with the permission filter) and to attribute lists. "After a marker" is
the mirror of "before" and stays in unless research finds it needs a
separate mechanism.

**Alternatives considered:**

- **B, ideal: A plus a signed cursor, an HTTP route, an exact count and
  pushed updates.** More than the consumer needs; each extra is its own
  design (Not in scope).
- **C, lateral: a "newest window" row per list**, kept up to date on every
  write. It serves only the newest page, can drift from the list, and makes
  every write dearer.

## Not In Scope

- **An HTTP route with paging** (`/properties/<list>/items?before=…`): the
  consumer needs the Python API only; a wire change has its own protocol and
  grant questions.
- **A signed or encrypted cursor**: a tampered rank moves only within the
  caller's own list, and AC-16 filters a peer's view (owner, 2026-12-02).
- **Paging by index (`start=`)**: an index is a count of everything before
  it, the whole-list read this avoids.
- **An exact count without reading the list**: v2 has a count hint; an
  exact count is a separate design.
- **Pushed updates**: polling after the marker serves this round; pushing
  belongs to subscriptions.
- **Catching inserts behind the marker**: AC-12's limit; it would need a
  change feed.
- **Deprecating or removing v1 lists**: a separate decision; research only
  informs it.
- **The newest-window row (C)**: rejected above.

## Open Questions

### About the codebase

1. Is rank order the list order applications see, on both databases, after
   every kind of write, including an insert at a position and a
   `compact()`?
2. What does PostgreSQL need for a bounded range read in rank order: the
   index, its Alembic migration, and whether the `properties` table's
   collation or existing rows change?
3. What happens to a marker after `compact()` rewrites ranks: does an old
   marker then point at another item, and how is that detected?
4. Does "after a marker" cost the same as "before", so live updates stay in
   (the owner's condition: in unless too expensive)?
5. Which layers need the method (the four wrappers, attribute lists), and how
   does the authenticated store's per-item filter keep a page to at most N
   without reading unbounded rows when most items are hidden?
6. Do spanned items on a page cost one body read each, or can bodies be
   fetched in a batch?
7. How many v1 lists can still exist, what would deprecating them take, and
   does a page read on a v1 list work at whole-list cost without errors?
8. Does `append_once`'s read of every head (the consumer's research) share a
   fix with this, or is it separate?
9. Can rows read per call be observed today (a log line, a counter) for the
   success measures?
10. **In `../actingweb_mcp`:** which patterns it already uses for reading
    lists (whole-list reads that are then sliced, its own markers or
    cursors, browser-held state, comment and version-history plans), and
    what they say about the interface this should offer. Read only; that
    repository's production code is not touched.

### About users and the outside world

11. Which other long lists does the owner have in mind besides comments, and
    how long do they get?
12. What page size and polling interval does the consumer's UI plan to use?
