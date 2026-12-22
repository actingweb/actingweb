import logging
import os
import time
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from pynamodb.attributes import (
    JSONAttribute,
    NumberAttribute,
    UnicodeAttribute,
    UTCDateTimeAttribute,
)
from pynamodb.constants import PAY_PER_REQUEST_BILLING_MODE
from pynamodb.exceptions import DeleteError, DoesNotExist, PutError, UpdateError
from pynamodb.models import Model

from actingweb import pacing
from actingweb.db.dynamodb._ensure import ensure_table
from actingweb.db.exceptions import AttributeKeyCollision, DbError, require_json
from actingweb.db.utils import mask_row_name

# ``delete_by_chain`` scans whole token buckets; past this many rows in one
# bucket it logs a WARNING that the scan is outgrowing its budget (see the
# method's docstring).
CHAIN_SCAN_WARN_ROWS = 1000

logger = logging.getLogger(__name__)


def _is_expected_miss(e: Exception) -> bool:
    """Whether a conditional operation failed because no row exists or its
    condition did not hold, as opposed to a fault."""
    return (
        isinstance(e, DoesNotExist)
        or getattr(e, "cause_response_code", None) == "ConditionalCheckFailedException"
    )


def _log_unexpected(
    op: str, actor_id: str, bucket: str, name: str, e: Exception
) -> None:
    """Log a conditional operation's failure unless it is the expected miss
    (no row, or the condition failed): the method answers False either way,
    and a throttle or network fault must not be silent (it would read as "a
    concurrent caller won")."""
    if _is_expected_miss(e):
        return
    logger.warning(
        f"{op} on {bucket}:{mask_row_name(name)} of {actor_id} failed: "
        f"{type(e).__name__}: {e}"
    )


def ttl_deadline(ttl_seconds: int) -> int:
    """The stored ``ttl_timestamp`` for a row that lives ``ttl_seconds``.

    Adds ``TTL_CLOCK_SKEW_BUFFER`` so DynamoDB's native TTL never reaps a row
    before its application-level expiry, whatever the clock skew.
    """
    from ...constants import TTL_CLOCK_SKEW_BUFFER

    return int(time.time()) + ttl_seconds + TTL_CLOCK_SKEW_BUFFER


"""
    DbAttribute handles all db operations for an attribute (internal)
    AWS DynamoDB is used as a backend.
"""


class Attribute(Model):
    """
    DynamoDB data model for a property
    """

    class Meta:  # type: ignore[misc]
        table_name = os.getenv("AWS_DB_PREFIX", "demo_actingweb") + "_attributes"
        billing_mode = PAY_PER_REQUEST_BILLING_MODE
        region = os.getenv("AWS_DEFAULT_REGION", "us-west-1")
        host = os.getenv("AWS_DB_HOST", None)

    id = UnicodeAttribute(hash_key=True)
    bucket_name = UnicodeAttribute(range_key=True)
    bucket = UnicodeAttribute()
    name = UnicodeAttribute()
    data = JSONAttribute(null=True)
    timestamp = UTCDateTimeAttribute(null=True)
    # TTL timestamp for automatic DynamoDB expiration (Unix epoch timestamp)
    # Enable DynamoDB TTL on this field for automatic cleanup
    ttl_timestamp = NumberAttribute(null=True)


def normalize_json(data: Any) -> Any:
    """Normalize JSON data by serializing with sorted keys, so that
    ``{"a": 1, "b": 2}`` and ``{"b": 2, "a": 1}`` compare equal. Raises
    ``TypeError`` or ``ValueError`` for a value JSON cannot order or encode,
    a non-finite number included."""
    import json

    if data is None:
        return None
    return json.loads(json.dumps(data, sort_keys=True, allow_nan=False))


def as_json(value: Any) -> Any:
    """The caller's value as the store would hold it: a tuple becomes a
    list, an int key its string. Raises ``TypeError`` or ``ValueError`` for
    a value JSON cannot encode, a non-finite number included."""
    import json

    return json.loads(json.dumps(value, allow_nan=False))


def json_values_equal(a: Any, b: Any) -> bool:
    """JSON value equality, as PostgreSQL's ``jsonb`` applies it, for two
    decoded JSON values (pass the caller's side through :func:`as_json`).

    Key order does not matter, numbers compare numerically (``1.0`` equals
    ``1``), and booleans, numbers, strings, null, lists and objects are
    distinct kinds (``true`` is not ``1``, as it is to Python's ``==``).
    """
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, int | float) and isinstance(b, int | float):
        if isinstance(a, float) != isinstance(b, float):
            # An int against a float: compare the decimals their JSON text
            # names, as jsonb's numeric does (Python's == compares the
            # float's binary value: 10**30 != 1e30, 2**70 == float(2**70)).
            from decimal import Decimal

            return Decimal(repr(a)) == Decimal(repr(b))
        return a == b
    if isinstance(a, dict):
        return (
            isinstance(b, dict)
            and a.keys() == b.keys()
            and all(json_values_equal(a[k], b[k]) for k in a)
        )
    if isinstance(a, list):
        return (
            isinstance(b, list)
            and len(a) == len(b)
            and all(json_values_equal(x, y) for x, y in zip(a, b, strict=True))
        )
    if isinstance(a, str):
        return isinstance(b, str) and a == b
    if a is None:
        return b is None
    return False


def _condition_failed(e: Exception) -> bool:
    return getattr(e, "cause_response_code", None) == "ConditionalCheckFailedException"


# What a delete reads: the keys and the bucket, never ``data``, so a row whose
# data cannot be read back (see ``_serialised``) can still be deleted.
_KEY_FIELDS = ["id", "bucket_name", "bucket"]


def _serialised(value: Any) -> Any:
    """``value`` as ``JSONAttribute`` stores it (JSON text), in PynamoDB's
    already-serialised form, for a condition or an update action.

    PynamoDB takes a one-key dict whose key is a DynamoDB type name (``S``,
    ``N``, ``M``...) as an already-serialised value and skips the
    attribute's serialiser, so a condition on ``{"S": "x"}`` compared the
    bare ``x`` and an update wrote it, leaving a row ``JSONAttribute``
    cannot read back. ``None`` stays None (a NULL)."""
    if value is None:
        return None
    return {"S": Attribute.data.serialize(value)}


def _stored_data_condition(bucket: str, name: str, stored: Any) -> Any:
    """The condition for a write that must find the row as it was read: the
    row exists, belongs to ``bucket`` under ``name`` and holds ``stored``.

    A null row has two forms in DynamoDB: a row created with null data has
    no ``data`` attribute, and one updated to null holds ``data: {NULL:
    true}``; each test below holds for one of them. The row and its bucket
    are always part of it: "no ``data``" also holds for a missing row, and
    an ``UpdateItem`` on a missing key would create one.
    """
    row = (
        Attribute.id.exists() & (Attribute.bucket == bucket) & (Attribute.name == name)
    )
    if stored is None:
        return row & (Attribute.data.does_not_exist() | (Attribute.data == None))  # noqa: E711
    return row & (Attribute.data == _serialised(stored))


class DbAttribute:
    """
    DbProperty does all the db operations for property objects

    The actor_id must always be set. get(), set() will set a new internal handle
    that will be reused by set() (overwrite attribute) and
    delete().
    """

    # DynamoDB's item size limit, as DbProperty declares it; read with getattr
    # (it is not part of the runtime-checkable protocol).
    MAX_ROW_BYTES: int | None = 409_600

    @staticmethod
    def get_bucket(
        actor_id: str | None = None, bucket: str | None = None, *, strict: bool = True
    ) -> dict[str, dict[str, Any]] | None:
        """Returns a dict of attributes from a bucket, each with data and timestamp

        ``{}`` for an empty bucket. A read fault raises ``DbError``;
        ``strict=False`` answers it with None. Expired rows are returned:
        a sweep that reads a bucket to find what to delete must find them.

        ``bucket_name`` is ``bucket + ":" + name``, so ``begins_with(bucket)``
        would also match every bucket that has this one as a prefix — bucket
        ``remote:abc`` seeing ``remote:abcd``'s rows. The delimiter narrows the
        Query, and the exact ``t.bucket`` compare is what actually separates
        them, because both halves of the composite key may themselves contain
        ``:`` (bucket ``remote:{peer_id}``, name ``list:{name}:{index}``), so
        bucket ``remote:abc``/name ``x`` and bucket ``remote``/name ``abc:x``
        produce an identical ``bucket_name``. Same guard as
        ``delete_by_chain()`` below and
        ``db/dynamodb/subscription_suspension.py``'s cascade check.
        """
        if not actor_id or not bucket:
            return None
        ret = {}
        try:
            # The pages are fetched while iterating, so the try covers the
            # loop, not just the lazy query() call.
            for t in Attribute.query(
                actor_id,
                Attribute.bucket_name.startswith(bucket + ":"),
                consistent_read=True,
            ):
                if t.bucket != bucket:
                    continue
                ret[t.name] = {
                    "data": t.data,
                    "timestamp": t.timestamp,
                }
        except Exception as e:
            if strict:
                raise DbError("attribute get_bucket") from e
            logger.error(f"Error reading bucket {bucket} of {actor_id}: {e}")
            return None
        return ret

    @staticmethod
    def get_attr(
        actor_id: str | None = None,
        bucket: str | None = None,
        name: str | None = None,
        *,
        strict: bool = True,
    ) -> dict[str, Any] | None:
        """One attribute as ``{"data", "timestamp"}``, None when absent.

        A read fault raises ``DbError``; ``strict=False`` answers it with
        None. An expired row is returned (only ``get_attr_strict`` hides it).
        """
        if not actor_id or not bucket or not name:
            return None
        try:
            r = Attribute.get(actor_id, bucket + ":" + name, consistent_read=True)
        except DoesNotExist:
            return None
        except Exception as e:
            if strict:
                raise DbError("attribute get_attr") from e
            logger.error(
                f"Error reading attribute {bucket}/{mask_row_name(name)} of "
                f"{actor_id}: {e}"
            )
            return None
        # Same guard as get_bucket(): the composite key can collide across
        # buckets, and the stored ``bucket`` is what says whose row it is.
        if r.bucket != bucket:
            return None
        return {
            "data": r.data,
            "timestamp": r.timestamp,
        }

    @staticmethod
    def get_attr_strict(
        actor_id: str | None = None, bucket: str | None = None, name: str | None = None
    ) -> dict[str, Any] | None:
        """Point-read one attribute, distinguishing absence from failure.

        ``get_attr()`` collapses every outcome into ``None``: a missing row, a
        throttle, an expired credential and a missing table are
        indistinguishable. That is tolerable for a cache read and wrong for any
        caller whose "row is absent" branch is a decision rather than a
        fallback — the deletion tombstone read being the case in the library.

        Absence returns ``None``; a fault raises ``DbError`` so the caller can
        tell "I looked and it is not there" from "I could not look".

        An expired row reads as absent. DynamoDB's TTL sweep may lag by up to
        48 hours, and a tombstone past its window must stop suppressing writes
        on time rather than whenever the sweeper gets to it.
        """
        if not actor_id or not bucket or not name:
            return None
        try:
            r = Attribute.get(actor_id, bucket + ":" + name, consistent_read=True)
        except DoesNotExist:
            return None
        except Exception as e:
            raise DbError("attribute get_attr_strict") from e
        if r.bucket != bucket:
            return None
        if r.ttl_timestamp is not None and r.ttl_timestamp <= int(time.time()):
            return None
        return {
            "data": r.data,
            "timestamp": r.timestamp,
        }

    @staticmethod
    def set_attr(
        actor_id=None,
        bucket=None,
        name=None,
        data=None,
        timestamp=None,
        ttl_seconds=None,
    ):
        """Sets a data value for a given attribute in a bucket.

        Args:
            actor_id: The actor ID
            bucket: The bucket name
            name: The attribute name
            data: The data to store (JSON-serializable)
            timestamp: Optional timestamp
            ttl_seconds: Optional TTL in seconds from now. If provided,
                         DynamoDB will automatically delete this item after expiry.
                         Note: A 1-hour buffer is added for clock skew safety.

        A falsy ``data`` deletes the row: True when it is gone after the call
        (an absent row counts). A fault raises ``DbError``.
        """
        require_json(data, "attribute data")
        if not actor_id or not name or not bucket:
            return False
        if not data:
            try:
                # Keys and bucket only: a row whose data cannot be read back
                # (see _serialised) must still be deletable.
                item = Attribute.get(
                    actor_id,
                    bucket + ":" + name,
                    consistent_read=True,
                    attributes_to_get=_KEY_FIELDS,
                )
                if item.bucket == bucket:
                    item.delete()
            except DoesNotExist:
                pass
            except Exception as e:
                raise DbError("attribute delete") from e
            return True

        # Calculate TTL timestamp if provided
        ttl_timestamp = None
        if ttl_seconds is not None:
            ttl_timestamp = ttl_deadline(ttl_seconds)

        # Defensive sanitization of data before storing
        from actingweb.db.utils import sanitize_json_data

        data = sanitize_json_data(data, log_source="attribute")

        new = Attribute(
            id=actor_id,
            bucket_name=bucket + ":" + name,
            bucket=bucket,
            name=name,
            data=data,
            timestamp=timestamp,
            ttl_timestamp=ttl_timestamp,
        )
        try:
            # Never over a row another bucket owns under the same key
            # ("a" + "b:c" and "a:b" + "c" share "a:b:c").
            new.save(
                condition=Attribute.id.does_not_exist() | (Attribute.bucket == bucket)
            )
        except PutError as e:
            if _condition_failed(e):
                raise AttributeKeyCollision(bucket, name, actor_id) from e
            raise DbError("attribute set") from e
        except Exception as e:
            raise DbError("attribute set") from e
        return True

    def delete_attr(self, actor_id=None, bucket=None, name=None):
        """Deletes an attribute in a bucket"""
        return self.set_attr(actor_id=actor_id, bucket=bucket, name=name, data=None)

    @staticmethod
    def delete_attr_conditional(actor_id=None, bucket=None, name=None):
        """Atomically delete an attribute, returning True only if THIS call
        removed an existing item.

        The DeleteItem carries a ``attribute_exists(id)`` condition, so when
        two callers race on the same attribute exactly one delete succeeds and
        the other fails its condition check (item already gone). Backs
        single-use/atomic-consume semantics (e.g. mobile-ticket redemption).

        Args:
            actor_id: The actor ID
            bucket: The bucket name
            name: The attribute name

        Returns:
            True if this call removed an existing item, False otherwise
        """
        if not actor_id or not bucket or not name:
            return False
        try:
            # Keys and bucket only: a row whose data cannot be read back
            # can still be consumed.
            item = Attribute.get(
                actor_id,
                bucket + ":" + name,
                consistent_read=True,
                attributes_to_get=_KEY_FIELDS,
            )
        except Exception as e:  # PynamoDB DoesNotExist exception
            _log_unexpected("delete_attr_conditional", actor_id, bucket, name, e)
            return False
        if item.bucket != bucket:
            return False
        try:
            # Condition fails (raises) if a concurrent caller already deleted it.
            item.delete(condition=Attribute.id.exists())
            return True
        except Exception as e:
            _log_unexpected("delete_attr_conditional", actor_id, bucket, name, e)
            return False

    @staticmethod
    def conditional_update_attr(
        actor_id=None,
        bucket=None,
        name=None,
        old_data=None,
        new_data=None,
        timestamp=None,
        ttl_seconds=None,
        *,
        clear_ttl=False,
        strict=False,
    ):  # type: ignore[misc]
        """Conditionally update an attribute only if current data matches old_data.

        This provides atomic compare-and-swap functionality for race-free updates.

        ``old_data`` is compared with the stored data by JSON value
        (``json_values_equal``): key order and number spelling do not
        matter, ``true`` is not ``1``, and a null row matches ``None``. The
        update is then conditioned on the row still holding what was read.

        Args:
            actor_id: The actor ID
            bucket: The bucket name
            name: The attribute name
            old_data: Expected current data value (for comparison)
            new_data: New data to set if current matches old_data
            timestamp: Optional timestamp
            ttl_seconds: When given, the same conditional update sets
                ``ttl_timestamp`` (plus the clock-skew buffer, as ``set_attr``
                does)
            clear_ttl: the same conditional update removes the row's
                ``ttl_timestamp`` (it then never expires); ignored when
                ``ttl_seconds`` is given
            strict: raise ``DbError`` for a fault (4.0); a missing row and
                a failed condition still answer False

        Returns:
            True if update succeeded (current matched old_data), False
            otherwise; without ``strict`` also for a fault
        """
        require_json(new_data, "attribute data")
        if not actor_id or not bucket or not name:
            return False

        bucket_name = bucket + ":" + name

        # Defensive sanitization of data before storing
        from actingweb.db.utils import sanitize_json_data

        old_data = sanitize_json_data(old_data, log_source="attribute")
        new_data = sanitize_json_data(new_data, log_source="attribute")

        if strict:
            # The caller's values are checked before the store is touched:
            # an exception inside the try below is then the store's, and a
            # value JSON cannot order or encode (a non-finite number
            # included) is the caller's TypeError or ValueError, not an
            # outage to be retried forever.
            normalize_json(old_data)
            normalize_json(new_data)

        try:
            # Without strict, an old_data JSON cannot encode answers False.
            wanted = as_json(old_data)
            # Get current item with consistent read
            item = Attribute.get(actor_id, bucket_name, consistent_read=True)
            if item.bucket != bucket:
                return False

            # JSON value equality: key order and number spelling do not
            # matter, and true is not 1 (as in PostgreSQL's jsonb).
            if not json_values_equal(item.data, wanted):
                return False

            # The data matches by value: update on a condition that the row
            # still holds what was read (its stored text, whatever the key
            # order of old_data), so a writer in between makes this lose.
            actions: Sequence[object] = [Attribute.data.set(_serialised(new_data))]
            if timestamp:
                actions = list(actions) + [Attribute.timestamp.set(timestamp)]
            if ttl_seconds is not None:
                actions = list(actions) + [
                    Attribute.ttl_timestamp.set(ttl_deadline(ttl_seconds))
                ]
            elif clear_ttl:
                actions = list(actions) + [Attribute.ttl_timestamp.remove()]

            item.update(
                actions=actions,  # type: ignore[arg-type]
                condition=_stored_data_condition(bucket, name, item.data),
            )
            return True

        except Exception as e:
            # Item doesn't exist or condition check failed (race condition)
            _log_unexpected("conditional_update_attr", actor_id, bucket, name, e)
            if strict and not _is_expected_miss(e):
                raise DbError("attribute conditional update", actor_id) from e
            return False

    @staticmethod
    def create_attr_if_absent(
        actor_id: str | None = None,
        bucket: str | None = None,
        name: str | None = None,
        data: Any = None,
        timestamp: datetime | None = None,
        ttl_seconds: int | None = None,
    ) -> bool:
        """Create an attribute only if no live row holds its name.

        See ``DbAttributeProtocol.create_attr_if_absent`` for the contract.
        One ``PutItem`` conditioned on the key being absent, or on the stored
        row being in the same bucket with a ``ttl_timestamp`` at or before
        now (the expiry rule ``get_attr_strict`` applies). A lost condition
        is followed by one consistent read: JSON-equal stored data means the
        row is this call's own (an SDK retry of a write that landed).
        """
        require_json(data, "attribute data")
        if not actor_id or not bucket or not name:
            raise ValueError("create_attr_if_absent needs actor_id, bucket and name")

        from actingweb.db.utils import sanitize_json_data

        bucket_name = bucket + ":" + name
        data = sanitize_json_data(data, log_source="attribute")
        item = Attribute(
            id=actor_id,
            bucket_name=bucket_name,
            bucket=bucket,
            name=name,
            data=data,
            timestamp=timestamp,
            ttl_timestamp=(
                ttl_deadline(ttl_seconds) if ttl_seconds is not None else None
            ),
        )
        # A lost condition can be followed by the winner's row vanishing before
        # the read-back (a delete, the TTL reaper): the name is then free, so
        # the write is tried once more rather than reported as lost.
        for attempt in range(2):
            now = int(time.time())
            try:
                item.save(
                    condition=Attribute.id.does_not_exist()
                    | ((Attribute.bucket == bucket) & (Attribute.ttl_timestamp <= now))
                )
                return True
            except PutError as e:
                if e.cause_response_code != "ConditionalCheckFailedException":
                    raise DbError("attribute create", actor_id) from e
            except Exception as e:
                raise DbError("attribute create", actor_id) from e

            try:
                stored = Attribute.get(actor_id, bucket_name, consistent_read=True)
            except DoesNotExist:
                if attempt == 0:
                    continue
                return False
            except Exception as e:
                raise DbError("attribute create read-back", actor_id) from e
            # bucket_name is "<bucket>:<name>", so bucket "a:b" + name "c" and
            # bucket "a" + name "b:c" share a key. The row then belongs to the
            # other bucket: a loss, whatever its data.
            if stored.bucket != bucket:
                return False
            return json_values_equal(stored.data, as_json(data))
        return False

    # -- list primitives (thoughts/plans/2026-11-13-attribute-list-v2-port.md)
    #
    # The list core stores strings; each method reads and writes the
    # attribute's ``data`` as given (no sanitising: a compare-and-swap must
    # compare what was written). A row another bucket owns under the same
    # composite key is never read, matched, overwritten or deleted; a put or
    # create that meets one raises ``AttributeKeyCollision``. TTLs are
    # ignored.

    @staticmethod
    def get_attr_range(
        actor_id: str,
        bucket: str,
        lower: str,
        upper: str,
        *,
        keys_only: bool = False,
        consistent_read: bool = True,
    ) -> dict[str, Any]:
        """Rows of ``bucket`` whose name is in ``[lower, upper]`` (bytes)."""
        if not actor_id or not bucket or lower > upper:
            return {}
        condition = Attribute.bucket_name.between(
            bucket + ":" + lower, bucket + ":" + upper
        )
        fields = ["bucket", "name"] if keys_only else ["bucket", "name", "data"]
        results: dict[str, Any] = {}
        try:
            for item in Attribute.query(
                actor_id,
                range_key_condition=condition,
                consistent_read=consistent_read,
                attributes_to_get=fields,
            ):
                if item.bucket != bucket:
                    continue
                results[str(item.name)] = "" if keys_only else item.data
        except Exception as e:
            raise DbError("attribute range read", actor_id) from e
        return results

    @staticmethod
    def get_attr_prefix(
        actor_id: str,
        bucket: str,
        prefix: str,
        *,
        keys_only: bool = False,
        consistent_read: bool = True,
    ) -> dict[str, Any]:
        """Rows of ``bucket`` whose name begins with ``prefix``."""
        if not actor_id or not bucket:
            return {}
        condition = Attribute.bucket_name.startswith(bucket + ":" + prefix)
        fields = ["bucket", "name"] if keys_only else ["bucket", "name", "data"]
        results: dict[str, Any] = {}
        try:
            for item in Attribute.query(
                actor_id,
                range_key_condition=condition,
                consistent_read=consistent_read,
                attributes_to_get=fields,
            ):
                if item.bucket != bucket:
                    continue
                results[str(item.name)] = "" if keys_only else item.data
        except Exception as e:
            raise DbError("attribute prefix read", actor_id) from e
        return results

    @staticmethod
    def get_last_attr_in_range(
        actor_id: str, bucket: str, lower: str, upper: str
    ) -> str | None:
        """The greatest name of ``bucket`` in ``[lower, upper]``, or None.
        Reads backwards past rows another bucket owns."""
        if not actor_id or not bucket or lower > upper:
            return None
        condition = Attribute.bucket_name.between(
            bucket + ":" + lower, bucket + ":" + upper
        )
        try:
            for item in Attribute.query(
                actor_id,
                range_key_condition=condition,
                consistent_read=True,
                scan_index_forward=False,
                attributes_to_get=["bucket", "name"],
                # Small pages: the first row usually answers, and a page
                # without a limit reads up to 1 MB.
                page_size=10,
            ):
                if item.bucket == bucket:
                    return str(item.name)
        except Exception as e:
            raise DbError("attribute last-in-range read", actor_id) from e
        return None

    @staticmethod
    def get_attr_range_page(
        actor_id: str,
        bucket: str,
        lower: str,
        upper: str,
        *,
        limit: int,
        reverse: bool = False,
        exclusive_start: str | None = None,
    ) -> tuple[list[tuple[str, Any]], str | None]:
        """A page of ``bucket``'s rows in byte order — see
        ``DbAttributeProtocol.get_attr_range_page``. Rows another bucket
        owns under a colliding key are skipped before they count; after
        ``10 * limit`` rows scanned the read stops with a continuation."""
        from actingweb.db.dynamodb.property import _page_bounds

        lo, hi = _page_bounds(lower, upper, reverse, exclusive_start)
        if not actor_id or not bucket or limit < 1 or lo is None or hi is None:
            return [], None
        prefix = bucket + ":"
        cap = 10 * limit
        out: list[tuple[str, Any]] = []
        scanned = 0
        last: str | None = None
        try:
            for item in Attribute.query(
                actor_id,
                range_key_condition=Attribute.bucket_name.between(
                    prefix + lo, prefix + hi
                ),
                consistent_read=True,
                scan_index_forward=not reverse,
                page_size=limit + 1,
            ):
                key = str(item.bucket_name)[len(prefix) :]
                if key == exclusive_start:
                    continue
                scanned += 1
                last = key
                if item.bucket == bucket:
                    out.append((str(item.name), item.data))
                    if len(out) == limit:
                        return out, None
                if scanned >= cap:
                    return out, last
        except Exception as e:
            raise DbError("attribute range page read", actor_id) from e
        return out, None

    @staticmethod
    def _owner(actor_id: str, bucket: str, name: str) -> str | None:
        """The bucket that owns the row at this key, or None when absent."""
        try:
            stored = Attribute.get(actor_id, bucket + ":" + name, consistent_read=True)
        except DoesNotExist:
            return None
        return str(stored.bucket)

    @staticmethod
    def create_attr_if_not_exists(
        actor_id: str, bucket: str, name: str, data: Any
    ) -> bool:
        """Create the row; True only when this call created it. False when
        the bucket already holds the name (whatever its data or TTL)."""
        require_json(data, "attribute data")
        item = Attribute(
            id=actor_id,
            bucket_name=bucket + ":" + name,
            bucket=bucket,
            name=name,
            data=data,
        )
        try:
            item.save(condition=Attribute.id.does_not_exist())
            return True
        except PutError as e:
            if not _condition_failed(e):
                raise DbError("attribute create", actor_id) from e
        except Exception as e:
            raise DbError("attribute create", actor_id) from e
        try:
            owner = DbAttribute._owner(actor_id, bucket, name)
        except Exception as e:
            raise DbError("attribute create read-back", actor_id) from e
        if owner is not None and owner != bucket:
            raise AttributeKeyCollision(bucket, name, actor_id)
        return False

    @staticmethod
    def create_attrs_if_not_exist(
        actor_id: str, bucket: str, rows: dict[str, Any]
    ) -> set[str]:
        """``create_attr_if_not_exists`` for each row: the names this call
        created. One conditional put per row (DynamoDB has no conditional
        batch write)."""
        require_json(rows, "attribute data")
        return {
            name
            for name, data in rows.items()
            if DbAttribute.create_attr_if_not_exists(actor_id, bucket, name, data)
        }

    @staticmethod
    def _matching_row(
        actor_id: str, bucket: str, name: str, expected: Any, op: str
    ) -> tuple[Attribute | None, Any]:
        """The row to write and the condition that it is still as read.

        A string ``expected`` (what list storage passes) is compared as
        given by the write's own condition: no read. Any other value is
        sanitised, round-tripped through JSON and compared by value with a
        consistent read of the row; ``(None, None)`` when there is no row,
        another bucket owns it or it holds something else. A read fault
        raises ``DbError``.
        """
        if isinstance(expected, str):
            item = Attribute(id=actor_id, bucket_name=bucket + ":" + name)
            return item, _stored_data_condition(bucket, name, expected)
        from actingweb.db.utils import sanitize_json_data

        wanted = as_json(sanitize_json_data(expected, log_source="attribute"))
        try:
            item = Attribute.get(actor_id, bucket + ":" + name, consistent_read=True)
        except DoesNotExist:
            return None, None
        except Exception as e:
            raise DbError(op, actor_id) from e
        if item.bucket != bucket or not json_values_equal(item.data, wanted):
            return None, None
        return item, _stored_data_condition(bucket, name, item.data)

    @staticmethod
    def set_attr_if_data_equals(
        actor_id: str, bucket: str, name: str, expected: Any, data: Any
    ) -> bool:
        """Replace the row's data when it equals ``expected`` by JSON value;
        False when it differs, the row is absent, or another bucket owns it.
        A string ``expected`` costs one conditional write; any other value a
        consistent read first (see ``_matching_row``)."""
        require_json(data, "attribute data")
        require_json(expected, "attribute data")
        item, condition = DbAttribute._matching_row(
            actor_id, bucket, name, expected, "attribute compare-and-swap"
        )
        if item is None:
            return False
        try:
            item.update(
                actions=[Attribute.data.set(_serialised(data))], condition=condition
            )
            return True
        except UpdateError as e:
            if _condition_failed(e):
                return False
            raise DbError("attribute compare-and-swap", actor_id) from e
        except Exception as e:
            raise DbError("attribute compare-and-swap", actor_id) from e

    @staticmethod
    def delete_attr_if_data_equals(
        actor_id: str, bucket: str, name: str, expected: Any
    ) -> bool:
        """Delete the row when its data equals ``expected`` by JSON value;
        False when it differs, the row is absent, or another bucket owns it.
        A string ``expected`` costs one conditional delete; any other value
        a consistent read first (see ``_matching_row``)."""
        require_json(expected, "attribute data")
        item, condition = DbAttribute._matching_row(
            actor_id, bucket, name, expected, "attribute conditional delete"
        )
        if item is None:
            return False
        try:
            item.delete(condition=condition)
            return True
        except DeleteError as e:
            if _condition_failed(e):
                return False
            raise DbError("attribute conditional delete", actor_id) from e
        except Exception as e:
            raise DbError("attribute conditional delete", actor_id) from e

    @staticmethod
    def delete_attrs(actor_id: str, bucket: str, names: list[str]) -> None:
        """Delete each named row of ``bucket`` (absent ones are fine). One
        delete per row, conditioned on the bucket, so a row another bucket
        owns stays."""
        for name in names:
            item = Attribute(id=actor_id, bucket_name=bucket + ":" + name)
            try:
                item.delete(condition=Attribute.bucket == bucket)
            except DeleteError as e:
                if _condition_failed(e):
                    continue
                raise DbError("attribute batch delete", actor_id) from e
            except Exception as e:
                raise DbError("attribute batch delete", actor_id) from e

    @staticmethod
    def put_attr(actor_id: str, bucket: str, name: str, data: Any) -> None:
        """Write the row unconditionally within the bucket. A falsy ``data``
        is refused (``ValueError``), never turned into a delete."""
        require_json(data, "attribute data")
        if not data:
            raise ValueError("put_attr does not store falsy data")
        item = Attribute(
            id=actor_id,
            bucket_name=bucket + ":" + name,
            bucket=bucket,
            name=name,
            data=data,
        )
        try:
            item.save(
                condition=Attribute.id.does_not_exist() | (Attribute.bucket == bucket)
            )
        except PutError as e:
            if _condition_failed(e):
                raise AttributeKeyCollision(bucket, name, actor_id) from e
            raise DbError("attribute put", actor_id) from e
        except Exception as e:
            raise DbError("attribute put", actor_id) from e

    @staticmethod
    def delete_bucket(actor_id=None, bucket=None):
        """Deletes an entire bucket

        Carries ``get_bucket()``'s guard, and needs it more: without the
        delimiter and the exact ``t.bucket`` compare this deletes the rows of
        every bucket that has this one as a prefix. ``RemotePeerStore``
        deletes bucket ``remote:{peer_id}`` on trust teardown and most call
        sites build that id with ``validate_peer_id=False``, so ending trust
        with peer ``abc`` would destroy peer ``abcd``'s dataset. Same guard as
        ``delete_by_chain()`` below.
        """
        if not actor_id or not bucket:
            return False
        try:
            for t in Attribute.query(
                actor_id,
                Attribute.bucket_name.startswith(bucket + ":"),
                consistent_read=True,
                attributes_to_get=_KEY_FIELDS,
            ):
                if t.bucket != bucket:
                    continue
                t.delete()
                # An account wipe's finisher renews its claim here (4.2).
                pacing.report_progress()
        except DbError:
            raise  # a progress hook's own (DeletionInProgress, a stop)
        except Exception as e:
            raise DbError("attribute delete_bucket") from e
        return True

    @staticmethod
    def delete_expired(now_epoch=None, buckets=None):  # type: ignore[misc]
        """Purge TTL-expired attributes.

        DynamoDB deletes expired items automatically when TTL is enabled on the
        ``ttl_timestamp`` attribute of the table (recommended; the field is
        written with a clock-skew buffer for exactly this purpose). A
        backend-driven purge here would require a full-table ``Scan``, which is
        intentionally avoided, so this relies on native TTL and reports 0
        deletions. Ensure DynamoDB TTL is enabled on the attributes table.

        Args:
            now_epoch: Ignored (native TTL uses the stored ttl_timestamp).
            buckets: Ignored.

        Returns:
            0 — deletion is handled asynchronously by DynamoDB TTL.
        """
        return 0

    @staticmethod
    def delete_by_chain(actor_id=None, buckets=None, chain_id=None, defer_name=None):  # type: ignore[misc]
        """Delete attributes whose stored ``data['chain_id']`` matches chain_id.

        Backs refresh-token family (chain) revocation. DynamoDB has no secondary
        index on the JSON-embedded ``chain_id``, so this queries the (shared)
        token buckets and filters in memory.

        **Cost.** Chain revocation is routine, not rare: every SPA logout and
        ``/oauth/revoke`` runs it, besides the theft response. It is acceptable
        while the two SPA token buckets together stay under about 1 MB (about
        3,000 rows, one page each; at most about 250 RCU per call). A WARNING
        is logged once per call when one bucket holds more than
        ``CHAIN_SCAN_WARN_ROWS`` rows. Beyond that budget the optimization is
        a GSI on a promoted top-level ``chain_id`` attribute.

        Args:
            actor_id: Storage partition id (the system actor the tokens live under).
            buckets: Bucket whitelist (the SPA access + refresh token buckets).
            chain_id: The refresh-token family identifier to delete.
            defer_name: A row name deleted after every other matching row, so
                a fault part-way (items are deleted one by one) leaves it in
                place for the caller to retry from.

        Returns:
            Number of items deleted.

        Raises:
            Exception: a query or delete failed. It is raised, never skipped:
                a non-zero count from one bucket would otherwise hide a
                bucket that was not swept.
        """
        if not actor_id or not chain_id or not buckets:
            return 0
        deleted = 0
        deferred = []
        for bucket in buckets:
            scanned = 0
            # ``bucket + ":"``: the row-key delimiter ``get_bucket`` and
            # ``delete_bucket`` use, so a sibling bucket sharing the prefix
            # (``spa_access_tokens_x``) is not read.
            for t in Attribute.query(
                actor_id,
                Attribute.bucket_name.startswith(bucket + ":"),
                consistent_read=True,
            ):
                scanned += 1
                data = t.data
                if (
                    t.bucket == bucket
                    and isinstance(data, dict)
                    and data.get("chain_id") == chain_id
                ):
                    if defer_name is not None and t.name == defer_name:
                        deferred.append(t)
                        continue
                    t.delete()
                    deleted += 1
            if scanned > CHAIN_SCAN_WARN_ROWS:
                logger.warning(
                    f"Chain revocation scanned {scanned} rows in bucket "
                    f"{bucket}; past {CHAIN_SCAN_WARN_ROWS} rows the per-call "
                    f"scan is outgrowing its budget. Promote chain_id to a "
                    f"top-level attribute with a GSI."
                )
        for t in deferred:
            t.delete()
            deleted += 1
        return deleted

    def __init__(self):
        ensure_table(Attribute)


class DbAttributeBucketList:
    """
    DbAttributeBucketList handles multiple buckets

    The  actor_id must always be set.
    """

    @staticmethod
    def fetch(
        actor_id: str | None = None, *, strict: bool = True
    ) -> dict[str, dict[str, dict[str, Any]]] | None:
        """Retrieves all the attributes of an actor_id from the database.

        A read fault raises ``DbError``; ``strict=False`` answers it with None.
        """
        if not actor_id:
            return None
        ret = {}
        try:
            for t in Attribute.query(actor_id):
                if t.bucket not in ret:
                    ret[t.bucket] = {}
                ret[t.bucket][t.name] = {
                    "data": t.data,
                    "timestamp": t.timestamp,
                }
        except Exception as e:
            if strict:
                raise DbError("attribute bucket list fetch") from e
            logger.error(f"Error reading the attributes of {actor_id}: {e}")
            return None
        return ret

    @staticmethod
    def fetch_timestamps(
        actor_id: str | None = None, *, strict: bool = True
    ) -> dict[str, Any] | None:
        """Retrieves timestamps for all buckets of an actor_id.

        A read fault raises ``DbError``; ``strict=False`` answers it with None.
        """
        if not actor_id:
            return None
        ret = {}
        try:
            for t in Attribute.query(actor_id):
                if t.bucket not in ret:
                    ret[t.bucket] = t.timestamp
        except Exception as e:
            if strict:
                raise DbError("attribute bucket list fetch_timestamps") from e
            logger.error(f"Error reading the attribute timestamps of {actor_id}: {e}")
            return None
        return ret

    @staticmethod
    def delete(actor_id=None):
        """Deletes all the attributes of an actor. A fault raises ``DbError``."""
        if not actor_id:
            return False
        try:
            for t in Attribute.query(actor_id, attributes_to_get=_KEY_FIELDS):
                t.delete()
                # An account wipe's finisher renews its claim here (4.2).
                pacing.report_progress()
        except DbError:
            raise  # a progress hook's own (DeletionInProgress, a stop)
        except Exception as e:
            raise DbError("attribute bucket list delete") from e
        return True

    def __init__(self):
        ensure_table(Attribute)
