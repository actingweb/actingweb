"""PostgreSQL implementation of property database operations."""

import logging
from typing import Any

from actingweb.db.exceptions import DbError
from actingweb.db.postgresql.connection import get_connection

logger = logging.getLogger(__name__)

# Version history and list pages (4.1) read names in byte order within an
# actor's partition; this index serves those reads (revision b8c9d0e1f2a3).
# check_ready() requires it on every PostgreSQL deployment.
NAME_INDEX = "ix_properties_name_c"
NAME_INDEX_REVISION = "b8c9d0e1f2a3"
NAME_INDEX_COLUMNS = '(id, name COLLATE "C")'


NAME_INDEX_CREATE = (
    f"CREATE INDEX CONCURRENTLY {NAME_INDEX} ON properties {NAME_INDEX_COLUMNS}"
)


def _rebuild_hint(*, drop: bool) -> str:
    """A fix that works whether or not the revision is recorded (at head,
    ``alembic upgrade head`` is a no-op)."""
    first = f"'DROP INDEX CONCURRENTLY {NAME_INDEX}', then " if drop else ""
    return (
        f"run 'alembic upgrade head'; if revision {NAME_INDEX_REVISION} is "
        f"already applied, run {first}'{NAME_INDEX_CREATE}'"
    )


def name_index_problems() -> list[str]:
    """What keeps the byte-order name reads from being bounded on this
    schema: the index missing, INVALID, or with that name but not a b-tree
    on ``properties`` keyed ``(id, name COLLATE "C")`` without a predicate.
    Storage options and INCLUDE columns do not matter. ``[]`` when ready.
    Raises on a fault (``check_ready()`` refuses then too)."""
    from actingweb.db.postgresql.connection import get_schema_name

    schema = get_schema_name()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT i.indisvalid, t.relname, am.amname, i.indpred IS NULL, "
                "(SELECT array_agg(a.attname ORDER BY k.n) "
                " FROM unnest(i.indkey::smallint[]) WITH ORDINALITY k(attnum, n) "
                " JOIN pg_attribute a ON a.attrelid = i.indrelid "
                " AND a.attnum = k.attnum WHERE k.n <= i.indnkeyatts), "
                "(SELECT array_agg(coalesce(co.collname, '') ORDER BY k.n) "
                " FROM unnest(i.indcollation::oid[]) WITH ORDINALITY k(coll, n) "
                " LEFT JOIN pg_collation co ON co.oid = k.coll), "
                "i.indnkeyatts "
                "FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid "
                "JOIN pg_class t ON t.oid = i.indrelid "
                "JOIN pg_am am ON am.oid = c.relam "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relname = %s AND n.nspname = %s",
                (NAME_INDEX, schema),
            )
            index = cur.fetchone()
    if index is None:
        return [f"the index {NAME_INDEX} is missing: {_rebuild_hint(drop=False)}"]
    valid, table, method, no_predicate, keys, collations, key_count = index
    shaped = (
        table == "properties"
        and method == "btree"
        and no_predicate
        and key_count == 2
        and list(keys or []) == ["id", "name"]
        and len(collations or []) >= 2
        and collations[1] in ("C", "POSIX")
    )
    if not valid:
        # A CREATE INDEX CONCURRENTLY that waits for older transactions
        # holds no lock on the index, so a running build and a failed one
        # look the same from here.
        return [
            f"the index {NAME_INDEX} is INVALID: a concurrent build failed "
            "part-way or is still running. If 'alembic upgrade head' is still "
            "running, wait for it to finish; otherwise run it again, which "
            f"drops and rebuilds the index, or 'REINDEX INDEX CONCURRENTLY "
            f"{NAME_INDEX}'"
        ]
    if not shaped:
        return [
            f"the index {NAME_INDEX} is not a b-tree on properties "
            f"{NAME_INDEX_COLUMNS} without a predicate (found: {method} on "
            f"{table} ({', '.join(keys or [])})): {_rebuild_hint(drop=True)}"
        ]
    return []


def _range_page_sql(table_clause: str, select: str) -> dict[tuple[bool, bool], str]:
    """The four page statements, keyed ``(reverse, started)``: one per
    direction, with and without an exclusive start. Constants, so the
    ``EXPLAIN`` test prepares exactly what runs."""
    out: dict[tuple[bool, bool], str] = {}
    for reverse in (False, True):
        for started in (False, True):
            past = (
                ('AND name COLLATE "C" ' + ("<" if reverse else ">") + " %s ")
                if started
                else ""
            )
            out[(reverse, started)] = (
                f"SELECT {select} WHERE {table_clause} "
                'AND name COLLATE "C" >= %s AND name COLLATE "C" <= %s '
                f"{past}"
                'ORDER BY name COLLATE "C" '
                + ("DESC" if reverse else "ASC")
                + " LIMIT %s"
            )
    return out


RANGE_PAGE_SQL = _range_page_sql("id = %s", "name, value FROM properties")


def _backoff(attempt: int) -> None:
    """A short, jittered wait before retrying a transaction that lost a
    deadlock or serialization check (both writers retrying at once would
    meet again)."""
    import random
    import time

    time.sleep(random.uniform(0.01, 0.05) * (attempt + 1))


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
    DbProperty does all the db operations for property objects.

    The actor_id must always be set. get(), set() and
    get_actor_id_from_property() will set a new internal handle
    that will be reused by set() (overwrite property) and
    delete().
    """

    handle: dict[str, Any] | None

    # PostgreSQL has no practical row cap for a property value, so the
    # property-list layer never spans items and sets no ceiling here unless
    # the application configures one (Config.list_item_max_bytes).
    MAX_ROW_BYTES: int | None = None

    def __init__(self, *, indexed_properties: list[str]) -> None:
        """Initialize DbProperty.

        Args:
            indexed_properties: Property names that support reverse lookup.
                Required: the names come from ``Config.indexed_properties``
                (use :func:`actingweb.db.get_property`), never from the
                environment, so a direct construction cannot silently
                disagree with the configured set.
        """
        self.handle = None
        self._indexed_properties = list(indexed_properties)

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
        """
        Get property value.

        Args:
            actor_id: The actor ID
            name: The property name

        Returns:
            Property value as string, or None if not found

        Raises:
            DbError: On a backend fault. Only row absence returns None.
        """
        if not actor_id or not name:
            return None

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT id, name, value
                        FROM properties
                        WHERE id = %s AND name = %s
                        """,
                        (actor_id, name),
                    )
                    row = cur.fetchone()

                    if row:
                        self.handle = {
                            "id": row[0],
                            "name": row[1],
                            "value": row[2],
                        }
                        return row[2]
                    else:
                        return None
        except Exception as e:
            logger.error(f"Error retrieving property {actor_id}/{name}: {e}")
            raise DbError("property read", actor_id) from e

    def get_actor_id_from_property(
        self,
        name: str | None = None,
        value: str | None = None,
        *,
        strict: bool = True,
    ) -> str | None:
        """
        Reverse lookup: find actor by property value.

        Resolved through the ``property_lookup`` table.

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
            # Only properties configured via with_indexed_properties()
            # support reverse lookup.
            logger.warning(
                f"Reverse lookup requested for non-indexed property "
                f"'{name}' — add it to with_indexed_properties() (or "
                f"INDEXED_PROPERTIES) to enable reverse lookup; "
                f"returning None"
            )
            return None

        from actingweb.db.postgresql.property_lookup import DbPropertyLookup

        lookup = DbPropertyLookup()
        actor_id = lookup.get(property_name=name, value=value)

        if actor_id:
            # Load the property into self.handle for subsequent operations
            try:
                with get_connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            SELECT id, name, value
                            FROM properties
                            WHERE id = %s AND name = %s
                            """,
                            (actor_id, name),
                        )
                        row = cur.fetchone()
                        if row:
                            self.handle = {
                                "id": row[0],
                                "name": row[1],
                                "value": row[2],
                            }
                        else:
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
        """
        Set property value (empty value deletes).

        Args:
            actor_id: The actor ID
            name: Property name
            value: Property value (None or empty string deletes)

        Returns:
            True on success, False only for a missing name or actor id.

        Raises:
            DbError: on a backend fault. The property write and its lookup
                row commit together or not at all.
        """
        if not name:
            return False

        # One encoding for every property write (plain and conditional)
        value = _serialize_property_value(value)

        # Empty value means delete
        if value is None:
            if actor_id and self._should_index_property(name):
                self._delete_indexed(actor_id, name)
            elif self.get(actor_id=actor_id, name=name):
                self.delete()  # This will also delete lookup entry
            return True

        if not actor_id:
            return False

        if self._should_index_property(name):
            self._set_indexed(actor_id, name, value)
            return True

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    # Use INSERT ... ON CONFLICT to upsert
                    cur.execute(
                        """
                        INSERT INTO properties (id, name, value)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (id, name)
                        DO UPDATE SET value = EXCLUDED.value
                        """,
                        (actor_id, name, value),
                    )
                conn.commit()

            # Update handle
            self.handle = {
                "id": actor_id,
                "name": name,
                "value": value,
            }
            return True
        except Exception as e:
            raise DbError("property set", actor_id) from e

    # Attempts of one indexed write: a concurrent first insert of the same
    # (actor, name), and a deadlock or serialization failure between two
    # transactions, retry the whole transaction.
    INDEXED_WRITE_ATTEMPTS = 3

    def _set_indexed(self, actor_id: str, name: str, value: str) -> None:
        """Write an indexed property and its lookup row in one transaction.

        The stored value is read ``FOR UPDATE`` inside the transaction, so
        two writers of one (actor, name) serialise and each releases the
        lookup row of the value it actually replaced (a value read earlier,
        outside, could be stale and leave the loser's row behind).
        """
        import psycopg

        for attempt in range(self.INDEXED_WRITE_ATTEMPTS):
            try:
                with get_connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            SELECT value FROM properties
                            WHERE id = %s AND name = %s
                            FOR UPDATE
                            """,
                            (actor_id, name),
                        )
                        row = cur.fetchone()
                        old_value = str(row[0]) if row and row[0] else None
                        if row is None:
                            cur.execute(
                                """
                                INSERT INTO properties (id, name, value)
                                VALUES (%s, %s, %s)
                                ON CONFLICT (id, name) DO NOTHING
                                """,
                                (actor_id, name, value),
                            )
                            if not cur.rowcount:
                                # A concurrent first insert won: read it
                                # (locked) on the next attempt.
                                conn.rollback()
                                continue
                        else:
                            cur.execute(
                                """
                                UPDATE properties SET value = %s
                                WHERE id = %s AND name = %s
                                """,
                                (value, actor_id, name),
                            )
                        self._update_lookup_entry_in_transaction(
                            cur, actor_id, name, old_value, value
                        )
                    conn.commit()
                self.handle = {"id": actor_id, "name": name, "value": value}
                return
            except (
                psycopg.errors.DeadlockDetected,
                psycopg.errors.SerializationFailure,
            ):
                _backoff(attempt)
                continue
            except Exception as e:
                raise DbError("property set", actor_id) from e
        logger.error(
            f"PROPERTY_WRITE_RACE_EXHAUSTED: property={name} actor={actor_id} "
            f"attempts={self.INDEXED_WRITE_ATTEMPTS}"
        )
        raise DbError(
            f"property write: lost {self.INDEXED_WRITE_ATTEMPTS} races", actor_id
        )

    def _delete_indexed(self, actor_id: str, name: str) -> None:
        """Delete an indexed property and release the lookup row of the value
        it held at the delete (``RETURNING``), not a handle's. A deadlock with
        a concurrent takeover (which holds the lookup row and waits on this
        property row) retries the transaction."""
        import psycopg

        for attempt in range(self.INDEXED_WRITE_ATTEMPTS):
            try:
                with get_connection() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            DELETE FROM properties
                            WHERE id = %s AND name = %s
                            RETURNING value
                            """,
                            (actor_id, name),
                        )
                        row = cur.fetchone()
                        if row and row[0]:
                            self._delete_lookup_entry_in_transaction(
                                cur, actor_id, name, str(row[0])
                            )
                    conn.commit()
                self.handle = None
                return
            except (
                psycopg.errors.DeadlockDetected,
                psycopg.errors.SerializationFailure,
            ):
                _backoff(attempt)
                continue
            except Exception as e:
                raise DbError("property delete", actor_id) from e
        logger.error(
            f"PROPERTY_WRITE_RACE_EXHAUSTED: property={name} actor={actor_id} "
            f"attempts={self.INDEXED_WRITE_ATTEMPTS} (delete)"
        )
        raise DbError(
            f"property delete: lost {self.INDEXED_WRITE_ATTEMPTS} races", actor_id
        )

    def _update_lookup_entry_in_transaction(
        self, cur: Any, actor_id: str, name: str, old_value: str | None, new_value: str
    ) -> None:
        """
        Update lookup table entry within a transaction (delete old, create new).

        Args:
            cur: Database cursor (within active transaction)
            actor_id: Actor ID
            name: Property name
            old_value: Previous property value
            new_value: New property value

        The new value is claimed through
        :func:`~actingweb.db.postgresql.property_lookup.claim_in_transaction`,
        which also takes over a row whose owner no longer holds the value, for
        a changed value and an unchanged one alike (a value stored during a
        collision has no row; once the other actor lets it go, this write
        indexes it).

        A failed statement raises: it has aborted the transaction, so the
        caller's commit would roll the property write back while reporting
        success. The caller's transaction rolls back and raises instead.
        """
        from .property_lookup import claim_in_transaction

        try:
            # Delete old lookup entry if exists (a DELETE of no row is no error)
            if old_value and old_value != new_value:
                cur.execute(
                    """
                    DELETE FROM property_lookup
                    WHERE property_name = %s AND value = %s AND actor_id = %s
                    """,
                    (name, old_value, actor_id),
                )
            claim_in_transaction(cur, name, new_value, actor_id)
        except Exception as e:
            logger.error(
                f"LOOKUP_TABLE_SYNC_FAILED: actor={actor_id} property={name} "
                f"old_value_len={len(old_value) if old_value else 0} "
                f"new_value_len={len(new_value)} error={e}"
            )
            raise

    def _delete_lookup_entry_in_transaction(
        self, cur: Any, actor_id: str | None, name: str, value: str
    ) -> None:
        """
        Delete lookup table entry within a transaction.

        Args:
            cur: Database cursor (within active transaction)
            actor_id: Actor ID
            name: Property name
            value: Property value

        A failed statement raises, for the reason
        ``_update_lookup_entry_in_transaction`` gives.
        """
        try:
            cur.execute(
                """
                DELETE FROM property_lookup
                WHERE property_name = %s AND value = %s AND actor_id = %s
                """,
                (name, value, actor_id),
            )
        except Exception as e:
            logger.warning(
                f"LOOKUP_DELETE_FAILED: actor={actor_id} property={name} "
                f"value_len={len(value)} error={e}"
            )
            raise

    def delete(self) -> bool:
        """
        Delete property using self.handle.

        Returns:
            True when the row is gone after the call (an already-absent row
            counts), False without a handle

        Raises:
            DbError: on a backend fault
        """
        if not self.handle:
            return False

        actor_id = self.handle.get("id")
        name = self.handle.get("name")
        value = self.handle.get("value")

        if not actor_id or not name:
            logger.error("DbProperty handle missing id or name field")
            return False

        if self._should_index_property(name):
            # Releases the lookup row of the value stored at the delete,
            # whatever this handle last read.
            self._delete_indexed(actor_id, name)
            return True

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    # Delete property
                    cur.execute(
                        """
                        DELETE FROM properties
                        WHERE id = %s AND name = %s
                        """,
                        (actor_id, name),
                    )

                    # Delete lookup entry if property is indexed
                    if name and value and self._should_index_property(name):
                        self._delete_lookup_entry_in_transaction(
                            cur, actor_id, name, value
                        )

                conn.commit()

            self.handle = None
            return True
        except Exception as e:
            raise DbError("property delete", actor_id) from e

    def get_range(
        self,
        actor_id: str | None = None,
        lower: str | None = None,
        upper: str | None = None,
        keys_only: bool = False,
        consistent_read: bool = True,
    ) -> dict[str, str]:
        """Range-read rows whose name is in ``[lower, upper]`` (inclusive).

        See ``DbPropertyProtocol.get_range`` for the contract. Uses a range
        comparison (``>=``/``<=``), never ``LIKE`` — no escaping surface.

        ``consistent_read`` is accepted and ignored: PostgreSQL reads are
        consistent by construction, there is no eventually-consistent read
        mode to opt into. It's part of the protocol (DynamoDB's callers
        pass it uniformly) rather than a DynamoDB detail leaking upward.
        """
        if not actor_id or lower is None or upper is None:
            return {}

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    if keys_only:
                        cur.execute(
                            """
                            SELECT name
                            FROM properties
                            WHERE id = %s
                              AND name COLLATE "C" >= %s
                              AND name COLLATE "C" <= %s
                            """,
                            (actor_id, lower, upper),
                        )
                        return {row[0]: "" for row in cur.fetchall()}
                    cur.execute(
                        """
                        SELECT name, value
                        FROM properties
                        WHERE id = %s
                          AND name COLLATE "C" >= %s
                          AND name COLLATE "C" <= %s
                        """,
                        (actor_id, lower, upper),
                    )
                    return {row[0]: row[1] for row in cur.fetchall()}
        except Exception as e:
            logger.error(f"Error range-reading properties for actor {actor_id}: {e}")
            raise DbError("property range read", actor_id) from e

    def get_prefix(
        self,
        actor_id: str | None = None,
        prefix: str | None = None,
        keys_only: bool = False,
        consistent_read: bool = True,
    ) -> dict[str, str]:
        """Read rows whose name begins with ``prefix``.

        See ``DbPropertyProtocol.get_prefix`` for the contract.

        ``starts_with(name, %s)`` with a BOUND parameter, deliberately not a
        ``COLLATE "C"`` bound pair like ``get_range`` above. A range needs an
        exact inclusive upper bound and a prefix has none — the same argument
        that rejects ``list:~`` as a sentinel rejects any synthesised bound
        here. Verified on a live PostgreSQL 16.11 under both the database's
        libc ``en_US.utf8`` collation and ``en-US-x-icu``:

        =========================================  =============  ==========
        expression                                 libc en_US     ICU en-US
        =========================================  =============  ==========
        ``'a' < '{'``                              true           **false**
        ``'a-a' < 'a+a'``                          false          **true**
        ``starts_with('list:a-b', 'list:a-')``     true           true
        ``starts_with('list:aXb', 'list:a-')``     false          false
        ``starts_with(U&'cafe\0301x', 'café')``    false          false
        =========================================  =============  ==========

        Ordering flips between the two collations; ``starts_with`` does not.
        It is byte-exact, folds no punctuation, and normalizes nothing — which
        is also what makes it agree with DynamoDB's ``begins_with``.

        NOT ``LIKE``, so there is no ``%``/``_``/escape surface at all:
        ``starts_with('list:memoryXa', 'list:memory_')`` is ``false``, i.e.
        ``_`` is a literal underscore. Worth stating, because every family
        prefix a caller is likely to pass contains one.

        ``starts_with`` is PostgreSQL 11+; the project floor is 12+.
        ``consistent_read`` is accepted and ignored, as for ``get_range``.

        The empty prefix returns ``{}`` before reaching SQL. PostgreSQL's
        ``starts_with(x, '')`` is ``true`` for every row — it would silently
        become the whole-partition dump this method exists to avoid, and
        would disagree with DynamoDB, which raises.
        """
        if not actor_id or not prefix:
            return {}

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    if keys_only:
                        cur.execute(
                            """
                            SELECT name
                            FROM properties
                            WHERE id = %s AND starts_with(name, %s)
                            """,
                            (actor_id, prefix),
                        )
                        return {row[0]: "" for row in cur.fetchall()}
                    cur.execute(
                        """
                        SELECT name, value
                        FROM properties
                        WHERE id = %s AND starts_with(name, %s)
                        """,
                        (actor_id, prefix),
                    )
                    return {row[0]: row[1] for row in cur.fetchall()}
        except Exception as e:
            logger.error(f"Error prefix-reading properties for actor {actor_id}: {e}")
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

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO properties (id, name, value)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (id, name) DO NOTHING
                        """,
                        (actor_id, name, serialized),
                    )
                    created = cur.rowcount == 1
                conn.commit()
            if created:
                self.handle = {"id": actor_id, "name": name, "value": serialized}
            return created
        except Exception as e:
            logger.error(
                f"Error conditionally creating property {actor_id}/{name}: {e}"
            )
            raise DbError("property conditional create", actor_id) from e

    def delete_if_value_equals(
        self, actor_id: str | None = None, name: str | None = None, value: Any = None
    ) -> bool:
        """Conditionally delete — see ``DbPropertyProtocol.delete_if_value_equals``.

        A zero rowcount covers both "someone changed it" and "someone
        already deleted it"; both mean the same thing to the caller.
        """
        if not actor_id or not name or value is None:
            return False

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        DELETE FROM properties
                        WHERE id = %s AND name = %s AND value = %s
                        """,
                        (actor_id, name, value),
                    )
                    deleted = cur.rowcount == 1
                conn.commit()
            if deleted and isinstance(self.handle, dict):
                if (
                    self.handle.get("id") == actor_id
                    and self.handle.get("name") == name
                ):
                    self.handle = None
            return deleted
        except Exception as e:
            logger.error(
                f"Error conditionally deleting property {actor_id}/{name}: {e}"
            )
            raise DbError("property conditional delete", actor_id) from e

    def set_if_value_equals(
        self,
        actor_id: str | None = None,
        name: str | None = None,
        expected: Any = None,
        value: Any = None,
    ) -> bool:
        """Conditionally set — see ``DbPropertyProtocol.set_if_value_equals``.

        A single atomic ``UPDATE ... WHERE value = %s``, mirroring
        ``delete_if_value_equals`` above: a zero rowcount covers both "the
        value changed" and "the row is gone" the same way.
        """
        if not actor_id or not name or expected is None or value is None:
            return False
        value = _serialize_property_value(value)
        if value is None:
            return False

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE properties
                        SET value = %s
                        WHERE id = %s AND name = %s AND value = %s
                        """,
                        (value, actor_id, name, expected),
                    )
                    updated = cur.rowcount == 1
                conn.commit()
            if updated:
                self.handle = {"id": actor_id, "name": name, "value": value}
            return updated
        except Exception as e:
            logger.error(f"Error conditionally setting property {actor_id}/{name}: {e}")
            raise DbError("property conditional set", actor_id) from e

    def get_last_in_range(
        self,
        actor_id: str | None = None,
        lower: str | None = None,
        upper: str | None = None,
    ) -> str | None:
        """Bytewise-greatest row name in ``[lower, upper]`` — see
        ``DbPropertyProtocol.get_last_in_range``.

        ``COLLATE "C"`` is load-bearing, not stylistic: rank keys mix
        upper- and lower-case, and a locale collation disagrees with byte
        order on exactly that (``max("Z", "a")`` is ``"a"`` bytewise, but
        ``"Z"`` under en_US) — a wrong maximum here becomes a mid-list
        append. Same caution family as ``fetch()``'s ``NOT LIKE``.
        """
        if not actor_id or lower is None or upper is None:
            return None

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT name
                        FROM properties
                        WHERE id = %s
                          AND name COLLATE "C" >= %s
                          AND name COLLATE "C" <= %s
                        ORDER BY name COLLATE "C" DESC
                        LIMIT 1
                        """,
                        (actor_id, lower, upper),
                    )
                    row = cur.fetchone()
                    return row[0] if row else None
        except Exception as e:
            logger.error(f"Error reading last-in-range for actor {actor_id}: {e}")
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
        An index scan of ``ix_properties_name_c`` with a LIMIT."""
        if not actor_id or limit < 1 or lower > upper:
            return [], None
        if exclusive_start is not None and not lower <= exclusive_start <= upper:
            return [], None
        params: list[Any] = [actor_id, lower, upper]
        if exclusive_start is not None:
            params.append(exclusive_start)
        params.append(limit)
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        RANGE_PAGE_SQL[(reverse, exclusive_start is not None)],
                        params,
                    )
                    rows = cur.fetchall()
        except Exception as e:
            raise DbError("property range page read", actor_id) from e
        return [(r[0], r[1] if r[1] is not None else "") for r in rows], None

    def batch_delete(
        self, actor_id: str | None = None, names: list[str] | None = None
    ) -> None:
        """Unconditional bulk delete — see ``DbPropertyProtocol.batch_delete``.

        A single ``DELETE ... WHERE id = %s AND name = ANY(%s)`` -- no
        25-item chunking needed, PostgreSQL has no such limit.
        """
        if not actor_id or not names:
            return
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        DELETE FROM properties
                        WHERE id = %s AND name = ANY(%s)
                        """,
                        (actor_id, names),
                    )
                conn.commit()
        except Exception as e:
            logger.error(f"Error batch-deleting properties for actor {actor_id}: {e}")
            raise DbError("property batch delete", actor_id) from e


class DbPropertyList:
    """
    DbPropertyList does all the db operations for list of property objects.

    The actor_id must always be set.
    """

    handle: Any | None
    actor_id: str | None
    props: dict[str, str] | None

    def __init__(self, *, indexed_properties: list[str]) -> None:
        """Initialize DbPropertyList.

        Args:
            indexed_properties: Property names that support reverse lookup
                (required; see :class:`DbProperty`).
        """
        self.handle = None
        self.actor_id = None
        self.props = None
        self._indexed_properties = list(indexed_properties)

    def fetch(
        self, actor_id: str | None = None, *, strict: bool = True
    ) -> dict[str, str] | None:
        """
        Retrieve the PLAIN (non-list) properties for an actor.

        Filters ``list:``-prefixed rows in the query itself via
        ``NOT LIKE 'list:%%'`` rather than fetching the whole partition and
        discarding list item rows client-side. Deliberately not a range
        comparison (unlike the DynamoDB backend, which cannot ``OR`` on a
        sort key and so needs one): PostgreSQL text ordering is
        collation-dependent, and a non-``C`` collation does not agree with
        byte order on punctuation, so a ``name < 'list:'`` condition would
        not reliably exclude every ``list:*`` row. ``NOT LIKE`` has no such
        dependency. (The ``%%`` is not a client-side-filter leftover: a
        literal, unparameterised ``%`` in the query text is misread by
        psycopg as an incomplete placeholder.)

        Args:
            actor_id: The actor ID

        Returns:
            Dict of {property_name: property_value}, or None for a read fault
            with ``strict=False``

        Raises:
            DbError: on a read fault (unless ``strict=False``)
        """
        if not actor_id:
            return None

        self.actor_id = actor_id

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT name, value
                        FROM properties
                        WHERE id = %s
                          AND name NOT LIKE 'list:%%'
                        ORDER BY name
                        """,
                        (actor_id,),
                    )
                    rows = cur.fetchall()

                    # Always {}, never None, once actor_id is valid --
                    # matching the DynamoDB backend, whose query iterator
                    # is truthy regardless of match count. Filtering
                    # list:-prefixed rows in SQL now (rather than
                    # client-side over the whole partition) means an actor
                    # with ONLY list: rows returns zero rows here same as
                    # one with none at all; both must still answer {},
                    # not None -- a caller distinguishing "no properties"
                    # from "an error" depends on it.
                    self.props = dict(rows)
                    return self.props
        except Exception as e:
            if strict:
                raise DbError("property list fetch", actor_id) from e
            logger.error(f"Error fetching properties for actor {actor_id}: {e}")
            return None

    def fetch_all_including_lists(
        self, actor_id: str | None = None, *, strict: bool = True
    ) -> dict[str, str] | None:
        """
        Retrieve ALL properties including list properties.

        Args:
            actor_id: The actor ID

        Returns:
            Dict of {property_name: property_value}, or None
        """
        if not actor_id:
            return None

        self.actor_id = actor_id

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT name, value
                        FROM properties
                        WHERE id = %s
                        ORDER BY name
                        """,
                        (actor_id,),
                    )
                    rows = cur.fetchall()

                    if rows:
                        props = {}
                        for row in rows:
                            name, value = row
                            props[name] = value
                        return props
                    else:
                        return None
        except Exception as e:
            if strict:
                raise DbError("property list fetch_all", actor_id) from e
            logger.error(f"Error fetching all properties for actor {actor_id}: {e}")
            return None

    def delete(self) -> bool:
        """
        Delete all properties for the actor.

        Note: PostgreSQL foreign key CASCADE automatically handles lookup entry cleanup,
        but we explicitly delete them here for consistency and clarity.

        Returns:
            True when the rows are gone, False without an actor id

        Raises:
            DbError: on a backend fault
        """
        if not self.actor_id:
            return False

        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    # Collect indexed properties before deletion
                    indexed_props: list[tuple[str, str]] = []
                    cur.execute(
                        """
                        SELECT name, value
                        FROM properties
                        WHERE id = %s
                        """,
                        (self.actor_id,),
                    )
                    for name, value in cur.fetchall():
                        if name in self._indexed_properties:
                            indexed_props.append((name, value))

                    # Delete all properties
                    cur.execute(
                        """
                        DELETE FROM properties
                        WHERE id = %s
                        """,
                        (self.actor_id,),
                    )

                    # Delete lookup entries (redundant with CASCADE but explicit)
                    # A failed statement aborts the transaction, so it is not
                    # caught here: the commit would roll everything back while
                    # this method reported success.
                    for name, value in indexed_props:
                        cur.execute(
                            """
                            DELETE FROM property_lookup
                            WHERE property_name = %s AND value = %s AND actor_id = %s
                            """,
                            (name, value, self.actor_id),
                        )

                conn.commit()

            self.handle = None
            return True
        except Exception as e:
            raise DbError("property list delete", self.actor_id) from e
