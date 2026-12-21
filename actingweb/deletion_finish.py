"""One finisher for an actor's deletion wipe, resumable from its tombstone.

Every path that wipes an actor goes through :func:`finish_deletion`: a
``DELETE /<id>`` (first or repeated), the replacement of an actor at adoption
and the factory-sibling sweep, a sign-in that meets a stalled wipe, and the
``actingweb-deletions`` operator command. A programmatic ``Actor.delete()``
stays a plain wipe with no hooks; calling it again is its resume.

The wipe has many writes and no transaction, so it can stop part-way. What
makes it resumable:

- **The tombstone says why.** The first write records the ``reason``,
  whether peers are notified, the ``actor_deleted`` kwargs, the actor's OAuth2
  client ids (their bucket goes with the wipe) and whether ``actor_deleted``
  has run. A resume uses what was recorded, so a replacement victim's peers,
  whose URLs a squatter chose, are never sent a DELETE, and ``actor_deleted``
  runs at least once per registered hook, again only after a ``DbError``.
- **One finisher at a time.** A finisher takes the tombstone's lease
  (:data:`~actingweb.constants.DELETION_LEASE`); another one that meets a
  live lease raises :class:`~actingweb.db.exceptions.DeletionInProgress`
  (503 with ``Retry-After``). A lease that lapsed is taken over.
- **Every step is idempotent, the row goes last**, and the tombstone gets its
  retention TTL only once the row delete is confirmed, so a stalled wipe stays
  visible to ``actingweb-deletions report``.

A **deferred** deletion (4.2, ``with_deferred_deletion()``) is split in two.
:func:`begin` asks ``actor_delete_requested``, writes the marker with
``deferred: true``, runs ``actor_deleted``, parks the creator (the account
refuses every caller and its address is free), sweeps the tokens, runs
``actor_deletion_begun`` and records the begin complete; it wipes nothing.
:func:`finish_by_id` completes what begin left, sweeps again, runs the
application's ``before_wipe``, wipes and records the finish. The one-call
:func:`finish_deletion` never wipes a deferred, unfinished deletion: it
completes its begin and raises :class:`~actingweb.db.exceptions.DeletionDeferred`.
"""

from __future__ import annotations

import datetime
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from . import deletion, pacing
from .constants import DELETED_ACTORS_BUCKET, DELETION_LEASE
from .db.exceptions import (
    DbError,
    DeletionDeferred,
    DeletionInProgress,
    DeletionNotBegun,
)

if TYPE_CHECKING:
    from .actor import Actor
    from .config import Config
    from .interface.hooks import HookRegistry

logger = logging.getLogger(__name__)

__all__ = [
    "finish_deletion",
    "begin",
    "finish_by_id",
    "REASON_DELETED",
    "REASON_REPLACED",
]

REASON_DELETED = "deleted"
REASON_REPLACED = "replaced_at_adoption"

# The fields a deferred deletion adds to the marker (4.2); a new deletion on
# an old marker resets them.
DEFERRED_RESET: dict[str, Any] = {
    "deferred": None,
    "begun_at": None,
    "swept": None,
    "releasing": None,
    "parked": None,
    "begin_complete": None,
}

# The caller's progress hook of finish_by_id is called at most this often
# (seconds); the lease keeper runs on every report.
PROGRESS_INTERVAL = 1.0


def finish_deletion(
    actor: Actor,
    *,
    config: Config,
    hooks: HookRegistry | None,
    origin: str,
    reason: str = REASON_DELETED,
    notify_peers: bool = True,
    hook_kwargs: dict[str, Any] | None = None,
    spa_revoked: bool = False,
    fire_complete: bool = True,
    pre_reads: tuple[Any, Any] | None = None,
    client_ids: list[str] | None = None,
    on_lease: Callable[[str], None] | None = None,
) -> int | None:
    """Start or resume the wipe of ``actor``; the tokens revoked when its row is gone.

    Args:
        actor: The actor to wipe (loaded; its row may already be gone on a
            resume).
        config: ActingWeb configuration.
        hooks: Lifecycle hooks; ``None`` fires none (the operator command).
        origin: Who finishes it (``delete``, ``sign_in``, ``replacement``,
            ``sweep``, ``operator``), for the logs. With ``delete`` and no
            resumable, unfinished tombstone the application's
            ``actor_delete_requested`` hooks are asked first (4.2).
        reason: Recorded on a first write; a resume keeps the recorded one.
        notify_peers: Recorded on a first write; a resume uses
            ``notify_peers and`` the recorded value.
        hook_kwargs: The ``actor_deleted`` kwargs, recorded on a first write.
        spa_revoked: The caller already revoked the actor's SPA tokens (a
            replacement revokes them for the victim and its siblings in one
            pass).
        fire_complete: Fire ``actor_deleted_complete`` when the row is gone.
        pre_reads: The ``(Trusts, Subscriptions)`` wrappers the caller already
            fetched strictly; read here otherwise.
        client_ids: Client ids the caller already read (merged with the
            ones read here and the ones a tombstone recorded).
        on_lease: Called with this finisher's lease id once it holds the
            lease, so a caller can tell its own lease from another
            finisher's afterwards (the operator command).

    Returns:
        The number of tokens revoked when the actor row is gone (0 is a
        success); None when the backend did not confirm the row removal
        (the tombstone stays; the next finisher resumes).

    Raises:
        DeletionRefused: ``origin="delete"`` and an ``actor_delete_requested``
            hook refused; nothing was written.
        DeletionDeferred: the tombstone is a deferred deletion that is not
            finished: its begin was completed, nothing was wiped (the
            application's ``finish_deletion`` wipes it).
        DeletionInProgress: another finisher holds the tombstone's lease.
        DbError: on a fault, before anything is removed when it is a read,
            or part-way, in which case the tombstone records what a resume
            needs.
    """
    actor_id = actor.id or ""
    if not actor_id:
        raise DbError("actor deletion without an id")
    _, data = deletion.read_tombstone(actor_id, config)
    if (
        origin == "delete"
        and not _resumable_unfinished(data)
        and not (_finished(data) and not _row_exists(actor_id, config))
    ):
        # The user asking now (4.2): the application may refuse, after the
        # strict reads and before anything is written. Not asked for a
        # finished deletion whose row is gone (a retry: done, below).
        if pre_reads is None:
            pre_reads = _pre_read(actor_id, config)
        if hooks is not None:
            hooks.decide_actor_delete_requested(_wrap(actor, config))
    if data is not None:
        data = deletion.claim_lease(actor_id, config, data)
        resumed = True
    else:
        resumed = False
    try:
        if _resumable_unfinished(data) and data and data.get("deferred"):
            # Never wiped here: the application's worker finishes it, with
            # its before_wipe. Its begin is completed (a sign-in or a
            # replacement then finds the address free).
            data = _complete_begin(actor, config, hooks, data, fire_begun=True)
            raise DeletionDeferred(actor_id)
        if data is not None and data.get("finished_at") and deletion.is_resumable(data):
            from .db import get_actor

            # Finished already. A finisher that loaded the actor before
            # another one removed its row (a DELETE retry, a sibling two
            # sign-ins sweep) finds the row gone: done, nothing to reset or
            # announce again, and nothing else read first (a fault there
            # would answer 503 for an actor that is gone). A live row is the
            # id re-created under the old tombstone, a new deletion (below).
            # A fault reading the row raises (the lease is released).
            if get_actor(config).get(actor_id=actor_id) is None:
                deletion.release_lease(actor_id, config, data)
                return 0
        if pre_reads is None:
            pre_reads = _pre_read(actor_id, config)
        client_ids_all = set(client_ids or [])
        client_ids_all.update(
            _client_ids_if_readable(config, actor_id, strict=not resumed)
        )
        if data is None:
            data = deletion.create_leased_tombstone(
                actor_id,
                config,
                reason=reason,
                notify_peers=notify_peers,
                hook_kwargs=hook_kwargs or {},
                client_ids=sorted(client_ids_all),
            )
        else:
            recorded = data.get("client_ids")
            if isinstance(recorded, list):
                client_ids_all.update(str(c) for c in recorded)
        if on_lease is not None and data.get("lease_id"):
            on_lease(str(data["lease_id"]))
        effective_peers = notify_peers and data.get("notify_peers") is not False
        if not deletion.is_resumable(data) or data.get("finished_at"):
            # A tombstone from before resumable deletion: whether
            # actor_deleted ran then is not knowable. A DELETE /<id> of the
            # live actor is the user asking now, so it fires (at least once
            # per hook, as documented: handlers are idempotent). Elsewhere
            # (the operator command) the common case is that it ran right
            # after the tombstone, and it is not fired again. Either way the
            # tombstone now records this deletion (reason, the peers choice,
            # the client ids), so a wipe that stalls again resumes as a
            # resumable one instead of coming back as "legacy, review". A
            # finished tombstone whose actor id is live again (re-created
            # without its tombstone cleared) is a new deletion too: its old
            # finish, hook flag, deferred fields and retention TTL do not
            # carry over.
            data = _update(
                actor_id,
                config,
                data,
                {
                    "reason": reason,
                    "notify_peers": bool(notify_peers),
                    "hook_kwargs": dict(hook_kwargs or {}),
                    "client_ids": sorted(client_ids_all),
                    "hook_fired": origin != "delete",
                    "finished_at": None,
                    **DEFERRED_RESET,
                },
                # Resumable now: it keeps no retention TTL until this wipe
                # is confirmed (a legacy row carried one).
                clear_ttl=True,
            )
        data = _fire_deleted(actor, config, hooks, data)
        # Renew the lease after the hook (which can be slow) and check it is
        # still ours: a finisher whose lease lapsed and was taken over stops
        # here (DeletionInProgress) instead of wiping beside the new one.
        data = _update(actor_id, config, data, deletion.lease_fields())
        # The keeper's clock starts at this renewal, not after the sweeps
        # below: a slow token or client sweep must count against the lease
        # (re-verification N6).
        keep_lease = _lease_keeper(actor_id, config, data)
        revoked = _sweep_tokens(
            actor_id,
            config,
            sorted(client_ids_all),
            # A resume whose actor row is already gone skips the bump: the
            # wipe below would not reach the bucket, and the new row would
            # be an orphan.
            bump=not resumed or _row_exists(actor_id, config),
            spa=not spa_revoked,
            keep=keep_lease,
        )
        gone = _wipe(actor, effective_peers, pre_reads, keep_lease)
    except BaseException:
        if data is not None:
            deletion.release_lease(actor_id, config, data)
        raise
    if not gone:
        logger.error(
            f"Deletion of actor {actor_id} ({origin}): the backend did not "
            "confirm the row removed; the next finisher resumes it"
        )
        deletion.release_lease(actor_id, config, data)
        return None
    _record_finish(actor_id, config, hooks, data, fire_complete=fire_complete)
    logger.info(
        f"Deletion of actor {actor_id} finished ({origin}"
        f"{', resumed' if resumed else ''})"
    )
    return revoked


def begin(
    actor: Actor,
    *,
    config: Config,
    hooks: HookRegistry | None,
    resume_only: bool = False,
) -> None:
    """Begin a deferred deletion of ``actor`` (4.2), or complete one begun.

    In order: the strict trust, subscription and client reads; the
    ``actor_delete_requested`` hooks (a refusal raises, nothing written);
    the marker, created with ``deferred: true`` and ``begun_at``;
    ``actor_deleted``; the park (the creator renamed to a parked value, the
    passphrase rotated, the address released); the token sweep;
    ``actor_deletion_begun``; then one write records the begin complete and
    releases the claim. Nothing is wiped.

    On a marked account (a resumable, unfinished marker, or a parked row) it
    completes the steps left, asks no ``actor_delete_requested`` hook and
    runs no hook a write records as run; a complete begin changes nothing.
    A step after the marker that faults is logged at ERROR and stops begin,
    the claim is released, and this returns normally: the deletion reads as
    stalled. A repeated begin, a finish or
    :func:`complete_stalled_begins` completes it; before the park a sign-in
    with the address does too, after it nothing that a caller sends reaches
    the account. When ``actor_deletion_begun`` raises, begin stays
    incomplete the same way and a repeated begin calls it again.

    Raises:
        DeletionRefused: an ``actor_delete_requested`` hook refused.
        DeletionInProgress: another finisher (a second begin, a finish)
            holds the marker's claim.
        DbError: a strict read or the marker's first write faulted; nothing
            is changed.
        Exception: what an ``actor_delete_requested`` hook raised that is no
            refusal; nothing is changed.

    ``resume_only`` (the stalled-begin sweep): only a deferred, unfinished
    marker whose begin is not complete is acted on, as the marker reads
    now; anything else (finished meanwhile, completed by another begin)
    changes nothing.
    """
    from .db import get_actor
    from .db.creator_rules import is_parked

    actor_id = actor.id or ""
    if not actor_id:
        raise DbError("actor deletion without an id")
    _, data = deletion.read_tombstone(actor_id, config)
    if resume_only and not (
        _resumable_unfinished(data)
        and (data or {}).get("deferred")
        and not (data or {}).get("begin_complete")
    ):
        return
    now = deletion._now().isoformat()
    if _resumable_unfinished(data):
        assert data is not None
        if data.get("deferred") and data.get("begin_complete"):
            # Complete: nothing to do while the row, read now (not the
            # caller's copy from before the park), is parked or gone.
            row = get_actor(config).get(actor_id=actor_id)
            if row is None or is_parked(row.get("creator")):
                return
        # A wipe begun before (a 4.1 stall, or with the setting off) is
        # deferred from now on: the application's worker finishes it.
        data = _claim_and_update(
            actor_id,
            config,
            data,
            {}
            if data.get("deferred")
            else {"deferred": True, "begun_at": data.get("begun_at") or now},
        )
    elif is_parked(actor.creator):
        # A parked row whose marker was lost or cleared: begun already.
        data = _leased_marker_for_parked(actor_id, config, data, now)
    else:
        _pre_read(actor_id, config)
        client_ids = _client_ids_if_readable(config, actor_id, strict=True)
        if hooks is not None:
            hooks.decide_actor_delete_requested(_wrap(actor, config))
        fields = {**DEFERRED_RESET, "deferred": True, "begun_at": now}
        if data is None:
            data = deletion.create_leased_tombstone(
                actor_id,
                config,
                reason=REASON_DELETED,
                notify_peers=True,
                hook_kwargs={},
                client_ids=client_ids,
                extra=fields,
            )
        else:
            # A marker left by an earlier, finished deletion of this id, or
            # one with no reason: a new deletion, every step again.
            data = _claim_and_update(
                actor_id,
                config,
                data,
                {
                    "reason": REASON_DELETED,
                    "notify_peers": True,
                    "hook_kwargs": {},
                    "client_ids": sorted(set(client_ids)),
                    "hook_fired": False,
                    "finished_at": None,
                    **fields,
                },
                clear_ttl=True,
            )
    step: list[str] = ["begin"]
    try:
        _complete_begin(actor, config, hooks, data, fire_begun=True, step=step)
    except DeletionInProgress as e:
        logger.warning(
            f"Deletion of actor {actor_id}: begin stopped at {step[-1]}: the "
            f"claim was taken over, or a write under it was not confirmed "
            f"({e})"
        )
        # A store fault reads as a lost condition too: give the claim back
        # while it is still this begin's (a no-op when it was taken).
        deletion.release_lease(actor_id, config, data)
    except DbError as e:  # folds DbError: begin answers success; it reads as stalled
        logger.error(
            f"Deletion of actor {actor_id}: begin stopped at {step[-1]} on a "
            f"store fault ({e}); begin_deletion, finish_deletion or "
            "complete_stalled_deletions completes it"
        )
        deletion.release_lease(actor_id, config, data)
    except BaseException:
        deletion.release_lease(actor_id, config, data)
        raise


def complete_stalled_begins(
    config: Config, hooks: HookRegistry | None, *, min_age_seconds: float
) -> list[str]:
    """Complete each deferred begin that stopped after its marker (4.2):
    the begin is not complete, no claim is held, the account row is there
    and it began at least ``min_age_seconds`` ago. Each one is begun again
    (no hook that can refuse is asked; ``actor_deletion_begun`` runs). The
    ids whose begin is complete afterwards are returned; one that faults
    again or is claimed meanwhile is logged and left for a later call.

    Raises:
        DbError: the markers could not be listed.
    """
    from .actor import Actor
    from .constants import DELETED_ACTORS_BUCKET, DELETED_ACTORS_STORE
    from .db import get_attribute

    rows = (
        get_attribute(config).get_bucket(
            actor_id=DELETED_ACTORS_STORE,
            bucket=DELETED_ACTORS_BUCKET,
            strict=True,
        )
        or {}
    )
    cutoff = deletion._now() - datetime.timedelta(seconds=min_age_seconds)
    completed: list[str] = []
    for actor_id in sorted(rows):
        raw = rows[actor_id].get("data") if isinstance(rows[actor_id], dict) else None
        data = raw if isinstance(raw, dict) else None
        if (
            data is None
            or not data.get("deferred")
            or data.get("begin_complete")
            or not _resumable_unfinished(data)
            or deletion.lease_remaining(data) > 0
        ):
            continue
        begun = deletion._parse_time(data.get("begun_at"))
        if begun is None or begun > cutoff:
            continue
        try:
            actor = Actor(actor_id, config=config)  # closed: internal
            if not actor.id:
                logger.warning(
                    f"Deletion of actor {actor_id}: its begin stopped and its "
                    "row is gone; finish_deletion or `actingweb-deletions "
                    "resume` removes what is left"
                )
                continue
            begin(actor, config=config, hooks=hooks, resume_only=True)
            _, after = deletion.read_tombstone(actor_id, config)
        except (DeletionInProgress, DbError) as e:  # folds DbError: a later call
            logger.warning(
                f"Deletion of actor {actor_id}: its stalled begin was not "
                f"completed ({e}); a later call tries again"
            )
            continue
        except Exception as e:
            # One account must not stop the sweep for every one after it.
            logger.error(
                f"Deletion of actor {actor_id}: completing its stalled begin "
                f"raised {type(e).__name__}: {e}; a later call tries again",
                exc_info=True,
            )
            continue
        if after and after.get("begin_complete"):
            completed.append(actor_id)
    if completed:
        logger.info(f"Completed {len(completed)} stalled deferred begin(s)")
    return completed


def finish_by_id(
    actor_id: str,
    *,
    config: Config,
    hooks: HookRegistry | None,
    progress: Callable[[], None] | None = None,
    before_wipe: Callable[[str], None] | None = None,
    origin: str = "finish",
    notify_peers: bool = True,
    on_lease: Callable[[str], None] | None = None,
) -> None:
    """Finish the deletion of ``actor_id`` (4.2): what begin left, the token
    sweep once more, ``before_wipe(actor_id)``, the wipe with the row last,
    the finish recorded and ``actor_deleted_complete``.

    A deletion that is not deferred (a 4.1 stall, one begun with the setting
    off) is finished without a park, as the one-call finisher resumes it. A
    row already gone has what remains removed by actor id (subscription
    rows, diffs, suspensions, the recorded clients, the version history).
    A finished deletion whose row is gone, and an id with neither a row nor
    a marker, return without a write.

    ``progress`` is called during the wipe, at most once a second: on
    DynamoDB inside the paced deletes and between attribute rows, on
    PostgreSQL between the wipe's steps. What it raises stops the wipe,
    releases the claim and reaches the caller as raised; a later finish
    continues. ``before_wipe`` runs under the claim once begin is complete
    and before anything is removed; what it raises does the same.

    Raises:
        DeletionNotBegun: the account is live and not being deleted.
        DeletionInProgress: another finisher holds the claim.
        DbError: a fault, also when the backend did not confirm the row
            removal; a later finish resumes.
    """
    from .actor import Actor
    from .db import get_actor
    from .db.creator_rules import is_parked

    _, data = deletion.read_tombstone(actor_id, config)
    row = get_actor(config).get(actor_id=actor_id)
    if row is None:
        if not _resumable_unfinished(data):
            return
        assert data is not None
        data = deletion.claim_lease(actor_id, config, data)
        try:
            if on_lease is not None and data.get("lease_id"):
                on_lease(str(data["lease_id"]))
            finish_row_gone(actor_id, config, data)
        except BaseException:
            deletion.release_lease(actor_id, config, data)
            raise
        _record_finish(actor_id, config, hooks, data, fire_complete=True)
        return
    parked = is_parked(row.get("creator"))
    if not parked and not _resumable_unfinished(data):
        raise DeletionNotBegun(actor_id)
    now = deletion._now().isoformat()
    if _resumable_unfinished(data):
        assert data is not None
        data = deletion.claim_lease(actor_id, config, data)
    else:
        data = _leased_marker_for_parked(actor_id, config, data, now)
    try:
        actor = Actor(actor_id, config=config)  # closed: internal
        if on_lease is not None and data.get("lease_id"):
            on_lease(str(data["lease_id"]))
        if not actor.id:
            raise DbError("actor read", actor_id)
        swept_now = False
        if data.get("deferred"):
            swept_now = not data.get("swept")
            data = _complete_begin(actor, config, hooks, data, fire_begun=False)
        else:
            data = _fire_deleted(actor, config, hooks, data)
        data = _update(actor_id, config, data, deletion.lease_fields())
        keep_lease = _lease_keeper(actor_id, config, data)
        if not swept_now:
            # Once more: what a refresh minted after begin's sweep goes too.
            recorded = data.get("client_ids")
            _sweep_tokens(
                actor_id,
                config,
                [str(c) for c in recorded] if isinstance(recorded, list) else [],
                bump=True,
                spa=True,
                keep=keep_lease,
            )
        if before_wipe is not None:
            before_wipe(actor_id)
            # The callback may have outlasted the claim: renewed, or stopped
            # here when another finisher took it meanwhile.
            deletion.renew_lease(actor_id, config, data.get("lease_id"))
        pre_reads = _pre_read(actor_id, config)
        effective_peers = notify_peers and data.get("notify_peers") is not False
        gone = _wipe(
            actor, effective_peers, pre_reads, _with_progress(keep_lease, progress)
        )
        if not gone:
            raise DbError("actor row delete", actor_id)
    except BaseException:
        deletion.release_lease(actor_id, config, data)
        raise
    _record_finish(actor_id, config, hooks, data, fire_complete=True)
    begun = deletion._parse_time(data.get("begun_at"))
    took = (
        f"{(deletion._now() - begun).total_seconds():.0f} s after it began"
        if begun is not None
        else "begun before 4.2"
    )
    logger.info(f"Deletion of actor {actor_id} finished ({origin}, {took})")


def finish_row_gone(actor_id: str, config: Config, data: dict[str, Any]) -> None:
    """What can remain of a deletion whose actor row is gone: what a peer's
    subscription created after the last wipe (rows, diffs), what a faulted
    wipe left (suspensions), the client index rows the marker recorded and
    the version history (a take that raced the delete). Removed by actor
    id; a fault raises ``DbError`` and leaves the deletion unfinished."""
    from .oauth2 import _delete_actor_clients
    from .subscription import (
        delete_actor_diffs_and_suspensions,
        delete_actor_subscription_rows,
    )
    from .versions import VersionStore

    delete_actor_subscription_rows(actor_id, config)
    delete_actor_diffs_and_suspensions(actor_id, config)
    ids = data.get("client_ids")
    _delete_actor_clients(
        config,
        actor_id,
        [str(c) for c in ids] if isinstance(ids, list) else [],
        actor_deleted=True,
    )
    VersionStore(actor_id, config).purge()


def _finished(data: dict[str, Any] | None) -> bool:
    return (
        bool(data)
        and deletion.is_resumable(data)
        and bool((data or {}).get("finished_at"))
    )


def _resumable_unfinished(data: dict[str, Any] | None) -> bool:
    return (
        bool(data)
        and deletion.is_resumable(data)
        and not (data or {}).get("finished_at")
    )


def _leased_marker_for_parked(
    actor_id: str, config: Config, data: dict[str, Any] | None, now: str
) -> dict[str, Any]:
    """A leased marker for a parked row with none (lost, or cleared before
    4.2's ``clear`` refused it) or with a finished one: begun, its hooks of
    begin taken as run."""
    fields = {
        **DEFERRED_RESET,
        "deferred": True,
        "parked": True,
        "begun_at": now,
    }
    if data is None:
        return deletion.create_leased_tombstone(
            actor_id,
            config,
            reason=REASON_DELETED,
            notify_peers=True,
            hook_kwargs={},
            client_ids=[],
            extra={**fields, "hook_fired": True},
        )
    return _claim_and_update(
        actor_id,
        config,
        data,
        {
            "reason": REASON_DELETED,
            "notify_peers": True,
            "hook_kwargs": {},
            "hook_fired": True,
            "finished_at": None,
            **fields,
        },
        clear_ttl=True,
    )


def _complete_begin(
    actor: Actor,
    config: Config,
    hooks: HookRegistry | None,
    data: dict[str, Any],
    *,
    fire_begun: bool,
    step: list[str] | None = None,
) -> dict[str, Any]:
    """The steps of a deferred begin the marker does not record as done,
    under the caller's claim: ``actor_deleted``, the park, the token sweep,
    then ``actor_deletion_begun`` (``fire_begun``; finish never fires it)
    and the begin recorded complete. With ``fire_begun`` the completion
    write also releases the claim. A fault raises."""
    actor_id = actor.id or ""
    trace = step if step is not None else []
    trace.append("actor_deleted")
    fired = not data.get("hook_fired")
    data = _fire_deleted(actor, config, hooks, data)
    if fired:
        # The application's hook can be slow: the claim is renewed after it.
        data = _update(actor_id, config, data, deletion.lease_fields())
    trace.append("park")
    data = _park(actor, config, data)
    if not data.get("swept"):
        trace.append("token sweep")
        recorded = data.get("client_ids")
        _sweep_tokens(
            actor_id,
            config,
            [str(c) for c in recorded] if isinstance(recorded, list) else [],
            bump=True,
            spa=True,
            keep=_lease_keeper(actor_id, config, data),
        )
        data = _update(
            actor_id,
            config,
            _under_lease(actor_id, config, data),
            {"swept": True, **deletion.lease_fields()},
        )
    if data.get("begin_complete"):
        if fire_begun:
            # A begin that met a complete one (it lost the marker create to
            # it, or repeated it): its claim goes back.
            deletion.release_lease(actor_id, config, data)
        return data
    if not fire_begun:
        return _update(actor_id, config, data, {"begin_complete": True})
    trace.append("actor_deletion_begun")
    if hooks is not None and not hooks.fire_actor_deletion_begun(_wrap(actor, config)):
        logger.error(
            f"Deletion of actor {actor_id}: an actor_deletion_begun hook failed; "
            "begin is not complete (begin_deletion or complete_stalled_deletions "
            "calls it again)"
        )
        deletion.release_lease(actor_id, config, data)
        return data
    trace.append("completion")
    return _update(
        actor_id,
        config,
        data,
        {"begin_complete": True, "claimed_until": None, "lease_id": None},
    )


def _park(actor: Actor, config: Config, data: dict[str, Any]) -> dict[str, Any]:
    """Park the account (4.2): ``releasing`` written first where a creators
    record will be released, the creator renamed and the passphrase
    rotated (:meth:`~actingweb.actor.Actor._park_creator`), then ``parked``
    written and ``releasing`` dropped. A row already parked has a record
    the marker still names released, whatever the marker says."""
    from .db.creator_rules import is_parked

    actor_id = actor.id or ""
    actor.actor = None
    actor.get(actor_id=actor_id)  # closed: internal
    if not actor.id:
        return data  # the row is gone: nothing to park
    if is_parked(actor.creator):
        releasing = data.get("releasing")
        if isinstance(releasing, str) and releasing:
            actor._release_creator_record(releasing)
        if data.get("parked") and not releasing:
            return data
        return _update(actor_id, config, data, {"parked": True, "releasing": None})
    old = actor.creator or ""
    if actor._creator_record_exists_for(old):
        data = _update(actor_id, config, data, {"releasing": old})
    actor._park_creator()
    return _update(actor_id, config, data, {"parked": True, "releasing": None})


def _fire_deleted(
    actor: Actor,
    config: Config,
    hooks: HookRegistry | None,
    data: dict[str, Any],
) -> dict[str, Any]:
    """``actor_deleted`` when the marker does not record it as run."""
    if hooks is None or data.get("hook_fired"):
        return data
    kwargs = data.get("hook_kwargs")
    _fire(
        hooks,
        "actor_deleted",
        actor,
        config,
        **(kwargs if isinstance(kwargs, dict) else {}),
    )
    return _update(actor.id or "", config, data, {"hook_fired": True})


def _sweep_tokens(
    actor_id: str,
    config: Config,
    client_ids: list[str],
    *,
    bump: bool,
    spa: bool,
    keep: Callable[[], None] | None,
) -> int:
    """The token sweep; the tokens revoked.

    Fenced by a generation bump: a refresh whose consume preceded the sweep
    mints after it, and its generation guard then deletes what it minted.
    The SPA sweep has no chain to mark (the MCP sweep marks each chain it
    reaches), so the generation is the fence. ``bump=False`` skips it (a
    resume whose row is gone: the wipe would not reach the bucket, and the
    new row would be an orphan)."""
    from . import session_generation
    from .oauth2 import _delete_actor_clients, _revoke_all_actor_tokens

    if bump:
        session_generation.bump(actor_id, config)
    revoked = _revoke_all_actor_tokens(config, actor_id, spa=spa)
    if keep is not None:
        keep()
    _delete_actor_clients(config, actor_id, sorted(client_ids), actor_deleted=True)
    if keep is not None:
        keep()  # a slow client sweep counts too (re-verification 3, V10)
    return revoked


def _wipe(
    actor: Actor,
    notify_peers: bool,
    pre_reads: tuple[Any, Any],
    keep: Callable[[], None],
) -> bool:
    """``Actor.delete`` with ``keep`` as its step callback and as the
    progress hook of its paced deletes and range reads: the property
    partition, list bodies and versions can each take longer than the
    lease."""
    with pacing.progress_hook(keep):
        return bool(
            actor.delete(
                notify_peers=notify_peers,
                _pre_reads=pre_reads,
                _between_steps=keep,
            )
        )


def _with_progress(
    keep: Callable[[], None], progress: Callable[[], None] | None
) -> Callable[[], None]:
    """The lease keeper, then the caller's ``progress`` at most once every
    :data:`PROGRESS_INTERVAL` seconds."""
    if progress is None:
        return keep
    last = [float("-inf")]

    def both() -> None:
        keep()
        moment = time.monotonic()
        if moment - last[0] >= PROGRESS_INTERVAL:
            last[0] = moment
            progress()

    return both


def _record_finish(
    actor_id: str,
    config: Config,
    hooks: HookRegistry | None,
    data: dict[str, Any],
    *,
    fire_complete: bool,
) -> None:
    """The finish recorded (``mark_finished``, which also drops
    ``releasing``), expired markers purged on PostgreSQL, and
    ``actor_deleted_complete`` when this finisher announces it."""
    announce = deletion.mark_finished(actor_id, config, data)
    if config.database == "postgresql" and data.get("deferred"):
        _purge_expired_markers(config)
    if fire_complete and hooks is not None and announce:
        kwargs = data.get("hook_kwargs")
        _fire(
            hooks,
            "actor_deleted_complete",
            None,
            config,
            actor_id=actor_id,
            **(kwargs if isinstance(kwargs, dict) else {}),
        )


def _purge_expired_markers(config: Config) -> None:
    """PostgreSQL has no native TTL: a finish removes deletion markers whose
    retention ended (4.2). A fault is logged; the next finish retries."""
    from .db import get_attribute

    try:
        get_attribute(config).delete_expired(buckets=[DELETED_ACTORS_BUCKET])
    except Exception as e:  # folds DbError: housekeeping after a finished deletion
        logger.warning(f"Could not purge expired deletion markers: {e}")


def _row_exists(actor_id: str, config: Config) -> bool:
    from .db import get_actor

    return get_actor(config).get(actor_id=actor_id) is not None


def _wrap(actor: Actor, config: Config) -> Any:
    from .interface.actor_interface import ActorInterface

    return ActorInterface(
        actor, service_registry=getattr(config, "service_registry", None)
    )


def _pre_read(actor_id: str, config: Config) -> tuple[Any, Any]:
    """Strict trust and subscription reads, before anything is written."""
    from . import subscription as subscription_module
    from . import trust as trust_module

    trusts = trust_module.Trusts(actor_id=actor_id, config=config)
    trusts.fetch()  # strict: raises DbError
    subs = subscription_module.Subscriptions(actor_id=actor_id, config=config)
    subs.fetch()  # strict: raises DbError
    return trusts, subs


def _client_ids_if_readable(
    config: Config, actor_id: str, *, strict: bool
) -> list[str]:
    """The actor's OAuth2 client ids. On a first attempt a fault raises (the
    ids must be recorded before any bucket goes); on a resume the bucket may
    already be gone, so the recorded ids are the source and a fault here is
    folded."""
    from .oauth2 import _actor_client_ids

    if strict:
        return _actor_client_ids(config, actor_id)
    try:
        return _actor_client_ids(config, actor_id)
    except DbError as e:  # folds DbError: resume; the tombstone's ids cover it
        logger.warning(
            f"Resuming deletion of actor {actor_id}: its client bucket could not "
            f"be read ({e}); using the client ids its tombstone recorded"
        )
        return []


def _lease_keeper(
    actor_id: str, config: Config, data: dict[str, Any] | None
) -> Callable[[], None]:
    """A callback ``Actor.delete`` runs before each peer-notifying step,
    and the progress hook of its paced deletes and range reads
    (``actingweb.pacing``), so it is called often and returns at once when
    nothing is due: it
    renews this finisher's lease once a third of it has passed, so a wipe
    whose peer DELETEs are slow (each up to the proxy timeout) does not
    outlive the lease and get a second finisher beside it. A lease another
    finisher took over raises ``DeletionInProgress``, which stops this one."""
    lease_id = (data or {}).get("lease_id")
    last = [time.monotonic()]

    def keep() -> None:
        if time.monotonic() - last[0] < DELETION_LEASE / 3:
            return
        deletion.renew_lease(actor_id, config, lease_id)
        last[0] = time.monotonic()

    return keep


def _claim_and_update(
    actor_id: str,
    config: Config,
    data: dict[str, Any],
    changes: dict[str, Any],
    *,
    clear_ttl: bool = False,
) -> dict[str, Any]:
    """Claim the marker and write ``changes`` under the claim; a fault in
    that write gives the claim back before it raises."""
    data = deletion.claim_lease(actor_id, config, data)
    if not changes and not clear_ttl:
        return data
    try:
        return _update(actor_id, config, data, changes, clear_ttl=clear_ttl)
    except BaseException:
        deletion.release_lease(actor_id, config, data)
        raise


def _under_lease(actor_id: str, config: Config, data: dict[str, Any]) -> dict[str, Any]:
    """The marker read afresh after a step whose keeper may have renewed the
    claim; ``DeletionInProgress`` when it is no longer this one's."""
    _, fresh = deletion.read_tombstone(actor_id, config)
    if fresh is None or fresh.get("lease_id") != data.get("lease_id"):
        raise DeletionInProgress(actor_id, max(1, deletion.lease_remaining(fresh)))
    return fresh


def _update(
    actor_id: str,
    config: Config,
    data: dict[str, Any],
    changes: dict[str, Any],
    *,
    clear_ttl: bool = False,
) -> dict[str, Any]:
    """Change the tombstone under the lease this finisher holds."""
    changed = deletion.update_tombstone(
        actor_id, config, data, changes, clear_ttl=clear_ttl
    )
    if changed is None:
        # Someone took the lease from under us (ours lapsed): stop, the
        # other finisher carries on.
        raise DeletionInProgress(actor_id, 1)
    return changed


def _fire(
    hooks: HookRegistry,
    event: str,
    actor: Actor | None,
    config: Config,
    **kwargs: Any,
) -> None:
    from .oauth2 import _fire_lifecycle

    _fire_lifecycle(hooks, event, actor, config, **kwargs)
