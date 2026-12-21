"""Exceptions shared across database backends."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any


def _rebuild_db_error(
    cls: type["DbError"], args: tuple[Any, ...], state: dict[str, Any]
) -> "DbError":
    """The copy or unpickled form of a :class:`DbError`: built without its
    ``__init__``, whose arguments differ per subclass, with the text, the
    attributes and the notes as they were."""
    e = cls.__new__(cls)
    e.args = args
    e.__dict__.update(state)
    return e


class DbError(Exception):
    """A database backend operation failed unexpectedly.

    Distinct from a backend returning ``None`` (property absence) or
    ``False`` (a reported write failure): this means the backend itself
    faulted (timeout, throttle, connection error, ...). The message is
    sanitized (no backend-internal detail) but can name an actor id, so the
    integrations answer with a fixed body and never ``str(e)``; the original
    exception is chained via ``raise ... from e`` for logs.
    """

    def __init__(self, op: str, actor_id: str | None = None) -> None:
        actor_part = f" for actor {actor_id}" if actor_id else ""
        super().__init__(f"database error during {op}{actor_part}")

    def __reduce__(self) -> tuple[Any, ...]:
        # copy, pickle and process pools rebuild an exception from this; the
        # default (``cls(*args)``) would pass the full text as ``op`` and
        # double it, or fail for a subclass with other arguments (4.0).
        return (_rebuild_db_error, (type(self), self.args, self.__dict__))


class DbErrorAfterWrite(DbError):
    """A property or list write was stored, and the fault came after it,
    registering its diff for subscribers (4.0).

    The value is stored; the diff is not registered, so a subscriber's copy
    stays stale until the next diff or a resync. A repeat of a plain set is
    safe (it writes the same value and registers the diff); a repeat of an
    unkeyed append adds a second item, while ``append_once`` does not. A
    plain ``DbError`` means nothing was written, or that the caller cannot
    tell. Over HTTP it answers 503 with the code ``stored_not_notified``
    and no ``Retry-After``.
    """


@contextmanager
def after_write(op: str, actor_id: str | None = None) -> Iterator[None]:
    """Raise a ``DbError`` from the block as :class:`DbErrorAfterWrite`:
    wraps the diff registration that follows a stored write."""
    try:
        yield
    except DbErrorAfterWrite:
        raise
    except DbError as e:
        raise DbErrorAfterWrite(op, actor_id) from e


class DbContention(DbError):
    """A conditional write kept losing to concurrent writers of the same row
    (4.0): not a store fault, but nothing was written. It is a ``DbError``,
    so it is answered as one (503 with ``Retry-After``); the integrations log
    it as a WARNING naming the contention, not as a database fault."""

    def __init__(self, op: str, actor_id: str | None = None) -> None:
        super().__init__(op, actor_id)
        actor_part = f" for actor {actor_id}" if actor_id else ""
        self.args = (f"contention on the {op}{actor_part}",)


class CreatorTaken(DbError):
    """A create or creator change was refused because another actor holds
    the creator.

    Raised by the actor backends under ``with_unique_creator()`` (and by
    PostgreSQL whenever its unique index exists, flag or not). It
    subclasses ``DbError`` so code that fails closed on a fault also stops
    here, but it is a conflict, not an availability fault: the HTTP layer
    answers it with 409 (the factory keeps its 403), never 503. Test for it
    before ``DbError``.
    """

    def __init__(self, creator: str | None = None) -> None:
        Exception.__init__(self, "creator is held by another actor")
        self.creator = creator


class DeletionInProgress(DbError):
    """Another request is finishing this actor's deletion right now.

    Raised when a sign-in, a repeated ``DELETE /<id>`` or the operator
    command meets an actor whose deletion tombstone is held by a live lease
    (another finisher is running the wipe). It subclasses ``DbError`` so code
    that fails closed on a fault also stops here, and the HTTP layer answers
    it with 503, but with ``Retry-After`` set to ``retry_after`` (the lease's
    remainder in whole seconds, at least 1) rather than the fixed fault
    value, and it is logged at INFO: it is a wait, not a fault. Test for it
    before ``DbError``.
    """

    def __init__(self, actor_id: str | None = None, retry_after: int = 1) -> None:
        Exception.__init__(
            self,
            f"deletion of actor {actor_id} is in progress"
            if actor_id
            else "an actor deletion is in progress",
        )
        self.actor_id = actor_id
        self.retry_after = max(1, int(retry_after))


class AttributeKeyCollision(DbError):
    """An attribute write met a row another bucket owns under the same
    composite key.

    Both backends key an attribute as ``bucket + ":" + name``, so bucket
    ``a`` name ``b:c`` and bucket ``a:b`` name ``c`` share a key, and a peer
    id may contain ``:``. A write never replaces the other bucket's row; it
    raises this instead. It subclasses ``DbError`` so fail-closed code stops
    here too, but it is not an availability fault: retrying meets the same
    row. The replica path treats it as a refused key, not a 503."""

    def __init__(self, bucket: str, name: str, actor_id: str | None = None) -> None:
        Exception.__init__(
            self,
            f"attribute key {bucket!r}/{name!r} is held by another bucket"
            + (f" for actor {actor_id}" if actor_id else ""),
        )
        self.bucket = bucket
        self.name = name
        self.actor_id = actor_id


class UnserialisableValue(ValueError, TypeError):
    """A value the store cannot encode as JSON (a ``datetime``, a ``set``, an
    object, or a non-finite number: ``NaN`` and ``Infinity`` are not JSON),
    refused before any store call: nothing was written.

    Not a ``DbError``: that answers 503 with ``Retry-After``, and a retry of
    this write can never succeed. A ``ValueError`` (a caller's bad input),
    and a ``TypeError`` too, which is what ``json`` raised before 4.0 caught
    it here.
    """

    def __init__(self, what: str, cause: BaseException) -> None:
        self.what = what
        super().__init__(f"{what} cannot be stored: not JSON-encodable ({cause})")


def require_json(value: object, what: str) -> None:
    """Raise :class:`UnserialisableValue` when ``json`` cannot encode
    ``value`` as standard JSON (a non-finite number included); called before
    a write reaches the store."""
    import json

    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as e:
        raise UnserialisableValue(what, e) from e


class DeletionDeferred(DbError):
    """The one-call finisher met a deferred account deletion that is not
    finished (4.2, ``with_deferred_deletion()``).

    It completed what the deletion's begin left (the account is closed and
    its address free) and wiped nothing: the application finishes it with
    ``ActingWebApp.finish_deletion``. A sign-in that meets it goes on as if
    no account was found. It subclasses ``DbError`` so code that fails
    closed stops here too; test for it before ``DbError``, as
    :class:`DeletionInProgress`.
    """

    def __init__(self, actor_id: str | None = None) -> None:
        Exception.__init__(
            self,
            f"deletion of actor {actor_id} is deferred"
            if actor_id
            else "an actor deletion is deferred",
        )
        self.actor_id = actor_id


class DeletionRefused(Exception):
    """An ``actor_delete_requested`` hook refused the deletion (4.2).

    Raise it from the hook, with a ``reason`` the caller may be shown, or
    return ``False``. Nothing was written. Over HTTP a ``DELETE /<id>``
    answers 403 with the code ``deletion_refused``. Not a ``DbError``.
    """

    def __init__(self, reason: str = "") -> None:
        super().__init__(reason or "deletion refused")
        self.reason = reason


class DeferredDeletionNotConfigured(Exception):
    """``ActingWebApp.begin_deletion`` was called with the setting off
    (4.2): call ``with_deferred_deletion()`` first. Nothing was written.
    Not a ``DbError``."""

    def __init__(self) -> None:
        super().__init__(
            "begin_deletion needs with_deferred_deletion(); nothing was written"
        )


class DeletionNotBegun(Exception):
    """``finish_deletion`` was called for an account that is live and not
    being deleted (4.2). Nothing was removed. Not a ``DbError``."""

    def __init__(self, actor_id: str | None = None) -> None:
        super().__init__(
            f"actor {actor_id} is not being deleted"
            if actor_id
            else "the actor is not being deleted"
        )
        self.actor_id = actor_id
