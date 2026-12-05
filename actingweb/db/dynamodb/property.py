# mypy: disable-error-code="override"
import logging
import os
import random
import time
from typing import Any

from pynamodb.attributes import UnicodeAttribute
from pynamodb.constants import PAY_PER_REQUEST_BILLING_MODE
from pynamodb.exceptions import (
    DeleteError,
    DoesNotExist,
    PutError,
    PynamoDBConnectionError,
    UpdateError,
)
from pynamodb.models import Model

from actingweb import pacing
from actingweb.db.dynamodb._ensure import ensure_table
from actingweb.db.exceptions import DbError

logger = logging.getLogger(__name__)


"""
    DbProperty handles all db operations for a property
    AWS DynamoDB is used as a backend.
"""

_BATCH_DELETE_PAGE = 25  # BatchWriteItem's limit
_PAUSE_FIRST = 0.1
_PAUSE_MAX = 2.0
#: The service codes that mean "slower", not "no".
_THROTTLE_CODES = frozenset(
    {
        "ThrottlingException",
        "ProvisionedThroughputExceededException",
        "RequestLimitExceeded",
        "ThrottledException",
    }
)
#: The hidden partitions whose single writes are paced: version rows
#: (``{actor_id}$ver``) and a list's side rows (``{actor_id}$aux``: the body
#: rows of large items, written in runs to one partition, and with them
#: the key rows of ``append_once``).
_PACED_PARTITION_SUFFIXES = ("$ver", "$aux")


def _pause(seconds: float) -> None:
    time.sleep(seconds)


def _paced_write(actor_id: str | None, what: str, call: Any) -> Any:
    """Run one write; in a hidden partition (versions, large list items'
    body rows), send it again while DynamoDB
    throttles it, with the pauses of ``_paced_batch_delete``, until the
    pauses add up to the budget (``pacing.throttle_budget()``, 20 s unless
    ``with_throttle_pacing`` set another; the SDK's own retries
    inside each attempt come on top). Elsewhere, for an impatient caller
    and for any other fault, the write is tried once.

    The attempt that raised the throttle was not applied. An earlier attempt
    of the SDK's can have been (applied, answer lost, retry throttled): a
    conditional write then answers its failed condition, as it does after
    any SDK retry that landed.
    """
    if (
        not actor_id
        or not actor_id.endswith(_PACED_PARTITION_SUFFIXES)
        or not pacing.is_patient()
    ):
        return call()
    waited = 0.0
    pause = _PAUSE_FIRST
    while True:
        try:
            return call()
        except PynamoDBConnectionError as e:
            if e.cause_response_code not in _THROTTLE_CODES:
                raise
            delay = pause * random.uniform(0.5, 1.0)
            if waited + delay > pacing.throttle_budget():
                logger.warning(
                    "THROTTLED: %s for %s still throttled after %.1fs of pauses",
                    what,
                    actor_id,
                    waited,
                )
                raise
            _pause(delay)
            waited += delay
            pause = min(pause * 2, _PAUSE_MAX)


def _paced_batch_delete(actor_id: str, names: list[str]) -> None:
    """Delete the named rows of one partition, 25 a request, slowing down
    for a throttled table instead of giving up.

    A request DynamoDB throttles, and the keys it returns unprocessed, are
    sent again after a pause (from 0.05 s to 2 s, with jitter) that doubles
    while nothing gets through and halves when something does. Large rows
    are the case: a delete is billed by the row's size, so one page of
    350 KB body rows is several times what a partition takes in a second.
    Only a standstill is given up on: when the pauses since the last row
    that got through add up to the budget (``pacing.throttle_budget()``; the SDK's own
    retries inside each request come on top), a WARNING counts the rows
    left and a ``PutError`` is raised. A delete that keeps getting rows
    through runs until it is done. What was deleted stays deleted, so a
    repeat goes on from there. Any other fault is raised at once.

    ``actingweb.pacing``: the caller's progress hook runs after every
    request and every pause (an actor's deletion renews its lease there),
    and an impatient caller (or a budget of 0) gets what 4.0 did:
    PynamoDB's batch write, which resends unprocessed keys at once up to
    ``Meta.max_retry_attempts`` times and raises ``PutError``.
    """
    if not pacing.is_patient():
        with Property.batch_write() as batch:
            for name in dict.fromkeys(names):
                batch.delete(Property(id=actor_id, name=name))
        return
    connection = Property._get_connection()
    waited = 0.0
    pause = _PAUSE_FIRST
    pending = list(dict.fromkeys(names))
    while pending:
        page, pending = pending[:_BATCH_DELETE_PAGE], pending[_BATCH_DELETE_PAGE:]
        failure: PutError | None = None
        try:
            data = connection.batch_write_item(
                delete_items=[{"id": actor_id, "name": name} for name in page]
            )
        except PutError as e:
            if e.cause_response_code not in _THROTTLE_CODES:
                raise
            failure = e
            left = page
        else:
            left = [
                str(item["DeleteRequest"]["Key"]["name"]["S"])
                for unprocessed in ((data or {}).get("UnprocessedItems") or {}).values()
                for item in unprocessed
            ]
        pacing.report_progress()
        progressed = len(left) < len(page)
        if progressed:
            # Some got through: not a standstill.
            waited = 0.0
            pause = max(_PAUSE_FIRST, pause / 2)
        if not left:
            continue
        rows_left = len(left) + len(pending)
        delay = pause * random.uniform(0.5, 1.0)
        if waited + delay > pacing.throttle_budget():
            logger.warning(
                "THROTTLED: bulk delete for %s gave up with %d rows left, "
                "after %.1fs of pauses in which none got through",
                actor_id,
                rows_left,
                waited,
            )
            raise failure or PutError(
                f"Failed to batch delete: {rows_left} rows left "
                f"after {waited:.1f}s without progress"
            )
        _pause(delay)
        waited += delay
        pacing.report_progress()
        if not progressed:
            pause = min(pause * 2, _PAUSE_MAX)
        pending = left + pending


def _page_bounds(
    lower: str, upper: str, reverse: bool, exclusive_start: str | None
) -> tuple[str | None, str | None]:
    """The inclusive key bounds of a page: ``[lower, upper]`` narrowed to
    the start's side (the start included, dropped by the caller), or
    ``(None, None)`` when the page is empty by contract."""
    if lower > upper:
        return None, None
    if exclusive_start is None:
        return lower, upper
    if not lower <= exclusive_start <= upper:
        return None, None
    return (lower, exclusive_start) if reverse else (exclusive_start, upper)


class Property(Model):
    """
    DynamoDB data model for a property.

    Declares NO global secondary index: reverse lookup goes through the
    ``property_lookup_v2`` table (value digest -> actor), so the table has no
    value-keyed GSI and no 2048-byte GSI-key limit on property values.
    """

    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]
        table_name = os.getenv("AWS_DB_PREFIX", "demo_actingweb") + "_properties"
        billing_mode = PAY_PER_REQUEST_BILLING_MODE
        region = os.getenv("AWS_DEFAULT_REGION", "us-west-1")
        host = os.getenv("AWS_DB_HOST", None)
        # Optional PynamoDB configuration attributes
        connect_timeout_seconds: int | None = None
        read_timeout_seconds: int | None = None
        # NOT None, unlike its siblings above: Connection.__init__ treats a
        # None max_retry_attempts as "use pynamodb.settings' default" (3),
        # but BatchWrite.commit()'s unprocessed-item retry loop reads
        # Meta.max_retry_attempts directly with no such fallback, and
        # `retries >= None` raises TypeError. An impatient batch_delete()
        # (_paced_batch_delete) still uses that loop.
        max_retry_attempts: int = 3
        max_pool_connections: int | None = None
        extra_headers: dict[str, str] | None = None
        aws_access_key_id: str | None = None
        aws_secret_access_key: str | None = None
        aws_session_token: str | None = None

    id = UnicodeAttribute(hash_key=True)
    name = UnicodeAttribute(range_key=True)
    value = UnicodeAttribute()


def _serialize_property_value(value: Any) -> str | None:
    """Serialize a property value the same way ``DbProperty.set()`` does
    (:func:`actingweb.db.utils.serialize_property_value`).

    Returns ``None`` if the serialized value is empty (nothing to write —
    callers treat this as "would delete", which conditional-create callers
    must reject rather than silently no-op).
    """
    from actingweb.db.utils import serialize_property_value

    return serialize_property_value(value)


class DbProperty:
    """
    DbProperty does all the db operations for property objects

    The actor_id must always be set. get(), set() and
    get_actor_id_from_property() will set a new internal handle
    that will be reused by set() (overwrite property) and
    delete().
    """

    # The largest row DynamoDB stores (400 KB, attribute names included).
    # The property-list layer reads this to set its span threshold and item
    # ceiling defaults (see actingweb.config.Config.list_item_span_threshold).
    MAX_ROW_BYTES: int | None = 409_600

    def __init__(self, *, indexed_properties: list[str]) -> None:
        """Initialize DbProperty.

        Args:
            indexed_properties: Property names that support reverse lookup.
                Required: the names come from ``Config.indexed_properties``
                (use :func:`actingweb.db.get_property`), never from the
                environment, so a direct construction cannot silently
                disagree with the configured set.
        """
        self.handle: Property | None = None
        self._indexed_properties = list(indexed_properties)
        ensure_table(Property)

    def _should_index_property(self, name: str) -> bool:
        """
        Check if property should be indexed in lookup table.

        Returns True if:
        1. Property name is in configured indexed_properties list
        2. Property is not a list-property item/meta row (belt-and-braces —
           list names are never configured as indexed properties, but this
           makes it structurally impossible for lookup-table sync to touch
           list storage rows)
        """
        return name in self._indexed_properties and not name.startswith("list:")

    def get(self, actor_id: str | None = None, name: str | None = None) -> str | None:
        """Retrieves the property from the database.

        Returns ``None`` only when the row is absent. A backend fault
        (throttle, timeout, connection error) raises ``DbError`` instead of
        being reported as absence.
        """
        if not actor_id or not name:
            return None
        if self.handle is not None and (
            str(self.handle.id) != actor_id or str(self.handle.name) != name
        ):
            # A handle cached from a previous get()/set() call for a
            # different (actor_id, name) must never be reused — discard it
            # and take the fresh-fetch path below.
            self.handle = None
        if self.handle:
            try:
                self.handle.refresh()
            except DoesNotExist:
                return None
            except Exception as e:
                raise DbError("property read", actor_id) from e
            return str(self.handle.value) if self.handle.value else None
        try:
            self.handle = Property.get(actor_id, name, consistent_read=True)
        except DoesNotExist:
            return None
        except Exception as e:
            raise DbError("property read", actor_id) from e
        return str(self.handle.value) if self.handle.value else None

    def get_actor_id_from_property(
        self,
        name: str | None = None,
        value: str | None = None,
        *,
        strict: bool = True,
    ) -> str | None:
        """
        Reverse lookup: find actor by property value.

        Resolved through the ``property_lookup_v2`` table (one ``GetItem``).

        Args:
            name: Property name (e.g., "oauthId")
            value: Property value to search for
            strict: When False, a read fault answers None instead of raising

        Returns:
            Actor ID if found, None otherwise

        Raises:
            DbError: on a read fault (unless ``strict=False``)
        """
        if not name or not value:
            return None
        try:
            return self._get_actor_id_from_property(name, value)
        except DbError:
            if strict:
                raise
            logger.error(f"Reverse lookup for '{name}' failed; returning None")
            return None

    def _get_actor_id_from_property(self, name: str, value: str) -> str | None:
        if name not in self._indexed_properties:
            # Enforce the documented contract: only properties configured
            # via with_indexed_properties() support reverse lookup.
            logger.warning(
                f"Reverse lookup requested for non-indexed property "
                f"'{name}' — add it to with_indexed_properties() (or "
                f"INDEXED_PROPERTIES) to enable reverse lookup; "
                f"returning None"
            )
            return None

        from actingweb.db.dynamodb.property_lookup import DbPropertyLookup

        lookup = DbPropertyLookup()
        actor_id = lookup.get(property_name=name, value=value)  # raises

        if actor_id:
            # Load the property into self.handle for subsequent operations
            try:
                self.handle = Property.get(actor_id, name, consistent_read=True)
            except DoesNotExist:
                logger.warning(
                    f"Lookup found actor {actor_id} but property {name} doesn't exist"
                )
                return None
            except Exception as e:
                raise DbError("property reverse lookup") from e

        return actor_id

    def set(
        self, actor_id: str | None = None, name: str | None = None, value: Any = None
    ) -> bool:
        """Sets a new value for the property name"""
        if not name:
            return False

        # One encoding for every property write (plain and conditional)
        value = _serialize_property_value(value)

        # Empty value means delete
        if value is None:
            if self._should_index_property(name) and actor_id:
                self._delete_indexed(actor_id, name)
            elif self.get(actor_id=actor_id, name=name):
                self.delete()  # This will also delete lookup entry
            return True

        if (
            actor_id
            and self.handle is not None
            and (str(self.handle.id) != actor_id or str(self.handle.name) != name)
        ):
            # Same rule as get(): a handle cached for a different
            # (actor_id, name) must never be reused.
            self.handle = None

        if self._should_index_property(name):
            handle_actor_id = (
                str(self.handle.id) if self.handle and self.handle.id else actor_id
            )
            if not handle_actor_id:
                return False
            self._set_indexed(handle_actor_id, name, value)
            return True

        # Save property
        if not self.handle:
            if not actor_id:
                return False
            self.handle = Property(id=actor_id, name=name, value=value)
        else:
            self.handle.value = value
        try:
            _paced_write(actor_id, "property write", self.handle.save)
        except Exception as e:
            raise DbError("property write", actor_id) from e
        return True

    # One budget for every attempt of an indexed write: a lost race against
    # another writer of this (actor, name), and a failed takeover, both
    # re-read and try again.
    INDEXED_WRITE_ATTEMPTS = 3

    def _stored_value(self, actor_id: str, name: str) -> str | None:
        """The value stored now, from a consistent read (``refresh()`` on a
        handle is not consistent). Raises ``DbError`` on a fault."""
        try:
            row = Property.get(actor_id, name, consistent_read=True)
        except DoesNotExist:
            return None
        except Exception as e:
            raise DbError("property read", actor_id) from e
        return str(row.value) if row.value else None

    @staticmethod
    def _value_is(old_value: str | None) -> Any:
        """The condition that the property row still holds ``old_value``
        (or holds none)."""
        if old_value is None:
            return Property.value.does_not_exist()
        return Property.value == old_value

    def _set_indexed(self, actor_id: str, name: str, value: str) -> None:
        """Write an indexed property conditioned on the value it read, and
        keep its lookup row in step; a lost race re-reads and retries."""
        for _ in range(self.INDEXED_WRITE_ATTEMPTS):
            old_value = self._stored_value(actor_id, name)
            if old_value == value:
                # Nothing to write: the stored value is the new one. The heal
                # claims a missing (or stale) lookup row, conditioned on the
                # value still being stored.
                self.handle = Property(id=actor_id, name=name, value=value)
                self._heal_lookup(actor_id, name, value)
                return
            if self._write_indexed(actor_id, name, old_value, value):
                return
        logger.error(
            f"PROPERTY_WRITE_RACE_EXHAUSTED: property={name} actor={actor_id} "
            f"attempts={self.INDEXED_WRITE_ATTEMPTS}"
        )
        raise DbError(
            f"property write: lost {self.INDEXED_WRITE_ATTEMPTS} races", actor_id
        )

    def _heal_lookup(self, actor_id: str, name: str, value: str) -> None:
        """Index an unchanged value whose lookup row is missing or stale.

        A value stored during a collision has no lookup row; once the other
        actor lets the value go, the next write of the same value claims the
        free row, or takes it over when the previous owner no longer holds
        the value (:func:`~actingweb.db.dynamodb.property_lookup.take_over`).
        One consistent read when the row is this actor's (the usual case).
        The claim's condition checks confirm the property still holds
        ``value`` and the actor row still exists, so neither a concurrent
        value change nor a racing actor delete can leave a row pointing at a
        value the actor gave up. Best effort: the property write itself
        already succeeded, so a fault here is logged, not raised.
        """
        from actingweb.db.dynamodb.actor import Actor, DbActor
        from actingweb.db.dynamodb.property_lookup import (
            DbPropertyLookup,
            PropertyLookupV2,
            compute_lookup_key,
            owner_holds,
            take_over,
        )

        def own_checks(t: Any) -> None:
            # The actor too: a delete that removed the actor row between
            # the write and here must not get a lookup row back.
            t.condition_check(Actor, actor_id, condition=Actor.id.exists())
            t.condition_check(
                Property, actor_id, name, condition=Property.value == value
            )

        try:
            owner = DbPropertyLookup().get(property_name=name, value=value)
            if owner == actor_id:
                return
            if owner is not None:
                if not owner_holds(owner, name, value):
                    take_over(
                        name, value, owner=owner, new_owner=actor_id, extra=own_checks
                    )
                return

            def build(t: Any) -> None:
                own_checks(t)
                t.save(
                    PropertyLookupV2(
                        lookup_key=compute_lookup_key(name, value),
                        actor_id=actor_id,
                        property_name=name,
                    ),
                    condition=PropertyLookupV2.lookup_key.does_not_exist(),
                )

            # A failed condition (the value moved on, or another actor took
            # the row first) is not a fault: nothing to heal.
            DbActor._run_transaction(build, op="property lookup heal", creators="none")  # pyright: ignore[reportPrivateUsage]
        except Exception as e:  # folds DbError: best effort, logged
            logger.warning(
                f"LOOKUP_HEAL_FAILED: property={name} actor={actor_id} error={e}"
            )

    def _write_indexed(
        self, actor_id: str, name: str, old_value: str | None, new_value: str
    ) -> bool:
        """Write an indexed property and its lookup row in one transaction,
        conditioned on the property still holding ``old_value``.

        The lookup create succeeds when no row exists or the actor already
        owns it. A row owned by another actor that still holds the value is
        a collision: logged, and the property is written without a lookup
        row (the unique reverse mapping stays with its owner). A row whose
        owner no longer holds the value is taken over. The old value's
        lookup row is released in the same transaction when this actor owns
        it. False when another writer changed the property first (the
        caller re-reads); any other failure raises ``DbError``.
        """
        from actingweb.db.dynamodb.actor import DbActor
        from actingweb.db.dynamodb.property_lookup import (
            DbPropertyLookup,
            PropertyLookupV2,
            compute_lookup_key,
            owner_holds,
            take_over,
        )

        ensure_table(PropertyLookupV2)  # cached: created lazily like the property table
        new_key = compute_lookup_key(name, new_value)
        own_or_absent = PropertyLookupV2.lookup_key.does_not_exist() | (
            PropertyLookupV2.actor_id == actor_id
        )
        include_delete = bool(old_value and old_value != new_value)
        old_key = compute_lookup_key(name, old_value) if old_value else None
        value_is_old = self._value_is(old_value)

        def release_and_save(t: Any, with_delete: bool) -> None:
            if with_delete and old_key:
                t.delete(
                    PropertyLookupV2(
                        lookup_key=old_key, actor_id=actor_id, property_name=name
                    ),
                    condition=own_or_absent,
                )
            t.save(
                Property(id=actor_id, name=name, value=new_value),
                condition=value_is_old,
            )

        # A delete whose row another actor owns (a past collision) cannot be
        # part of the transaction; it is retried without the delete. That
        # retry is structural, not a lost race, and is not counted as one.
        for _ in range(2):

            def build(t: Any, with_delete: bool = include_delete) -> None:
                # Items are ordered deletes, then puts: [delete], Property,
                # lookup row.
                release_and_save(t, with_delete)
                t.save(
                    PropertyLookupV2(
                        lookup_key=new_key, actor_id=actor_id, property_name=name
                    ),
                    condition=own_or_absent,
                )

            codes = DbActor._run_transaction(build, op="property set", creators="none")  # pyright: ignore[reportPrivateUsage]
            if codes is None:
                self.handle = Property(id=actor_id, name=name, value=new_value)
                return True
            offset = 1 if include_delete else 0
            if len(codes) > offset and codes[offset] == "ConditionalCheckFailed":
                return False  # the property changed since it was read
            create_failed = (
                len(codes) > offset + 1
                and codes[offset + 1] == "ConditionalCheckFailed"
            )
            delete_failed = include_delete and codes[0] == "ConditionalCheckFailed"
            if create_failed:
                owner = DbPropertyLookup().get(property_name=name, value=new_value)
                if owner is None:
                    return False  # released meanwhile: the retry claims it
                if owner == actor_id:
                    return False
                if not owner_holds(owner, name, new_value):
                    with_delete = include_delete and not delete_failed
                    taken = take_over(
                        name,
                        new_value,
                        owner=owner,
                        new_owner=actor_id,
                        extra=lambda t, w=with_delete: release_and_save(t, w),
                    )
                    if taken:
                        self.handle = Property(id=actor_id, name=name, value=new_value)
                    return taken
                logger.error(
                    f"LOOKUP_COLLISION: property={name} "
                    f"digest={new_key[:12]} actor={actor_id} — "
                    "two actors share an indexed value; not overwriting"
                )
                # Release the old mapping this actor owns and write the
                # property alone, in one transaction: the value stays
                # unindexed, and a lost race releases nothing.
                with_delete = include_delete and not delete_failed
                fallback = DbActor._run_transaction(  # pyright: ignore[reportPrivateUsage]
                    lambda t, w=with_delete: release_and_save(t, w),
                    op="property set",
                    creators="none",
                )
                if fallback is None:
                    self.handle = Property(id=actor_id, name=name, value=new_value)
                    return True
                offset_fb = 1 if with_delete else 0
                if (
                    len(fallback) > offset_fb
                    and fallback[offset_fb] == "ConditionalCheckFailed"
                ):
                    return False  # the property changed since it was read
                if with_delete:
                    include_delete = False  # the old row is not ours: retry
                    continue
                raise DbError("property set", actor_id)
            if delete_failed:
                include_delete = False
                continue
            raise DbError("property set", actor_id)
        raise DbError("property set", actor_id)

    def _delete_indexed(self, actor_id: str, name: str) -> None:
        """Delete an indexed property conditioned on the value read and
        release that value's lookup row (not a stale handle's) in one
        transaction, the release conditioned on the row still being this
        actor's: a row a takeover gave to another actor stays."""
        from actingweb.db.dynamodb.actor import DbActor
        from actingweb.db.dynamodb.property_lookup import (
            PropertyLookupV2,
            compute_lookup_key,
        )

        for _ in range(self.INDEXED_WRITE_ATTEMPTS):
            stored = self._stored_value(actor_id, name)
            if stored is None:
                self.handle = None
                return
            key = compute_lookup_key(name, stored)
            for with_release in (True, False):

                def build(
                    t: Any, w: bool = with_release, v: str = stored, k: str = key
                ) -> None:
                    t.delete(
                        Property(id=actor_id, name=name),
                        condition=Property.value == v,
                    )
                    if w:
                        t.delete(
                            PropertyLookupV2(
                                lookup_key=k, actor_id=actor_id, property_name=name
                            ),
                            condition=PropertyLookupV2.lookup_key.does_not_exist()
                            | (PropertyLookupV2.actor_id == actor_id),
                        )

                codes = DbActor._run_transaction(
                    build, op="property delete", creators="none"
                )  # pyright: ignore[reportPrivateUsage]
                if codes is None:
                    self.handle = None
                    return
                if codes and codes[0] == "ConditionalCheckFailed":
                    break  # the property changed since it was read: re-read
                # The lookup row is another actor's (a past collision or a
                # takeover): delete the property alone.
            else:
                raise DbError("property delete", actor_id)
        logger.error(
            f"PROPERTY_WRITE_RACE_EXHAUSTED: property={name} actor={actor_id} "
            f"attempts={self.INDEXED_WRITE_ATTEMPTS} (delete)"
        )
        raise DbError(
            f"property delete: lost {self.INDEXED_WRITE_ATTEMPTS} races", actor_id
        )

    def _delete_lookup_entry(self, actor_id: str | None, name: str, value: str) -> None:
        """
        Delete lookup table entry.

        Best-effort deletion - logs errors but doesn't fail property delete.
        """
        try:
            from actingweb.db.dynamodb.property_lookup import delete_if_owner

            # Only while it is this actor's: a row a takeover gave to another
            # actor meanwhile stays.
            if actor_id:
                delete_if_owner(name, value, actor_id)
        except Exception as e:
            logger.warning(
                f"LOOKUP_DELETE_FAILED: actor={actor_id} property={name} "
                f"value_len={len(value)} error={e}"
            )
            # Don't fail the property delete

    def delete(self) -> bool:
        """Deletes the property in the database after a get()"""
        if not self.handle:
            return False

        # Save values before deletion
        actor_id = str(self.handle.id) if self.handle.id else None
        name = str(self.handle.name) if self.handle.name else None
        value = str(self.handle.value) if self.handle.value else None

        if actor_id and name and self._should_index_property(name):
            # Conditioned on the stored value, and its lookup row released,
            # whatever this handle last read.
            self._delete_indexed(actor_id, name)
            return True

        # Delete property
        self.handle.delete()
        self.handle = None

        # Delete lookup entry if property is indexed
        if name and value and self._should_index_property(name):
            self._delete_lookup_entry(actor_id, name, value)

        return True

    def get_range(
        self,
        actor_id: str | None = None,
        lower: str | None = None,
        upper: str | None = None,
        keys_only: bool = False,
        consistent_read: bool = True,
    ) -> dict[str, str]:
        """Range-read rows whose name is in ``[lower, upper]``.

        See ``DbPropertyProtocol.get_range`` for the contract. DynamoDB's
        KeyConditionExpression rejects two separate comparisons on the same
        key (``>=`` AND ``<`` is invalid), so this uses ``between()``,
        which is INCLUSIVE on both ends — the caller MUST choose ``upper``
        as a sentinel value that can never equal a real row name (e.g. a
        delimiter character no real key contains), so inclusive-vs-exclusive
        at the boundary is unobservable. DynamoDB already returns range-key
        query results in ascending sort-key order, but this is NOT relied
        upon — the caller re-sorts.
        """
        if not actor_id or lower is None or upper is None:
            return {}

        condition = Property.name.between(lower, upper)
        attributes_to_get = ["name"] if keys_only else ["name", "value"]

        try:
            results: dict[str, str] = {}
            for item in Property.query(
                actor_id,
                range_key_condition=condition,
                consistent_read=consistent_read,
                attributes_to_get=attributes_to_get,
            ):
                results[str(item.name)] = "" if keys_only else str(item.value or "")
                pacing.report_progress()
            return results
        except DbError:
            raise  # a progress hook's own (DeletionInProgress)
        except Exception as e:
            raise DbError("property range read", actor_id) from e

    def get_prefix(
        self,
        actor_id: str | None = None,
        prefix: str | None = None,
        keys_only: bool = False,
        consistent_read: bool = True,
    ) -> dict[str, str]:
        """Read rows whose name begins with ``prefix``.

        See ``DbPropertyProtocol.get_prefix`` for the contract. Uses
        DynamoDB's native ``begins_with`` on the range key, which is EXACT
        for an arbitrary UTF-8 prefix: String sort keys are ordered by
        their UTF-8 bytes, and UTF-8 is prefix-preserving, so "sorts under
        this prefix" and "starts with these bytes" are the same set. That
        is why this is not a ``get_range`` with a synthesised upper bound —
        no such bound is exact.

        ``begins_with`` performs NO Unicode normalization, so an NFD prefix
        does not match an NFC name. This is deliberate and matches
        PostgreSQL's ``starts_with()``; it is what makes the two backends
        return byte-identical key sets.

        The empty prefix is rejected here rather than passed down:
        ``begins_with(name, "")`` is a ``ValidationException``.
        """
        if not actor_id or not prefix:
            return {}

        condition = Property.name.startswith(prefix)
        attributes_to_get = ["name"] if keys_only else ["name", "value"]

        try:
            results: dict[str, str] = {}
            for item in Property.query(
                actor_id,
                range_key_condition=condition,
                consistent_read=consistent_read,
                attributes_to_get=attributes_to_get,
            ):
                results[str(item.name)] = "" if keys_only else str(item.value or "")
                pacing.report_progress()
            return results
        except DbError:
            raise  # a progress hook's own (DeletionInProgress)
        except Exception as e:
            raise DbError("property prefix read", actor_id) from e

    def create_if_not_exists(
        self, actor_id: str | None = None, name: str | None = None, value: Any = None
    ) -> bool:
        """Conditionally create a row — see ``DbPropertyProtocol.create_if_not_exists``."""
        if not actor_id or not name:
            return False

        serialized = _serialize_property_value(value)
        if serialized is None:
            return False

        item = Property(id=actor_id, name=name, value=serialized)
        try:
            _paced_write(
                actor_id,
                "property conditional create",
                lambda: item.save(condition=Property.id.does_not_exist()),
            )
        except PutError as e:
            if e.cause_response_code == "ConditionalCheckFailedException":
                return False
            raise DbError("property conditional create", actor_id) from e
        except Exception as e:
            raise DbError("property conditional create", actor_id) from e
        return True

    def delete_if_value_equals(
        self, actor_id: str | None = None, name: str | None = None, value: Any = None
    ) -> bool:
        """Conditionally delete — see ``DbPropertyProtocol.delete_if_value_equals``.

        The condition covers both "someone changed it" and "someone already
        deleted it": DynamoDB fails an equality condition on a missing
        attribute just as it does on a differing one, and both mean the same
        thing to the caller (re-resolve and retry).
        """
        if not actor_id or not name or value is None:
            return False

        item = Property(id=actor_id, name=name)
        try:
            _paced_write(
                actor_id,
                "property conditional delete",
                lambda: item.delete(condition=Property.value == value),
            )
        except DeleteError as e:
            if e.cause_response_code == "ConditionalCheckFailedException":
                return False
            raise DbError("property conditional delete", actor_id) from e
        except Exception as e:
            raise DbError("property conditional delete", actor_id) from e
        return True

    def set_if_value_equals(
        self,
        actor_id: str | None = None,
        name: str | None = None,
        expected: Any = None,
        value: Any = None,
    ) -> bool:
        """Conditionally set — see ``DbPropertyProtocol.set_if_value_equals``.

        Same condition-failure-vs-fault distinction as
        ``delete_if_value_equals``: a differing stored value and a vanished
        row both fail the equality condition on ``value`` the same way.
        """
        if not actor_id or not name or expected is None or value is None:
            return False
        value = _serialize_property_value(value)
        if value is None:
            return False

        item = Property(id=actor_id, name=name)
        try:
            _paced_write(
                actor_id,
                "property conditional set",
                lambda: item.update(
                    actions=[Property.value.set(value)],
                    condition=Property.value == expected,
                ),
            )
        except UpdateError as e:
            if e.cause_response_code == "ConditionalCheckFailedException":
                return False
            raise DbError("property conditional set", actor_id) from e
        except Exception as e:
            raise DbError("property conditional set", actor_id) from e
        return True

    def get_last_in_range(
        self,
        actor_id: str | None = None,
        lower: str | None = None,
        upper: str | None = None,
    ) -> str | None:
        """Bytewise-greatest row name in ``[lower, upper]`` — see
        ``DbPropertyProtocol.get_last_in_range``.

        ``scan_index_forward=False, limit=1`` reads DynamoDB's natural
        range-key sort order backwards and stops at the first item — one
        item's read capacity, not the whole range's.
        """
        if not actor_id or lower is None or upper is None:
            return None

        condition = Property.name.between(lower, upper)
        try:
            for item in Property.query(
                actor_id,
                range_key_condition=condition,
                consistent_read=True,
                scan_index_forward=False,
                limit=1,
                attributes_to_get=["name"],
            ):
                return str(item.name)
            return None
        except Exception as e:
            raise DbError("property last-in-range read", actor_id) from e

    def get_range_page(
        self,
        actor_id: str,
        lower: str,
        upper: str,
        *,
        limit: int,
        reverse: bool = False,
        exclusive_start: str | None = None,
    ) -> tuple[list[tuple[str, str]], str | None]:
        """A page in byte order — see ``DbPropertyProtocol.get_range_page``.

        The start is folded into the key condition (``between`` is
        inclusive, so one row more is read and the start itself dropped):
        no raw ``ExclusiveStartKey``, and a start that is no row works.
        ``page_size`` is DynamoDB's Limit, so the Query scans about
        ``limit`` rows; PynamoDB pages on past 1 MB until ``limit``.
        """
        lo, hi = _page_bounds(lower, upper, reverse, exclusive_start)
        if not actor_id or limit < 1 or lo is None or hi is None:
            return [], None
        want = limit + (1 if exclusive_start is not None else 0)
        out: list[tuple[str, str]] = []
        try:
            for item in Property.query(
                actor_id,
                range_key_condition=Property.name.between(lo, hi),
                consistent_read=True,
                scan_index_forward=not reverse,
                limit=want,
                page_size=want,
            ):
                name = str(item.name)
                if name == exclusive_start:
                    continue
                out.append((name, str(item.value or "")))
                if len(out) == limit:
                    break
        except Exception as e:
            raise DbError("property range page read", actor_id) from e
        return out, None

    def batch_delete(
        self, actor_id: str | None = None, names: list[str] | None = None
    ) -> None:
        """Unconditional bulk delete — see ``DbPropertyProtocol.batch_delete``.

        25 rows a ``BatchWriteItem``; a throttled request and unprocessed
        keys are sent again with backoff, for up to
        the budget of standstill (``_paced_batch_delete``).
        """
        if not actor_id or not names:
            return
        try:
            _paced_batch_delete(actor_id, names)
        except DbError:
            raise  # a progress hook's own (DeletionInProgress)
        except Exception as e:
            raise DbError("property batch delete", actor_id) from e


class DbPropertyList:
    """
    DbPropertyList does all the db operations for list of property objects

    The actor_id must always be set.
    """

    def __init__(self, *, indexed_properties: list[str]) -> None:
        """Initialize DbPropertyList.

        Args:
            indexed_properties: Property names that support reverse lookup
                (required; see :class:`DbProperty`).
        """
        self.handle: Any | None = None
        self.actor_id: str | None = None
        self.props: dict[str, str] | None = None
        self._indexed_properties = list(indexed_properties)
        ensure_table(Property)

    def fetch(
        self, actor_id: str | None = None, *, strict: bool = True
    ) -> dict[str, str] | None:
        """Retrieves the PLAIN (non-list) properties of an actor_id from
        the database.

        A read fault raises ``DbError``; ``strict=False`` answers it with
        None.

        Two range-constrained Queries rather than a whole-partition Query
        with client-side filtering: DynamoDB cannot ``OR`` on a sort key,
        so excluding the ``list:``-prefixed rows takes a pair of Queries
        covering everything below and everything above that namespace,
        instead of paying for (and discarding) every list item row on
        every plain-property read.

        The upper sentinel is ``"list;"`` (``;`` is 0x3B, the byte right
        after ``:``), NOT ``"list:~"``: ``~`` is 0x7E, so any list whose
        NAME starts with a byte above ``~`` -- every non-ASCII list name --
        would sort after ``"list:~"`` and leak back into this result.
        ``name < "list:"`` and ``name >= "list;"`` is exact: a plain
        property named ``"list"`` sorts in the first range, one named
        ``"listen"`` in the second, and every ``list:*`` row in neither.
        """
        if not actor_id:
            return None
        self.actor_id = actor_id
        self.props = {}
        # Property.query() returns a truthy iterator regardless of match
        # count, so fetch() has always returned {} (not None) for an actor
        # whose partition holds no plain properties -- preserved here by
        # unconditionally returning self.props rather than reintroducing a
        # falsy-handle check against either query's result.
        try:
            for condition in (Property.name < "list:", Property.name >= "list;"):
                self.handle = Property.query(actor_id, range_key_condition=condition)
                for d in self.handle:
                    self.props[d.name] = d.value
        except Exception as e:
            self.props = {}
            if strict:
                raise DbError("property list fetch", actor_id) from e
            logger.error(f"Error fetching the properties of {actor_id}: {e}")
            return None
        return self.props

    def fetch_all_including_lists(
        self, actor_id: str | None = None, *, strict: bool = True
    ) -> dict[str, str] | None:
        """Retrieves ALL properties including list properties - for internal PropertyListStore use

        A read fault raises ``DbError``; ``strict=False`` answers it with
        None.
        """
        if not actor_id:
            return None
        self.actor_id = actor_id
        props = {}
        try:
            for d in Property.query(actor_id):
                props[d.name] = d.value
        except Exception as e:
            if strict:
                raise DbError("property list fetch_all", actor_id) from e
            logger.error(f"Error fetching all properties of {actor_id}: {e}")
            return None
        return props

    def delete(self) -> bool:
        """Deletes all the properties in the database"""
        if not self.actor_id:
            return False

        # Single partition read: collect indexed properties (for lookup-row
        # cleanup) and item names, then delete everything in one batched
        # operation (Phase 12: thoughts/plans/2026-08-20-v2-positional-
        # access-cost.md) instead of one DeleteItem round trip per row.
        indexed_props: list[tuple[str, str]] = []
        names: list[str] = []
        try:
            for p in Property.query(self.actor_id):
                if str(p.name) in self._indexed_properties:
                    indexed_props.append((str(p.name), str(p.value)))
                names.append(str(p.name))
                pacing.report_progress()
        except DbError:
            raise  # a progress hook's own (DeletionInProgress)
        except Exception as e:
            raise DbError("property list delete", self.actor_id) from e

        if names:
            try:
                _paced_batch_delete(self.actor_id, names)
            except DbError:
                raise  # a progress hook's own (DeletionInProgress)
            except Exception as e:
                raise DbError("property batch delete", self.actor_id) from e

        # Delete lookup entries
        if indexed_props and self.actor_id:
            from actingweb.db.dynamodb.property_lookup import delete_if_owner

            for name, value in indexed_props:
                try:
                    # Only while it is this actor's: a shared indexed value
                    # may map to another actor's row (a collision, or a
                    # takeover), which must survive this actor's deletion.
                    delete_if_owner(name, value, self.actor_id)
                except Exception as e:
                    logger.warning(
                        f"Failed to delete lookup entry for property {name}: {e}"
                    )

        self.handle = None
        return True
