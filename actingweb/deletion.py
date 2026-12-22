"""Deletion tombstones: positive, durable evidence that an actor is gone.

Why this exists
---------------

``Actor.delete()`` removes the actor row **last**, after wiping properties,
subscriptions, trusts and attribute buckets. For the whole of that wipe the
actor still resolves, so a consumer's "is this actor still there?" check answers
*yes* while the actor's data is being erased underneath it. Existence checks
fail **open** exactly in the window where they matter.

That window is entered deliberately by the documented pattern. The
``actor_deleted`` hook is where an application cancels an external subscription,
and cancelling triggers an asynchronous provider webhook that arrives straight
back into the window — and writes rows for an actor that no longer exists.

Checking existence harder is not the fix, because ``get_by_id()`` returns
``None`` for "deleted" *and* for "the read failed". A guard that skips work on
``None`` also skips it on a throttle, silently. For a paid-subscription webhook
that means the customer paid and never got access.

The design
----------

A tombstone inverts the polarity of the check. It is *positive* evidence,
written **before** the wipe begins and outliving it by
:data:`~actingweb.constants.DELETION_TOMBSTONE_TTL`, and reads answer with three
values rather than two:

- :attr:`DeletionStatus.DELETED` — confirmed gone. Suppress the write.
- :attr:`DeletionStatus.NOT_DELETED` — confirmed no tombstone. Proceed.
- :attr:`DeletionStatus.UNKNOWN` — the store could not be read. Proceed.

``UNKNOWN`` resolving to "proceed" is the whole point: the worst case is one
orphan row, which an operator sweep can find, whereas the reverse costs a paying
customer their access with nothing logged. A guard keyed on absence has no such
safe direction available, which is why it cannot be written correctly.

Usage::

    from actingweb.interface import ActorInterface, DeletionStatus

    if ActorInterface.get_deletion_status(actor_id, config) == DeletionStatus.DELETED:
        return  # late provider callback for a deleted account

The read is a single strongly-consistent point read (one DynamoDB ``GetItem`` /
one indexed PostgreSQL ``SELECT``), so it is cheap enough for a webhook path.

Storage lives under :data:`~actingweb.constants.DELETED_ACTORS_STORE`, an id
that is never itself an actor — a marker inside the deleted actor's own bucket
would be destroyed by the very wipe it is meant to describe.
"""

from __future__ import annotations

import datetime
import logging
import math
import secrets
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from .constants import (
    DELETED_ACTORS_BUCKET,
    DELETED_ACTORS_STORE,
    DELETION_BEGIN_TAIL_RETRY,
    DELETION_LEASE,
    DELETION_TOMBSTONE_TTL,
)
from .db import get_attribute
from .db.exceptions import DbError, DeletionInProgress

if TYPE_CHECKING:
    from .config import Config

logger = logging.getLogger(__name__)

__all__ = [
    "DeletionStatus",
    "mark_actor_deleted",
    "clear_actor_tombstone",
    "get_deletion_status",
    "read_tombstone",
    "is_resumable",
    "lease_remaining",
    "DeletionState",
    "DeletionRecord",
    "read_record",
]


class DeletionStatus(StrEnum):
    """Tri-state answer to "has this actor been deleted?".

    A ``StrEnum`` so it logs and serialises as its value.
    """

    DELETED = "deleted"
    """A tombstone was found: the actor has been deleted."""

    NOT_DELETED = "not_deleted"
    """The tombstone store was read and holds no tombstone for this actor."""

    UNKNOWN = "unknown"
    """The tombstone store could not be read. Treat as "proceed", not "deleted"."""


def mark_actor_deleted(
    actor_id: str | None,
    config: Config | None,
    ttl_seconds: int | None = None,
    *,
    reason: str | None = None,
    notify_peers: bool = True,
    hook_kwargs: dict[str, Any] | None = None,
    client_ids: list[str] | None = None,
    hook_fired: bool = False,
) -> bool:
    """Write a deletion tombstone for ``actor_id``.

    Without ``reason`` this is the plain tombstone earlier releases wrote,
    with the retention TTL. With ``reason`` it is a resumable tombstone
    (:mod:`actingweb.deletion_finish`): it records why it was written
    (``deleted`` or ``replaced_at_adoption``), whether the wipe notifies
    peers, the ``actor_deleted`` kwargs, the actor's OAuth2 client ids and
    whether ``actor_deleted`` has run, and it carries **no** TTL until the
    wipe is confirmed finished (:func:`mark_finished`), so a stalled wipe
    never ages out of ``actingweb-deletions report``.

    Failure is logged at ERROR but not raised: a user asking to delete their
    account must not be blocked by the bookkeeping. The ERROR matters because a
    missing tombstone reopens the race for that actor. A backend fault
    (``DbError``) is the exception: it is raised, before anything is removed.

    Args:
        actor_id: The actor being deleted.
        config: ActingWeb configuration.
        ttl_seconds: Override the default retention (plain tombstones only,
            unless given explicitly).
        reason: Why the actor is deleted; makes the tombstone resumable.
        notify_peers: Whether the wipe sends peers a DELETE.
        hook_kwargs: The kwargs ``actor_deleted`` is fired with.
        client_ids: The actor's OAuth2 client ids, read before any bucket
            goes, so a resumed wipe can still remove their index rows.
        hook_fired: Whether ``actor_deleted`` has already run.

    Returns:
        True if the tombstone was written.
    """
    if not actor_id or not config:
        return False
    data: dict[str, Any] = {
        "actor_id": actor_id,
        "deleted_at": _now().isoformat(),
    }
    if reason is not None:
        data.update(
            {
                "reason": reason,
                "notify_peers": bool(notify_peers),
                "hook_kwargs": dict(hook_kwargs or {}),
                "client_ids": sorted(set(client_ids or [])),
                "hook_fired": bool(hook_fired),
            }
        )
    if ttl_seconds is None and reason is None:
        ttl_seconds = DELETION_TOMBSTONE_TTL
    try:
        db = get_attribute(config)
        return bool(
            db.set_attr(
                actor_id=DELETED_ACTORS_STORE,
                bucket=DELETED_ACTORS_BUCKET,
                name=actor_id,
                data=data,
                ttl_seconds=ttl_seconds,
            )
        )
    except DbError:
        raise
    except Exception as e:
        logger.error(
            f"Failed to write deletion tombstone for actor {actor_id}: {e}. "
            "Deletion will proceed, but late writes for this actor cannot be "
            "suppressed by a tombstone check."
        )
        return False


def clear_actor_tombstone(
    actor_id: str | None, config: Config | None, *, strict: bool = False
) -> bool:
    """Remove any tombstone for ``actor_id``.

    Called on actor creation. Actor ids are normally generated and never reused,
    but ``Actor.create(actor_id=...)`` accepts a caller-supplied id; without
    this, re-creating such an id would leave it permanently reported as
    ``DELETED`` and every write for the live actor suppressed.

    ``strict=True`` (a caller-supplied id) confirms the removal with a
    strict read and raises ``DbError`` on a fault or when the tombstone is
    still there, so the create can fail instead of leaving a live actor
    tombstoned.

    Args:
        actor_id: The actor being created.
        config: ActingWeb configuration.
        strict: Confirm the removal; raise instead of folding a fault.

    Returns:
        True if the delete was issued (including when there was nothing there).
    """
    if not actor_id or not config:
        return False
    if strict:
        db = get_attribute(config)
        db.delete_attr(
            actor_id=DELETED_ACTORS_STORE,
            bucket=DELETED_ACTORS_BUCKET,
            name=actor_id,
        )
        if (
            db.get_attr_strict(
                actor_id=DELETED_ACTORS_STORE,
                bucket=DELETED_ACTORS_BUCKET,
                name=actor_id,
            )
            is not None
        ):
            raise DbError("deletion tombstone clear", actor_id)
        return True
    try:
        db = get_attribute(config)
        return bool(
            db.delete_attr(
                actor_id=DELETED_ACTORS_STORE,
                bucket=DELETED_ACTORS_BUCKET,
                name=actor_id,
            )
        )
    except Exception as e:  # folds DbError: non-strict clear only (a generated id, which no tombstone can name); strict=True raises
        logger.error(f"Failed to clear deletion tombstone for actor {actor_id}: {e}")
        return False


def read_tombstone(
    actor_id: str | None, config: Config | None
) -> tuple[DeletionStatus, dict[str, Any] | None]:
    """The deletion status and the tombstone's data, from one strict read.

    Expired rows are hidden by ``get_attr_strict`` on both backends.

    Raises:
        DbError: when the tombstone store cannot be read. Callers that fail
            closed (a sign-in, ``DELETE``, the MCP bridge) let it propagate;
            :func:`get_deletion_status` folds it into ``UNKNOWN``.
    """
    if not actor_id or not config:
        raise DbError("actor deletion status", actor_id)
    db = get_attribute(config)
    row: dict[str, Any] | None = db.get_attr_strict(
        actor_id=DELETED_ACTORS_STORE,
        bucket=DELETED_ACTORS_BUCKET,
        name=actor_id,
    )
    if not row:
        return DeletionStatus.NOT_DELETED, None
    data = row.get("data")
    return DeletionStatus.DELETED, dict(data) if isinstance(data, dict) else {}


def get_deletion_status(actor_id: str | None, config: Config | None) -> DeletionStatus:
    """Whether ``actor_id`` has been deleted, or whether that is unknowable.

    One strongly-consistent point read. See the module docstring for why the
    third state exists and why callers should treat it as "proceed".

    Args:
        actor_id: The actor to check.
        config: ActingWeb configuration.

    Returns:
        :class:`DeletionStatus`. ``UNKNOWN`` when the store is unreachable —
        never as a stand-in for "not deleted".
    """
    if not actor_id or not config:
        return DeletionStatus.UNKNOWN
    try:
        status, _ = read_tombstone(actor_id, config)
    except Exception as e:  # folds DbError: UNKNOWN by design; callers proceed or fail closed (see module docstring)
        logger.error(
            f"Could not read deletion tombstone for actor {actor_id}: {e}. "
            "Reporting UNKNOWN; callers must not read this as 'not deleted'."
        )
        return DeletionStatus.UNKNOWN
    return status


def is_resumable(data: dict[str, Any] | None) -> bool:
    """Whether a tombstone records why it was written (a ``reason``).

    A tombstone without one was written by a release before resumable
    deletion, or by a caller of :func:`mark_actor_deleted` without
    ``reason``; a sign-in leaves a vouched actor carrying one untouched.
    """
    return bool(data) and isinstance(data, dict) and bool(data.get("reason"))


def lease_remaining(
    data: dict[str, Any] | None, now: datetime.datetime | None = None
) -> int:
    """Whole seconds left on a tombstone's lease, 0 when there is none."""
    if not data:
        return 0
    until = _parse_time(data.get("claimed_until"))
    if until is None:
        return 0
    left = (until - (now or _now())).total_seconds()
    return max(0, math.ceil(left))


def retry_hint(
    data: dict[str, Any] | None, now: datetime.datetime | None = None
) -> int:
    """The seconds a caller refused by the claim on ``data`` should wait:
    the lease's remainder, or at most ``DELETION_BEGIN_TAIL_RETRY`` while a
    deferred begin past its token sweep holds it (only
    ``actor_deletion_begun`` and the completion write are left)."""
    remaining = lease_remaining(data, now)
    if (
        remaining > 0
        and data
        and data.get("deferred")
        and data.get("swept")
        and not data.get("begin_complete")
    ):
        return min(remaining, DELETION_BEGIN_TAIL_RETRY)
    return remaining


def update_tombstone(
    actor_id: str,
    config: Config,
    current: dict[str, Any],
    changes: dict[str, Any],
    *,
    ttl_seconds: int | None = None,
    clear_ttl: bool = False,
) -> dict[str, Any] | None:
    """Change fields of a tombstone, conditioned on it holding ``current``.

    ``clear_ttl`` removes the row's TTL in the same write: a tombstone that
    becomes resumable must not expire before its wipe is confirmed.

    Returns the new data, or None when another writer changed the row first
    (the caller re-reads). The conditional write answers False on a fault as
    well as on a lost condition, so a False is followed by a strict read:
    a row that already holds the new data counts as written (an SDK retry
    that landed), a fault raises ``DbError``.
    """
    new = {**current, **changes}
    db = get_attribute(config)
    # Only when asked for, so a backend written before the keyword existed
    # fails only the legacy rewrite that needs it, not every deletion.
    extra: dict[str, Any] = {"clear_ttl": True} if clear_ttl else {}
    if db.conditional_update_attr(
        actor_id=DELETED_ACTORS_STORE,
        bucket=DELETED_ACTORS_BUCKET,
        name=actor_id,
        old_data=current,
        new_data=new,
        ttl_seconds=ttl_seconds,
        **extra,
    ):
        return new
    _, now_data = read_tombstone(actor_id, config)
    if now_data == new:
        return new
    return None


def claim_lease(
    actor_id: str,
    config: Config,
    data: dict[str, Any],
    *,
    now: datetime.datetime | None = None,
) -> dict[str, Any]:
    """Take the tombstone's lease for one finisher; return the new data.

    Raises:
        DeletionInProgress: another finisher holds a live lease, or took it
            between the read and this write.
        DbError: on a fault.
    """
    moment = now or _now()
    remaining = retry_hint(data, moment)
    if remaining > 0:
        raise DeletionInProgress(actor_id, remaining)
    claimed = update_tombstone(
        actor_id,
        config,
        data,
        {
            "claimed_until": (
                moment + datetime.timedelta(seconds=DELETION_LEASE)
            ).isoformat(),
            "lease_id": secrets.token_hex(8),
        },
    )
    if claimed is None:
        _, latest = read_tombstone(actor_id, config)
        raise DeletionInProgress(actor_id, retry_hint(latest, moment) or DELETION_LEASE)
    return claimed


def create_leased_tombstone(
    actor_id: str,
    config: Config,
    *,
    reason: str,
    notify_peers: bool,
    hook_kwargs: dict[str, Any],
    client_ids: list[str],
    now: datetime.datetime | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Write a resumable tombstone holding this finisher's lease, only if none
    exists; return its data.

    One conditional create, so two first finishers at once (two ``DELETE``
    requests) cannot both run: the loser meets the winner's lease. ``extra``
    adds fields to the first write (4.2: a deferred deletion's ``deferred``
    and ``begun_at``); a field of its own wins over the defaults. When
    another finisher wrote first, its tombstone is claimed as it is and
    ``extra`` is not applied.

    Raises:
        DeletionInProgress: another finisher wrote the tombstone first and
            holds its lease.
        DbError: on a fault.
    """
    moment = now or _now()
    data: dict[str, Any] = {
        "actor_id": actor_id,
        "deleted_at": moment.isoformat(),
        "reason": reason,
        "notify_peers": bool(notify_peers),
        "hook_kwargs": dict(hook_kwargs),
        "client_ids": sorted(set(client_ids)),
        "hook_fired": False,
        "claimed_until": (
            moment + datetime.timedelta(seconds=DELETION_LEASE)
        ).isoformat(),
        "lease_id": secrets.token_hex(8),
        **(extra or {}),
    }
    db = get_attribute(config)
    if db.create_attr_if_absent(
        actor_id=DELETED_ACTORS_STORE,
        bucket=DELETED_ACTORS_BUCKET,
        name=actor_id,
        data=data,
    ):
        return data
    _, existing = read_tombstone(actor_id, config)
    if existing is None:
        raise DbError("deletion tombstone write", actor_id)
    return claim_lease(actor_id, config, existing, now=moment)


def release_lease(actor_id: str, config: Config, data: dict[str, Any]) -> None:
    """Give a lease back after a failed attempt (best effort, logged).

    The row is read afresh (``Actor.delete``'s re-stamp changes it under the
    lease), and released only while it still holds this finisher's lease.
    """
    lease_id = data.get("lease_id")
    try:
        for _ in range(3):
            _, current = read_tombstone(actor_id, config)
            if current is None or not lease_id or current.get("lease_id") != lease_id:
                return
            if (
                update_tombstone(
                    actor_id,
                    config,
                    current,
                    {"claimed_until": None, "lease_id": None},
                )
                is not None
            ):
                return
    except Exception as e:  # folds DbError: best-effort release; the lease lapses on its own after DELETION_LEASE
        logger.warning(
            f"Could not release the deletion lease for actor {actor_id}: {e}; "
            f"it lapses within {DELETION_LEASE} s"
        )


def restamp(actor_id: str | None, config: Config | None, notify_peers: bool) -> bool:
    """``Actor.delete``'s own tombstone write; return the ``notify_peers`` to use.

    The deliberate second write: it moves ``deleted_at`` to the start of the
    wipe so late-write suppression runs from the wipe, not from before a
    possibly long ``actor_deleted`` hook. It changes ``deleted_at`` only and
    never what the first write recorded (``reason``, ``notify_peers``, the
    hook kwargs, the client ids, ``hook_fired``, and a deferred deletion's
    ``begun_at``, 4.2), so a stalled replacement stays a replacement. With no tombstone (a programmatic ``Actor.delete()``,
    which fires no hooks) it writes a resumable one with ``hook_fired=True``.

    Returns:
        ``notify_peers and`` what the tombstone recorded: a re-call of
        ``Actor.delete()`` cannot notify the peers of a replacement victim.
    """
    if not actor_id or not config:
        return notify_peers
    _, data = read_tombstone(actor_id, config)
    if data is None:
        mark_actor_deleted(
            actor_id,
            config,
            reason="deleted",
            notify_peers=notify_peers,
            hook_fired=True,
        )
        return notify_peers
    recorded = data.get("notify_peers")
    effective = notify_peers and (recorded is not False)
    for _ in range(2):
        changed = update_tombstone(
            actor_id,
            config,
            data,
            {"deleted_at": _now().isoformat()},
            ttl_seconds=None if is_resumable(data) else DELETION_TOMBSTONE_TTL,
        )
        if changed is not None:
            return effective
        _, data = read_tombstone(actor_id, config)
        if data is None:
            break
        recorded = data.get("notify_peers")
        effective = notify_peers and (recorded is not False)
    logger.warning(
        f"Deletion tombstone for actor {actor_id} changed under the re-stamp; "
        "deleted_at was left as the first write set it"
    )
    return effective


def lease_fields(now: datetime.datetime | None = None) -> dict[str, Any]:
    """A renewed lease's ``claimed_until`` (the ``lease_id`` is kept)."""
    moment = now or _now()
    return {
        "claimed_until": (
            moment + datetime.timedelta(seconds=DELETION_LEASE)
        ).isoformat()
    }


def renew_lease(actor_id: str, config: Config, lease_id: str | None) -> None:
    """Renew the lease ``lease_id`` holds, on the row read afresh (the
    re-stamp changes it under the finisher).

    Raises:
        DeletionInProgress: the lease is no longer this finisher's (it lapsed
            and another took it over): stop, the other one carries on.
        DbError: on a store fault.
    """
    for _ in range(3):
        _, current = read_tombstone(actor_id, config)
        if current is None or not lease_id or current.get("lease_id") != lease_id:
            raise DeletionInProgress(actor_id, max(1, lease_remaining(current)))
        if update_tombstone(actor_id, config, current, lease_fields()) is not None:
            return
    raise DeletionInProgress(actor_id, 1)


def mark_finished(actor_id: str, config: Config, data: dict[str, Any] | None) -> bool:
    """Record a confirmed wipe and start the retention TTL; return whether
    this finisher announces it (``actor_deleted_complete``). The write also
    drops a deferred deletion's ``releasing`` (4.2): a finished marker
    keeps no email.

    Until this runs a resumable tombstone has no TTL. The row is read
    afresh (``Actor.delete``'s re-stamp changed it). When it no longer holds
    this finisher's lease (``data``'s ``lease_id``), another finisher took a
    lapsed lease and finishes too; this one does not announce, so the
    completion is announced once. A fault is logged and answers True: the
    actor row is already gone, and the tombstone stays (it suppresses late
    writes, which is its job) without a TTL.
    """
    lease_id = (data or {}).get("lease_id")
    try:
        for _ in range(3):
            _, current = read_tombstone(actor_id, config)
            if current is None:
                return True
            if lease_id and current.get("lease_id") not in (lease_id, None):
                return False
            if not lease_id and lease_remaining(current) > 0:
                # No lease of our own (a programmatic delete, the operator
                # command) and a finisher holds a live one: it marks the
                # finish and announces it itself.
                return False
            if current.get("finished_at"):
                return False
            if (
                update_tombstone(
                    actor_id,
                    config,
                    current,
                    {
                        "finished_at": _now().isoformat(),
                        "claimed_until": None,
                        "lease_id": None,
                        "releasing": None,
                    },
                    ttl_seconds=DELETION_TOMBSTONE_TTL,
                )
                is not None
            ):
                return True
        return False
    except Exception as e:  # folds DbError: bookkeeping after the actor row is gone; a raise would fail a finished deletion
        logger.error(
            f"Deletion of actor {actor_id} finished, but its tombstone could not "
            f"be marked finished: {e}"
        )
        return True


def finish_unleased(actor_id: str, config: Config) -> None:
    """``mark_finished`` for a wipe no finisher holds: a programmatic
    ``Actor.delete()`` (``ActorInterface.delete()``, ``Actor.create``'s
    ``delete=True``) whose row removal is confirmed. A tombstone under a live
    lease belongs to a finisher, which marks it itself and announces once;
    it is left alone. Faults are folded and logged, as in ``mark_finished``.
    """
    try:
        _, current = read_tombstone(actor_id, config)
    except Exception as e:  # folds DbError: bookkeeping after the actor row is gone
        logger.error(
            f"Deletion of actor {actor_id} finished, but its tombstone could not "
            f"be read to mark it finished: {e}"
        )
        return
    if current is None or current.get("finished_at") or lease_remaining(current):
        return
    mark_finished(actor_id, config, None)


class DeletionState(StrEnum):
    """Where an account's deletion stands (4.2), defined by its row."""

    LIVE = "live"
    """The row is live and no deletion of it is under way."""

    PENDING = "pending"
    """Its data is still to be removed: begun (its creator parked) or a wipe
    that stopped part-way, with no finisher at work."""

    IN_PROGRESS = "in_progress"
    """As ``PENDING``, with a finisher (a begin or a finish) holding the
    claim now; ``lease_seconds`` says for how much longer."""

    GONE = "gone"
    """The row is gone. ``finished_at`` is None while a finish is owed."""

    UNKNOWN = "unknown"
    """The marker or the row could not be read."""


@dataclass(frozen=True)
class DeletionRecord:
    """What a deletion's marker and the account row say, for in-process
    use (4.2): it carries no reason and no hook kwargs, and must not be
    served to a caller that is not authenticated for the account."""

    state: DeletionState
    row_exists: bool | None
    """None when unknown."""
    deferred: bool
    begin_complete: bool
    begun_at: datetime.datetime | None
    finished_at: datetime.datetime | None
    """None with ``GONE``: a finish is still owed, or no marker is left
    (expired 30 days after the finish, or the id never had one; then
    ``deferred`` is false too)."""
    lease_seconds: int
    """A live claim's remainder in whole seconds; 0 when none."""


def read_record(actor_id: str | None, config: Config | None) -> DeletionRecord:
    """The :class:`DeletionRecord` of ``actor_id``: one strict read of the
    marker and one of the actor row. A fault answers ``UNKNOWN``.

    Row gone: ``GONE``, whatever the marker. Row parked, or live with an
    unfinished resumable marker: ``PENDING``, or ``IN_PROGRESS`` under a
    live claim. Row live otherwise (no marker, a reason-less one, or a
    finished one an earlier account of the same id left): ``LIVE``.
    """
    from .db import get_actor
    from .db.creator_rules import is_parked

    if not actor_id or not config:
        return _unknown()
    try:
        _, data = read_tombstone(actor_id, config)
        row = get_actor(config).get(actor_id=actor_id)
    except Exception as e:  # folds DbError: UNKNOWN by design
        logger.error(f"Could not read the deletion record of actor {actor_id}: {e}")
        return _unknown()
    data = data or {}
    unfinished = is_resumable(data) and not data.get("finished_at")
    finished_at = _parse_time(data.get("finished_at"))
    if row is None:
        return DeletionRecord(
            state=DeletionState.GONE,
            row_exists=False,
            deferred=bool(data.get("deferred")),
            begin_complete=bool(data.get("begin_complete")),
            begun_at=_parse_time(data.get("begun_at")),
            finished_at=None if unfinished else finished_at,
            lease_seconds=lease_remaining(data) if unfinished else 0,
        )
    if not (is_parked(row.get("creator")) or unfinished):
        return DeletionRecord(
            state=DeletionState.LIVE,
            row_exists=True,
            deferred=False,
            begin_complete=False,
            begun_at=None,
            finished_at=None,
            lease_seconds=0,
        )
    lease = lease_remaining(data) if unfinished else 0
    return DeletionRecord(
        state=DeletionState.IN_PROGRESS if lease > 0 else DeletionState.PENDING,
        row_exists=True,
        deferred=bool(data.get("deferred")) or not unfinished,
        begin_complete=bool(data.get("begin_complete")),
        begun_at=_parse_time(data.get("begun_at")) if unfinished else None,
        finished_at=None,
        lease_seconds=lease,
    )


def _unknown() -> DeletionRecord:
    return DeletionRecord(
        state=DeletionState.UNKNOWN,
        row_exists=None,
        deferred=False,
        begin_complete=False,
        begun_at=None,
        finished_at=None,
        lease_seconds=0,
    )


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _parse_time(value: Any) -> datetime.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.UTC)
    return parsed
