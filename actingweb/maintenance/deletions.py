"""Find and finish actor deletions that stopped part-way: ``actingweb-deletions``.

An actor's wipe (``DELETE /<id>``, a replacement at adoption, a sign-in that
finished a stalled one) is many writes behind a deletion tombstone, and the
actor row goes last. A wipe that stalled (a backend fault, a crashed process)
leaves a live row under a tombstone. The next ``DELETE`` or sign-in finishes
it; this command finds the ones nobody comes back for.

Subcommands (dry run unless ``--apply``):

``report [ACTOR_ID]``
    Tombstones whose actor row still exists, each as ``stalled`` (finish it
    with ``resume``), ``in progress`` (a finisher holds its lease right now)
    or ``legacy, review`` (a tombstone with no recorded reason, written before
    resumable deletion: a stalled ``DELETE``, or a live actor whose create
    failed to clear it; ``resume`` it or ``clear`` it). Also tombstones whose
    row is gone but whose wipe never recorded its end (``unfinished``: client
    index rows may remain). Exit 0 when nothing is stalled, legacy or
    unfinished, 1 otherwise, 2 when the tombstone store cannot be read.
    A deferred deletion (4.2, ``with_deferred_deletion()``) whose begin is
    complete is ``waiting`` for the application's worker, printed with its
    ``begun_at``; it does not make the exit 1 unless ``--max-wait SECONDS``
    is given and it has waited longer. One whose begin is not complete is
    ``stalled``.
``resume [ACTOR_ID] [--apply]``
    Finish the stalled and unfinished ones (a legacy one only when named).
    A deferred deletion, waiting or stalled, is skipped unless its id is
    named: the application's worker finishes it (with its ``before_wipe``);
    named, it is wiped here without hooks. Skipped ones do not make the
    exit 1.
    Fires **no** application hooks: the finished actor ids are printed as
    their own list, so the application's ``actor_deleted_complete`` cleanup
    can be run for them. Peers are notified as each tombstone recorded
    (``--no-notify-peers`` turns it off for all). With ``--apply`` on
    PostgreSQL it also purges expired rows from the tombstone and
    email-verification index buckets, which nothing else purges (DynamoDB
    reaps them with its native TTL). Dry run: exit 1 when there is work.
``clear ACTOR_ID [--apply]``
    Remove the tombstone of a live actor the operator judges stray (confirmed
    with a strict read). Refused for a closed account (its creator parked)
    and for a deferred deletion's marker.

Run it with the same environment as the application (``DATABASE_BACKEND``,
the database prefix, credentials, ``INDEXED_PROPERTIES``), and pass
``--no-unique-creator`` when the application runs without
``with_unique_creator()``: the creators record of a finished actor is released
only under the setting the application uses. ``force_email_prop_as_creator``
is always off here, so loading an actor to wipe it never renames its creator.

Cost: one read of the tombstone bucket (every tombstone of the retention
window; on PostgreSQL also expired ones until purged) and, per unfinished
tombstone, one point read of the tombstone (which skips an expired one) and
one actor-row read; ``resume`` adds a full wipe per stalled actor, and per
unfinished one the same two reads again just before its clean-up (an id
created again since the scan is left alone).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from dataclasses import dataclass, field
from typing import Any

from actingweb.db.exceptions import DbError, DeletionInProgress
from actingweb.maintenance._common import preflight

logger = logging.getLogger(__name__)

PROG = "actingweb-deletions"

STALLED = "stalled"
# A deferred deletion whose begin is complete (4.2): the application's worker
# finishes it.
WAITING = "waiting"
IN_PROGRESS = "in progress"
LEGACY = "legacy, review"
UNFINISHED = "unfinished"
# Not a scan state: what resume found when an unfinished deletion's id was
# created again before its clean-up.
IN_USE_AGAIN = "in use again"


class StoreUnavailable(Exception):
    """The tombstone store or the actor table could not be read."""


class ChangedSinceScan(Exception):
    """An unfinished deletion was no longer unfinished when ``resume`` came
    to it (its id created again, another finisher at work): left alone.
    ``state`` is what it is now, ``None`` when nothing is left to finish."""

    def __init__(self, actor_id: str, state: str | None) -> None:
        super().__init__(actor_id, state)
        self.actor_id = actor_id
        self.state = state


@dataclass
class Finding:
    actor_id: str
    state: str
    reason: str | None
    deleted_at: str | None
    data: dict[str, Any] = field(default_factory=dict)


def make_config(args: argparse.Namespace) -> Any:
    """The deployment's config: its backend, its uniqueness setting."""
    from actingweb.config import Config

    return Config(
        database=os.getenv("DATABASE_BACKEND", "dynamodb"),
        unique_creator=bool(args.unique_creator),
        force_email_prop_as_creator=False,
    )


def scan(config: Any, only: str | None = None) -> list[Finding]:
    """Every tombstone that is not a finished wipe, classified."""
    from actingweb import deletion
    from actingweb.constants import DELETED_ACTORS_BUCKET, DELETED_ACTORS_STORE
    from actingweb.db import get_actor, get_attribute

    try:
        if only:
            _, data = deletion.read_tombstone(only, config)
            rows: dict[str, Any] = {only: {"data": data}} if data is not None else {}
        else:
            rows = (
                get_attribute(config).get_bucket(
                    actor_id=DELETED_ACTORS_STORE,
                    bucket=DELETED_ACTORS_BUCKET,
                    strict=True,
                )
                or {}
            )
    except DbError as e:  # folds DbError: reported, exit 2
        raise StoreUnavailable(f"cannot read the deletion tombstones: {e}") from e
    findings: list[Finding] = []
    actors = get_actor(config)
    for actor_id in sorted(rows):
        raw = rows[actor_id].get("data") if isinstance(rows[actor_id], dict) else None
        data = dict(raw) if isinstance(raw, dict) else {}
        finished = bool(data.get("finished_at"))
        if finished and not only:
            continue  # a finished wipe (reading its row would cost one per row)
        try:
            if not only:
                # The bucket listing returns expired rows (both backends);
                # the point read hides them as every other path does, so an
                # expired legacy tombstone is not reported for ever. An
                # unfinished deferred marker carries no TTL (4.2): with many
                # waiting deletions the second read is skipped.
                if not (
                    data.get("deferred")
                    and deletion.is_resumable(data)
                    and not finished
                ):
                    _, fresh = deletion.read_tombstone(actor_id, config)
                    if fresh is None:
                        continue
                    data = fresh
                    finished = bool(data.get("finished_at"))
            row = actors.get(actor_id=actor_id)
        except DbError as e:  # folds DbError: reported, exit 2
            raise StoreUnavailable(f"cannot read actor {actor_id}: {e}") from e
        resumable = deletion.is_resumable(data)
        if not row:
            if resumable and not finished:
                findings.append(
                    Finding(
                        actor_id,
                        # Row gone under a live lease: a finisher is between
                        # its row delete and its finish mark; leave it be.
                        IN_PROGRESS
                        if deletion.lease_remaining(data) > 0
                        else UNFINISHED,
                        data.get("reason"),
                        data.get("deleted_at"),
                        data,
                    )
                )
            continue  # a pre-resumable tombstone of a finished wipe (it has a TTL)
        if not resumable or finished:
            # A finished wipe whose actor row is live again (an id re-created
            # without its tombstone cleared) needs review like a legacy one.
            state = LEGACY
        elif deletion.lease_remaining(data) > 0:
            state = IN_PROGRESS
        elif data.get("deferred") and data.get("begin_complete"):
            state = WAITING
        else:
            state = STALLED
        findings.append(
            Finding(actor_id, state, data.get("reason"), data.get("deleted_at"), data)
        )
    return findings


def _print(findings: list[Finding]) -> None:
    if not findings:
        print("No unfinished deletions.")
        return
    for f in findings:
        begun = f.data.get("begun_at")
        print(
            f"{f.actor_id}\t{f.state}\treason={f.reason or '-'}\t"
            f"deleted_at={f.deleted_at or '-'}"
            + (f"\tbegun_at={begun}" if f.data.get("deferred") else "")
        )


def _waited(finding: Finding) -> float | None:
    """Seconds since a deferred deletion began; None when unknown."""
    from actingweb import deletion

    begun = deletion._parse_time(finding.data.get("begun_at"))  # pyright: ignore[reportPrivateUsage]
    if begun is None:
        return None
    return (deletion._now() - begun).total_seconds()  # pyright: ignore[reportPrivateUsage]


def cmd_report(args: argparse.Namespace) -> int:
    findings = scan(make_config(args), args.actor_id)
    _print(findings)
    max_wait = getattr(args, "max_wait", None)
    overdue = [
        f
        for f in findings
        if f.state == WAITING
        and max_wait is not None
        and (_waited(f) is None or (_waited(f) or 0) > max_wait)
    ]
    for f in overdue:
        print(f"{f.actor_id}: waiting longer than {max_wait:g} s")
    if overdue:
        return 1
    return 1 if any(f.state not in (IN_PROGRESS, WAITING) for f in findings) else 0


def _finish_one(config: Any, finding: Finding, notify_peers: bool) -> None:
    from actingweb import actor as actor_module
    from actingweb import deletion
    from actingweb.deletion_finish import finish_deletion

    if finding.state == UNFINISHED:
        # The row is gone; what can remain is the client index rows the
        # tombstone recorded, and what a peer's subscription created after
        # the last wipe left (rows, diffs) or a faulted wipe left
        # (suspensions). Remove them by actor id and record the end.
        #
        # Classified afresh first: a create under this id since the scan
        # clears the tombstone and brings the row back, and wiping by actor
        # id would then remove a live actor's subscriptions and clients.
        # The clean-up then works from what it read now (the client ids of
        # the tombstone that stands now, not of one a create and a second
        # delete replaced since the scan).
        try:
            now = scan(config, finding.actor_id)
            if not now:
                from actingweb.db import get_actor

                live = get_actor(config).get(actor_id=finding.actor_id)
                raise ChangedSinceScan(finding.actor_id, IN_USE_AGAIN if live else None)
        except StoreUnavailable as e:
            raise DbError("deletion re-read", finding.actor_id) from e
        if now[0].state != UNFINISHED:
            raise ChangedSinceScan(finding.actor_id, now[0].state)
        finding = now[0]
        # What can remain with the row gone, removed by actor id (the same
        # core finish_deletion uses, 4.2): subscription rows and diffs a
        # peer created after the last wipe, suspensions a faulted wipe left,
        # the client index rows the tombstone recorded and the version
        # history. A fault leaves the deletion unfinished for the next run.
        from actingweb.deletion_finish import finish_row_gone

        finish_row_gone(finding.actor_id, config, finding.data)
        deletion.mark_finished(finding.actor_id, config, None)
        _confirm_finished(config, finding.actor_id, own_lease=None)
        return
    if finding.data.get("deferred"):
        # Named (4.2): wiped here, without the application's hooks or its
        # before_wipe, through the same core as finish_deletion.
        from actingweb.deletion_finish import finish_by_id

        leases_d: list[str] = []
        finish_by_id(
            finding.actor_id,
            config=config,
            hooks=None,
            origin="operator",
            notify_peers=notify_peers,
            on_lease=leases_d.append,
        )
        _confirm_finished(
            config, finding.actor_id, own_lease=leases_d[-1] if leases_d else None
        )
        return
    target = actor_module.Actor(
        actor_id=finding.actor_id, config=config
    )  # closed: internal
    if not target.id:
        raise DbError("actor read", finding.actor_id)
    leases: list[str] = []
    if (
        finish_deletion(
            target,
            config=config,
            hooks=None,
            origin="operator",
            notify_peers=notify_peers,
            on_lease=leases.append,
        )
        is None
    ):
        raise DbError("actor row delete", finding.actor_id)
    _confirm_finished(
        config, finding.actor_id, own_lease=leases[-1] if leases else None
    )


def _confirm_finished(config: Any, actor_id: str, *, own_lease: str | None) -> None:
    """Raise unless the tombstone records the finish. ``mark_finished``
    folds a fault (the row is gone either way), and "finished" must not be
    printed for a tombstone the next report lists again. A live lease that
    is not ``own_lease`` (this run's, after ``finish_deletion``; None in the
    unfinished branch, which holds none) is another finisher's, which marks
    the end itself: in progress, not a failure. A live lease of this run's
    own means its mark faulted."""
    from actingweb import deletion

    _, data = deletion.read_tombstone(actor_id, config)
    if data is not None and not data.get("finished_at"):
        remaining = deletion.lease_remaining(data)
        if remaining > 0 and (own_lease is None or data.get("lease_id") != own_lease):
            # Another finisher took the lease and finishes it: in progress,
            # not a failure.
            raise DeletionInProgress(actor_id, remaining)
        raise DbError("tombstone not marked finished", actor_id)


def cmd_resume(args: argparse.Namespace) -> int:
    config = make_config(args)
    findings = scan(config, args.actor_id)
    # A deferred deletion is the application's worker's to finish (4.2),
    # unless the operator names it.
    deferred = [
        f
        for f in findings
        if f.data.get("deferred")
        and f.state in (STALLED, WAITING)
        and not args.actor_id
    ]
    todo = [
        f
        for f in findings
        if f not in deferred
        and (
            f.state in (STALLED, UNFINISHED, WAITING)
            or (f.state == LEGACY and args.actor_id)
        )
    ]
    for f in deferred:
        how = (
            "the application completes its begin through `complete_stalled_deletions`"
            if f.state == STALLED
            else "the application's worker finishes it through `finish_deletion`"
        )
        print(
            f"skipping {f.actor_id} ({f.state}; deferred: {how}; name the id "
            "to wipe it without hooks)"
        )
    if not args.apply:
        for f in todo:
            print(f"would finish {f.actor_id} ({f.state})")
        for f in findings:
            if f not in todo and f not in deferred:
                print(f"skipping {f.actor_id} ({f.state})")
        print(f"Dry run: would finish {len(todo)}. Re-run with --apply.")
        return 1 if todo else 0
    finished: list[str] = []
    failed = 0
    for f in todo:
        try:
            _finish_one(config, f, notify_peers=not args.no_notify_peers)
        except DeletionInProgress as e:
            print(f"{f.actor_id}: in progress, skipped (retry in {e.retry_after} s)")
            failed += 1
            continue
        except ChangedSinceScan as e:
            if e.state is None:
                print(f"{f.actor_id}: nothing left to finish, skipped")
            elif e.state == IN_USE_AGAIN:
                # Nothing for this command to do: the tombstone (and the
                # client ids it recorded) went with the create.
                print(
                    f"{f.actor_id}: id in use again, skipped; what the old "
                    "deletion left (client index rows, subscriptions a peer "
                    "created after its last wipe) was not removed"
                )
            else:
                print(
                    f"{f.actor_id}: now {e.state}, skipped "
                    f"(run: {PROG} report {f.actor_id})"
                )
                failed += 1
            continue
        except DbError as e:  # folds DbError: reported per actor, exit 1
            print(f"{f.actor_id}: failed: {e}")
            failed += 1
            continue
        finished.append(f.actor_id)
        print(f"{f.actor_id}: finished")
    if config.database == "postgresql":
        _purge_expired(config)
    if finished:
        print(
            "Finished (no application hooks ran; run your actor_deleted_complete "
            "cleanup for these):"
        )
        for actor_id in finished:
            print(actor_id)
    remaining = [
        f
        for f in findings
        if f not in todo and f not in deferred and f.state != IN_PROGRESS
    ]
    return 1 if failed or remaining else 0


def _purge_expired(config: Any) -> None:
    from actingweb.constants import (
        DELETED_ACTORS_BUCKET,
        EMAIL_VERIFY_TOKEN_INDEX_BUCKET,
    )
    from actingweb.db import get_attribute

    try:
        purged = get_attribute(config).delete_expired(
            buckets=[DELETED_ACTORS_BUCKET, EMAIL_VERIFY_TOKEN_INDEX_BUCKET]
        )
        print(f"Purged {purged} expired tombstone and verification-index rows.")
    except Exception as e:  # folds DbError: purge after resumes; next run retries
        print(f"Could not purge expired rows: {e}")


def cmd_clear(args: argparse.Namespace) -> int:
    from actingweb import deletion

    config = make_config(args)
    findings = scan(config, args.actor_id)
    if findings and findings[0].data.get("deferred"):
        print(
            f"{args.actor_id}: a deferred deletion ({findings[0].state}); not "
            "cleared: its account is closed or about to be, and the "
            "application's worker finishes it"
        )
        return 1
    if _is_parked_row(config, args.actor_id):
        print(
            f"{args.actor_id}: a closed account (its creator is parked); not "
            "cleared: finish its deletion instead"
        )
        return 1
    if not findings:
        print(f"{args.actor_id}: no tombstone on a live actor; nothing to clear")
        return 0
    if not args.apply:
        print(f"would clear the tombstone of {args.actor_id} ({findings[0].state})")
        return 1
    try:
        deletion.clear_actor_tombstone(args.actor_id, config, strict=True)
    except DbError as e:  # folds DbError: reported, exit 1
        print(f"{args.actor_id}: failed: {e}")
        return 1
    print(f"{args.actor_id}: tombstone cleared")
    return 0


def _is_parked_row(config: Any, actor_id: str) -> bool:
    from actingweb.db import get_actor
    from actingweb.db.creator_rules import is_parked

    try:
        row = get_actor(config).get(actor_id=actor_id)
    except DbError as e:  # folds DbError: reported, exit 2
        raise StoreUnavailable(f"cannot read actor {actor_id}: {e}") from e
    return row is not None and is_parked(row.get("creator"))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG, description=(__doc__ or "").strip().split("\n\n")[0]
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--no-unique-creator",
            dest="unique_creator",
            action="store_false",
            help="the application runs without with_unique_creator()",
        )

    rep = sub.add_parser("report", help="list unfinished deletions")
    rep.add_argument("actor_id", nargs="?", default=None)
    rep.add_argument(
        "--max-wait",
        type=float,
        default=None,
        metavar="SECONDS",
        help="exit 1 when a deferred deletion has waited longer than this",
    )
    common(rep)

    res = sub.add_parser("resume", help="finish stalled deletions")
    res.add_argument("actor_id", nargs="?", default=None)
    res.add_argument("--apply", action="store_true", help="write (default: dry run)")
    res.add_argument(
        "--no-notify-peers",
        action="store_true",
        help="send no peer a DELETE, whatever the tombstones recorded",
    )
    common(res)

    clr = sub.add_parser("clear", help="remove a stray tombstone from a live actor")
    clr.add_argument("actor_id")
    clr.add_argument("--apply", action="store_true", help="write (default: dry run)")
    common(clr)
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    args = _build_parser().parse_args(argv)
    refused = preflight(PROG, writing=bool(getattr(args, "apply", False)))
    if refused is not None:
        return refused
    handlers = {"report": cmd_report, "resume": cmd_resume, "clear": cmd_clear}
    try:
        return handlers[args.command](args)
    except StoreUnavailable as e:
        print(f"{PROG}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
