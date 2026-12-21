import inspect
import logging
import weakref
from typing import Any, cast

from actingweb.db import get_attribute, get_attribute_bucket_list
from actingweb.db.creator_rename import AttrWrite, RenameOutcome
from actingweb.db.exceptions import DbError
from actingweb.db.utils import mask_row_name
from actingweb.property_list_span import AUX_SUFFIX

logger = logging.getLogger(__name__)


class InternalStore:
    """Access to internal attributes using .prop notation"""

    def __init__(
        self,
        actor_id: str | None = None,
        config: Any | None = None,
        bucket: str | None = None,
        *,
        owner: Any | None = None,
    ) -> None:
        """``owner`` is the ``Actor`` this store belongs to, held weakly:
        when a write of ``email`` renames the actor (``with_email_as_creator``,
        :mod:`actingweb.creator_sync`), the owner's creator and backend handle
        follow, so a later ``modify`` on it is not conditioned on the old
        creator. A store built without one updates only itself."""
        if not bucket:
            bucket = "_internal"
        self._db = Attributes(actor_id=actor_id, bucket=bucket, config=config)
        self._owner = weakref.ref(owner) if owner is not None else None
        # The bucket is loaded lazily on first access: constructing the
        # store (which happens on every Actor construction) must not cost a
        # database query when the attributes are never touched.
        self._loaded = False
        self.__initialised = True

    def _ensure_loaded(self) -> None:
        """Load the whole bucket into the instance on first access.

        Must run before the first write as well as the first read: a write
        populates the underlying Attributes cache with a single key, after
        which get_bucket() would return a partial bucket.
        """
        if self.__dict__.get("_loaded"):
            return
        self.__dict__["_loaded"] = True
        # The one folding read: ``actor.store.x`` never raises on a fault.
        # ``loaded`` stays False after one, and is the caller's signal.
        d = self.__dict__["_db"].get_bucket(strict=False)
        # Kept here, not read from the Attributes cache flag: that flag also
        # drops when a conditional write loses (the cache is invalidated) on
        # a healthy backend, which is not a failed read.
        self.__dict__["_read_ok"] = self.__dict__["_db"].loaded
        if d:
            for k, v in d.items():
                # Populate directly — no write-through back to the database
                self.__dict__[k] = (v or {}).get("data")

    @property
    def loaded(self) -> bool:
        """Whether the bucket was read and the backend answered.

        The store reads its bucket with ``strict=False``, so a backend fault
        leaves every attribute reading ``None`` for the life of this
        instance; a caller that acts on an absent value must check this
        first.
        """
        self._ensure_loaded()
        return bool(self.__dict__.get("_read_ok", False))

    def _owning_actor(self) -> Any | None:
        """The ``Actor`` this store belongs to, if it was built with one and
        still exists. A method with a leading underscore: any other name
        would shadow a stored attribute of that name."""
        ref = self.__dict__.get("_owner")
        return ref() if ref is not None else None

    def mark_empty(self, creator: str | None = None) -> None:
        """Treat the bucket as read and empty, without a database read.

        For an actor that was just created: its bucket has nothing in it yet.
        ``creator`` is the creator it was created with: a write of that
        address as its ``email`` is then a plain write, with no read (the
        OAuth create's ``store.email = identifier``).
        """
        if creator:
            from actingweb.db.creator_rules import normalise_creator

            self.__dict__["_created_for"] = normalise_creator(creator)
        self.__dict__["_loaded"] = True
        self.__dict__["_read_ok"] = True
        self.__dict__["_db"].mark_loaded_empty()

    def set_confirmed(self, k: str, v: Any, *, raise_on_fault: bool = False) -> bool:
        """Write ``k`` and confirm it landed with a strict read-back.

        A plain assignment raises ``DbError`` on a fault but cannot catch a
        lost acknowledgement. Use this where a value that silently fails to
        land changes a security decision, such as the ``auth_method``
        marker. ``v=None`` deletes ``k`` and confirms it is gone. Returns
        ``False`` on a fault or a mismatch and never raises, unless
        ``raise_on_fault`` is set: then a fault raises ``DbError`` (a
        mismatch still answers False).
        """
        db = self.__dict__["_db"]
        if k == "email" and v is not None:
            linked = self._write_email(AttrWrite("email", v), raise_on_fault)
            if linked is not None:
                return linked is RenameOutcome.APPLIED
        try:
            self._ensure_loaded()
            if v is None:
                # The read decides, whatever the delete answered.
                db.delete_attr(name=k)
            elif not db.set_attr(name=k, data=v):
                return False
            backend = db.dbprop
            if not backend:
                return False
            row = backend.get_attr_strict(
                actor_id=db.actor_id, bucket=db.bucket, name=k
            )
        except DbError:  # folds DbError: False unless raise_on_fault
            if raise_on_fault:
                raise
            logger.error(
                f"Could not confirm the write of {mask_row_name(k)}: a store fault"
            )
            return False
        except Exception as e:  # folds DbError: returns False (not confirmed); every caller fails closed or rolls back
            logger.error(f"Could not confirm the write of {mask_row_name(k)}: {e}")
            return False
        if v is None:
            if row is not None:
                return False
            self.__dict__.pop(k, None)
            return True
        if not row or row.get("data") != v:
            return False
        self.__dict__[k] = v
        return True

    def read_strict(self, k: str) -> Any:
        """Read ``k`` from the database now (not the cached copy) and cache
        it; None when no row holds it. Raises ``DbError`` on a fault."""
        self._ensure_loaded()
        db = self.__dict__["_db"]
        row = (
            db.dbprop.get_attr_strict(actor_id=db.actor_id, bucket=db.bucket, name=k)
            if db.dbprop
            else None
        )
        if isinstance(row, dict) and "data" in row:
            self.__dict__[k] = row["data"]
            return row["data"]
        self.__dict__.pop(k, None)
        return None

    def replace_if_equal(self, k: str, expected: Any, v: Any) -> bool:
        """Replace ``k`` with ``v`` only while it holds ``expected`` (one
        conditional update). True when replaced. False when it holds
        something else, or on a fault (``conditional_update_attr`` folds
        both, and so does this). On False this instance re-reads ``k`` at
        once, strictly; when that read faults too, or the row is gone, it
        answers None for ``k``. Never raises."""
        self._ensure_loaded()
        db = self.__dict__["_db"]
        if k == "email" and isinstance(expected, str) and v is not None:
            linked = self._write_email(AttrWrite("email", v, "equals", expected), False)
            if linked is RenameOutcome.APPLIED:
                return True
            if linked is not None:
                self._reread(k)
                return False
        if db.conditional_update_attr(name=k, old_data=expected, new_data=v):
            self.__dict__[k] = v
            return True
        self.__dict__.pop(k, None)
        try:
            row = (
                db.dbprop.get_attr_strict(
                    actor_id=db.actor_id, bucket=db.bucket, name=k
                )
                if db.dbprop
                else None
            )
        except DbError:  # folds DbError: the documented False; the key forgotten
            return False
        if isinstance(row, dict) and "data" in row:
            self.__dict__[k] = row["data"]
        return False

    def set_if_absent(self, k: str, v: Any) -> bool:
        """Write ``k`` only if no row holds it (one atomic create). True when
        this call wrote it, or the stored value already equals ``v``; False
        when another value is stored (this instance then reads the winner's
        value, strictly, so it never answers None for a held key). Raises
        ``DbError`` on a fault."""
        self._ensure_loaded()
        db = self.__dict__["_db"]
        if k == "email" and v is not None:
            linked = self._write_email(AttrWrite("email", v, "absent"), True)
            if linked is RenameOutcome.APPLIED:
                return True
            if linked is RenameOutcome.ATTR_CONDITION:
                return self._reread(k) == v
            if linked is not None:
                raise DbError("stored email write", db.actor_id)
        won = db.create_attr_if_absent(name=k, data=v)
        if won:
            self.__dict__[k] = v
            return True
        self.__dict__.pop(k, None)
        row = (
            db.dbprop.get_attr_strict(actor_id=db.actor_id, bucket=db.bucket, name=k)
            if db.dbprop
            else None
        )
        if isinstance(row, dict) and "data" in row:
            self.__dict__[k] = row["data"]
        return False

    def __getitem__(self, k: str) -> Any:
        return self.__getattr__(k)

    def __setitem__(self, k: str, v: Any) -> None:
        return self.__setattr__(k, v)

    def __setattr__(self, k: str, v: Any) -> None:
        if "_InternalStore__initialised" not in self.__dict__:
            return object.__setattr__(self, k, v)
        if k is None:
            raise ValueError
        self._ensure_loaded()
        if v is None:
            self.__dict__["_db"].delete_attr(name=k)
            if k in self.__dict__:
                self.__delattr__(k)
        else:
            if k == "email":
                linked = self._write_email(AttrWrite("email", v), True)
                if linked is RenameOutcome.APPLIED:
                    return
                if linked is not None:
                    raise DbError("stored email write", self.__dict__["_db"].actor_id)
            # Write first: the write raises DbError on a fault, and the store
            # must not then answer the value storage never got.
            self.__dict__["_db"].set_attr(name=k, data=v)
            self.__dict__[k] = v

    def _write_email(self, write: Any, raise_on_fault: bool) -> Any:
        """The linked write of ``email``
        (:func:`actingweb.creator_sync.write_stored_email`): None when it is
        a plain write, else the rename's outcome. With ``raise_on_fault``
        False a fault, a held address included, is logged and answered as a
        failed outcome."""
        from actingweb.creator_sync import write_stored_email

        try:
            return write_stored_email(self, write)
        except DbError as e:  # folds DbError: a failed outcome unless raise_on_fault
            if raise_on_fault:
                raise
            logger.error(
                f"The stored email of {self.__dict__['_db'].actor_id} was not "
                f"written: {type(e).__name__}"
            )
            return RenameOutcome.ROW_CHANGED

    def _reread(self, k: str) -> Any:
        """Read ``k`` strictly into this instance; None when absent or on a
        fault (the key then reads None)."""
        self.__dict__.pop(k, None)
        db = self.__dict__["_db"]
        try:
            row = (
                db.dbprop.get_attr_strict(
                    actor_id=db.actor_id, bucket=db.bucket, name=k
                )
                if db.dbprop
                else None
            )
        except DbError:  # folds DbError: the key forgotten, as replace_if_equal does
            return None
        if isinstance(row, dict) and "data" in row:
            self.__dict__[k] = row["data"]
            return row["data"]
        return None

    def __getattr__(self, k: str) -> Any:
        # Only reached when k is not in __dict__. Avoid triggering a load
        # for private/dunder lookups (pickling, introspection).
        if k.startswith("_"):
            return None
        self._ensure_loaded()
        return self.__dict__.get(k)


class Attributes:
    """
    Attributes is the main entity keeping an attribute.

    It needs to be initalized at object creation time.

    """

    def get_bucket(self, strict: bool = True) -> dict[str, Any] | None:
        """Retrieves the attribute bucket from the database.

        A read fault raises ``DbError``. With ``strict=False`` it answers
        ``{}`` instead and leaves :attr:`loaded` False, so a caller can tell
        an empty bucket from one that could not be read. Display reads pass
        it; a read whose "absent" branch is a decision must not.

        Tracks full-bucket loads with a flag rather than data emptiness:
        a set_attr()/get_attr() may have cached individual entries, and
        treating a partially-cached dict as "loaded" would silently return
        an incomplete bucket.

        ``_bucket_loaded`` is set only when the backend answered, and it
        means "loaded, and the backend answered". ``get_attr()`` treats the
        flag as authoritative about ABSENCE: a bucket that could not be read
        must never become "the bucket has no such attribute" for the life of
        this instance. Expired rows are returned, as the backend returns
        them.
        """
        if not self._bucket_loaded:
            if self.dbprop:
                try:
                    fetched_data = self.dbprop.get_bucket(
                        actor_id=self.actor_id, bucket=self.bucket
                    )
                except DbError:  # folds DbError: strict=False read, the caller asked
                    if strict:
                        raise
                    logger.error(
                        f"Bucket {self.bucket} of {self.actor_id} could not be "
                        "read; answering {} (strict=False)"
                    )
                    self.data = {}
                    return self.data
                # None only for missing arguments (or a backend double that
                # folds a fault): the bucket stays unloaded.
                if fetched_data is None:
                    self.data = {}
                else:
                    # Cast needed due to dict invariance in value types
                    self.data = cast(dict[str, dict[str, Any] | None], fetched_data)
                    self._bucket_loaded = True
            else:
                self.data = {}
                self._bucket_loaded = True
        return self.data

    @property
    def loaded(self) -> bool:
        """True once :meth:`get_bucket` got an answer from the backend.

        ``get_bucket(strict=False)`` returns ``{}`` both for an empty bucket
        and after a backend fault. Check this after calling it to tell them
        apart: an empty bucket leaves ``loaded`` True, a faulted read leaves
        it False (as it is before any read). After a strict read that
        returned, it is always True.
        """
        return self._bucket_loaded

    def mark_loaded_empty(self) -> None:
        """Record the bucket as read and empty without asking the backend."""
        self.data = {}
        self._bucket_loaded = True

    def get_attr(
        self, name: str | None = None, strict: bool = True
    ) -> dict[str, Any] | None:
        """Retrieves a single attribute.

        A read fault raises ``DbError``; ``strict=False`` answers it with
        ``None`` (and caches nothing). An expired row is returned, as
        ``get_bucket()[name]`` would return it: only the backend's
        ``get_attr_strict`` hides expired rows.

        A fully-loaded bucket is AUTHORITATIVE: once ``get_bucket()`` has
        returned a dict, a name absent from it is absent from storage, and
        answering ``None`` here costs no query. Before, every absent name
        cost one point read per instance.

        The early return also stops this method polluting a loaded bucket.
        The miss path below caches ``self.data[name] = None``, and
        ``get_bucket()`` returns ``self.data`` BY IDENTITY — so a loaded
        bucket used to grow keys that have no stored row, and a caller
        iterating the "bucket" saw names that do not exist.

        "Absent" stays distinguishable from "present with a null value": a
        stored row holding ``null`` reads back as the truthy dict
        ``{"data": None, "timestamp": ...}``, while absence is ``None``.
        """
        if not name:
            return None
        # Ensure self.data is initialized (defensive check)
        if self.data is None:
            self.data = {}
        if name not in self.data:
            if self._bucket_loaded:
                return None
            if self.dbprop:
                try:
                    row = self.dbprop.get_attr(
                        actor_id=self.actor_id, bucket=self.bucket, name=name
                    )
                except DbError:  # folds DbError: strict=False read, the caller asked
                    if strict:
                        raise
                    logger.error(
                        f"Attribute {self.bucket}/{mask_row_name(name)} of "
                        f"{self.actor_id} could "
                        "not be read; answering None (strict=False)"
                    )
                    return None
                self.data[name] = row
            else:
                self.data[name] = None
        return self.data[name]

    def set_attr(
        self,
        name: str | None = None,
        data: Any | None = None,
        timestamp: Any | None = None,
        ttl_seconds: int | None = None,
    ) -> bool:
        """Sets new data for this attribute.

        Args:
            name: Attribute name
            data: Data to store (JSON-serializable)
            timestamp: Optional timestamp
            ttl_seconds: Optional TTL in seconds. If provided, DynamoDB will
                         automatically delete this item after expiry.
        """
        if not self.actor_id or not self.bucket or not name:
            return False
        # Ensure self.data is initialized (defensive check)
        if self.data is None:
            self.data = {}
        assert self.data is not None  # Type narrowing for pyright
        if not data:
            # Both backends treat a FALSY data as a delete and return True
            # (delete_attr() is literally set_attr(data=None)), so caching
            # an entry here would make the dict disagree with storage about
            # presence -- and get_attr() now treats a loaded dict as
            # authoritative about absence. `not data`, not `data is None`:
            # {} / [] / "" / 0 / False all delete on the backend too.
            self.data.pop(name, None)
        else:
            if self.data.get(name) is None:
                self.data[name] = {}
            attr_data = self.data[name]
            assert attr_data is not None  # Type narrowing for pyright
            attr_data["data"] = data
            attr_data["timestamp"] = timestamp
        if self.dbprop:
            try:
                ok = self.dbprop.set_attr(
                    actor_id=self.actor_id,
                    bucket=self.bucket,
                    name=name,
                    data=data,
                    timestamp=timestamp,
                    ttl_seconds=ttl_seconds,
                )
            except Exception:
                # The cache was updated before the call; storage may hold
                # either value now.
                self._unload_after_failed_delete(name)
                raise
            if not ok and not data:
                self._unload_after_failed_delete(name)
            return ok
        return False

    def _unload_after_failed_delete(self, name: str) -> None:
        """A delete the backend did not confirm must not leave the loaded
        bucket asserting absence.

        The cache entry is changed BEFORE the backend call, so if the
        backend then raises or reports failure the dict disagrees with
        storage -- and ``get_attr()`` would answer from the authoritative
        dict for the life of this instance. Clearing the flag is the
        fail-safe repair: the next ``get_attr()`` or ``get_bucket()`` reads
        through again.
        """
        self.data.pop(name, None)
        self._bucket_loaded = False

    def conditional_update_attr(
        self,
        name: str | None = None,
        old_data: Any | None = None,
        new_data: Any | None = None,
        timestamp: Any | None = None,
        ttl_seconds: int | None = None,
        *,
        strict: bool = False,
        clear_ttl: bool = False,
    ) -> bool:
        """Conditionally update an attribute only if current data matches old_data.

        This provides atomic compare-and-swap functionality for race-free updates.

        Args:
            name: Attribute name
            old_data: Expected current data value (for comparison)
            new_data: New data to set if current matches old_data
            timestamp: Optional timestamp
            ttl_seconds: When given, the same write sets the row's storage TTL.
                Unlike ``set_attr`` it never re-creates a row that is gone.
            strict: Raise ``DbError`` on a store fault (4.0). The default is
                ``False``, unlike the reads' ``strict=True``: see Returns.
            clear_ttl: Remove the row's storage TTL in the same write (4.2),
                so a row that was given one is kept. ``ttl_seconds``, when
                given, wins.

        Returns:
            True if update succeeded (current matched old_data), False otherwise.

            By default both backends also answer False on a fault; a caller
            that must tell the two apart re-reads with the backend's
            ``get_attr_strict``. With ``strict=True`` the backend raises
            ``DbError`` for a fault, and False means the condition did not
            hold: the row holds something other than ``old_data``, there is
            no row, or another bucket holds the key.

            One False is not a lost race, in either mode: a write that
            landed and whose answer was lost can be retried by the database
            client, and the retry then finds its own ``new_data`` and fails
            the condition. A caller that must know puts a value unique to
            the call in ``new_data`` and reads the row after a False.

        Raises:
            TypeError, ValueError: only with ``strict=True``, for a value
                JSON cannot order or encode (the caller's error, raised
                before the store is touched).
            DbError: only with ``strict=True``, when the store faulted,
                chained to the backend's exception. The write may or may not
                have landed; read the row before repeating it.
            TypeError: also when a custom backend's
                ``conditional_update_attr`` does not take ``strict`` (or
                ``clear_ttl``, when it is asked for); the message says what
                to add.
        """
        if not self.actor_id or not self.bucket or not name:
            return False
        if not self.dbprop:
            return False

        # Only when asked for, so a backend (or test double) written before
        # the keyword existed keeps working for every other caller.
        ttl_kwargs: dict[str, Any] = (
            {"ttl_seconds": ttl_seconds} if ttl_seconds is not None else {}
        )
        if clear_ttl and ttl_seconds is None:
            accepted = inspect.signature(self.dbprop.conditional_update_attr).parameters
            if "clear_ttl" not in accepted and not any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in accepted.values()
            ):
                raise TypeError(
                    f"{type(self.dbprop).__name__}.conditional_update_attr() "
                    "does not support clear_ttl=True: add a keyword "
                    "'clear_ttl: bool = False' that removes the row's TTL "
                    "(see docs/reference/database-backends.rst)"
                )
            ttl_kwargs["clear_ttl"] = True
        if strict:
            # Asked before the call, by signature: catching the backend's
            # TypeError would also catch the one strict raises for a value
            # that cannot be compared.
            accepted = inspect.signature(self.dbprop.conditional_update_attr).parameters
            if "strict" not in accepted and not any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in accepted.values()
            ):
                raise TypeError(
                    f"{type(self.dbprop).__name__}.conditional_update_attr() "
                    "does not support strict=True: add a keyword-only "
                    "'strict: bool = False' that raises DbError on a fault "
                    "(see docs/reference/database-backends.rst)"
                )
            ttl_kwargs["strict"] = True
        # Use the database backend's atomic conditional update
        success = self.dbprop.conditional_update_attr(
            actor_id=self.actor_id,
            bucket=self.bucket,
            name=name,
            old_data=old_data,
            new_data=new_data,
            timestamp=timestamp,
            **ttl_kwargs,
        )

        # Update local cache only if successful
        if success:
            if self.data is None:
                self.data = {}
            assert self.data is not None  # Type narrowing for pyright
            if name not in self.data or self.data[name] is None:
                self.data[name] = {}
            attr_data = self.data[name]
            assert attr_data is not None  # Type narrowing for pyright
            attr_data["data"] = new_data
            attr_data["timestamp"] = timestamp

        return success

    def create_attr_if_absent(
        self,
        name: str | None = None,
        data: Any | None = None,
        timestamp: Any | None = None,
        ttl_seconds: int | None = None,
    ) -> bool:
        """Create an attribute only if no live row holds ``name`` (atomic).

        True means this call won: it created the row or replaced an expired
        one (or the stored row already holds JSON-equal data, an SDK-retried
        create that landed). False means a live row holds the name, or
        another bucket owns the key; a later ``get_attr(name)`` on this
        instance then reads the winner's row. Two callers writing identical
        data both win, so a caller that needs exactly one winner puts a
        per-call nonce in ``data``. Read the row back with the backend's
        ``get_attr_strict`` to see the same expiry rule (``get_attr`` returns
        expired rows). See ``DbAttributeProtocol.create_attr_if_absent``.

        Raises:
            ValueError: ``name`` is missing, or the store is not loaded.
            DbError: on a backend fault (not False).
        """
        if not name:
            raise ValueError("create_attr_if_absent needs a name")
        if not self.actor_id or not self.bucket or not self.dbprop:
            raise ValueError("create_attr_if_absent needs a loaded attribute store")

        won = self.dbprop.create_attr_if_absent(
            actor_id=self.actor_id,
            bucket=self.bucket,
            name=name,
            data=data,
            timestamp=timestamp,
            ttl_seconds=ttl_seconds,
        )
        if self.data is None:
            self.data = {}
        if won:
            self.data[name] = {"data": data, "timestamp": timestamp}
        else:
            # The cache must not keep a miss: the next get_attr(name) reads
            # the winner's row through.
            self.data.pop(name, None)
            self._bucket_loaded = False
        return won

    def delete_attr_if_data_equals(self, name: str, expected: Any) -> bool:
        """Delete ``name`` only while it still holds ``expected`` (atomic).

        ``expected`` is compared with the stored data by JSON value, on both
        backends: key order and number spelling (``1.0``, ``1``) do not
        matter, booleans, numbers, strings and null are distinct (a stored
        ``true`` is not ``1``), a null row matches ``None``, and ``expected``
        is compared as its JSON encoding (a tuple is a list, an int key its
        string). A row past its TTL is compared and deleted like any other,
        as ``get_attr`` returns it. A sweep over ``get_bucket()`` iterates
        over a copy (``list(bucket.items())``): ``get_bucket()`` returns this
        instance's cache, which this method changes.

        Returns:
            True when this call deleted the row. False when the row holds
            something else, there is no row, or another bucket owns the key;
            a later ``get_attr(name)`` on this instance then reads the store.
            As with ``conditional_update_attr``, a False does not prove the
            delete did not land (an SDK retry of a delete that did).

        Raises:
            ValueError: ``name`` is missing, or the store is not loaded.
            UnserialisableValue: JSON cannot encode ``expected`` (a
                non-finite number included); the store is not touched.
            DbError: on a backend fault, never False.
        """
        if not name:
            raise ValueError("delete_attr_if_data_equals needs a name")
        if not self.actor_id or not self.bucket or not self.dbprop:
            raise ValueError(
                "delete_attr_if_data_equals needs a loaded attribute store"
            )
        from .db.exceptions import require_json
        from .db.utils import sanitize_json_data

        # Refused before the sanitiser walks it (a circular value would
        # recurse there).
        require_json(expected, "attribute data")
        expected = sanitize_json_data(expected, log_source="attribute")
        if self.data is None:
            self.data = {}
        try:
            deleted = self.dbprop.delete_attr_if_data_equals(
                actor_id=self.actor_id, bucket=self.bucket, name=name, expected=expected
            )
        except Exception:
            self._unload_after_failed_delete(name)
            raise
        if deleted:
            self.data.pop(name, None)
        else:
            # The cache must not keep a value the store no longer holds.
            self.data.pop(name, None)
            self._bucket_loaded = False
        return deleted

    def delete_attr(self, name: str | None = None) -> bool:
        if not name:
            return False
        if self.data and name in self.data:
            del self.data[name]
        if self.dbprop:
            try:
                ok = self.dbprop.delete_attr(
                    actor_id=self.actor_id, bucket=self.bucket, name=name
                )
            except Exception:
                self._unload_after_failed_delete(name)
                raise
            if not ok:
                self._unload_after_failed_delete(name)
            return ok
        return False

    def delete_attr_conditional(self, name: str | None = None) -> bool:
        """Atomically delete a single attribute, returning True only if this
        call removed an existing value.

        This is the race-free counterpart to :meth:`delete_attr`: concurrent
        callers racing on the same attribute see exactly one True. Use it to
        enforce single-use consume semantics (e.g. mobile-ticket redemption),
        where the caller that wins the delete is the only one allowed to act on
        the value.
        """
        if not name or not self.dbprop:
            return False
        success = self.dbprop.delete_attr_conditional(
            actor_id=self.actor_id, bucket=self.bucket, name=name
        )
        if success and self.data and name in self.data:
            del self.data[name]
        return success

    def delete_bucket(self) -> bool:
        """Deletes the attribute bucket in the database, with its attribute
        lists' side bucket ``{bucket}$aux`` (span bodies and key rows).

        The side bucket goes first; a fault there still deletes the main
        bucket, then raises it."""
        if not self.dbprop:
            return False
        # Version history (4.1): the bucket's versions go first, and a fault
        # raises before any of its rows go. A replica or library bucket is
        # skipped without a read.
        if self.config is not None and self.actor_id and self.bucket:
            from .versions import VersionStore

            VersionStore(self.actor_id, self.config).purge_bucket(self.bucket)
        side_fault: Exception | None = None
        if self.bucket and "$" not in self.bucket:
            try:
                self.dbprop.delete_bucket(
                    actor_id=self.actor_id, bucket=self.bucket + AUX_SUFFIX
                )
            except Exception as e:  # folds DbError: re-raised below
                side_fault = e
        deleted = self.dbprop.delete_bucket(actor_id=self.actor_id, bucket=self.bucket)
        if side_fault is not None:
            raise side_fault
        if deleted:
            if self.config:
                self.dbprop = get_attribute(self.config)
            else:
                self.dbprop = None
            self.data = {}
            self._bucket_loaded = False
            return True
        else:
            return False

    def __init__(
        self,
        actor_id: str | None = None,
        bucket: str | None = None,
        config: Any | None = None,
    ) -> None:
        """A attribute must be initialised with actor_id and bucket"""
        self.config = config
        if self.config:
            self.dbprop = get_attribute(self.config)
        else:
            self.dbprop = None
        self.bucket = bucket
        self.actor_id = actor_id
        self.data: dict[str, dict[str, Any] | None] = {}
        # The bucket is loaded lazily by get_bucket(): most consumers only
        # ever read/write single attributes (get_attr/set_attr), and eagerly
        # loading the whole bucket here cost a database query per
        # construction — including twice per Actor construction.
        self._bucket_loaded = False


class Buckets:
    """Handles all attribute buckets of a specific actor_id

    Access the attributes
    in .props as a dictionary
    """

    def fetch(self) -> dict[str, dict[str, dict[str, Any]]] | bool:
        if not self.actor_id:
            return False
        if self.list:
            result = self.list.fetch(actor_id=self.actor_id)
            return result if result is not None else False
        return False

    def fetch_timestamps(self) -> dict[str, Any] | bool:
        if not self.actor_id:
            return False
        if self.list:
            result = self.list.fetch_timestamps(actor_id=self.actor_id)
            return result if result is not None else False
        return False

    def delete(self) -> bool:
        if not self.list:
            return False
        # Version history (4.1): every bucket's versions first; a fault
        # raises before any bucket's rows go.
        if self.config is not None and self.actor_id:
            from .versions import VersionStore

            VersionStore(self.actor_id, self.config).purge_buckets()
        self.list.delete(actor_id=self.actor_id)
        if self.config:
            self.list = get_attribute_bucket_list(self.config)
        else:
            self.list = None
        return True

    def __init__(self, actor_id: str | None = None, config: Any | None = None) -> None:
        """attributes must always be initialised with an actor_id"""
        self.config = config
        if not actor_id:
            self.list = None
            return
        if self.config:
            self.list = get_attribute_bucket_list(self.config)
        else:
            self.list = None
        self.actor_id = actor_id
