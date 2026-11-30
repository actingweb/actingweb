#!/usr/bin/env python3
"""
Sweep all actors' property lists for index corruption (holes, orphans,
duplicate residue) or rank-key bloat, and optionally repair.

Handles both list storage formats described in
thoughts/plans/2026-08-08-property-list-index-integrity.md:
- v1 (dense-integer-key): can develop holes/orphans when a delete/insert
  shift loop is interrupted mid-way (process death, throttle, timeout) --
  see thoughts/research/2026-08-07-property-list-index-integrity.md.
- v2 (fractional rank key): cannot have holes/orphans by construction;
  "unhealthy" here means rank keys have grown long from repeated
  insert-between operations and are approaching the length cap, a
  malformed or broken spanned item, or two copies of an append_once() item
  sharing one key (older than an hour).

Run with the SAME environment as the application (DATABASE_BACKEND and its
backend-specific connection settings), e.g.::

    poetry run python scripts/verify_property_lists.py
    poetry run python scripts/verify_property_lists.py --repair
    poetry run python scripts/verify_property_lists.py --rps 20 \\
        --checkpoint-file .verify.checkpoint.json

Dry-run (report only) by default. --repair invokes ListProperty.compact()
on every unhealthy v1 list that has holes or orphans, and on every
v2 list whose rank keys need a rebalance; a v2 list whose only repairable
finding is duplicate keyed items gets ListProperty.repair_keys() (no
rebalance). Like compact(), run it with writes quiesced. It never touches a list whose only
finding is adjacent_duplicates -- compact() itself leaves duplicate
residue intact (a duplicate always means a destroyed item, and silently
collapsing one copy would bless the data loss as intentional).

--attributes adds each actor's attribute lists (4.0): the replica buckets
``remote:{peer}`` of its trusted peers, plus any --bucket named. Lists are
found by a skip-scan, never a whole-bucket read. A dry run writes nothing
and reports a list still in the pre-4.0 attribute layout as such; --repair
converts a healthy one (as its first change would), and applies
repair_keys()/compact() as for property lists. A list in both layouts, or
an old-layout list that is damaged, stays unhealthy; with
--delete-damaged-replicas (and --repair) such a list in a ``remote:``
bucket is deleted, so the peer's next baseline rebuilds it (never in any
other bucket: nothing would rebuild it). --repair-reverted applies to
property lists only. The checkpoint records whether --attributes was given;
a run refuses a checkpoint written in the other mode.

Exit code 0 if every list is healthy (or was repaired to healthy) by the
end of the run, 1 if any list is still unhealthy or errored. 2 if the actor list
could not be read (nothing was scanned), or the checkpoint is of the other
mode. 3 if nothing else is wrong but a list holds data a later library
version stored (4.0 stored-format rule): those lists are reported on lines
of their own (``NEWER FORMAT``) and neither repaired nor swept; run the
command from that version.

With ``--spans`` or ``--sweep-spans``, side-partition rows named for a list
that has no meta row are reported too, and never removed.

``spanned_items_with_head`` and ``spanned_items_without_head`` are counted
with this command's own bare ``Config()``, which declares no head fields:
"with" means the spanned item has any stored head, not that it covers the
fields the application declares now. ``verify()`` called inside the
application counts under its declaration.
"""

import argparse
import json
import logging
import os
import sys
import threading
import time
from typing import Any

from actingweb.db.exceptions import DbError
from actingweb.list_core import ListItemNewerFormatError
from actingweb.maintenance._common import preflight

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(message)s",
)

logger = logging.getLogger("verify_property_lists")


class RateLimiter:
    """Thread-safe items/second limiter (same shape as
    backfill_property_lookup.py's), used here to bound lists checked per
    second rather than raw DB items per second."""

    def __init__(self, rps: float | None) -> None:
        self._interval = 1.0 / rps if rps and rps > 0 else 0.0
        self._lock = threading.Lock()
        self._next_at = 0.0

    def wait(self) -> None:
        if not self._interval:
            return
        with self._lock:
            now = time.monotonic()
            wake_at = max(self._next_at, now)
            self._next_at = wake_at + self._interval
        delay = wake_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)


class CheckpointModeMismatch(Exception):
    """The checkpoint was written by a run of the other mode (with or
    without --attributes): resuming from it would skip actors whose lists
    of the other kind were never swept."""


class Checkpoint:
    """Set of actor IDs already swept this run, persisted for resume, with
    the mode that swept them (``"properties"`` or ``"attributes"``; a bare
    list, as written before 4.0, is ``"properties"``)."""

    def __init__(self, path: str | None, mode: str = "properties") -> None:
        self._path = path
        self._mode = mode
        self._done: set[str] = set()
        if path and os.path.exists(path):
            try:
                with open(path) as f:
                    stored = json.load(f)
            except Exception as e:  # folds DbError: no DB access (checkpoint file)
                logger.warning(f"Could not read checkpoint {path}: {e}")
                return
            if isinstance(stored, dict):
                stored_mode = stored.get("mode", "properties")
                done = stored.get("done", [])
            else:
                stored_mode, done = "properties", stored
            if stored_mode != mode:
                raise CheckpointModeMismatch(
                    f"Checkpoint {path} was written by a {stored_mode} run; this "
                    f"is a {mode} run. Finish that run, or delete the file."
                )
            self._done = set(done)
            logger.info(
                f"Resuming from checkpoint {path} "
                f"({len(self._done)} actors already swept)"
            )

    def is_done(self, actor_id: str) -> bool:
        return actor_id in self._done

    def mark_done(self, actor_id: str) -> None:
        self._done.add(actor_id)
        if self._path:
            tmp = f"{self._path}.tmp"
            with open(tmp, "w") as f:
                json.dump({"mode": self._mode, "done": sorted(self._done)}, f)
            os.replace(tmp, self._path)


def sweep_actor(
    actor_id: str,
    config: Any,
    repair: bool,
    limiter: RateLimiter,
    identity_key: str | None = None,
    repair_reverted: bool = False,
    spans: bool = False,
    sweep_spans: bool = False,
    *,
    attributes: bool = False,
    buckets: tuple[str, ...] = (),
    delete_damaged_replicas: bool = False,
    newer: list[str] | None = None,
) -> tuple[int, int, int]:
    """Verify (and optionally repair) every list belonging to one actor.

    ``spans`` passes ``verify(spans=True)``: enumerate each v2 list's body
    rows (every body byte, on DynamoDB). ``sweep_spans`` (with ``repair``)
    runs ``sweep_span_orphans()`` (no rebalance, no body copy) on every v2
    list before verifying it, healthy or not: an orphan generation does not
    make a list unhealthy. The sweep is the one body enumeration; the verify
    after it reads bodies only with ``spans``. Without ``repair``,
    ``sweep_spans`` reports what a sweep would find (``verify(spans=True)``).

    ``attributes`` adds the actor's attribute lists (see the module
    docstring); ``buckets`` names buckets beyond the ``remote:{peer}`` ones
    of its trusted peers.

    A list, or an item of it, a later library version stored (4.0
    stored-format rule) is reported on a line of its own, appended to
    ``newer`` when given, and neither repaired nor swept. With ``spans`` or
    ``sweep_spans``, side-partition rows named for a list that has no meta
    row are reported too, and never removed.

    Returns (lists_checked, lists_unhealthy_after, lists_errored).
    """
    from actingweb.property import PropertyListStore
    from actingweb.property_list import ListProperty

    list_store = PropertyListStore(actor_id=actor_id, config=config)
    list_names = list_store.list_all()

    checked = 0
    unhealthy_after = 0
    errored = 0

    targets: list[tuple[str, Any, str | None]] = [
        (
            f"actor={actor_id} list={name}",
            lambda name=name: ListProperty(actor_id=actor_id, name=name, config=config),
            None,
        )
        for name in list_names
    ]
    if attributes:
        try:
            targets += _attribute_targets(actor_id, config, buckets, limiter)
        except Exception as e:  # folds DbError: counted as error, exit 1
            logger.error(f"actor={actor_id}: attribute lists could not be listed: {e}")
            errored += 1

    def newer_found(label: str, what: str) -> None:
        line = (
            f"{label}: NEWER FORMAT: {what}, stored by a later library "
            "version. Not repaired or swept; upgrade the library to read it"
        )
        print(line)
        logger.warning(line)
        if newer is not None:
            newer.append(label)

    for label, make, bucket in targets:
        limiter.wait()
        checked += 1
        list_prop = make()
        try:
            list_prop.storage_format()
        except ListItemNewerFormatError:
            newer_found(label, "the list's layout")
            continue
        except Exception:  # folds DbError: the steps below report it
            pass
        if bucket is not None:
            outcome = _settle_attribute_layout(
                list_prop, label, bucket, repair, delete_damaged_replicas
            )
            if outcome == "done":
                continue
            if outcome == "unhealthy":
                unhealthy_after += 1
                continue
            if outcome == "error":
                errored += 1
                continue
        # The span sweep runs first, ahead of verify and of the healthy
        # short-circuit (an orphan body generation does not make a list
        # unhealthy). It enumerates the list's body rows itself, so the
        # verify after it reads bodies again only when --spans asks: one
        # content read for --repair --sweep-spans, not three. What it found
        # and could not remove decides health below, since that verify does
        # not look at spans. A sweep fault is counted and the list is still
        # verified.
        swept: dict[str, Any] | None = None
        sweep_failed = False
        if repair and sweep_spans:
            try:
                if list_prop.storage_format() == 2:
                    sweep_report: dict[str, Any] = list_prop.sweep_span_orphans()
                    if sweep_report.get("newer_format_heads"):
                        newer_found(
                            label,
                            f"{len(sweep_report['newer_format_heads'])} item(s)",
                        )
                        continue
                    swept = sweep_report
                    logger.info(
                        f"{label}: span sweep removed "
                        f"{sweep_report.get('orphan_span_gens_removed', 0)} orphan "
                        f"generation(s), {sweep_report.get('broken_spans_removed', 0)} "
                        f"broken span(s) and "
                        f"{sweep_report.get('malformed_heads_removed', 0)} "
                        f"malformed head(s)"
                    )
            except Exception as e:  # folds DbError: counted as error, exit 1
                logger.error(f"{label}: sweep_span_orphans() failed: {e}")
                errored += 1
                sweep_failed = True
        try:
            # verify() fetches the actor's whole property partition, so this
            # is one dump per list. That is inherent to checking integrity
            # (which is this script's job) -- unlike the migrate script,
            # which only needs the format and uses storage_format().
            report = list_prop.verify(
                identity_key=identity_key,
                spans=spans or (sweep_spans and not repair),
            )
        except ListItemNewerFormatError:
            newer_found(label, "the list's layout")
            continue
        except Exception as e:  # folds DbError: counted as error, exit 1
            logger.error(f"{label}: verify() failed: {e}")
            if not sweep_failed:  # one list counts once
                errored += 1
            continue

        if report.get("newer_format_heads"):
            newer_found(label, f"{len(report['newer_format_heads'])} item(s)")
            continue

        # v1 and v2 reports carry different fields, and the foreign-row
        # handling below branches on the format, so resolve it first.
        is_v2 = report.get("format") == 2

        if is_v2 and (report.get("spanned_items") or "span_body_rows" in report):
            logger.info(
                f"{label}: spanned_items="
                f"{report.get('spanned_items')} span_bytes={report.get('span_bytes')}"
                # Counts only: a head's fields are never printed. Taken
                # with this command's Config, which declares no head
                # fields: "with" means any stored head.
                f" spanned_items_with_head={report.get('spanned_items_with_head')}"
                f" spanned_items_without_head="
                f"{report.get('spanned_items_without_head')}"
                " (head counts: any stored head; the application's own"
                " verify() counts under its declaration)"
                + (
                    f" span_body_rows={report['span_body_rows']} "
                    f"orphan_span_gens={report['orphan_span_gens']} "
                    f"broken_spans={len(report['broken_spans'])}"
                    if "span_body_rows" in report
                    else ""
                )
            )
        if report.get("malformed_heads"):
            logger.warning(
                f"{label}: "
                f"{len(report['malformed_heads'])} head row(s) hold a malformed "
                f"storage envelope -- --repair --sweep-spans removes the ones "
                f"that carry the library's marker; a head that is not valid "
                f"JSON is kept with its bodies for recovery: remove that item "
                f"with delete_by_handle() once its value is saved"
            )

        # Rows of the OTHER storage format sharing this list's name: what an
        # interrupted migration or downgrade leaves. Not a health failure --
        # they are inert to every reader of the current format, and the
        # migrate script's re-run sweeps them -- but this is the only sweep
        # an operator runs that would ever surface them, and the remedy is a
        # command rather than a manual repair. So: say it, then move on.
        if report.get("foreign_format_rows"):
            # Two very different situations share this field, and the
            # difference decides whether those rows are junk or the data.
            #
            # On a HEALTHY list they are residue from an interrupted
            # migration or downgrade: inert, and cleared by a re-run.
            #
            # On a DAMAGED v1 list they are almost certainly the list --
            # a migration that got format-reverted, with the items alive in
            # the v2 rows and the v1 range empty. Telling an operator to
            # "clear it by re-running --migrate" there is telling them to
            # delete the only surviving copy. This line used to say exactly
            # that, unconditionally.
            reverted = not is_v2 and (
                report["missing_indices"] or report["orphan_indices"]
            )
            if reverted:
                logger.warning(
                    f"{label}: DAMAGED **and** carrying "
                    f"{report['foreign_format_rows']} row(s) of the v2 storage "
                    f"format. This is a REVERTED MIGRATION, not an ordinary "
                    f"hole -- the items are probably intact in those v2 rows. "
                    f"Do NOT sweep them and do NOT run --repair on this list: "
                    f"both destroy the only surviving copy and leave the list "
                    f"reporting healthy. Recover first."
                )
            else:
                logger.info(
                    f"{label}: {report['foreign_format_rows']} "
                    f"row(s) of the other storage format present -- residue from "
                    f"an interrupted migration/downgrade. Inert to readers of "
                    f"this list's format; clear it by re-running "
                    f"actingweb-migrate-property-lists --migrate"
                )

        if report.get("dangling_key_rows"):
            logger.info(
                f"{label}: "
                f"{len(report['dangling_key_rows'])} dangling key row(s) "
                f"(append_once() items deleted while their key-row delete "
                f"failed) -- informational; the next call with the key, or "
                f"--repair on an unhealthy list, removes them"
            )

        # Broken spans the sweep found and could not remove (the head
        # changed under it): the verify above did not look at spans, so this
        # decides, whatever else the list needs. A malformed head left in
        # place is already in the report (verify marks it unhealthy).
        sweep_left = 0
        if swept is not None:
            sweep_left = len(swept.get("broken_spans") or []) - swept.get(
                "broken_spans_removed", 0
            )
            if sweep_left > 0:
                logger.warning(
                    f"{label}: UNHEALTHY: the span sweep "
                    f"left {sweep_left} broken span(s) in place (changed under "
                    f"the sweep) -- re-run, or remove the item(s) with "
                    f"delete_by_handle()"
                )
                if report["healthy"]:
                    unhealthy_after += 1
                    continue

        if report["healthy"]:
            continue

        # Report shape depends on storage format -- v1 lists can have
        # holes/orphans (a stored length disagreeing with what's actually
        # present); v2 lists structurally cannot (position is always
        # derived from what's present), so their report carries rank-length
        # info instead. See ListProperty.verify()/._v2_verify().
        if is_v2:
            logger.warning(
                f"{label}: UNHEALTHY (v2) "
                f"length={report['length']} "
                f"max_rank_length={report['max_rank_length']} "
                f"adjacent_duplicates={report['adjacent_duplicates']}"
            )
        else:
            logger.warning(
                f"{label}: UNHEALTHY "
                f"stored_length={report['stored_length']} "
                f"readable_count={report['readable_count']} "
                f"missing_indices={report['missing_indices']} "
                f"orphan_indices={report['orphan_indices']} "
                f"adjacent_duplicates={report['adjacent_duplicates']}"
            )
        if report.get("duplicate_keyed_items"):
            logger.warning(
                f"{label}: keyed items share a key at "
                f"ranks {report['duplicate_keyed_items']} -- --repair keeps the "
                f"one the key row names and removes the others"
            )
        if report["adjacent_duplicates"]:
            logger.warning(
                f"{label}: duplicate residue reported "
                f"-- --repair never rewrites this, resolve manually"
            )
        if (
            identity_key
            and report.get("identity_checked_count") == 0
            and (report.get("length") or report.get("readable_count"))
        ):
            logger.warning(
                f"{label}: NO row carries "
                f"'{identity_key}' -- the identity duplicate check compared "
                f"nothing. A clean result here means 'not checked', not "
                f"'no duplicates'. Check the field name."
            )
        if report.get("duplicate_identities"):
            for identity, positions in sorted(
                report["duplicate_identities"].items(), key=lambda kv: str(kv[0])
            ):
                logger.warning(
                    f"{label}: {identity_key}={identity} "
                    f"appears at positions {positions} -- --repair never "
                    f"rewrites this, resolve manually"
                )

        if not repair:
            unhealthy_after += 1
            continue

        keys_only = False
        if is_v2:
            # compact() under v2 rebalances rank keys and nothing else. A
            # list flagged unhealthy ONLY for duplicate identities is not
            # something it can fix, so running it would rewrite every row
            # -- including the documented interrupted-compaction exposure
            # -- and leave the list just as unhealthy afterwards. Duplicate
            # keyed items (append_once()) are repaired by repair_keys()
            # alone, without the rebalance, unless the ranks need it too.
            keys_only = bool(
                report.get("duplicate_keyed_items") and not report["needs_rebalance"]
            )
            needs_repair = bool(report["needs_rebalance"] or keys_only)
        else:
            needs_repair = bool(report["missing_indices"] or report["orphan_indices"])

        if not needs_repair:
            # v1, only adjacent_duplicates: compact() would rewrite nothing.
            unhealthy_after += 1
            continue

        try:
            if is_v2 and keys_only:
                compact_report = list_prop.repair_keys()
            else:
                compact_report = list_prop.compact(allow_reverted=repair_reverted)
        except Exception as e:  # folds DbError: counted as error, exit 1
            logger.error(f"{label}: repair failed: {e}")
            errored += 1
            continue

        if compact_report.get("compacted") is False:
            # compact() refused a reverted migration and said why. Counted
            # as still-unhealthy rather than errored: nothing failed, the
            # tool declined to make it worse.
            unhealthy_after += 1
            continue

        post = list_prop.verify(identity_key=identity_key)
        if post["healthy"] and sweep_left <= 0:
            logger.info(f"{label}: repaired")
        else:
            unhealthy_after += 1

    if spans or sweep_spans:
        try:
            _report_side_rows_without_meta(actor_id, config, set(list_names))
        except Exception as e:  # folds DbError: counted as error, exit 1
            logger.error(f"actor={actor_id}: side rows could not be listed: {e}")
            errored += 1

    return checked, unhealthy_after, errored


def _report_side_rows_without_meta(
    actor_id: str, config: Any, list_names: set[str]
) -> dict[str, int]:
    """Side-partition rows (``list:{name}-$<kind>-...``) named for a list
    that has no meta row: reported, never removed. A later version's row
    kind under a deleted list, or residue a recreated list would adopt.
    One keys-only prefix read of the actor's side partition (every body
    byte on DynamoDB). Returns ``{list_name: rows}``."""
    from actingweb.property_list import get_property
    from actingweb.property_list_span import aux_partition

    rows = get_property(config).get_prefix(
        actor_id=aux_partition(actor_id), prefix="list:", keys_only=True
    )
    found: dict[str, int] = {}
    for name in rows or {}:
        if "-$" not in name:
            continue
        list_name = name[len("list:") :].split("-$", 1)[0]
        if list_name not in list_names:
            found[list_name] = found.get(list_name, 0) + 1
    for list_name, count in sorted(found.items()):
        line = (
            f"actor={actor_id} list={list_name}: {count} side-partition row(s) "
            "named for a list with no meta row -- kept; a list created under "
            "this name would read them as its own"
        )
        print(line)
        logger.warning(line)
    return found


def _attribute_targets(
    actor_id: str, config: Any, buckets: tuple[str, ...], limiter: RateLimiter
) -> list[tuple[str, Any, str | None]]:
    """``(label, make list, bucket)`` for each attribute list of the actor's
    ``remote:{peer}`` buckets and of ``buckets``. Each enumeration read is
    paced by ``limiter``."""
    from actingweb.attribute_list import ListAttribute
    from actingweb.attribute_list_store import AttributeListStore
    from actingweb.db import get_trust_list
    from actingweb.remote_storage import get_remote_bucket

    limiter.wait()
    trusts = get_trust_list(config).fetch(actor_id, strict=True) or []
    names = [
        get_remote_bucket(str(t.get("peerid")), validate=False)
        for t in trusts
        if t.get("peerid")
    ]
    targets: list[tuple[str, Any, str | None]] = []
    for bucket in dict.fromkeys([*names, *buckets]):
        store = AttributeListStore(actor_id=actor_id, bucket=bucket, config=config)
        for name in store._skip_scan(on_read=limiter.wait):  # noqa: SLF001
            targets.append(
                (
                    f"actor={actor_id} bucket={bucket!r} list={name!r}",
                    lambda b=bucket, n=name: ListAttribute(actor_id, b, n, config),
                    bucket,
                )
            )
    return targets


def _settle_attribute_layout(
    list_attr: Any, label: str, bucket: str, repair: bool, delete_damaged: bool
) -> str:
    """The layout half of an attribute list's check: ``"v2"`` (verify it),
    ``"done"`` (an old-layout list in a dry run: reported, nothing to
    verify yet), ``"unhealthy"`` or ``"error"``."""
    from actingweb.attribute_list import OLD_LAYOUT
    from actingweb.list_core import ListCorruptionError, ListLayoutConflictError

    try:
        old = list_attr.storage_format() == OLD_LAYOUT
        if old and not repair:
            logger.info(
                f"{label}: in the pre-4.0 attribute layout -- converted on "
                f"its first change, or by --repair"
            )
            return "done"
        if repair:
            if list_attr.convert():
                logger.info(f"{label}: converted from the pre-4.0 layout")
        return "v2"
    except ListLayoutConflictError:
        why = "rows of both layouts (a pre-4.0 writer beside a converted list)"
    except ListCorruptionError:
        why = "damaged in the pre-4.0 layout (a hole or a wrong length)"
    except Exception as e:  # folds DbError: counted as error, exit 1
        logger.error(f"{label}: layout check failed: {e}")
        return "error"
    if not (repair and delete_damaged):
        logger.warning(
            f"{label}: UNHEALTHY: {why}"
            + (
                " -- --repair --delete-damaged-replicas deletes it so the "
                "peer's next baseline rebuilds it"
                if bucket.startswith("remote:")
                else " -- resolve manually (nothing rebuilds a list here)"
            )
        )
        return "unhealthy"
    if not bucket.startswith("remote:"):
        logger.warning(
            f"{label}: UNHEALTHY: {why} -- not deleted: "
            f"--delete-damaged-replicas applies to remote: buckets only"
        )
        return "unhealthy"
    try:
        list_attr.delete()
    except Exception as e:  # folds DbError: counted as error, exit 1
        logger.error(f"{label}: delete failed: {e}")
        return "error"
    owed = _owe_replica_rebuild(list_attr, bucket)
    logger.warning(
        f"{label}: {why} -- deleted; "
        + (
            f"a rebuild is owed for {owed} subscription(s) to the peer"
            if owed
            else "no subscription to the peer stores it now"
        )
    )
    return "done"


def _owe_replica_rebuild(list_attr: Any, bucket: str) -> int:
    """Mark a rebuild owed for each subscription to the replica's peer whose
    baseline carries the list (the whole ``properties`` target, or that
    list), so the next callback or sync replaces the deleted list (a next
    ``append`` alone would recreate a partial one). None such: nothing
    subscribes to the list any more. Returns how many were marked; a fault
    is logged."""
    from types import SimpleNamespace

    from actingweb.callback_processor import CallbackProcessor
    from actingweb.db import get_subscription_list

    peer_id = bucket[len("remote:") :]
    actor_id = list_attr.actor_id
    config = list_attr.config
    try:
        rows = get_subscription_list(config).fetch(actor_id, strict=True) or []
        processor = CallbackProcessor(
            actor=SimpleNamespace(id=actor_id, config=config)  # type: ignore[arg-type]
        )
        marked = 0
        for row in rows:
            # Only a subscription whose baseline carries the list: one to the
            # whole properties target, or to that list. Another one's rebuild
            # would find the list not carried and delete it again.
            if (
                isinstance(row, dict)
                and row.get("peerid") == peer_id
                and row.get("callback")
                and row.get("target") == "properties"
                and not row.get("resource")
                and (row.get("subtarget") or "") in ("", list_attr.name)
            ):
                if processor.settle_rebuild(
                    peer_id,
                    str(row.get("subscriptionid") or ""),
                    rebuilt=False,
                    lists=[list_attr.name],
                ):
                    marked += 1
                else:
                    logger.warning(
                        f"Marking the rebuild of {peer_id}:"
                        f"{row.get('subscriptionid')} lost every compare-and-swap"
                    )
        return marked
    except Exception as e:  # folds DbError: the list is deleted; logged
        logger.error(f"Marking the rebuild of {bucket} faulted: {e}")
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Sweep all actors' property lists (and, with --attributes, "
            "attribute lists) for index corruption."
        )
    )
    parser.add_argument(
        "--repair",
        action="store_true",
        help="invoke compact() on unhealthy lists (default: dry-run report only)",
    )
    parser.add_argument(
        "--repair-reverted",
        action="store_true",
        help=(
            "with --repair, also compact a v1 list that is damaged AND carries "
            "rows of the v2 format. That combination is a REVERTED MIGRATION, "
            "not an ordinary hole: the items are probably intact in the v2 "
            "rows. Compacting does not delete them -- it makes the list report "
            "HEALTHY while they become unreferenced, so the warning that they "
            "matter disappears and the NEXT clear()/delete()/migrate re-run "
            "sweeps them for real. Pass this only after extracting those rows, "
            "or after deciding to abandon them"
        ),
    )
    parser.add_argument(
        "--spans",
        action="store_true",
        help=(
            "also enumerate each v2 list's spanned-item body rows and report "
            "span_body_rows, orphan_span_gens and broken_spans. Reads every "
            "body byte on DynamoDB"
        ),
    )
    parser.add_argument(
        "--sweep-spans",
        action="store_true",
        help=(
            "with --repair, run sweep_span_orphans() on every v2 list with "
            "orphan or broken spans or malformed heads (no rebalance): remove "
            "orphan body generations older "
            "than an hour and heads whose bodies are missing (the remedy a "
            "409 for a broken span names). Implies --spans"
        ),
    )
    parser.add_argument(
        "--rps",
        type=float,
        default=10.0,
        help="max lists checked per second (default 10; 0 = unlimited)",
    )
    parser.add_argument(
        "--identity-key",
        default=None,
        help=(
            "field name identifying an item (e.g. 'id'). Duplicate "
            "detection defaults to comparing raw stored bytes, which STOPS "
            "finding a duplicate once either copy is edited -- pass this if "
            "your items have an identifying field"
        ),
    )
    parser.add_argument(
        "--attributes",
        action="store_true",
        help=(
            "also sweep each actor's attribute lists: the remote:{peer} "
            "buckets of its trusted peers, plus any --bucket. A list still in "
            "the pre-4.0 attribute layout is reported (dry run) or converted "
            "(--repair)"
        ),
    )
    parser.add_argument(
        "--bucket",
        action="append",
        default=[],
        help="with --attributes, an attribute bucket to sweep too (repeatable)",
    )
    parser.add_argument(
        "--delete-damaged-replicas",
        action="store_true",
        help=(
            "with --repair --attributes: delete a list in a remote: bucket "
            "that is damaged or in both layouts, so the peer's next baseline "
            "rebuilds it. Refused for any other bucket"
        ),
    )
    parser.add_argument(
        "--checkpoint-file",
        default=".verify_property_lists.checkpoint.json",
        help="resume state file (default .verify_property_lists.checkpoint.json)",
    )
    args = parser.parse_args(argv)
    if args.delete_damaged_replicas and not (args.repair and args.attributes):
        parser.error("--delete-damaged-replicas needs --repair and --attributes")
    if args.bucket and not args.attributes:
        parser.error("--bucket needs --attributes")
    if args.repair_reverted and args.attributes:
        logger.info("--repair-reverted applies to property lists only")

    from actingweb.config import Config
    from actingweb.db import get_actor_list

    refused = preflight("actingweb-verify-property-lists", writing=args.repair)
    if refused is not None:
        return refused
    config = Config()
    logger.info(f"Mode: {'REPAIR' if args.repair else 'dry-run'}; rps={args.rps}")

    # Streamed: memory does not grow with the fleet. Eventually consistent
    # (only ids are used; each actor's lists are read afterwards), resumed
    # from the per-actor checkpoint.
    rows = iter(get_actor_list(config).iter_rows())
    actors_read = 0

    try:
        checkpoint = Checkpoint(
            args.checkpoint_file if args.repair else None,
            mode="attributes" if args.attributes else "properties",
        )
    except CheckpointModeMismatch as e:
        logger.error(str(e))
        return 2
    limiter = RateLimiter(args.rps)

    total_checked = 0
    total_unhealthy = 0
    total_errored = 0
    newer_lists: list[str] = []
    actors_swept = 0

    while True:
        try:
            actor = next(rows)
        except StopIteration:
            break
        except DbError as e:  # folds DbError: exit 2, the sweep stops here
            if not actors_read:
                logger.error(f"The actor list could not be read; nothing scanned: {e}")
            else:
                logger.error(
                    f"The actor list could not be read past {actors_read} "
                    f"actor(s); the sweep stopped there: {e}. Re-run"
                    + (" to resume from the checkpoint." if args.repair else ".")
                )
            return 2
        actors_read += 1
        actor_id = actor.get("id") if isinstance(actor, dict) else None
        if not actor_id or checkpoint.is_done(actor_id):
            continue
        newer_before = len(newer_lists)
        checked, unhealthy, errored = sweep_actor(
            actor_id,
            config,
            args.repair,
            limiter,
            args.identity_key,
            repair_reverted=args.repair_reverted,
            spans=args.spans,
            sweep_spans=args.sweep_spans,
            attributes=args.attributes,
            buckets=tuple(args.bucket),
            delete_damaged_replicas=args.delete_damaged_replicas,
            newer=newer_lists,
        )
        total_checked += checked
        total_unhealthy += unhealthy
        total_errored += errored
        actors_swept += 1
        # Only checkpoint an actor left fully healthy. Marking a
        # still-unhealthy or errored actor done would let the next --repair
        # run skip it and report clean over unrepaired corruption. Lists
        # that --repair deliberately never fixes (duplicate residue) keep
        # the actor out of the checkpoint until an operator resolves them,
        # which is the intended nag.
        if not errored and not unhealthy and len(newer_lists) == newer_before:
            checkpoint.mark_done(actor_id)

    if not actors_read:
        logger.info("No actors found")
        return 0

    logger.info(
        f"Summary: actors_swept={actors_swept} lists_checked={total_checked} "
        f"unhealthy_remaining={total_unhealthy} errors={total_errored}"
    )
    if not args.repair and total_unhealthy:
        logger.info(
            "Re-run with --repair to close holes/orphans (duplicate residue "
            "is never auto-repaired)."
        )
    # Gate on --repair, matching the sibling migrate script. A read-only
    # run has no business deleting the resume state of an interrupted
    # --repair: it did not create that file and cannot know the repair run
    # had finished with it.
    if (
        args.repair
        and total_unhealthy == 0
        and total_errored == 0
        and os.path.exists(args.checkpoint_file)
    ):
        os.unlink(args.checkpoint_file)

    if newer_lists:
        print(
            f"{len(newer_lists)} list(s) hold data a later library version "
            "stored; they were not checked or repaired. Run this command from "
            "that version."
        )
    if total_unhealthy or total_errored:
        return 1
    # Its own status: nothing is wrong, but this version could not judge.
    return 3 if newer_lists else 0


if __name__ == "__main__":
    sys.exit(main())
