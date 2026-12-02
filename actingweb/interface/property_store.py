"""
Simplified property store interface for ActingWeb actors.
"""

import contextlib
import json
import logging
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any, Optional

from ..db.exceptions import DbError, DbErrorAfterWrite, after_write
from ..property import PropertyStore as CorePropertyStore
from ..property_list import (
    UNSET,
    AppendOnceResult,
    ListItemHandle,
    ListPage,
    build_list_diff,
    handle_old_item_fields,
)

if TYPE_CHECKING:
    from ..actor import Actor as CoreActor
    from ..config import Config
    from .hooks import HookRegistry

logger = logging.getLogger(__name__)

# Distinguishes "argument not passed" from "value is None" in
# _register_diff below (property_list.UNSET, shared with build_list_diff).
_UNSET: Any = UNSET


class PropertyStore:
    """
    Clean interface for actor property management.

    Provides dictionary-like access to actor properties with automatic
    subscription notifications and hook execution.

    Example usage:
        actor.properties.email = "user@example.com"
        actor.properties["config"] = {"theme": "dark"}

        if "email" in actor.properties:
            print(actor.properties.email)

        for key, value in actor.properties.items():
            print(f"{key}: {value}")
    """

    def __init__(
        self,
        core_store: CorePropertyStore,
        actor: Optional["CoreActor"] = None,
        hooks: Optional["HookRegistry"] = None,
        config: Optional["Config"] = None,
    ):
        self._core_store = core_store
        self._actor = actor
        self._hooks = hooks
        self._config = config

    def _execute_property_hook(
        self, key: str, operation: str, value: Any, path: list[str]
    ) -> Any:
        """Execute property hook and return transformed value (or original if no hook)."""
        if not self._hooks or not self._actor:
            return value

        try:
            from .actor_interface import ActorInterface

            # Create ActorInterface wrapper for hook execution
            actor_interface = ActorInterface(self._actor)

            # Execute hook - returns transformed value or None if rejected
            result = self._hooks.execute_property_hooks(
                key, operation, actor_interface, value, path
            )
            return result if result is not None else value
        except DbError:
            raise
        except Exception as e:
            logger.warning(f"Error executing property hook for {key}: {e}")
            return value

    def _previous(self, key: str | None) -> Any:
        """What ``key`` holds before a write (all properties for None), read
        only when a resource-level subscriber needs it (4.0)."""
        if not self._actor or not hasattr(
            self._actor, "previous_for_resource_subscribers"
        ):
            return None
        read = (
            (lambda: self._core_store[key])
            if key is not None
            else (lambda: self.to_dict())
        )
        return self._actor.previous_for_resource_subscribers("properties", key, read)

    def _register_diff(
        self, key: str, value: Any, resource: str = "", previous: Any = None
    ) -> None:
        """Register a diff for subscription notifications."""
        if not self._actor:
            return

        try:
            # None is a delete: the encoded ``""`` every writer sends (4.0;
            # a raw ``""`` was dropped before it reached a subscriber).
            blob = json.dumps(value if value is not None else "")
            kwargs: dict[str, Any] = {}
            if previous is not None:
                kwargs["previous"] = previous
            self._actor.register_diffs(
                target="properties",
                subtarget=key,
                resource=resource or None,
                blob=blob,
                **kwargs,
            )
        except DbError as e:  # folds DbError: re-raised as DbErrorAfterWrite
            # The value is written; the caller answers 503 so the subscriber's
            # gap is not silent (a retry writes the value again).
            raise DbErrorAfterWrite(
                f"diff registration after the write of {key}",
                getattr(self._actor, "id", None),
            ) from e
        except Exception as e:
            logger.warning(f"Error registering diff for {key}: {e}")

    def __getitem__(self, key: str) -> Any:
        """Get property value by key."""
        return self._core_store[key]

    def __setitem__(self, key: str, value: Any) -> None:
        """Set property value by key with hook execution and diff registration."""
        # Execute pre-store hook
        transformed = self._execute_property_hook(key, "put", value, [key])

        previous = self._previous(key)

        # Store the value
        self._core_store[key] = transformed

        # Register diff for subscribers
        self._register_diff(key, transformed, previous=previous)

    def __delitem__(self, key: str) -> None:
        """Delete property by key with diff registration."""
        previous = self._previous(key)
        self._core_store[key] = None
        self._register_diff(key, "", previous=previous)

    # --- Conditional writes (4.1) -------------------------------------------

    def _previous_known(self, key: str, value: Any) -> Any:
        """``previous`` for a diff when the value before the write is known
        (a conditional write's ``expected``): no read."""
        if not self._actor or not hasattr(
            self._actor, "previous_for_resource_subscribers"
        ):
            return None
        return self._actor.previous_for_resource_subscribers(
            "properties", key, lambda: value
        )

    def replace_if_equal(self, key: str, expected: str, value: Any) -> bool:
        """Store ``value`` when property ``key`` holds ``expected`` (the
        stored string, as ``store[key]`` returns it); return whether it wrote.

        The put hook runs first and its value is what is stored; a write
        that happened registers the diff the plain write registers, with
        ``expected`` as the previous value. ``False`` registers nothing and
        covers "holds something else" and "does not exist" alike.

        Raises:
            ValueError: a reverse-lookup indexed name, a ``list:`` name, a
                name with a control character, a value a write stores as a
                delete, or an ``expected`` that is not a string.
            DbError: a store fault. ``DbErrorAfterWrite`` when the diff
                fails after the write.
        """
        core = self._core_store
        core._check_conditional_write(
            key, value=value, expected=expected, check_value=True, check_expected=True
        )
        transformed = self._execute_property_hook(key, "put", value, [key])
        previous = self._previous_known(key, expected)
        if not core.replace_if_equal(key, expected, transformed):
            return False
        self._register_diff(key, transformed, previous=previous)
        return True

    def set_if_absent(self, key: str, value: Any) -> bool:
        """Store ``value`` when property ``key`` does not exist; return
        whether it wrote. Hook and diff as :meth:`replace_if_equal`.

        Raises:
            ListNameTakenError: a list of that name exists.
            ValueError, DbError: as :meth:`replace_if_equal`.
        """
        core = self._core_store
        core._check_conditional_write(key, value=value, check_value=True)
        transformed = self._execute_property_hook(key, "put", value, [key])
        if not core.set_if_absent(key, transformed):
            return False
        self._register_diff(key, transformed)
        return True

    def delete_if_equal(self, key: str, expected: str) -> bool:
        """Delete property ``key`` when it holds ``expected``; return whether
        it deleted. No hook runs (a Python delete runs none); a delete that
        happened registers the plain delete's diff.

        Raises:
            ValueError, DbError: as :meth:`replace_if_equal`.
        """
        core = self._core_store
        core._check_conditional_write(key, expected=expected, check_expected=True)
        previous = self._previous_known(key, expected)
        if not core.delete_if_equal(key, expected):
            return False
        self._register_diff(key, "", previous=previous)
        return True

    def __contains__(self, key: str) -> bool:
        """Check if property exists."""
        try:
            return self._core_store[key] is not None
        except (KeyError, AttributeError):
            return False

    def __iter__(self) -> Iterator[str]:
        """Iterate over property keys."""
        try:
            if hasattr(self._core_store, "get_all"):
                all_props = self._core_store.get_all()
                if isinstance(all_props, dict):
                    return iter(all_props.keys())
            return iter([])
        except (AttributeError, TypeError):
            return iter([])

    def __getattr__(self, key: str) -> Any:
        """Get property value as attribute."""
        try:
            return self._core_store[key]
        except (KeyError, AttributeError) as err:
            raise AttributeError(f"Property '{key}' not found") from err

    def __setattr__(self, key: str, value: Any) -> None:
        """Set property value as attribute."""
        if key.startswith("_"):
            super().__setattr__(key, value)
        else:
            if hasattr(self, "_core_store") and self._core_store is not None:
                self[key] = value  # Use __setitem__ for hooks/diffs

    def get(self, key: str, default: Any = None) -> Any:
        """Get property value with default."""
        try:
            value = self._core_store[key]
            return value if value is not None else default
        except (KeyError, AttributeError):
            return default

    def set(self, key: str, value: Any) -> None:
        """Set property value with hooks and diff registration."""
        self[key] = value  # Delegate to __setitem__

    def set_without_notification(self, key: str, value: Any) -> None:
        """Set property value without triggering subscription notifications.

        Use this for internal operations where notifications are not desired.
        """
        self._core_store[key] = value

    def delete(self, key: str) -> bool:
        """Delete property and return True if it existed."""
        try:
            if key in self:
                del self[key]  # Use __delitem__ for diff registration
                return True
            return False
        except (KeyError, AttributeError):
            return False

    def keys(self) -> Iterator[str]:
        """Get all property keys."""
        return iter(self)

    def values(self) -> Iterator[Any]:
        """Get all property values (single bulk read)."""
        yield from self.to_dict().values()

    def items(self) -> Iterator[tuple[str, Any]]:
        """Get all property key-value pairs (single bulk read)."""
        yield from self.to_dict().items()

    def update(self, other: dict[str, Any]) -> None:
        """Update properties from dictionary with hooks and diff registration."""
        for key, value in other.items():
            self[key] = value

    def clear(self) -> None:
        """Clear all properties: one diff carrying every deleted name, then
        the deletes (4.0, specification 1.5; a diff per name and a second,
        empty, registration before). Lists are not properties here and stay.

        The diff is registered from a snapshot of the names before anything
        is deleted: a fault registering it raises with nothing deleted, and
        a fault in a delete after it raises with the subscribers told of
        deletes a retry finishes (which registers again, a no-op for a
        replica). The other order would lose the notification for good.
        A caller that gets an exception from ``clear()`` calls it again: some
        subscribers may already have been told.

        Its callbacks are sent after the deletes (``deferred_callbacks``): a
        subscriber that reads this actor back on the callback (a rebuild it
        owes) finds the names gone. A name whose value changed after the
        snapshot (another write) is not deleted, and a diff with its value
        follows the clear's, so the subscribers end where the actor does;
        a write that lands between that check and the delete is still lost,
        as with any clear.
        """
        snapshot = self.to_dict()
        if not snapshot:
            return
        actor = self._actor
        defer = (
            actor.deferred_callbacks()
            if actor is not None
            and callable(getattr(type(actor), "deferred_callbacks", None))
            else contextlib.nullcontext()
        )
        with defer:
            self._clear_snapshot(snapshot)

    def _clear_snapshot(self, snapshot: dict[str, Any]) -> None:
        if self._actor:
            previous = (
                self._actor.previous_for_resource_subscribers(
                    "properties", None, lambda: snapshot
                )
                if hasattr(self._actor, "previous_for_resource_subscribers")
                else None
            )
            kwargs: dict[str, Any] = {}
            if previous is not None:
                kwargs["previous"] = previous
            self._actor.register_diffs(
                target="properties",
                subtarget=None,
                blob=json.dumps(dict.fromkeys(snapshot, "")),
                **kwargs,
            )
        now = self.to_dict()
        for key, value in snapshot.items():
            if key not in now:
                continue  # already gone
            if now[key] != value:
                # Written after the snapshot: kept, and told after the
                # clear's diff (verification M3).
                if self._actor:
                    # After the clear's first deletes: a fault here comes
                    # after a write.
                    with after_write("diff registration in clear", self._actor.id):
                        self._actor.register_diffs(
                            target="properties", subtarget=key, blob=now[key]
                        )
                continue
            self._core_store[key] = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary with one backend read.

        Reads everything via get_all() instead of re-fetching each key
        individually (the old path issued one GetItem per property right
        after having bulk-read them all).
        """
        try:
            if hasattr(self._core_store, "get_all"):
                all_props = self._core_store.get_all()
                if isinstance(all_props, dict):
                    return dict(all_props)
        except (AttributeError, TypeError):
            pass
        return {}

    @property
    def core_store(self) -> CorePropertyStore:
        """Access underlying core property store."""
        return self._core_store


class NotifyingListProperty:
    """Wrapper around ListProperty that registers diffs for subscription notifications.

    All list mutation operations will trigger register_diffs to notify subscribers
    of changes to the property list.
    """

    def __init__(
        self,
        list_prop: Any,  # ListProperty
        list_name: str,
        actor: Optional["CoreActor"] = None,
    ):
        self._list_prop = list_prop
        self._list_name = list_name
        self._actor = actor

    def _register_diff(
        self,
        operation: str = "",
        item: Any = _UNSET,
        index: int | None = None,
        items: list[Any] | None = None,
        old_item: Any = _UNSET,
        spanned_bytes: int | None = None,
    ) -> None:
        """Register a diff for the list property change.

        Args:
            operation: The operation type (append, update, delete, etc.)
            item: Single item data for append/update/insert operations
            index: Index for update/delete/insert operations
            items: Multiple items for extend operation
            old_item: pre-update value, for "update" diffs raised by
                ``update_where()``/``update_by_handle()`` -- lets a v2 peer
                match the diff to its own row by value (via
                ``old_item``) instead of by ``index``, which is only
                reliable under v1. See ``remote_storage._apply_list_operation``.
        """
        if not self._actor:
            return

        try:
            # Create a summary of the change
            # Note: For delete_all, we don't query length to avoid recreating metadata
            if operation == "delete_all":
                length = 0
            else:
                # get_metadata()["length"] rather than len(self._list_prop):
                # under v2 the latter is a whole-list range Query, doubled
                # on every notified append (once inside append() itself,
                # once here). The metadata length is exact under v1 and
                # advisory-but-bounded under v2 -- see ListProperty's class
                # docstring for the drift bound.
                length = self._list_prop.get_metadata()["length"]

            if operation == "append" and index is None:
                # Derived from the length just computed above, instead of
                # a second len(self._list_prop) call in append() below.
                index = length - 1

            # The subtarget is the list's own name (no "list:" prefix, which
            # is a storage detail). A diff over the span threshold, or for a
            # spanned item not read, is a reference -- see build_list_diff().
            diff_info = build_list_diff(
                self._list_name,
                operation,
                length=length,
                config=self._list_prop.config,
                item=item,
                index=index,
                items=items,
                old_item=old_item,
                spanned_bytes=spanned_bytes,
            )
            self._actor.register_diffs(
                target="properties",
                subtarget=self._list_name,
                resource=None,
                blob=json.dumps(diff_info),
            )
        except DbError as e:  # folds DbError: re-raised as DbErrorAfterWrite
            # The list change is written; the caller answers 503 so the
            # subscriber's gap is not silent.
            raise DbErrorAfterWrite(
                f"diff registration after a change of list {self._list_name}",
                getattr(self._actor, "id", None),
            ) from e
        except Exception as e:
            logger.warning(f"Error registering diff for list {self._list_name}: {e}")

    # Read-only operations - delegate directly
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
        """List metadata -- see ListProperty.get_metadata(). Under v2,
        ``length`` is the advisory ``count_hint``, not a counted value."""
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
        """Read-only -- see ListProperty.find()."""
        return self._list_prop.find(identity_key, value, consistent=consistent)

    def find_all(
        self, identity_key: str, value: Any, consistent: bool = True
    ) -> list[Any]:
        """Read-only -- see ListProperty.find_all()."""
        return self._list_prop.find_all(identity_key, value, consistent=consistent)

    def page(
        self,
        limit: int,
        *,
        before: str | None = None,
        after: str | None = None,
        resolve: bool = True,
    ) -> ListPage:
        """Read-only -- see ListProperty.page(). v2 only."""
        return self._list_prop.page(limit, before=before, after=after, resolve=resolve)

    def items_with_handles(
        self, *, resolve: bool = True
    ) -> list[tuple[ListItemHandle, Any]]:
        """Read-only -- see ListProperty.items_with_handles(). v2 only."""
        return self._list_prop.items_with_handles(resolve=resolve)

    def items_with_handles_from_rows(
        self, rows: dict[str, Any], *, resolve: bool = True
    ) -> list[tuple[ListItemHandle, Any]]:
        """Read-only -- see ListProperty.items_with_handles_from_rows().
        v2 only; its handles are for reading and ``item_at()``."""
        return self._list_prop.items_with_handles_from_rows(rows, resolve=resolve)

    def item_at(self, handle: ListItemHandle) -> tuple[ListItemHandle, Any]:
        """Read-only -- see ListProperty.item_at(). v2 only."""
        return self._list_prop.item_at(handle)

    def refresh_head_fields(self, handle: ListItemHandle) -> bool:
        """See ListProperty.refresh_head_fields(). Registers no diff: the
        item's value does not change, only its head row's hints."""
        return self._list_prop.refresh_head_fields(handle)

    def verify(
        self, identity_key: str | None = None, spans: bool = False
    ) -> dict[str, Any]:
        """Read-only integrity check -- see ListProperty.verify(). No diff
        is registered; nothing changes.

        Pass ``identity_key`` if your items carry an identifying field:
        duplicate detection defaults to byte comparison, which stops
        finding a duplicate once either copy is edited."""
        return self._list_prop.verify(identity_key=identity_key, spans=spans)

    # Mutation operations - register diffs after completion
    def __setitem__(self, index: int, value: Any) -> None:
        self._list_prop[index] = value
        self._register_diff("update", item=value, index=index)

    def __delitem__(self, index: int) -> None:
        del self._list_prop[index]
        self._register_diff("delete", index=index)

    def set_description(self, description: str) -> None:
        self._list_prop.set_description(description)
        self._register_diff("metadata")

    def set_explanation(self, explanation: str) -> None:
        self._list_prop.set_explanation(explanation)
        self._register_diff("metadata")

    def append(self, item: Any) -> None:
        self._list_prop.append(item)
        # Include the item in the callback so subscribers can use it
        # directly. Index is length - 1 since append adds to the end --
        # left to _register_diff to derive from the length it already
        # computes, rather than a second len(self._list_prop) call here.
        self._register_diff("append", item=item)

    def append_once(self, item: Any, *, key: str) -> AppendOnceResult:
        """See ``ListProperty.append_once()``. Registers the item's diff from
        the call that announces it (``result.announced``): an ``append`` from
        the creating call, or an ``insert`` at the item's position from a
        repeat that finished a call which stopped before its key row."""
        result = self._list_prop.append_once(item, key=key)
        if result.announced:
            if result.created or result.announce_index is None:
                self._register_diff("append", item=result.item)
            else:
                self._register_diff(
                    "insert", item=result.item, index=result.announce_index
                )
        return result

    def extend(self, items: list[Any]) -> None:
        self._list_prop.extend(items)
        # Include all items in the callback
        self._register_diff("extend", items=items)

    def clear(self) -> None:
        self._list_prop.clear()
        self._register_diff("clear")

    def delete(self) -> None:
        self._list_prop.delete()
        self._register_diff("delete_all")

    def pop(self, index: int = -1) -> Any:
        result = self._list_prop.pop(index)
        self._register_diff("pop", index=index)
        return result

    def insert(self, index: int, item: Any) -> None:
        self._list_prop.insert(index, item)
        self._register_diff("insert", item=item, index=index)

    def remove(self, value: Any) -> None:
        self._list_prop.remove(value)
        self._register_diff("remove", item=value)

    def delete_by_handle(self, handle: ListItemHandle) -> bool:
        """Single-shot value-addressed delete -- see
        ListProperty.delete_by_handle(). Registers a "remove" diff (the
        closed operation vocabulary has no dedicated handle-delete entry)
        carrying the removed item's decoded value, only when the delete
        actually succeeded -- a ``False`` return means nothing changed."""
        # A spanned (or malformed) item's value is not read: the diff is a
        # reference sized from the handle.
        fields = handle_old_item_fields(self._list_prop, handle)
        removed = self._list_prop.delete_by_handle(handle)
        if removed:
            if "old_item" in fields:
                self._register_diff("remove", item=fields["old_item"])
            else:
                self._register_diff("remove", spanned_bytes=fields["spanned_bytes"])
        return removed

    def update_by_handle(self, handle: ListItemHandle, item: Any) -> bool:
        """Single-shot value-addressed update -- see
        ListProperty.update_by_handle(). Registers an "update" diff
        carrying both the new item and ``old_item`` (decoded from the
        handle), only when the update actually succeeded. No index --
        a handle is not positional."""
        fields = handle_old_item_fields(self._list_prop, handle)
        updated = self._list_prop.update_by_handle(handle, item)
        if not updated:
            return updated
        # The old item, or a reference sized from the handle plus the new
        # value when the old one spans and was not read.
        self._register_diff("update", item=item, **fields)
        return updated

    def remove_where(
        self, identity_key: str, value: Any, *, first_only: bool = False
    ) -> int:
        """See ListProperty.remove_where(). Registers one "remove" diff per
        item actually removed, carrying its decoded value -- the closed
        operation vocabulary has no dedicated bulk-remove entry, so a
        multi-match remove_where() looks to subscribers like several
        individual remove() calls.

        ListProperty.remove_where() returns the removed items themselves
        (not just a count), so the diffs raised here name exactly the rows
        this call removed -- no separate before-mutation snapshot, so
        nothing to drift out of sync with a concurrent mutation between
        two reads."""
        removed_items = self._list_prop.remove_where(
            identity_key, value, first_only=first_only
        )
        for item in removed_items:
            self._register_diff("remove", item=item)
        return len(removed_items)

    def update_where(
        self, identity_key: str, value: Any, item: Any, *, first_only: bool = False
    ) -> int:
        """See ListProperty.update_where(). Registers one "update" diff per
        item actually updated, carrying the new value and ``old_item``
        (the pre-update value) -- no index; a value-addressed update
        under v1 or v2 alike is not positional, and
        ``_apply_list_operation`` on the receiving side resolves an
        "update" diff by ``old_item`` when present regardless.

        ListProperty.update_where() returns the pre-update values of the
        rows it actually updated, so this raises diffs from that directly
        instead of a separately-taken before-mutation snapshot -- same
        rationale as remove_where() above."""
        old_items = self._list_prop.update_where(
            identity_key, value, item, first_only=first_only
        )
        for old_item in old_items:
            self._register_diff("update", item=item, old_item=old_item)
        return len(old_items)

    def compact(self, sweep_span_orphans: bool = False) -> dict[str, Any]:
        """Repair holes/orphans -- see ListProperty.compact(). Registers a
        "metadata" diff (the closed operation vocabulary has no dedicated
        "compact" entry) so subscribers re-read the list rather than trust
        a positional diff for what is a storage-layer rewrite."""
        report = self._list_prop.compact(sweep_span_orphans=sweep_span_orphans)
        self._register_diff("metadata")
        return report

    def repair_keys(self) -> dict[str, Any]:
        """Repair ``append_once()`` key rows -- see
        ListProperty.repair_keys(). Registers a "metadata" diff, as
        compact() does, since a removed duplicate changes the list."""
        report = self._list_prop.repair_keys()
        # Items may be gone: a reference, so subscribers rebuild (4.0; a
        # plain metadata diff left them holding the removed duplicates).
        self._register_diff("metadata", spanned_bytes=0)
        return report

    def sweep_span_orphans(self) -> dict[str, Any]:
        """Remove spanned-item leftovers -- see
        ListProperty.sweep_span_orphans(). Registers a "metadata" diff, as
        compact() does, since a removed broken or malformed head changes
        the list."""
        report = self._list_prop.sweep_span_orphans()
        # A removed broken head changes the list: a reference (see
        # repair_keys()).
        self._register_diff("metadata", spanned_bytes=0)
        return report

    def migrate_to_v2(self, allow_damaged: bool = False) -> dict[str, Any]:
        """Migrate this list from v1 to v2 storage -- see
        ListProperty.migrate_to_v2(), including what ``allow_damaged``
        gives up. Registers a "metadata" diff (same rationale as
        compact()) only when a migration actually happened."""
        report = self._list_prop.migrate_to_v2(allow_damaged=allow_damaged)
        if report.get("migrated"):
            self._register_diff("metadata")
        return report


class PropertyListStore:
    """Property list store wrapper that adds register_diffs for subscription notifications.

    Wraps the core PropertyListStore and returns NotifyingListProperty instances
    for all list accesses, ensuring that list mutations trigger subscription notifications.
    """

    def __init__(
        self,
        core_list_store: Any,  # PropertyListStore from property.py
        actor: Optional["CoreActor"] = None,
    ):
        self._core_store = core_list_store
        self._actor = actor

    def exists(self, name: str) -> bool:
        """Check if a list property exists."""
        return self._core_store.exists(name)

    def list_all(self) -> list[str]:
        """List all existing list property names."""
        return self._core_store.list_all()

    def list_all_with_rows(self) -> tuple[list[str], dict[str, str]]:
        """List all existing list property names, alongside the raw rows
        the names were derived from -- see
        `property.PropertyListStore.list_all_with_rows()`.

        The rows are an opaque, point-in-time snapshot of the actor's
        whole partition: feed them to a list's `prime_from_rows()` /
        `to_list_from_rows()`, never inspect or parse a row name.

        For ONE namespace of lists see `list_prefix_with_rows()`. Its cost
        does not go the way the names suggest: on a measured account this
        dump was 1,361.0 RCU over 11 queries and the five scoped reads
        covering the same lists were 1,363.5 over 15, so replacing one dump
        with several scoped calls is marginally worse. A backend fault
        raises `DbError` (4.0), as `list_prefix_with_rows()` does.
        """
        return self._core_store.list_all_with_rows()

    def list_prefix_with_rows(self, prefix: str) -> tuple[list[str], dict[str, str]]:
        """List property names beginning with `prefix`, and their rows --
        see `property.PropertyListStore.list_prefix_with_rows()` for the
        full contract.

        BOTH halves are scoped: `names` holds only the matching lists. Code
        migrating from `list_all_with_rows()` that keeps iterating `names`
        silently stops seeing every list outside the prefix.

        `prefix` is a prefix, not a namespace -- it also matches a list
        named exactly `prefix` and siblings like `{prefix}-old`. Pass the
        delimiter (`"memory_"`, not `"memory"`) if you mean a namespace.

        Reads are eventually consistent; a backend fault RAISES `DbError`
        rather than returning empty, because for a scoped read an empty
        result is an ordinary answer. An empty `prefix` raises `ValueError`.
        """
        return self._core_store.list_prefix_with_rows(prefix)

    def __getattr__(self, name: str) -> NotifyingListProperty:
        """Return a NotifyingListProperty for the requested list name."""
        if name.startswith("_"):
            raise AttributeError(
                f"'{self.__class__.__name__}' object has no attribute '{name}'"
            )

        # Get the underlying ListProperty from core store
        list_prop = getattr(self._core_store, name)
        # Wrap it with notification support
        return NotifyingListProperty(list_prop, name, self._actor)
