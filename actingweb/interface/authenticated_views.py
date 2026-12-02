"""
Authenticated views for ActingWeb actors.

Provides permission-enforced access to actor resources based on trust relationships.
"""

import json
import logging
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any, Optional

from ..access_decision import (
    Decision,
    decide,
    grant_snapshot,
    subscription_allowed,
)
from ..db.exceptions import DbError
from ..permission_evaluator import (
    TOO_DEEP,
    GrantSnapshot,
    PermissionResult,
    PermissionType,
    as_json_object,
    drop_excluded,
    exclusion_patterns,
    get_permission_evaluator,
    holds_excluded,
    withheld,
)
from ..property import rows_for
from ..property_list import AppendOnceResult, ListItemHandle, ListPage

if TYPE_CHECKING:
    from ..config import Config
    from .actor_interface import ActorInterface
    from .hooks import HookRegistry
    from .property_store import PropertyStore
    from .subscription_manager import SubscriptionManager


class PermissionError(Exception):
    """Raised when an operation is denied due to insufficient permissions."""

    pass


logger = logging.getLogger(__name__)


def _client_trust_peer_id(actor: "ActorInterface", client_id: str) -> str:
    """The peer id of the trust row that authorises ``client_id`` (4.0),
    as MCP authentication resolves it (``find_client_trust``); never a peer
    id the caller passed, which could name another row. "" when the client
    has no trust row."""
    if not client_id or not getattr(actor, "id", None):
        return ""
    from ..oauth2_server.trust_lookup import find_client_trust

    try:
        trust = find_client_trust(actor.trust.relationships, client_id, actor.id)
    except DbError:
        raise
    except Exception as e:
        # Fails closed: evaluated as the client id, which has no trust row.
        logger.debug(f"Could not resolve the trust row of client {client_id}: {e}")
        return ""
    return str(getattr(trust, "peerid", "") or "") if trust is not None else ""


def _view_decision(
    config: "Config",
    actor_id: str,
    auth_context: "AuthContext",
    key: str,
    operation: str,
    *,
    snapshot: GrantSnapshot | None = None,
) -> Decision:
    """The shared access decision for a view's accessor (4.0): an OAuth2/MCP
    client is never sent to the access table, a peer is when its grant does
    not mention properties."""
    return decide(
        config,
        actor_id,
        auth_context.permission_id,
        PermissionType.PROPERTIES,
        key,
        operation,
        # Resolved here (a patch on this module applies, as for the handlers).
        evaluator=get_permission_evaluator(config),
        snapshot=snapshot,
        is_client=auth_context.is_client or None,
    )


class AuthContext:
    """Authentication context for permission evaluation."""

    def __init__(
        self,
        peer_id: str = "",
        client_id: str = "",
        trust_relationship: dict[str, Any] | None = None,
    ):
        self.peer_id = peer_id
        self.client_id = client_id
        self.trust_relationship = trust_relationship or {}
        # The peer id of the client's trust row, which permissions are kept
        # under (``oauth2_client:<email>:<client>``, not the client id).
        # Resolved on first use, by the resolver ``AuthenticatedActorView``
        # sets: a view nobody checks a permission on reads no trust.
        self.client_peer_id = ""
        self._client_resolver: Any = None

    @property
    def accessor_id(self) -> str:
        """Get the accessor identifier (peer_id or client_id)."""
        return self.peer_id or self.client_id

    @property
    def permission_id(self) -> str:
        """The id permissions are evaluated for: the peer id, or for a
        client the peer id of its trust row (the client id when it has none,
        which is then granted nothing)."""
        if self.peer_id:
            return self.peer_id
        if self.client_id and not self.client_peer_id and self._client_resolver:
            # The resolver is dropped only once it answered: a fault (a
            # DbError, which propagates) leaves the next check to try again.
            self.client_peer_id = self._client_resolver()
            self._client_resolver = None
        return self.client_peer_id or self.client_id

    @property
    def is_peer(self) -> bool:
        """Check if this is a peer access (actor-to-actor)."""
        return bool(self.peer_id)

    @property
    def is_client(self) -> bool:
        """Check if this is a client access (OAuth2/MCP)."""
        return bool(self.client_id) and not self.peer_id


class AuthenticatedPropertyStore:
    """Property store wrapper that enforces permission checks.

    All operations check permissions before delegating to the underlying store.
    """

    def __init__(
        self,
        property_store: "PropertyStore",
        auth_context: AuthContext,
        actor_id: str,
        config: Optional["Config"] = None,
    ):
        self._store = property_store
        self._auth_context = auth_context
        self._actor_id = actor_id
        self._config = config

    def _check_permission(self, key: str, operation: str) -> None:
        """Check permission and raise PermissionError if denied."""
        if not self._auth_context.accessor_id:
            # No accessor - allow (owner mode fallback)
            return

        if not self._config:
            # No config - allow for backward compatibility
            return

        try:
            self._last_decision = _view_decision(
                self._config, self._actor_id, self._auth_context, key, operation
            )
            if not self._last_decision.allowed:
                raise PermissionError(
                    f"Access denied: {operation} on '{key}' for {self._auth_context.accessor_id}"
                )
        except PermissionError:
            raise
        except DbError:
            raise
        except Exception as e:
            # Fail closed on permission system errors (security best practice)
            logger.error(
                f"Permission system error for {operation} on '{key}': {e}. "
                f"Denying access as security precaution."
            )
            raise PermissionError(
                f"Permission system error: unable to verify {operation} access to '{key}'"
            ) from e

    def _readable(self, key: str, value: Any) -> Any:
        """``value`` without the parts the accessor's grant excludes (4.0).

        The store hands back what the database holds, an object as JSON
        text: it is parsed to be filtered, and handed back as text again,
        so the caller gets the type it always got."""
        decision = getattr(self, "_last_decision", None)
        if not self._auth_context.accessor_id or decision is None:
            return value
        parsed = as_json_object(value)  # once (only text opening [ or {)
        if parsed is TOO_DEEP:
            return None  # never to a peer, whatever its grant (4.0)
        if decision.snapshot is None:
            return value
        rules = decision.snapshot.rules(PermissionType.PROPERTIES)
        if not exclusion_patterns(rules):
            return value
        if parsed is None:
            return drop_excluded(rules, key, value)
        kept = drop_excluded(rules, key, parsed)
        if withheld(parsed, kept):
            return None  # too deep to filter: withheld
        return value if kept == parsed else json.dumps(kept)

    def __getitem__(self, key: str) -> Any:
        """Get property value with permission check."""
        self._check_permission(key, "read")
        return self._readable(key, self._store[key])

    def _refuse_excluded_parts(self, key: str, value: Any) -> None:
        """A write or delete that would touch a part the accessor's grant
        excludes (the stored value or the new one holds it) is refused, as
        over REST; an ``admin`` peer is not (4.0)."""
        decision = getattr(self, "_last_decision", None)
        if not self._auth_context.accessor_id or decision is None:
            return
        grant = decision.snapshot
        if grant is None or grant.relationship.lower() == "admin":
            return
        rules = grant.rules(PermissionType.PROPERTIES)
        if not exclusion_patterns(rules):
            return
        # The stored value comes back as JSON text: parsed, or its excluded
        # parts went unseen and a write replaced them (4.0).
        values: list[Any] = []
        for candidate in (self._store.get(key, None), value):
            if isinstance(candidate, str | bytes):
                candidate = as_json_object(candidate)
            if candidate is TOO_DEEP or isinstance(candidate, dict | list):
                values.append(candidate)
        if values and holds_excluded(rules, key, *values):
            raise PermissionError(
                f"Access denied: a part of '{key}' is excluded for "
                f"{self._auth_context.accessor_id}"
            )

    def __setitem__(self, key: str, value: Any) -> None:
        """Set property value with permission check."""
        self._check_permission(key, "write")
        self._refuse_excluded_parts(key, value)
        self._store[key] = value

    def __delitem__(self, key: str) -> None:
        """Delete property with permission check."""
        self._check_permission(key, "delete")
        self._refuse_excluded_parts(key, None)
        del self._store[key]

    def __contains__(self, key: str) -> bool:
        """Check if property exists (requires read permission)."""
        try:
            self._check_permission(key, "read")
            return key in self._store
        except PermissionError:
            return False

    def __iter__(self) -> Iterator[str]:
        """Iterate over accessible property keys."""
        # Filter to only keys we have read access to
        for key in self._store:
            try:
                self._check_permission(key, "read")
                yield key
            except PermissionError:
                continue

    def get(self, key: str, default: Any = None) -> Any:
        """Get property value with permission check."""
        try:
            self._check_permission(key, "read")
            return self._readable(key, self._store.get(key, default))
        except PermissionError:
            return default

    def set(self, key: str, value: Any) -> None:
        """Set property value with permission check."""
        self[key] = value

    def delete(self, key: str) -> bool:
        """Delete property with permission check."""
        try:
            del self[key]
            return True
        except (PermissionError, KeyError):
            return False

    def keys(self) -> Iterator[str]:
        """Get accessible property keys."""
        return iter(self)

    def values(self) -> Iterator[Any]:
        """Get accessible property values."""
        for key in self:
            yield self[key]

    def items(self) -> Iterator[tuple[str, Any]]:
        """Get accessible property key-value pairs."""
        for key in self:
            yield (key, self[key])

    def to_dict(self) -> dict[str, Any]:
        """Convert accessible properties to dictionary."""
        return dict(self.items())


class _PermissionEnforcingListView:
    """Per-operation permission gate around a single list's
    ``NotifyingListProperty``.

    ``AuthenticatedPropertyListStore.__getattr__`` only checks ``read``
    before handing out a list -- returning the raw ``NotifyingListProperty``
    there let a read-only accessor mutate through it (append,
    ``__setitem__``, ``__delitem__``, ...) once past that one check. This
    view re-checks permission on every mutating call instead, and delegates
    reads unconditionally: the ``read`` check already ran before this view
    was constructed.

    Its public surface mirrors ``NotifyingListProperty`` method for method
    (see ``TestPermissionProxySurface`` in the test suite, which asserts
    the two stay in sync) -- a method added to ``NotifyingListProperty``
    without a matching entry here would otherwise be unreachable through
    ``actor.property_lists.<name>``, the only path the fluent API offers.
    """

    def __init__(
        self, list_prop: Any, list_name: str, parent: "AuthenticatedPropertyListStore"
    ):
        self._list_prop = list_prop
        self._list_name = list_name
        self._parent = parent

    def _check(self, operation: str) -> None:
        self._parent._check_permission(self._list_name, operation)

    # Reads -- `read` was already checked before this view was constructed.
    def __len__(self) -> int:
        return len(self._list_prop)

    def __getitem__(self, index: int) -> Any:
        return self._list_prop[index]

    def __iter__(self) -> Iterator[Any]:
        return iter(self._list_prop)

    def get_description(self) -> str:
        return self._list_prop.get_description()

    def get_explanation(self) -> str:
        return self._list_prop.get_explanation()

    def get_metadata(self) -> dict[str, Any]:
        return self._list_prop.get_metadata()

    def to_list(self, consistent: bool = True) -> list[Any]:
        return self._list_prop.to_list(consistent=consistent)

    def to_indexed_list(self, consistent: bool = True) -> list[tuple[int, Any]]:
        return self._list_prop.to_indexed_list(consistent=consistent)

    def prime_from_rows(self, rows: dict[str, Any]) -> None:
        self._list_prop.prime_from_rows(rows)

    def to_list_from_rows(
        self, rows: dict[str, Any], *, resolve: bool = True
    ) -> list[Any]:
        return self._list_prop.to_list_from_rows(rows, resolve=resolve)

    def sizes_from_rows(self, rows: dict[str, Any]) -> list[int]:
        return self._list_prop.sizes_from_rows(rows)

    def check_item_size(self, item: Any) -> None:
        self._list_prop.check_item_size(item)

    def slice(self, start: int, end: int, consistent: bool = True) -> list[Any]:
        return self._list_prop.slice(start, end, consistent=consistent)

    def index(self, value: Any, start: int = 0, stop: int | None = None) -> int:
        return self._list_prop.index(value, start, stop)

    def count(self, value: Any) -> int:
        return self._list_prop.count(value)

    def find(self, identity_key: str, value: Any, consistent: bool = True) -> Any:
        return self._list_prop.find(identity_key, value, consistent=consistent)

    def find_all(
        self, identity_key: str, value: Any, consistent: bool = True
    ) -> list[Any]:
        return self._list_prop.find_all(identity_key, value, consistent=consistent)

    def page(
        self,
        limit: int,
        *,
        before: str | None = None,
        after: str | None = None,
        resolve: bool = True,
    ) -> ListPage:
        return self._list_prop.page(limit, before=before, after=after, resolve=resolve)

    def items_with_handles(
        self, *, resolve: bool = True
    ) -> list[tuple[ListItemHandle, Any]]:
        return self._list_prop.items_with_handles(resolve=resolve)

    def items_with_handles_from_rows(
        self, rows: dict[str, Any], *, resolve: bool = True
    ) -> list[tuple[ListItemHandle, Any]]:
        return self._list_prop.items_with_handles_from_rows(rows, resolve=resolve)

    def item_at(self, handle: ListItemHandle) -> tuple[ListItemHandle, Any]:
        return self._list_prop.item_at(handle)

    def verify(
        self, identity_key: str | None = None, spans: bool = False
    ) -> dict[str, Any]:
        return self._list_prop.verify(identity_key=identity_key, spans=spans)

    # Mutations -- `write` by default; `delete` for __delitem__/clear/delete,
    # matching AuthenticatedPropertyStore's per-operation split.
    def __setitem__(self, index: int, value: Any) -> None:
        self._check("write")
        self._list_prop[index] = value

    def __delitem__(self, index: int) -> None:
        self._check("delete")
        del self._list_prop[index]

    def set_description(self, description: str) -> None:
        self._check("write")
        self._list_prop.set_description(description)

    def set_explanation(self, explanation: str) -> None:
        self._check("write")
        self._list_prop.set_explanation(explanation)

    def append(self, item: Any) -> None:
        self._check("write")
        self._list_prop.append(item)

    def append_once(self, item: Any, *, key: str) -> AppendOnceResult:
        self._check("write")
        return self._list_prop.append_once(item, key=key)

    def extend(self, items: list[Any]) -> None:
        self._check("write")
        self._list_prop.extend(items)

    def clear(self) -> None:
        self._check("delete")
        self._list_prop.clear()

    def delete(self) -> None:
        self._check("delete")
        self._list_prop.delete()

    def pop(self, index: int = -1) -> Any:
        self._check("write")
        return self._list_prop.pop(index)

    def insert(self, index: int, item: Any) -> None:
        self._check("write")
        self._list_prop.insert(index, item)

    def remove(self, value: Any) -> None:
        self._check("write")
        self._list_prop.remove(value)

    def delete_by_handle(self, handle: ListItemHandle) -> bool:
        self._check("write")
        return self._list_prop.delete_by_handle(handle)

    def update_by_handle(self, handle: ListItemHandle, item: Any) -> bool:
        self._check("write")
        return self._list_prop.update_by_handle(handle, item)

    def refresh_head_fields(self, handle: ListItemHandle) -> bool:
        self._check("write")
        return self._list_prop.refresh_head_fields(handle)

    def remove_where(
        self, identity_key: str, value: Any, *, first_only: bool = False
    ) -> int:
        self._check("delete")
        return self._list_prop.remove_where(identity_key, value, first_only=first_only)

    def update_where(
        self, identity_key: str, value: Any, item: Any, *, first_only: bool = False
    ) -> int:
        self._check("write")
        return self._list_prop.update_where(
            identity_key, value, item, first_only=first_only
        )

    def compact(self, sweep_span_orphans: bool = False) -> dict[str, Any]:
        self._check("write")
        return self._list_prop.compact(sweep_span_orphans=sweep_span_orphans)

    def repair_keys(self) -> dict[str, Any]:
        self._check("write")
        return self._list_prop.repair_keys()

    def sweep_span_orphans(self) -> dict[str, Any]:
        self._check("write")
        return self._list_prop.sweep_span_orphans()

    def migrate_to_v2(self, allow_damaged: bool = False) -> dict[str, Any]:
        self._check("write")
        return self._list_prop.migrate_to_v2(allow_damaged=allow_damaged)


# List names that collide with a method on either PropertyListStore, and so
# cannot be reached through AuthenticatedPropertyListStore.__getattr__.
# Computed rather than hand-listed, so a method added to either store lands
# here without anyone remembering to update a literal -- an omission would be
# a latent TypeError at best and, if __getattr__ ever resolved to the
# unauthenticated store's bound method, a read bypass at worst.
def _property_list_store_method_names() -> frozenset[str]:
    from ..property import PropertyListStore as _CorePropertyListStore
    from .property_store import PropertyListStore as _WrappedPropertyListStore

    return frozenset(
        name
        for cls in (_CorePropertyListStore, _WrappedPropertyListStore)
        for name in vars(cls)
        if not name.startswith("_")
    )


_PROPERTY_LIST_STORE_METHOD_NAMES = _property_list_store_method_names()


class AuthenticatedPropertyListStore:
    """Property list store wrapper that enforces permission checks.

    Note on log volume, not disclosure: the bulk readers below evaluate
    every discovered list name in ONE
    `evaluate_bulk_property_access()` call, and that method logs every
    DENIED name at WARNING per call. Those records are owner-side and go
    to `actingweb.permission_evaluator`; nothing here re-emits a denied
    name. Worth knowing before one of these lands on a hot path.
    """

    def __init__(
        self,
        property_list_store: Any,  # PropertyListStore
        auth_context: AuthContext,
        actor_id: str,
        config: Optional["Config"] = None,
    ):
        self._store = property_list_store
        self._auth_context = auth_context
        self._actor_id = actor_id
        self._config = config

    def _check_permission(self, list_name: str, operation: str) -> None:
        """Check permission for list property access."""
        if not self._auth_context.accessor_id:
            return

        if not self._config:
            # No config - allow for backward compatibility
            return

        try:
            # List properties use the same decision as regular properties
            # No "list:" prefix - that's an internal storage detail only
            decision = _view_decision(
                self._config, self._actor_id, self._auth_context, list_name, operation
            )
            if not decision.allowed:
                raise PermissionError(
                    f"Access denied: {operation} on list '{list_name}' for {self._auth_context.accessor_id}"
                )
        except PermissionError:
            raise
        except DbError:
            raise
        except Exception as e:
            # Fail closed on permission system errors (security best practice)
            logger.error(
                f"Permission system error for {operation} on list '{list_name}': {e}. "
                f"Denying access as security precaution."
            )
            raise PermissionError(
                f"Permission system error: unable to verify {operation} access to list '{list_name}'"
            ) from e

    def __getattr__(self, name: str) -> Any:
        """Get a permission-enforcing view of the named list.

        Only `read` is checked here; the returned view re-checks `write`/
        `delete` on each mutating call so a read-only accessor cannot
        mutate through the object this returns (see
        `_PermissionEnforcingListView`).

        A name that collides with a `PropertyListStore` METHOD raises
        `AttributeError` rather than resolving either way. Both readings
        are wrong and one is dangerous: treating it as a list name
        permission-checks a method name -- which the shared decision may
        allow (a grant that does not mention properties leaves a name to the
        access table) -- and returns a view wrapping a bound method, which raises
        `TypeError` when called; while "resolve it to the store's method"
        would hand a permission-scoped accessor the UNAUTHENTICATED
        store's `list_all_with_rows()`, turning a `TypeError` into a full
        unfiltered read bypass. The consequence, already true for
        `exists`/`delete`, is that a user list actually NAMED `list_all`
        is unreachable through this view.
        """
        if name.startswith("_"):
            return super().__getattribute__(name)

        if name in _PROPERTY_LIST_STORE_METHOD_NAMES:
            raise AttributeError(
                f"'{name}' is a {type(self).__name__} method name, so it "
                f"cannot be used as a list name here. A list actually named "
                f"'{name}' is unreachable through the authenticated view."
            )

        self._check_permission(name, "read")
        return _PermissionEnforcingListView(getattr(self._store, name), name, self)

    def _permitted(self, names: list[str]) -> list[str] | None:
        """`names` filtered to those this accessor may read.

        Returns `None` when the permission system could not answer, which
        callers turn into an empty result -- following
        `handlers/properties.py`: *"On error, exclude all list properties
        for security"*. Drop-all, never partial.

        A name is permitted as the shared decision answers it (4.0, default
        deny): a rule the grant states that does not match denies, and a name
        a grant that does not mention properties leaves undecided follows the
        access table for a peer and is refused for a client, as in
        `_check_permission()` and the REST `listall()` handler. One bulk
        call, not one per name.

        No denied name is ever returned, raised or logged from here. In
        the single-list path a name in an error message came from the
        CALLER, so echoing it tells them nothing; here the names came from
        storage, so naming one would tell an accessor that a list exists
        which they are not permitted to know about.
        """
        if not self._auth_context.accessor_id or not self._config:
            return names

        try:
            evaluator = get_permission_evaluator(self._config)
            results = evaluator.evaluate_bulk_property_access(
                self._actor_id,
                self._auth_context.permission_id,
                list(names),
                "read",
            )
            # A name the grant's rule does not decide (the grant does not
            # mention properties) is the access table's for a peer and
            # refused for a client (4.0), as a direct read decides it.
            undecided = [
                n for n in names if results.get(n) == PermissionResult.NOT_FOUND
            ]
            by_table: set[str] = set()
            if undecided:
                snapshot = grant_snapshot(
                    self._config,
                    self._actor_id,
                    self._auth_context.permission_id,
                    evaluator=evaluator,
                )
                if snapshot is None:
                    raise RuntimeError("grant unavailable")
                by_table = {
                    n
                    for n in undecided
                    if _view_decision(
                        self._config,
                        self._actor_id,
                        self._auth_context,
                        n,
                        "read",
                        snapshot=snapshot,
                    ).allowed
                }
            permitted = [
                n
                for n in names
                if results.get(n) == PermissionResult.ALLOWED or n in by_table
            ]
        except DbError:
            raise
        except Exception as e:
            logger.error(
                "Permission system error during bulk list read for actor %s: %s. "
                "Returning no lists as a security precaution.",
                self._actor_id,
                e,
            )
            return None

        return permitted

    def list_all(self) -> list[str]:
        """Every list name this accessor may read.

        Defined explicitly rather than left to `__getattr__`, which would
        permission-check `"list_all"` as a list name and then return a
        view wrapping a bound method -- a `TypeError` on call.

        A denied list is simply absent. An empty result is therefore
        indistinguishable from "this actor has no lists", the same trade
        `exists()` makes deliberately below.
        """
        permitted = self._permitted(self._store.list_all())
        return [] if permitted is None else permitted

    def list_all_with_rows(self) -> tuple[list[str], dict[str, str]]:
        """`list_all_with_rows()`, with denied lists removed from BOTH
        halves -- see `property.PropertyListStore.list_all_with_rows()`.

        Rows are narrowed with `property.rows_for()`, the library's own
        attribution logic, never a bare `startswith()` prune: for a denied
        list `foo`, `startswith("list:foo-")` also strips PERMITTED
        sibling `foo-old`'s item rows while leaving its `-meta` row, after
        which `to_list_from_rows()` reports that permitted list as empty
        with nothing raised.

        On a permission-system error this returns `([], {})` rather than a
        partial result.
        """
        names, rows = self._store.list_all_with_rows()
        return self._filtered(names, rows)

    def list_prefix_with_rows(self, prefix: str) -> tuple[list[str], dict[str, str]]:
        """`list_prefix_with_rows()`, with denied lists removed from both
        halves -- see `property.PropertyListStore.list_prefix_with_rows()`
        for the prefix semantics, the cost contrast and the error
        contract.

        `ValueError` on an empty prefix and `DbError` on a backend fault
        both propagate: neither is a permission outcome, and both would be
        indistinguishable from "you may read nothing here" if swallowed.
        """
        names, rows = self._store.list_prefix_with_rows(prefix)
        return self._filtered(names, rows)

    def _filtered(
        self, names: list[str], rows: dict[str, str]
    ) -> tuple[list[str], dict[str, str]]:
        permitted = self._permitted(names)
        if permitted is None:
            return [], {}
        return permitted, rows_for(permitted, rows)

    def exists(self, name: str) -> bool:
        """Check if list exists (requires read permission)."""
        try:
            self._check_permission(name, "read")
            return self._store.exists(name)
        except PermissionError:
            return False

    def delete(self, name: str) -> bool:
        """Delete a list (requires delete permission).

        Lists are created lazily on first write, so there is no matching
        `create()` -- one existed here previously but its arguments passed
        straight through to `PropertyListStore.__getattr__`, which resolves
        any name to a `NotifyingListProperty` and returned it uncalled;
        calling that result raised `TypeError` after the permission check
        already passed. This method had the identical bug: `self._store` is
        a `PropertyListStore`, so `self._store.delete(name)` resolved
        `delete` as a LIST NAME through `__getattr__`, not a method, and
        called `NotifyingListProperty.delete()` -- which takes no
        arguments -- with `name` as an extra positional argument.
        """
        self._check_permission(name, "delete")
        getattr(self._store, name).delete()
        return True


class AuthenticatedSubscriptionManager:
    """Subscription manager wrapper that enforces permission checks."""

    def __init__(
        self,
        subscription_manager: "SubscriptionManager",
        auth_context: AuthContext,
        actor_id: str,
        config: Optional["Config"] = None,
    ):
        self._manager = subscription_manager
        self._auth_context = auth_context
        self._actor_id = actor_id
        self._config = config

    def _check_subscription_permission(
        self, target: str, subtarget: str = "", resource: str = ""
    ) -> None:
        """Check if accessor can subscribe to the given target: read access
        to what it carries, as the route decides it (4.0)."""
        if not self._auth_context.accessor_id:
            return

        if not self._config:
            # No config - allow for backward compatibility
            return

        try:
            decision = subscription_allowed(
                self._config,
                self._actor_id,
                self._auth_context.permission_id,
                target,
                subtarget,
                resource,
                evaluator=get_permission_evaluator(self._config),
                is_client=self._auth_context.is_client or None,
            )
        except DbError:
            raise
        except Exception as e:
            # Fail closed on permission system errors (security best practice)
            logger.error(
                f"Subscription permission check error for {target}: {e}. "
                f"Denying access as security precaution."
            )
            raise PermissionError(
                f"Permission system error: unable to verify subscription to {target}"
            ) from e
        if not decision.allowed:
            raise PermissionError(
                f"Subscription denied: {self._auth_context.accessor_id} to {target}"
            )

    def create_local_subscription(
        self,
        target: str,
        subtarget: str = "",
        resource: str = "",
        granularity: str = "high",
    ) -> Any:
        """Accept a subscription request from the authenticated peer/client."""
        self._check_subscription_permission(target, subtarget, resource)

        # Create subscription with the accessor as the peer
        return self._manager._core_actor.create_subscription(
            # A client's subscription is kept under its trust's peer id, the
            # id its diffs are filtered for (4.0).
            peerid=self._auth_context.permission_id,
            target=target,
            subtarget=subtarget or None,
            resource=resource or None,
            granularity=granularity,
        )

    def _own_rows(self, subscriptions: list[Any]) -> list[Any]:
        """Only the subscriptions of the accessor's own trust.

        Owner mode (no accessor) sees every row. A peer view sees the rows
        whose peer is the peer itself; a client view the rows whose peer is
        its trust's peer id or its client id (where subscriptions were filed
        before 4.0), never a peer id a passed trust dict names."""
        if not self._auth_context.accessor_id:
            return subscriptions
        if self._auth_context.is_peer:
            own = {self._auth_context.peer_id}
        else:
            own = {
                self._auth_context.permission_id,
                self._auth_context.accessor_id,
            }
        own.discard("")
        return [sub for sub in subscriptions if getattr(sub, "peer_id", None) in own]

    # Read-only listings, limited to the accessor's own trust
    @property
    def all_subscriptions(self) -> list[Any]:
        """Get the subscriptions this view may see (all of them in owner mode)."""
        return self._own_rows(self._manager.all_subscriptions)

    @property
    def outbound_subscriptions(self) -> list[Any]:
        """Get outbound subscriptions this view may see."""
        return self._own_rows(self._manager.outbound_subscriptions)

    @property
    def inbound_subscriptions(self) -> list[Any]:
        """Get inbound subscriptions this view may see."""
        return self._own_rows(self._manager.inbound_subscriptions)

    def get_subscriptions_by_peer(self) -> dict[str, Any]:
        """The manager's map, limited to the keys this view may see: every
        key in owner mode, a peer view its own, a client view its trust's
        peer id and its client id."""
        groups = self._manager.get_subscriptions_by_peer()
        return {g.peer_id: g for g in self._own_rows(list(groups.values()))}


class AuthenticatedActorView:
    """A view of an actor with enforced permission checks.

    This class wraps ActorInterface and enforces permission checks on all
    operations based on the auth_context provided at construction time.

    Three modes of operation:

    1. Owner Mode (direct ActorInterface access):
       actor.properties["key"] = value  # Full access, no checks

    2. Peer Mode (actor.as_peer()):
       peer_view = actor.as_peer(peer_id, trust)
       peer_view.properties["key"] = value  # Permission checks enforced

    3. Client Mode (actor.as_client()):
       client_view = actor.as_client(client_id, trust)
       client_view.properties["key"] = value  # Permission checks enforced
    """

    def __init__(
        self,
        actor: "ActorInterface",
        auth_context: AuthContext,
        hooks: Optional["HookRegistry"] = None,
    ):
        self._actor = actor
        self._auth_context = auth_context
        self._hooks = hooks
        self._config = getattr(actor._core_actor, "config", None)
        if auth_context.is_client and not auth_context.client_peer_id:
            auth_context._client_resolver = lambda: _client_trust_peer_id(
                actor, auth_context.client_id
            )

        # Cached authenticated stores
        self._properties: AuthenticatedPropertyStore | None = None
        self._property_lists: AuthenticatedPropertyListStore | None = None
        self._subscriptions: AuthenticatedSubscriptionManager | None = None

    @property
    def id(self) -> str | None:
        """Actor ID."""
        return self._actor.id

    @property
    def creator(self) -> str | None:
        """Actor creator."""
        return self._actor.creator

    @property
    def url(self) -> str:
        """Actor URL."""
        return self._actor.url

    @property
    def auth_context(self) -> AuthContext:
        """Get the authentication context for this view."""
        return self._auth_context

    @property
    def properties(self) -> AuthenticatedPropertyStore:
        """Property store with permission checks enforced."""
        if self._properties is None:
            self._properties = AuthenticatedPropertyStore(
                self._actor.properties,
                self._auth_context,
                self._actor.id or "",
                self._config,
            )
        return self._properties

    @property
    def property_lists(self) -> AuthenticatedPropertyListStore:
        """Property list store with permission checks enforced."""
        if self._property_lists is None:
            self._property_lists = AuthenticatedPropertyListStore(
                self._actor.property_lists,
                self._auth_context,
                self._actor.id or "",
                self._config,
            )
        return self._property_lists

    @property
    def subscriptions(self) -> AuthenticatedSubscriptionManager:
        """Subscription manager with permission checks enforced."""
        if self._subscriptions is None:
            self._subscriptions = AuthenticatedSubscriptionManager(
                self._actor.subscriptions,
                self._auth_context,
                self._actor.id or "",
                self._config,
            )
        return self._subscriptions

    @property
    def trust(self):
        """Trust manager (read-only for authenticated views)."""
        # Trust management operations should go through the actor directly
        # This is exposed for reading trust relationship info
        return self._actor.trust

    def is_valid(self) -> bool:
        """Check if this actor is valid."""
        return self._actor.is_valid()

    def to_dict(self) -> dict[str, Any]:
        """Convert accessible actor data to dictionary."""
        return {
            "id": self.id,
            "creator": self.creator,
            "url": self.url,
            "properties": self.properties.to_dict(),
            "accessor": self._auth_context.accessor_id,
        }
