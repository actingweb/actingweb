import copy
import functools
import json
import logging
import re
import urllib.parse
from collections.abc import Callable
from typing import Any

from actingweb.actor import previous_kw
from actingweb.db import get_property_list
from actingweb.handlers import base_handler
from actingweb.list_core import UNRESOLVED, ListNameTakenError
from actingweb.property_list import (
    ListCorruptionError,
    ListItemNewerFormatError,
    ListItemSpanError,
    ListItemTooLargeError,
    ListMetadataContentionError,
    build_list_diff,
    handle_old_item_fields,
)

from ..access_decision import (
    PERMISSION_DENIED,
    Decision,
    decide,
    forbidden_body,
    log_evaluator_unavailable,
    peer_of,
)
from ..db.exceptions import DbError, after_write
from ..identifiers import first_control_character
from ..permission_evaluator import (
    TOO_DEEP,
    PermissionType,
    as_json_object,
    beyond_parser,
    drop_excluded,
    exclusion_patterns,
    get_permission_evaluator,
    holds_excluded,
    withheld,
)


def merge_dict(d1, d2):
    """Modifies d1 in-place to contain values from d2.

    If any value in d1 is a dictionary (or dict-like), *and* the corresponding
    value in d2 is also a dictionary, then merge them in-place.
    Thanks to Edward Loper on stackoverflow.com
    """
    for k, v2 in list(d2.items()):
        v1 = d1.get(k)  # returns None if v1 has no value for this key
        if isinstance(v1, dict) and isinstance(v2, dict):
            merge_dict(v1, v2)
        else:
            d1[k] = v2


def delete_dict(d1, path):
    """Deletes path (an array of strings) in d1 dict.

    d1 is modified to no longer contain the attr/value pair
    or dict that is specified by path.
    """
    if not d1 or not isinstance(d1, dict):
        # Nothing to walk (4.0: a list or scalar raised, a 500).
        return False
    if len(path) > 1 and path[1] and len(path[1]) > 0:
        return delete_dict(d1.get(path[0]), path[1:])
    if len(path) == 1 and path[0] and path[0] in d1:
        try:
            del d1[path[0]]
            return True
        except KeyError:
            return False
    return False


logger = logging.getLogger(__name__)


def _write_list_error(
    response: Any,
    status: int,
    reason: str,
    body: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
) -> None:
    """Write a structured JSON error for a list operation.

    The one writer behind the 409 (corrupted list), the 413 (item too
    large) and the 503 (metadata contention) responses, so every list error
    has the same shape: a status, a reason phrase and a JSON body whose
    ``error`` names the condition.
    """
    if response:
        response.set_status(status, reason)
        response.headers["Content-Type"] = "application/json"
        for header, value in (headers or {}).items():
            response.headers[header] = value
        response.write(json.dumps(body))


def _write_list_corrupted_response(response: Any, name: str, error: Exception) -> None:
    """Write the structured 409 response for a ListCorruptionError.

    Shared by every handler class in this module that serves list content
    (PropertiesHandler, PropertyListItemsHandler). The exception's own
    message (list name + index only, never item values) is safe to put in
    the body.
    """
    logger.error(f"List '{name}' is corrupted: {error}")
    _write_list_error(
        response,
        409,
        "List corrupted",
        {
            "error": "list_corrupted",
            "list": name,
            "detail": str(error),
            # A broken span names its own repair (ListItemSpanError.remedy).
            "remedy": getattr(error, "remedy", "compact"),
        },
    )


def _write_list_newer_format_response(
    response: Any, name: str, error: Exception
) -> None:
    """The 409 for a list, or an item of it, a later library version stored:
    a fixed code and no detail (the detail goes to the log)."""
    logger.warning(f"List '{name}' holds data a later version stored: {error}")
    _write_list_error(
        response,
        409,
        "List stored by a later version",
        {"error": "list_item_newer_format", "code": "list_item_newer_format"},
    )


NEWER_FORMAT_MARKER: dict[str, str] = {"error": "list_item_newer_format"}


def _write_list_item_too_large_response(
    response: Any, name: str, error: ListItemTooLargeError
) -> None:
    """Write the structured 413 response for a ListItemTooLargeError.

    Nothing was written: the size check runs before any row. The error's
    message carries the list name, sizes and limit only, never item
    content.
    """
    logger.warning(f"List '{name}' item refused: {error}")
    _write_list_error(
        response,
        413,
        "List item too large",
        {
            "error": "list_item_too_large",
            "list": name,
            "bytes": error.bytes,
            "limit": error.limit,
            "detail": str(error),
            "remedy": "split the item or raise list_item_max_bytes",
        },
    )


_LIST_METADATA_CONTENTION_RETRY_AFTER_SECONDS = "1"


def _write_list_metadata_contention_response(response: Any, error: Exception) -> None:
    """Write the structured 503 response for a ListMetadataContentionError.

    A contended metadata row is a retryable condition, not a server fault
    -- a bare 500 behind an API gateway sends consumers hunting a bug that
    is not there. ``Retry-After`` names the same bound the CAS retry loop
    itself already applied, so a well-behaved client's next attempt lands
    after the contention this response is reporting has had a chance to
    clear.
    """
    logger.warning(f"List metadata contention: {error}")
    _write_list_error(
        response,
        503,
        "List metadata contended",
        {"error": "list_metadata_contended", "detail": str(error)},
        headers={"Retry-After": _LIST_METADATA_CONTENTION_RETRY_AFTER_SECONDS},
    )


class _HookDenied(Exception):
    """A property hook answered PERMISSION_DENIED: the request is a 403."""


def _hook_denials_are_403(method: Callable[..., Any]) -> Callable[..., Any]:
    """A handler method in which a property hook's PERMISSION_DENIED (raised
    as ``_HookDenied`` by ``_run_hooks``) answers 403 (4.0)."""

    @functools.wraps(method)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return method(self, *args, **kwargs)
        except _HookDenied:
            self._forbid()
            return None

    return wrapper


def _decide_property(
    handler: Any, actor_id: str, auth_obj: Any, property_path: str, operation: str
) -> bool:
    """The property check every handler in this module shares (4.0).

    A peer is answered by the shared access decision
    (:func:`actingweb.access_decision.decide`), with the evaluator this
    module resolves (a test's patch on it applies), and the ``Decision`` is
    kept on the handler for the rest of the request. A caller that is not a
    peer (the creator, a trustee) is answered by the access table, as
    before.
    """
    peer_id = peer_of(auth_obj)
    handler._decision = None
    if auth_obj is None:
        # No authenticated caller at all: nothing to decide with (4.0; it
        # raised AttributeError, a 500).
        return False
    if not peer_id:
        legacy_subpath = property_path.split("/")[0] if property_path else ""
        method_map = {"read": "GET", "write": "PUT", "delete": "DELETE"}
        return bool(
            auth_obj.check_authorisation(
                path="properties",
                subpath=legacy_subpath,
                method=method_map.get(operation, "GET"),
            )
        )
    try:
        evaluator = get_permission_evaluator(handler.config)
    except DbError:
        raise
    except Exception as e:
        log_evaluator_unavailable(
            f"Permission evaluator unavailable for {actor_id}:{peer_id}: {e}"
        )
        handler._decision = Decision(False, "unavailable")
        return False
    decision = decide(
        handler.config,
        actor_id,
        peer_id,
        PermissionType.PROPERTIES,
        property_path,
        operation,
        evaluator=evaluator,
        snapshot=getattr(handler, "_snapshot_for", {}).get(peer_id),
    )
    if decision.snapshot is not None:
        handler._snapshot_for = {peer_id: decision.snapshot}
    handler._decision = decision
    if not decision.allowed:
        logger.debug(
            f"Property access denied: {actor_id} -> {peer_id} -> "
            f"{property_path!r} ({operation}, {decision.reason})"
        )
    return decision.allowed


def _forbid(handler: Any, *, refused: list[str] | None = None) -> None:
    """403 with a body that says little (4.0): ``forbidden``, or
    ``not_approved`` for an unapproved row; a refused bulk POST lists the
    names it refused, which the caller sent."""
    if not handler.response:
        return
    body = forbidden_body(getattr(handler, "_decision", None))
    if refused is not None:
        body["refused"] = refused
    handler.response.set_status(403, "Forbidden")
    handler.response.headers["Content-Type"] = "application/json"
    handler.response.write(json.dumps(body))


def _property_rules(handler: Any) -> Any:
    """The peer's properties rule from the request's decision, or None
    (not a peer, or no grant read)."""
    decision = getattr(handler, "_decision", None)
    if decision is None or decision.snapshot is None:
        return None
    return decision.snapshot.rules(PermissionType.PROPERTIES)


def _parsed(value: Any) -> Any:
    """A stored or posted value as JSON when it is JSON, else as it is;
    ``TOO_DEEP`` for text nested beyond the parser (4.0)."""
    if isinstance(value, str | bytes):
        try:
            return json.loads(value)
        except RecursionError:
            return TOO_DEEP
        except (TypeError, ValueError):
            # Text a JSON client reads as an object or array (behind a
            # byte-order mark, UTF-16 in its bytes) is one here too: the
            # read, the write check and the filter agree on it (4.0). Only
            # such text is parsed again.
            # (Bytes that failed are not JSON to a client either:
            # ``json.loads(bytes)`` already decoded as a client does.)
            if isinstance(value, str) and (
                "\ufeff" in value[:4] or "\x00" in value[:4]
            ):
                as_object = as_json_object(value)
                return value if as_object is None else as_object
            return value
    return value


def _value_at(value: Any, path: list[str]) -> Any:
    """``value`` navigated by ``path``; None when a segment is missing."""
    for part in path:
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _resource_blob(stored: Any, path: list[str], blob: str) -> str:
    """The diff blob for a write at ``path`` (``<name>/<resource>/...``).

    ``register_diffs`` takes a resource's blob as the whole resource object:
    the resource as now stored, after the hooks, at any depth (4.0: the body
    alone put a value three levels down at the second level of every
    subscriber's copy, and a two-segment write sent the request body before
    the hooks). A resource that is no longer there (a deleted one) is the
    encoded ``""``.
    """
    if not isinstance(stored, dict) or path[1] not in stored:
        # Gone: the one delete representation, the encoded ``""`` (4.0; a
        # raw ``""`` was dropped before it reached a subscriber).
        return json.dumps("")
    # The resource as stored, after the hooks (4.0; a two-segment write sent
    # the request body).
    return json.dumps(stored[path[1]])


def register_list_diff(
    myself: Any, config: Any, name: str, operation: str, **fields: Any
) -> None:
    """Register a list diff (``build_list_diff``) for ``name`` on the
    subtarget that is the list's own name (4.0: list edits over REST and
    the web UI send list diffs, not the scalars they sent before)."""
    with after_write("diff registration after a write", getattr(myself, "id", None)):
        myself.register_diffs(
            target="properties",
            subtarget=name,
            blob=json.dumps(build_list_diff(name, operation, config=config, **fields)),
        )


_ITEM_INDEX_RE = re.compile(r"(?:0|[1-9][0-9]{0,17})")  # under 10**18


def item_index(segment: str) -> int | None:
    """The item index a path segment names: a canonical non-negative integer
    (``0``, ``7``; not ``-1``, ``01`` or ``+1``), else None (4.0)."""
    if _ITEM_INDEX_RE.fullmatch(segment):
        return int(segment)
    return None


class _ConcurrentlyModified(Exception):
    """A v2 item's conditional write lost to another writer."""


class _DeleteRefused(Exception):
    """The ``delete`` hook refused the item (``approve`` returned False)."""


def delete_list_item(
    list_prop: Any, index: int, approve: Callable[[Any], bool] | None = None
) -> dict[str, Any] | None:
    """Delete the item at ``index`` and return the ``delete`` diff's fields
    (``index``, ``length``, and ``old_item`` when it was read: on a v2 list
    with a delete hook; a v1 list's diff carries none); None when the index
    is out of range. Shared by ``/items`` and the path form (4.0).

    ``approve`` is given the item before anything is deleted; False raises
    ``_DeleteRefused``. On a v2 list the item it is given is the one the
    delete is conditioned on, so a concurrent change between the two
    answers ``_ConcurrentlyModified``, never the deletion of another item.

    Raises ``_ConcurrentlyModified`` when a v2 item changed since it was
    read, and lets a broken span (``ListItemSpanError``) through.
    """
    fields: dict[str, Any] = {"index": index}
    if list_prop.storage_format() == 2:
        # Heads without bodies: a hooked delete reads the body of the item
        # it deletes only (4.0; every spanned item's body was read).
        pairs = list_prop.items_with_handles(resolve=False)
        if index < 0 or index >= len(pairs):
            return None
        handle, item = pairs[index]
        if approve is not None:
            if item is UNRESOLVED:
                try:
                    fresh, item = list_prop.item_at(handle)
                except ListItemSpanError:
                    raise
                except IndexError as e:
                    # Deleted by another writer since the snapshot.
                    raise _ConcurrentlyModified(
                        f"list '{list_prop.name}' item at index {index} was "
                        f"concurrently modified"
                    ) from e
                if fresh.raw_value != handle.raw_value:
                    raise _ConcurrentlyModified(
                        f"list '{list_prop.name}' item at index {index} was "
                        f"concurrently modified"
                    )
            if not approve(item):
                raise _DeleteRefused()
        old_fields = handle_old_item_fields(list_prop, handle)
        if "old_item" in old_fields:
            fields["old_item"] = old_fields["old_item"]
        fields["length"] = len(pairs) - 1
        if not list_prop.delete_by_handle(handle):
            raise _ConcurrentlyModified(
                f"list '{list_prop.name}' item at index {index} was "
                f"concurrently modified"
            )
        return fields
    try:
        if approve is not None and not approve(list_prop[index]):
            raise _DeleteRefused()
        del list_prop[index]
    except ListItemSpanError:
        raise
    except IndexError:
        return None
    fields["length"] = list_length_hint(list_prop)
    return fields


def _hook_answer(result: Any) -> Any:
    """A hook's answer with a permission denial raised as ``_HookDenied``."""
    if result is PERMISSION_DENIED:
        raise _HookDenied()
    return result


def hooked_item(
    hooks: Any,
    actor_interface: Any,
    name: str,
    value: Any,
    position: int,
    auth_context: dict[str, Any] | None = None,
) -> Any:
    """The ``put`` hook for one list item, as every route that writes an
    item asks it (4.0): the value to store, or None when the application
    refused it (a ``None`` or a raise). The path is ``[name, str(position)]``;
    on an add the position is advisory (two adds at once can see the same
    one). A permission denial raises ``_HookDenied``."""
    return _hook_answer(
        hooks.execute_property_hooks(
            name, "put", actor_interface, value, [name, str(position)], auth_context
        )
    )


def hooked_item_delete(
    hooks: Any,
    actor_interface: Any,
    name: str,
    item: Any,
    position: int,
    auth_context: dict[str, Any] | None = None,
) -> bool:
    """The ``delete`` hook for one list item (4.0): False when it returned
    None. A raising hook does not refuse a delete (the hook contract). A
    permission denial raises ``_HookDenied``."""
    return (
        _hook_answer(
            hooks.execute_property_hooks(
                name,
                "delete",
                actor_interface,
                item,
                [name, str(position)],
                auth_context,
            )
        )
        is not None
    )


def hooked_metadata(
    hooks: Any,
    actor_interface: Any,
    name: str,
    fields: dict[str, Any],
    auth_context: dict[str, Any] | None = None,
) -> dict[str, str] | None:
    """The ``put`` hook for a list's metadata (4.0), with the fields sent
    (``description``, ``explanation``) and the path ``[name, "metadata"]``:
    the fields to store, as text, from the dict it returns (a field it
    leaves out, or answers ``None`` for, is not changed: it stored the text
    "None"), or None when it refused (``None``, a raise or anything but a
    dict). A permission denial raises ``_HookDenied``."""
    answer = _hook_answer(
        hooks.execute_property_hooks(
            name, "put", actor_interface, dict(fields), [name, "metadata"], auth_context
        )
    )
    if not isinstance(answer, dict):
        return None
    return {
        key: str(answer[key])
        for key in ("description", "explanation")
        if answer.get(key) is not None
    }


def hooked_list_read(
    hooks: Any,
    actor_interface: Any,
    name: str,
    items: list[Any],
    auth_context: dict[str, Any] | None = None,
) -> list[Any] | None:
    """The whole-list ``get`` hook (path ``[]``), as the path form asks it
    (4.0): the items to answer, or None when the hook hid the list (``None``
    or anything but a list). A permission denial raises ``_HookDenied``."""
    answer = _hook_answer(
        hooks.execute_property_hooks(
            name, "get", actor_interface, items, [], auth_context
        )
    )
    return answer if isinstance(answer, list) else None


def _storage_indices(
    indexed: list[tuple[int, Any]], shown: list[Any]
) -> list[tuple[int | None, Any]]:
    """The ``/items`` entries for what a whole-list ``get`` hook answered,
    for a hook that keeps the items' order (4.0): the same number of items
    keeps their storage indices by position (a hook that changes items in
    place); a different number gives each item the storage index of the
    next item it was given that it equals, in order, and ``None`` to one it
    made up or one equal to more than one stored row. Which item a changed value came from cannot be told from the
    answer alone, so a hook that reorders items, or hides one and adds
    another, is outside this contract (documented; the verification of
    2026-11-30 tried equality matching for the same count and it mislabelled
    in-place transforms)."""
    if len(shown) == len(indexed):
        return [(i, item) for (i, _), item in zip(indexed, shown, strict=True)]
    out: list[tuple[int | None, Any]] = []
    cursor = 0
    stored_values = [stored for _, stored in indexed]
    for item in shown:
        position = next(
            (k for k in range(cursor, len(indexed)) if indexed[k][1] == item), None
        )
        if position is None:
            out.append((None, item))
            continue
        cursor = position + 1
        # An item equal to more than one stored row cannot be told apart:
        # the one the hook kept may be a later one, so no index (the
        # re-review: rows 0 and 1 equal, the hook hiding row 0, listed the
        # shown one as row 0).
        if stored_values.count(item) > 1:
            out.append((None, item))
        else:
            out.append((indexed[position][0], item))
    return out


def project_bulk_batch(
    items: list[Any],
    updates: list[tuple[int, Any]],
    deletes: list[int],
    *,
    once_per_index: bool,
) -> list[Any]:
    """The list a bulk ``items`` update leaves, worked out before it is
    written, in the order the writes run: updates in the order given (an
    index at the end appends), then deletes, highest index first, each
    against the list as the updates left it. ``once_per_index`` is the v2
    rule: an index named twice is deleted once, and a pre-batch item the
    batch also updates is kept (its delete is reported concurrently
    modified); v1 deletes at the position each time. An index past the end
    is skipped, as the writes skip it."""
    out = list(items)
    for index, value in updates:
        if index < len(out):
            out[index] = value
        else:
            out.append(value)
    if once_per_index:
        updated = {index for index, _ in updates}
        deletes = [
            index
            for index in set(deletes)
            if not (index < len(items) and index in updated)
        ]
    for index in sorted(deletes, reverse=True):
        if index < len(out):
            del out[index]
    return out


def body_index(value: Any) -> int | None:
    """An item index sent in a JSON body: a non-negative integer, or a
    string that is a canonical one (``item_index``); None for anything else
    (a bool, a float, ``"1.9"``, a negative)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str):
        return item_index(value)
    return None


# A bulk list update over this many changes is announced as one resync of
# the list after the batch instead of a diff per change (4.0).
BULK_LIST_DIFF_LIMIT = 25


class _PostListDiffs:
    """What one list key of a ``POST /properties`` announces, recorded as
    the changes land so a request stopped part way announces what was
    written: one list diff per change, a run of appends as one ``extend``;
    or, for a batch over :data:`BULK_LIST_DIFF_LIMIT` changes, one resync
    of the list once anything was written (a batch stopped part way
    included). A resync whose request faults is logged, not answered as 503:
    the batch is committed, and a retried batch would apply its positional
    deletes to shifted items."""

    def __init__(self, name: str, length: int = 0) -> None:
        self.name = name
        self.length = length
        self.entries: list[dict[str, Any]] = []
        self.resync = False
        self.applied = False

    def created(self) -> None:
        self.entries.append({"operation": "extend", "items": [], "length": self.length})

    def appended(self, item: Any) -> None:
        if self.resync:
            self.applied = True
            return
        self.entries.append({"operation": "append", "item": item, "index": self.length})
        self.length += 1
        self.entries[-1]["length"] = self.length

    def updated(self, index: int, item: Any, **old_fields: Any) -> None:
        if self.resync:
            self.applied = True
            return
        self.entries.append(
            {
                "operation": "update",
                "item": item,
                "index": index,
                "length": self.length,
                **old_fields,
            }
        )

    def deleted(self, index: int, old_fields: dict[str, Any] | None = None) -> None:
        if self.resync:
            self.applied = True
            return
        self.length = max(self.length - 1, 0)
        entry: dict[str, Any] = {
            "operation": "delete",
            "index": index,
            "length": self.length,
        }
        if old_fields and "old_item" in old_fields:
            # The receiver tells equal items apart by the index (a batch can
            # create a duplicate of the item it then deletes).
            entry["old_item"] = old_fields["old_item"]
        self.entries.append(entry)

    def diffs(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for entry in self.entries:
            last = out[-1] if out else None
            if (
                entry["operation"] == "append"
                and last is not None
                and last["operation"] in ("append", "extend")
                and not (last["operation"] == "extend" and not last["items"])
            ):
                items = (
                    last["items"] if last["operation"] == "extend" else [last["item"]]
                )
                out[-1] = {
                    "operation": "extend",
                    "items": [*items, entry["item"]],
                    "length": entry["length"],
                }
            else:
                out.append(dict(entry))
        return out

    def register(self, myself: Any, config: Any) -> None:
        if self.resync:
            if self.applied:
                try:
                    myself.request_resync("properties", self.name)
                except DbError as e:  # folds DbError: the batch is committed; a 503 would have the client re-apply positional deletes
                    logger.error(
                        f"Resync of list {self.name!r} after a bulk update "
                        f"faulted; its subscribers may be stale until the next "
                        f"change or resync: {e}"
                    )
            return
        for diff in self.diffs():
            fields = dict(diff)
            operation = fields.pop("operation")
            register_list_diff(myself, config, self.name, operation, **fields)


def list_length_hint(list_prop: Any) -> int:
    """The length a diff carries when the caller has not counted the list:
    the metadata's (exact under v1, advisory under v2), 0 when unreadable."""
    try:
        return int(list_prop.get_metadata().get("length", 0) or 0)
    except DbError:
        raise
    except Exception:
        return 0


def _items_problem(name: str, value: Any) -> str | None:
    """The 400 a bulk list update's ``items`` would answer, checked before
    any key of the request is applied; None when its shape is valid."""
    if not isinstance(value, dict) or "items" not in value:
        return None
    items = value["items"]
    if not isinstance(items, list):
        return (
            f"Invalid 'items' field for property '{name}': expected list, "
            f"got {type(items).__name__}"
        )
    deleted_at: dict[int, int] = {}
    for i, spec in enumerate(items):
        if not isinstance(spec, dict):
            return (
                f"Invalid item at position {i}: must be a dictionary, got "
                f"{type(spec).__name__}"
            )
        if "index" not in spec:
            return f"Missing 'index' field in item at position {i}"
        index = spec["index"]
        if not isinstance(index, int) or isinstance(index, bool):
            return (
                f"Invalid index type in item at position {i}: expected integer, "
                f"got {type(index).__name__}"
            )
        if index < 0:
            return (
                f"Invalid index value in item at position {i}: {index} (must be >= 0)"
            )
        if len(spec) == 1:
            # An index deleted twice (4.0.0): on a v1 list the second delete
            # removed the next item, which its delete hook never saw.
            if index in deleted_at:
                return (
                    f"Index {index} is deleted twice (items at positions "
                    f"{deleted_at[index]} and {i})"
                )
            deleted_at[index] = i
    return None


class _PropertyHandlerBase(base_handler.BaseHandler):
    """What every handler of ``/properties`` shares (4.0)."""

    _decision: Decision | None = None

    def _check_property_permission(
        self, actor_id: str, auth_obj: Any, property_path: str, operation: str
    ) -> bool:
        """The shared access decision for a peer, the access table for a
        caller that is not one (see :func:`_decide_property`)."""
        return _decide_property(self, actor_id, auth_obj, property_path, operation)

    def _forbid(self, *, refused: list[str] | None = None) -> None:
        _forbid(self, refused=refused)

    def _create_auth_context(
        self,
        auth_obj: Any,
        operation: str = "read",
        *,
        permission_path: str | None = None,
    ) -> dict[str, Any]:
        """Auth context for a property hook: the peer, and the request's
        decision so the hook's own check does not decide again (4.0)."""
        context: dict[str, Any] = {
            "peer_id": peer_of(auth_obj),
            "config": self.config,
            "operation": operation,
        }
        if self._decision is not None:
            context["decision"] = self._decision
        if permission_path is not None:
            context["permission_path"] = permission_path
        return context

    def _list_tail_allowed(
        self, actor_id: str, auth_obj: Any, myself: Any, path: list[str], operation: str
    ) -> bool:
        """A path under an existing list (``<list>/<x>``) is decided on the
        list's own name as well (4.0): what such a path serves is the list,
        so the grant for the list answers. The list's existence is read only
        after the full path was allowed, so a refusal says nothing about
        which names exist."""
        if len(path) < 2 or not peer_of(auth_obj):
            return True
        if not self._is_list(myself, path[0]):
            return True
        return self._check_property_permission(actor_id, auth_obj, path[0], operation)

    def _respond_name_taken(self, error: Exception) -> None:
        """409: the name is a list where a property was written, or a
        property where a list was created (4.0; 400 or 500 before)."""
        if self.response:
            self.response.set_status(409, "Conflict")
            self.response.headers["Content-Type"] = "application/json"
            self.response.write(
                json.dumps({"error": "name_taken", "detail": str(error)})
            )

    def _is_list(self, myself: Any, name: str) -> bool:
        """Whether ``name`` is an existing list, read once per request."""
        known: dict[str, bool] = self.__dict__.setdefault("_known_lists", {})
        if name not in known:
            known[name] = bool(
                myself
                and getattr(myself, "property_lists", None) is not None
                and myself.property_lists.exists(name)
            )
        return known[name]

    def _touches_excluded(self, myself: Any, path: list[str], incoming: Any) -> bool:
        """Whether a peer's write or delete at ``path`` would touch a part its
        grant excludes: the stored value there, or the value written, holds
        an excluded descendant (4.0). An admin peer is not refused (its
        grant is the owner's; spec: an admin may manage the actor)."""
        decision = self._decision
        if decision is None or decision.snapshot is None or not path:
            return False
        if decision.snapshot.relationship.lower() == "admin":
            return False
        rules = decision.snapshot.rules(PermissionType.PROPERTIES)
        if not rules or not isinstance(rules, dict):
            return False
        stored_text = myself.property[path[0]] if myself and myself.property else None
        stored_whole = _parsed(stored_text)
        if stored_whole is TOO_DEEP or incoming is TOO_DEEP:
            # Too deep to tell whether it holds an excluded part: refused
            # when the grant excludes anything (4.0); with nothing excluded
            # there is nothing to tell.
            return bool(exclusion_patterns(rules))
        stored = _value_at(stored_whole, path[1:])
        values = [v for v in (stored, incoming) if isinstance(v, dict)]
        return bool(values) and holds_excluded(rules, "/".join(path), *values)

    def _may_delete_every_name(
        self, actor_id: str, auth_obj: Any, actor_interface: Any
    ) -> bool:
        """Whether the peer may delete each stored property, and none holds
        a part its grant excludes (one grant read for all). Lists are not
        cleared (owner, 2026-11-15), so no delete right on them is asked."""
        request_decision = self._decision
        try:
            names = list(actor_interface.properties.to_dict())
            for name in names:
                if not self._check_property_permission(
                    actor_id, auth_obj, name, "delete"
                ):
                    return False
                if self._touches_excluded(actor_interface.core_actor, [name], None):
                    return False
            return True
        finally:
            self._decision = request_decision

    def _run_hooks(self, *args: Any, **kwargs: Any) -> Any:
        """``execute_property_hooks``, with a permission denial raised so
        the method answers 403 (``_hook_denials_are_403``)."""
        hooks = self.hooks
        assert hooks is not None  # every caller checks self.hooks first
        result = hooks.execute_property_hooks(*args, **kwargs)
        if result is PERMISSION_DENIED:
            raise _HookDenied()
        return result


class PropertiesHandler(_PropertyHandlerBase):
    def _respond_list_corrupted(self, name: str, error: Exception) -> None:
        """Write the structured 409 response for a ListCorruptionError."""
        _write_list_corrupted_response(self.response, name, error)

    def _respond_list_metadata_contended(self, error: Exception) -> None:
        """Write the structured 503 response for a ListMetadataContentionError."""
        _write_list_metadata_contention_response(self.response, error)

    def _respond_list_item_too_large(
        self, name: str, error: ListItemTooLargeError
    ) -> None:
        """Write the structured 413 response for a ListItemTooLargeError."""
        _write_list_item_too_large_response(self.response, name, error)

    def _bulk_item_hook(
        self, myself: Any, check: Any, key: str, index: int, item_data: Any
    ) -> Any:
        """One bulk entry's ``put`` hook, in the validation pass (4.0): the
        value to write, or None having answered 403 (nothing of the batch
        is applied)."""
        if not self.hooks:
            return item_data
        actor_interface = self._get_actor_interface(myself)
        if not actor_interface:
            return item_data
        answer = hooked_item(
            self.hooks,
            actor_interface,
            key,
            item_data,
            index,
            self._create_auth_context(check, "write"),
        )
        if answer is None and self.response:
            self.response.set_status(403, "Bulk update rejected by hooks")
        return answer

    def _bulk_delete_allowed(
        self,
        myself: Any,
        check: Any,
        key: str,
        index: int,
        current: Callable[[], Any],
    ) -> bool:
        """An index-only bulk entry deletes: it asks for the ``delete`` grant
        and the ``delete`` hook with the item (``current()``), in the
        validation pass (4.0). False having answered 403."""
        request_decision = self._decision
        try:
            if peer_of(check) and not self._check_property_permission(
                getattr(myself, "id", ""), check, key, "delete"
            ):
                self._forbid()
                return False
            if not self.hooks:
                return True
            actor_interface = self._get_actor_interface(myself)
            if not actor_interface:
                return True
            if hooked_item_delete(
                self.hooks,
                actor_interface,
                key,
                current(),
                index,
                self._create_auth_context(check, "delete"),
            ):
                return True
        finally:
            self._decision = request_decision
        if self.response:
            self.response.set_status(403, "Bulk update rejected by hooks")
        return False

    @staticmethod
    def _v2_item(list_prop: Any, pair: tuple[Any, Any]) -> Any:
        """A v2 item from a ``resolve=False`` read: the slot, or the spanned
        item read through its handle."""
        handle, item = pair
        if item is UNRESOLVED:
            try:
                fresh, item = list_prop.item_at(handle)
            except ListItemSpanError:
                raise
            except IndexError as e:
                raise _ConcurrentlyModified(
                    f"list '{list_prop.name}' item at rank {handle.rank} was "
                    f"concurrently modified"
                ) from e
            if fresh.raw_value != handle.raw_value:
                raise _ConcurrentlyModified(
                    f"list '{list_prop.name}' item at rank {handle.rank} was "
                    f"concurrently modified"
                )
        return item

    def _metadata_hook_answer(
        self, myself: Any, check: Any, name: str, fields: dict[str, Any]
    ) -> dict[str, Any] | None:
        """The metadata fields to store for list ``name`` after the
        metadata hook (``fields`` as they are when no hook runs); None when
        the hook refused them."""
        if not self.hooks:
            return fields
        actor_interface = self._get_actor_interface(myself)
        if not actor_interface:
            return fields
        return hooked_metadata(
            self.hooks,
            actor_interface,
            name,
            fields,
            self._create_auth_context(check, "write"),
        )

    def _post_list(self, name: str, list_prop: Any, length: int | None = None) -> Any:
        """The diff recorder for list ``name`` in this POST."""
        recorder = self._post_lists.get(name)
        if recorder is None:
            recorder = _PostListDiffs(
                name, list_length_hint(list_prop) if length is None else length
            )
            self._post_lists[name] = recorder
        return recorder

    def _register_post_diffs(self, myself: Any, pair: dict[str, Any]) -> None:
        """Register what a POST changed: the scalar keys as one blob, as
        before; each list key as its own list diffs on the list's
        subtarget, or one resync for a batch over the limit."""
        lists = getattr(self, "_post_lists", {})
        scalars = {k: v for k, v in pair.items() if k not in lists}
        if scalars:
            with after_write(
                "diff registration after a write", getattr(myself, "id", None)
            ):
                myself.register_diffs(
                    target="properties",
                    blob=json.dumps(scalars),
                    **previous_kw(getattr(self, "_post_previous", None)),
                )
        for recorder in lists.values():
            recorder.register(myself, self.config)

    def _bulk_post_hook_allows(
        self,
        myself: Any,
        key: str,
        check: Any,
        items_before: Callable[[], list[Any]],
        updates: list[tuple[int, Any]],
        deletes: list[int],
        *,
        once_per_index: bool,
    ) -> bool:
        """The bulk ``items`` update's ``post`` hook, asked before anything
        of the batch is written (4.0.0): it is given the list as the batch
        will leave it and ``[key]``. ``False`` (403 set, nothing written)
        when it refuses; before 4.0.0 it ran after the writes, which were not
        rolled back, so a refusal answered 403 with the batch stored."""
        if not self.hooks:
            return True
        actor_interface = self._get_actor_interface(myself)
        if not actor_interface:
            return True
        projected = project_bulk_batch(
            items_before(), updates, deletes, once_per_index=once_per_index
        )
        auth_context = self._create_auth_context(check, "write")
        try:
            denied = (
                self._run_hooks(
                    key, "post", actor_interface, projected, [key], auth_context
                )
                is None
            )
        except _HookDenied:
            # The canonical refusal (PERMISSION_DENIED) answers as a None
            # does (verification re-run 1).
            denied = True
        if denied and self.response:
            self.response.set_status(403, "Bulk update rejected by hooks")
        return not denied

    def _delete_item(self, myself: Any, check: Any, name: str, index: int) -> None:
        """``DELETE /properties/<list>/<n>`` (4.0): the item goes and the
        rest close up; 404 out of range. The ``delete`` hook runs with
        ``[name, str(n)]`` and the item the delete is conditioned on, and its
        refusal is a 403; the diff is the one ``/items`` registers. Access
        was decided on the path and on the list name before this runs."""
        approve: Callable[[Any], bool] | None = None
        actor_interface = self._get_actor_interface(myself) if self.hooks else None
        if actor_interface:
            auth_context = self._create_auth_context(check, "delete")

            def run_delete_hook(item: Any) -> bool:
                return (
                    self._run_hooks(
                        name,
                        "delete",
                        actor_interface,
                        item,
                        [name, str(index)],
                        auth_context,
                    )
                    is not None
                )

            approve = run_delete_hook

        try:
            list_prop = getattr(myself.property_lists, name)
            fields = delete_list_item(list_prop, index, approve)
        except _DeleteRefused:
            if self.response:
                self.response.set_status(403)
            return
        except _ConcurrentlyModified as e:
            self._respond_list_metadata_contended(RuntimeError(str(e)))
            return
        except ListMetadataContentionError as e:
            self._respond_list_metadata_contended(e)
            return
        except ListItemNewerFormatError as e:
            _write_list_newer_format_response(self.response, name, e)
            return
        except ListCorruptionError as e:
            self._respond_list_corrupted(name, e)
            return
        if fields is None:
            if self.response:
                self.response.set_status(404, "List item not found")
            return
        register_list_diff(myself, self.config, name, "delete", **fields)
        if self.response:
            self.response.set_status(204)

    def _append_item(self, actor_id: str, myself: Any, check: Any, name: str) -> None:
        """``POST /properties/<list>`` appends the body as one item (4.0;
        400 before): 201 with ``Location`` naming the index the append
        landed at. The ``put`` hook runs first with ``[name, str(length)]``,
        as a ``PUT`` at the length does, and its refusal is a 400 with
        nothing written."""
        body = self.request.body
        if isinstance(body, bytes):
            body = body.decode("utf-8", "ignore")
        elif body is None:
            body = ""
        try:
            item_value: Any = json.loads(body)
        except RecursionError:
            if self.response:
                self.response.set_status(400, "Body nested too deep")
            return
        except (TypeError, ValueError):
            item_value = body
        try:
            list_prop = getattr(myself.property_lists, name)
            if self.hooks:
                actor_interface = self._get_actor_interface(myself)
                if actor_interface:
                    auth_context = self._create_auth_context(check, "write")
                    transformed = self._run_hooks(
                        name,
                        "put",
                        actor_interface,
                        item_value,
                        [name, str(len(list_prop))],
                        auth_context,
                    )
                    if transformed is None:
                        if self.response:
                            self.response.set_status(400, "Item rejected by hooks")
                        return
                    item_value = transformed
            index = list_prop.append_indexed(item_value)
        except ListMetadataContentionError as e:
            self._respond_list_metadata_contended(e)
            return
        except ListItemTooLargeError as e:
            self._respond_list_item_too_large(name, e)
            return
        except ListItemNewerFormatError as e:
            _write_list_newer_format_response(self.response, name, e)
            return
        except ListCorruptionError as e:
            self._respond_list_corrupted(name, e)
            return
        except (ValueError, TypeError) as e:
            # As the ``?index`` twin answers an item it cannot store.
            logger.error(f"Error appending to list '{name}': {e}")
            if self.response:
                self.response.set_status(400, "Error appending list item")
            return
        if index is None:
            # Stored, but its index could not be read: subscribers get a
            # resync of the list in place of a diff without a position, and
            # the client a 201 without Location (a retry would append again).
            try:
                myself.request_resync("properties", name)
            except DbError as e:  # folds DbError: the item is stored; a 503 would invite a duplicate retry
                logger.error(
                    f"Resync of list {name!r} after an append faulted; its "
                    f"subscribers may be stale until the next change: {e}"
                )
            if self.response:
                self.response.headers["Content-Type"] = "application/json"
                self.response.write(json.dumps({}))
                self.response.set_status(201, "Created")
            return
        register_list_diff(
            myself,
            self.config,
            name,
            "append",
            item=item_value,
            index=index,
            length=index + 1,
        )
        if self.response:
            self.response.headers["Location"] = str(
                f"{self.config.root}{actor_id}/properties/"
                f"{urllib.parse.quote(name, safe='')}/{index}"
            )
            self.response.headers["Content-Type"] = "application/json"
            self.response.write(json.dumps({"index": index}))
            self.response.set_status(201, "Created")

    @_hook_denials_are_403
    def get(self, actor_id, name):
        # A GET with a _method override changes state: refuse one a
        # page on another site started (see BaseHandler).
        if self._refuse_cross_site_override():
            return
        if self.request.get("_method") == "PUT":
            self.put(actor_id, name)
            return
        if self.request.get("_method") == "DELETE":
            self.delete(actor_id, name)
            return
        auth_result = self.authenticate_actor(actor_id, "properties", subpath=name)
        if not auth_result.success:
            return
        myself = auth_result.actor
        check = auth_result.auth_obj
        if not name:
            path = []
        else:
            path = name.split("/")
            name = path[0]
        # Use unified access control system for permission checking
        property_path = "/".join(path) if path else ""
        if not self._check_property_permission(actor_id, check, property_path, "read"):
            self._forbid()
            return
        # if name is not set, this request URI was the properties root
        if not name:
            self.listall(myself, check)
            return
        if not self._list_tail_allowed(actor_id, check, myself, path, "read"):
            self._forbid()
            return

        # Block direct access to list: prefixed properties
        # The "list:" prefix is an internal implementation detail
        if name.startswith("list:"):
            if self.response:
                self.response.set_status(404, "Not found")
            return

        # Try the simple property first (one read). Only on a miss consult
        # the list metadata — the collision checks guarantee a name cannot be
        # both a simple property and a list, so a simple-property hit never
        # needs the extra list-existence read.
        lookup = myself.property[name] if myself and myself.property else None

        # Check if this is a list property
        if lookup is None and self._is_list(myself, name):
            # This is a list property - handle format and index parameters
            logger.info(f"Processing list property '{name}'")
            index_param = (
                self.request.get("index") or None
            )  # Convert empty string to None
            if len(path) == 2 and item_index(path[1]) is not None:
                # ``/properties/<list>/<n>``: the item, as ``?index=n``
                # serves it (4.0; it answered the whole list).
                index_param = path[1]
            format_param = (
                self.request.get("format") or None
            )  # Convert empty string to None

            try:
                logger.info(f"Getting list property object for '{name}'")
                list_prop = getattr(myself.property_lists, name)
                logger.info(f"Got list_prop: {type(list_prop).__name__}")
                logger.info(f"index_param={index_param}, format_param={format_param}")

                if index_param is not None:
                    logger.info(f"Handling index access for index={index_param}")
                    # Get specific item by index
                    try:
                        index = int(index_param)
                        item = list_prop[index]

                        # Execute property hook if available
                        if self.hooks:
                            actor_interface = self._get_actor_interface(myself)
                            if actor_interface:
                                hook_path = [str(index)]
                                auth_context = self._create_auth_context(check, "read")
                                transformed = self._run_hooks(
                                    name,
                                    "get",
                                    actor_interface,
                                    item,
                                    hook_path,
                                    auth_context,
                                )
                                if transformed is not None:
                                    item = transformed
                                else:
                                    if self.response:
                                        self.response.set_status(404)
                                    return

                        out = json.dumps(item)
                    except ListCorruptionError:
                        raise  # let the outer handler write the structured 409
                    except (IndexError, ValueError):
                        if self.response:
                            self.response.set_status(404, "List item not found")
                        return
                else:
                    logger.info(
                        f"Handling list access (not index), format_param={format_param}"
                    )
                    # Determine response format
                    if format_param == "short":
                        logger.info("Using short format")
                        # Short format: return metadata only
                        # This matches the format used in GET /properties?metadata=true
                        metadata = {
                            "_list": True,
                            # Advisory under v2 (count_hint) -- avoids a
                            # whole-list range query for a count-only
                            # request. See ListProperty's class docstring
                            # for the drift bound.
                            "count": list_prop.get_metadata()["length"],
                            "description": list_prop.get_description(),
                            "explanation": list_prop.get_explanation(),
                        }
                        out = json.dumps(metadata)
                    else:
                        # Default (no format or format=full): return all items
                        # This is the expected behavior for subscriptions
                        all_items = list_prop.to_list()

                        # Execute property hook if available
                        logger.info(
                            f"Checking hooks: has_hooks={self.hooks is not None}"
                        )
                        if self.hooks:
                            actor_interface = self._get_actor_interface(myself)
                            logger.info(
                                f"Got actor_interface: {actor_interface is not None}"
                            )
                            if actor_interface:
                                hook_path = []
                                auth_context = self._create_auth_context(check, "read")
                                logger.info(
                                    f"Executing property hooks for '{name}', items count={len(all_items)}"
                                )
                                transformed = self._run_hooks(
                                    name,
                                    "get",
                                    actor_interface,
                                    all_items,
                                    hook_path,
                                    auth_context,
                                )
                                logger.info(
                                    f"Hook result: transformed is None? {transformed is None}"
                                )
                                if transformed is not None:
                                    all_items = transformed
                                else:
                                    logger.warning(
                                        f"Property hook returned None for '{name}', returning 404"
                                    )
                                    if self.response:
                                        self.response.set_status(404)
                                    return

                        out = json.dumps(all_items)

                if self.response:
                    self.response.set_status(200, "Ok")
                    self.response.headers["Content-Type"] = "application/json"
                    self.response.write(out)
                return

            except ListItemNewerFormatError as e:
                _write_list_newer_format_response(self.response, name, e)
                return
            except ListCorruptionError as e:
                self._respond_list_corrupted(name, e)
                return
            except DbError:
                raise
            except Exception as e:
                logger.error(f"Error accessing list property '{name}': {e}")
                if self.response:
                    self.response.set_status(500, "Error accessing list property")
                return

        # Regular property handling (lookup was fetched above)
        if not lookup:
            if self.response:
                self.response.set_status(404, "Property not found")
            return
        jsonblob = _parsed(lookup)
        if jsonblob is TOO_DEEP and peer_of(check):
            # Nested beyond the parser: never to a peer (nothing about it
            # can be checked, 4.0).
            if self.response:
                self.response.set_status(403, "Forbidden")
            return
        if jsonblob is TOO_DEEP or jsonblob is lookup:
            # Text as stored (not JSON, or the owner's text beyond the
            # parser). It has no parts (a sub-path is 404), and the read
            # hook and the filter decide it as they do a parsed value
            # (4.0: the hook's refusal was skipped here).
            if len(path) > 1:
                if self.response:
                    self.response.set_status(404)
                return
            value: Any = lookup
            if self.hooks:
                actor_interface = self._get_actor_interface(myself)
                if actor_interface:
                    auth_context = self._create_auth_context(check, "read")
                    transformed = self._run_hooks(
                        name or "*", "get", actor_interface, lookup, [], auth_context
                    )
                    if transformed is None:
                        if self.response:
                            self.response.set_status(404)
                        return
                    value = transformed
            if isinstance(value, bytes):
                # For a peer one decode, strict (4.0: a lenient decode on
                # output handed a client an object the strict parse had not
                # filtered); the owner reads what it stored, as before.
                try:
                    value = value.decode("utf-8")
                except UnicodeDecodeError:
                    if peer_of(check):
                        if self.response:
                            self.response.set_status(404)
                        return
                    value = value.decode("utf-8", "replace")
            if peer_of(check):
                # What a peer's client reads as JSON is filtered as JSON
                # (4.0): stored text behind a byte-order mark, or a hook's
                # object text, went out raw as an object, unfiltered.
                if isinstance(value, str | bytes):
                    as_object = as_json_object(value)
                    if as_object is TOO_DEEP:
                        if self.response:
                            self.response.set_status(403, "Forbidden")
                        return
                    if as_object is not None:
                        value = as_object
                filtered = drop_excluded(_property_rules(self), property_path, value)
                if withheld(value, filtered):
                    if self.response:
                        self.response.set_status(403, "Forbidden")
                    return
                value = filtered
            try:
                out = value if isinstance(value, str) else json.dumps(value)
            except (TypeError, ValueError):
                if self.response:
                    self.response.set_status(404)
                return
            if isinstance(value, str) and jsonblob is lookup:
                # A value that is not JSON is labelled as what it is (4.0;
                # it was labelled application/json).
                if self.response:
                    self.response.set_status(200, "Ok")
                    self.response.headers["Content-Type"] = "text/plain; charset=utf-8"
                    self.response.write(out)
                return
        else:
            try:
                out = jsonblob
                if len(path) > 1:
                    del path[0]
                    for p in path:
                        out = out[p]
                # Execute property hook if available
                if self.hooks:
                    actor_interface = self._get_actor_interface(myself)
                    if actor_interface:
                        # Use the original name for the hook, not the modified path.
                        # The path a hook receives is a pinned contract (a
                        # consumer's guard reads it; the wire test
                        # test_a_wildcard_hook_receives_the_path_it_always_has).
                        hook_path = path[1:] if len(path) > 1 else []
                        auth_context = self._create_auth_context(check, "read")
                        transformed = self._run_hooks(
                            name or "*",
                            "get",
                            actor_interface,
                            out,
                            hook_path,
                            auth_context,
                        )
                        if transformed is not None:
                            out = transformed
                        elif (
                            name
                        ):  # If hook returns None for specific property, it means 404
                            if self.response:
                                self.response.set_status(404)
                            return
                # A peer reads the value without its excluded descendants,
                # at any depth (4.0); one too deep to filter, or a hook's
                # text nested beyond the parser, is refused.
                filtered = drop_excluded(_property_rules(self), property_path, out)
                if withheld(out, filtered) or (peer_of(check) and beyond_parser(out)):
                    if self.response:
                        self.response.set_status(403, "Forbidden")
                    return
                out = json.dumps(filtered)
            except (TypeError, ValueError, KeyError):
                if self.response:
                    self.response.set_status(404)
                return
        if self.response:
            self.response.set_status(200, "Ok")
            self.response.headers["Content-Type"] = "application/json"
            self.response.write(out)

    def listall(self, myself, check):
        # Get actor interface for property access
        actor_interface = self._get_actor_interface(myself)
        if not actor_interface:
            if self.response:
                self.response.set_status(500, "Internal error")
            return

        # One partition read serves the whole response: simple properties,
        # list discovery, list metadata and (for format=full/metadata) list
        # items all come from this mapping instead of separate re-reads.
        all_rows: dict[str, Any] = {}
        if myself and myself.id and self.config:
            try:
                db_list = get_property_list(self.config)
                all_rows = db_list.fetch_all_including_lists(actor_id=myself.id) or {}
            except DbError:
                raise
            except Exception as e:
                # 500, not an empty listing: a subscriber takes ``{}`` as the
                # publisher's whole state and deletes its replica (4.0,
                # verification B2).
                logger.error(f"Error bulk-reading properties: {e}")
                if self.response:
                    self.response.set_status(500, "Error reading properties")
                return
        properties = {
            name: value
            for name, value in all_rows.items()
            if not name.startswith("list:")
        }
        # Check query parameters
        include_metadata = self.request.get("metadata") == "true"
        format_param = self.request.get("format") or None

        # Mutual exclusion: format and metadata cannot be used together
        if include_metadata and format_param:
            if self.response:
                self.response.set_status(
                    400, "Cannot use format and metadata parameters together"
                )
            return

        pair = {}
        if properties and len(properties) > 0:
            for name, value in list(properties.items()):
                js = _parsed(value)
                if js is TOO_DEEP:
                    # Nested beyond the parser: never listed for a peer
                    # (4.0); the owner gets the text as stored.
                    if peer_of(check):
                        continue
                    js = value
                pair[name] = js

        # A peer sees the names its grant lets it read, each decided on its
        # own (one grant read for all), and each value without its excluded
        # descendants (4.0). A name the grant's rule does not cover is not
        # listed; a grant that does not mention properties leaves each name
        # to the access table, as a direct read.
        peer_id = peer_of(check)

        def readable(names: list[str]) -> set[str]:
            if not peer_id or not actor_interface or not actor_interface.id:
                return set(names)
            request_decision = self._decision
            try:
                return {
                    n
                    for n in names
                    if self._check_property_permission(
                        str(actor_interface.id), check, n, "read"
                    )
                }
            finally:
                # The request's own decision (the listing) stays the one
                # hooks see.
                self._decision = request_decision

        if peer_id and pair:
            allowed_names = readable(list(pair))
            rules = _property_rules(self)
            kept_pair: dict[str, Any] = {}
            for n, v in pair.items():
                if n not in allowed_names:
                    continue
                filtered = drop_excluded(rules, n, v)
                # Too deep to filter (4.0): left out, not listed as null.
                if not withheld(v, filtered):
                    kept_pair[n] = filtered
            pair = kept_pair

        # Execute property hooks for all properties if available
        if self.hooks and pair:
            if actor_interface:
                auth_context = self._create_auth_context(check, "read")
                result = {}
                for key, value in pair.items():
                    transformed = self._run_hooks(
                        key, "get", actor_interface, value, [], auth_context
                    )
                    if transformed is not None:
                        # Filtered after the hook too, as a direct read is.
                        filtered = drop_excluded(
                            _property_rules(self) if peer_id else None,
                            key,
                            transformed,
                        )
                        if peer_id and (
                            withheld(transformed, filtered)
                            or beyond_parser(transformed)
                        ):
                            continue
                        result[key] = filtered
                pair = result

        # Note: Don't return early if pair is empty - we still need to add list properties below
        # The final output will be handled at the end of the function

        # Always discover list properties (needed for both metadata and non-metadata responses)
        list_names: set[str] = set()
        if (
            actor_interface
            and hasattr(actor_interface, "property_lists")
            and actor_interface.property_lists is not None
        ):
            # Derived from the bulk read above (same parse as list_all())
            all_list_names = {
                name[5:-5]
                for name in all_rows
                if name.startswith("list:") and name.endswith("-meta")
            }

            # Lists by the same per-name decision (4.0).
            list_names = readable(sorted(all_list_names))

        # Build response based on query parameters
        try:
            if include_metadata:
                # Metadata-only response: no property values, just structure info
                simple_names = list(pair.keys())
                simple_total_bytes = sum(len(json.dumps(v)) for v in pair.values())
                lists_info: dict[str, Any] = {}
                for list_name in list_names:
                    list_prop = getattr(actor_interface.property_lists, list_name)
                    list_prop.prime_from_rows(all_rows)
                    # Sizes from the heads: a spanned item's envelope
                    # carries its size, so no body is read here. A list
                    # with a malformed head is reported with an error
                    # marker, as format=full does, not a 409 for all.
                    try:
                        sizes = list_prop.sizes_from_rows(all_rows)
                    except ListItemNewerFormatError as e:
                        logger.warning(f"List '{list_name}': {e}")
                        lists_info[list_name] = dict(NEWER_FORMAT_MARKER)
                        continue
                    except ListItemSpanError as e:
                        logger.error(f"List '{list_name}' has a malformed head: {e}")
                        lists_info[list_name] = {
                            "error": "list_corrupted",
                            "detail": str(e),
                            "remedy": e.remedy,
                        }
                        continue
                    lists_info[list_name] = {
                        "count": len(sizes),
                        "total_bytes": sum(sizes),
                        "description": list_prop.get_description(),
                        "explanation": list_prop.get_explanation(),
                    }
                pair = {
                    "simple": {
                        "properties": simple_names,
                        "total_bytes": simple_total_bytes,
                    },
                    "lists": lists_info,
                }
            elif format_param == "full":
                # Full format: simple props as-is + list props with items, description, explanation
                for list_name in list_names:
                    list_prop = getattr(actor_interface.property_lists, list_name)
                    list_prop.prime_from_rows(all_rows)
                    try:
                        items = list_prop.to_list_from_rows(all_rows)
                    except ListItemNewerFormatError as e:
                        logger.warning(f"List '{list_name}': {e}")
                        pair[list_name] = {"_list": True, **NEWER_FORMAT_MARKER}
                        continue
                    except ListItemSpanError as e:
                        # One broken span must not fail the whole response:
                        # that list is reported with an error marker.
                        logger.error(f"List '{list_name}' has a broken span: {e}")
                        pair[list_name] = {
                            "_list": True,
                            "error": "list_corrupted",
                            "detail": str(e),
                            "remedy": e.remedy,
                        }
                        continue
                    # Execute property hooks on list items if available
                    if self.hooks and actor_interface:
                        auth_context = self._create_auth_context(check, "read")
                        transformed_items = []
                        for item in items:
                            transformed = self._run_hooks(
                                list_name,
                                "get",
                                actor_interface,
                                item,
                                [],
                                auth_context,
                            )
                            if transformed is not None:
                                transformed_items.append(transformed)
                            else:
                                transformed_items.append(item)
                        items = transformed_items
                    pair[list_name] = {
                        "_list": True,
                        "count": len(items),
                        "description": list_prop.get_description(),
                        "explanation": list_prop.get_explanation(),
                        "items": items,
                    }
            else:
                # Default / format=short: simple props as-is + minimal list markers
                for list_name in list_names:
                    list_prop = getattr(actor_interface.property_lists, list_name)
                    list_prop.prime_from_rows(all_rows)
                    try:
                        count = len(list_prop)
                    except ListItemNewerFormatError:
                        # A layout a later version wrote: this list only.
                        pair[list_name] = {"_list": True, **NEWER_FORMAT_MARKER}
                        continue
                    pair[list_name] = {"_list": True, "count": count}
        except ListItemNewerFormatError as e:
            _write_list_newer_format_response(self.response, e.list_name, e)
            return
        except ListCorruptionError as e:
            self._respond_list_corrupted(e.list_name, e)
            return

        out = json.dumps(pair)
        self.response.write(out)
        self.response.headers["Content-Type"] = "application/json"
        return

    @_hook_denials_are_403
    def put(self, actor_id, name):
        auth_result = self.authenticate_actor(actor_id, "properties", subpath=name)
        if not auth_result.success:
            return
        myself = auth_result.actor
        check = auth_result.auth_obj
        resource = None
        if not name:
            # ``PUT /properties`` names nothing to write (4.0: an
            # IndexError, a 500).
            if self.response:
                self.response.set_status(405, "Method Not Allowed")
                self.response.headers["Allow"] = "GET, POST, DELETE"
            return
        path = name.split("/")
        name = path[0]
        if len(path) >= 2 and len(path[1]) > 0:
            resource = path[1]

        # Check if this is a list operation (indicated by index parameter)
        # Note: request.get() may return None or "" when parameter is not present
        index_param = self.request.get("index")
        if len(path) == 2 and item_index(path[1]) is not None:
            # ``PUT /properties/<list>/<n>`` writes item n as ``?index=n``
            # does, when the first segment is a list (4.0). The path is
            # allowed first, so whether a list exists is read only then;
            # under any other name the segment is a nested key.
            if not check or not self._check_property_permission(
                actor_id, check, "/".join(path), "write"
            ):
                self._forbid()
                return
            if self._is_list(myself, name):
                # The path names the item; a ``?index`` beside it is not
                # read, as on GET.
                index_param = path[1]
        if index_param:
            # This is a list item operation - handle it appropriately.
            # Write permission first: the path, and the list it writes into
            # (an item's grant is the list's), so a peer cannot tell a list
            # it may not write from one that does not exist (4.0).
            property_path = "/".join(path) if path else ""
            if (
                not check
                or not self._check_property_permission(
                    actor_id, check, property_path, "write"
                )
                or not self._check_property_permission(actor_id, check, name, "write")
            ):
                self._forbid()
                return
            if not self._is_list(myself, name):
                if self.response:
                    self.response.set_status(404, f"List property '{name}' not found")
                return

            # Parse the body
            body = self.request.body
            if isinstance(body, bytes):
                body = body.decode("utf-8", "ignore")
            elif body is None:
                body = ""

            try:
                item_value = json.loads(body)
            except RecursionError:
                # Nested beyond the parser: never stored as text (a list's
                # items are not walked by the grant filter), 400 (4.0).
                if self.response:
                    self.response.set_status(400, "Body nested too deep")
                return
            except (TypeError, ValueError, KeyError):
                item_value = body

            # Get the list property and set the item at the specified index
            try:
                index = int(index_param)
                if index < 0:
                    if self.response:
                        self.response.set_status(
                            400, f"Invalid index: {index} (must be >= 0)"
                        )
                    return

                list_prop = getattr(myself.property_lists, name)
                # Phase 11 (thoughts/plans/2026-08-20-v2-positional-access-
                # cost.md): under v2, one items_with_handles() read serves
                # BOTH the length this branch needs (spec: index == length
                # MAY create, index > length MUST 404 -- unbounded
                # append(None) padding was both a DoS vector and a spec
                # violation) AND the handle the replace case below writes
                # through, instead of a length-only read here followed by
                # __setitem__'s own forced reload. Under v1 there is no
                # handle to resolve, so this stays the length-only read it
                # always was.
                v2_pairs = None
                if list_prop.storage_format() == 2:
                    v2_pairs = list_prop.items_with_handles(resolve=False)
                    length = len(v2_pairs)
                else:
                    length = len(list_prop)

                if index > length:
                    if self.response:
                        self.response.set_status(
                            404, f"Index {index} beyond list length {length}"
                        )
                    return

                # Execute property put hook if available
                if self.hooks:
                    actor_interface = self._get_actor_interface(myself)
                    if actor_interface:
                        auth_context = self._create_auth_context(check, "write")
                        transformed = self._run_hooks(
                            name,
                            "put",
                            actor_interface,
                            item_value,
                            [name, str(index)],
                            auth_context,
                        )
                        if transformed is not None:
                            item_value = transformed
                        else:
                            if self.response:
                                self.response.set_status(400, "Item rejected by hooks")
                            return

                # Set the item at the index (append if it equals the
                # current length; otherwise it's a bounds-checked replace)
                diff_fields: dict[str, Any] = {}
                if index == length:
                    list_prop.append(item_value)
                    operation = "append"
                    diff_fields = {"length": length + 1, "index": length}
                elif v2_pairs is not None:
                    # v2 replace: a conditional write against the handle
                    # resolved above, not the old unconditional
                    # list_prop[index] = ... (which forced its own fresh
                    # reload and always overwrote whatever it found,
                    # silently clobbering a concurrent writer). A failed
                    # condition now surfaces as the SAME retryable 503 a
                    # metadata CAS exhaustion does -- the client's correct
                    # response is the same either way: re-read and retry.
                    handle = v2_pairs[index][0]
                    old_fields = handle_old_item_fields(list_prop, handle)
                    if not list_prop.update_by_handle(handle, item_value):
                        self._respond_list_metadata_contended(
                            RuntimeError(
                                f"list '{name}' item at index {index} was "
                                f"concurrently modified"
                            )
                        )
                        return
                    operation = "update"
                    diff_fields = {"length": length, "index": index, **old_fields}
                else:
                    list_prop[index] = item_value
                    operation = "update"
                    diff_fields = {"length": length, "index": index}

                register_list_diff(
                    myself,
                    self.config,
                    name,
                    operation,
                    item=item_value,
                    **diff_fields,
                )

                if self.response:
                    self.response.set_status(204)
                return

            except ListMetadataContentionError as e:
                # append()/__setitem__ can raise this on a v1 list -- v1's
                # length write is semantic (advisory=False), so an
                # exhausted CAS retry surfaces here rather than being
                # swallowed. A v2 list's metadata touch is advisory: it
                # swallows contention and backend faults alike, so a v2
                # mutation that reaches this handler's except did not
                # commit an item row (the only v2 raise on this path is
                # the pre-write ListMetadataContentionError from a lost
                # meta-row create, which is safe to retry). Map to 503
                # rather than letting it fall through as an unhandled 500.
                self._respond_list_metadata_contended(e)
                return
            except ListItemTooLargeError as e:
                self._respond_list_item_too_large(name, e)
                return
            except ListItemNewerFormatError as e:
                _write_list_newer_format_response(self.response, name, e)
                return
            except ListItemSpanError as e:
                # An IndexError subclass: caught ahead of the generic arm so
                # a broken or malformed item answers 409 with its remedy.
                self._respond_list_corrupted(name, e)
                return
            except (ValueError, IndexError) as e:
                logger.error(f"Error setting list item at index {index_param}: {e}")
                if self.response:
                    self.response.set_status(400, "Error setting list item")
                return

        # Use unified access control system for permission checking
        property_path = "/".join(path) if path else ""
        if not check or not self._check_property_permission(
            actor_id, check, property_path, "write"
        ):
            self._forbid()
            return
        if not self._list_tail_allowed(actor_id, check, myself, path, "write"):
            self._forbid()
            return
        # Peers with a control character in the path were denied above by
        # the evaluator; the owner is refused here so no such identifier is
        # created. Every segment counts: a sub-path is the permission
        # target's tail, not a value.
        if self._reject_control_characters(path):
            return
        body = self.request.body
        if isinstance(body, bytes):
            body = body.decode("utf-8", "ignore")
        elif body is None:
            body = ""
        # A peer may not overwrite a value that holds, or write one that
        # would hold, a part its grant excludes (4.0).
        incoming = _parsed(body)
        if incoming is TOO_DEEP:
            # A body nested beyond the parser cannot be read (4.0: 500).
            self.response.set_status(400, "Body nested too deep")
            return
        if self._touches_excluded(myself, path, incoming):
            self._forbid()
            return
        if len(path) == 1:
            # Parsed once above (``incoming``): JSON, or the text as sent.
            is_json = incoming is not body
            new_body = incoming
            # Execute property put hook if available
            new = new_body
            if self.hooks:
                actor_interface = self._get_actor_interface(myself)
                if actor_interface and path:
                    property_name = path[0] if path else "*"
                    auth_context = self._create_auth_context(check, "write")
                    transformed = self._run_hooks(
                        property_name,
                        "put",
                        actor_interface,
                        new_body,
                        path[
                            1:
                        ],  # Exclude property name from path (already in property_name)
                        auth_context,
                    )
                    if transformed is not None:
                        new = transformed
                    else:
                        self.response.set_status(400, "Payload is not accepted")
                        return
            previous = myself.previous_for_resource_subscribers(
                "properties",
                name,
                lambda: myself.property[name] if myself.property else None,
            )
            stored = json.dumps(new) if is_json or not isinstance(new, str) else new
            try:
                if myself and myself.property:
                    myself.property[name] = stored
            except ListNameTakenError as e:
                self._respond_name_taken(e)
                return
            # The value stored, after the hooks (4.0; the request body
            # before them); an empty text is the encoded ``""`` a delete is.
            with after_write(
                "diff registration after a write", getattr(myself, "id", None)
            ):
                myself.register_diffs(
                    target="properties",
                    subtarget=name,
                    blob=stored if stored != "" else json.dumps(""),
                    **previous_kw(previous),
                )
            self.response.set_status(204)
            return
        # Keep text blob for later diff registration
        blob = body
        # Make store var to be merged with original struct
        body = incoming  # parsed once above
        store = {path[len(path) - 1]: body}
        # Make store to be at same level as orig value
        i = len(path) - 2
        while i > 0:
            c = copy.copy(store)
            store = {path[i]: c}
            i -= 1
        stored_text = myself.property[name] if myself and myself.property else None
        # Read as every other path reads it (a byte-order mark, UTF-16 text).
        orig = _parsed(stored_text) if stored_text else {}
        if not isinstance(orig, dict):
            # The stored value has no parts to merge into (text, a list or
            # a scalar, or JSON nested beyond the parser), and replacing the
            # whole would lose what the write did not name (4.0).
            self.response.set_status(409, "Stored value has no parts to update")
            return
        merge_dict(orig, store)
        res = orig
        # Execute property put hook if available
        final_res = res
        if self.hooks:
            actor_interface = self._get_actor_interface(myself)
            if actor_interface and path:
                property_name = path[0] if path else "*"
                auth_context = self._create_auth_context(check, "write")
                transformed = self._run_hooks(
                    property_name, "put", actor_interface, res, path[1:], auth_context
                )
                if transformed is not None:
                    final_res = transformed
                else:
                    self.response.set_status(400, "Payload is not accepted")
                    return
        res = final_res
        res = json.dumps(res)
        if myself and myself.property:
            try:
                myself.property[name] = res
            except ListNameTakenError as e:
                self._respond_name_taken(e)
                return
            except ValueError as e:
                # The store refuses a name it cannot key (a control
                # character); the request is malformed. A collision with a
                # list is ListNameTakenError, answered 409 above.
                self.response.set_status(400, str(e))
                return
        with after_write(
            "diff registration after a write", getattr(myself, "id", None)
        ):
            myself.register_diffs(
                target="properties",
                subtarget=name,
                resource=resource,
                blob=_resource_blob(final_res, path, blob),
                whole=res,
            )
        self.response.set_status(204)

    def _reject_control_characters(self, names: list[str]) -> bool:
        """Answer 400 and return True if any identifier carries a control character.

        Property names, list names and ``/properties`` path segments are
        identifiers (see identifiers.py); values are never checked here.
        """
        for candidate in names:
            bad = first_control_character(candidate)
            if bad is not None:
                if self.response:
                    self.response.set_status(
                        400,
                        f"Property name {candidate!r} contains the control "
                        f"character {bad}, which is not allowed in a name",
                    )
                return True
        return False

    @_hook_denials_are_403
    def post(self, actor_id, name):
        """POST /properties -- includes the bulk list-item update path.

        Bulk update semantics (a property value shaped as
        ``{"items": [{"index": N, ...fields}, ...]}`` against a list
        property): every ``index`` in the batch is interpreted against the
        list as it stood BEFORE the batch, regardless of the order items
        appear in the request. Updates (an item_spec with fields beyond
        ``index``) are applied first, in the given order -- they never
        shift positions. Deletes (an item_spec with ONLY ``index``) are
        applied last, in descending index order, so each delete's target
        index is still valid: a delete only shifts indices ABOVE it, and
        descending order guarantees every not-yet-processed delete is at or
        below the one just applied.
        """
        auth_result = self.authenticate_actor(actor_id, "properties", subpath=name)
        if not auth_result.success:
            return
        myself = auth_result.actor
        check = auth_result.auth_obj
        if not auth_result.authorize("POST", "properties", name):
            return
        if len(name) > 0:
            # Write access on the name first, so a peer that may not write
            # it gets the same 403 whether or not it names a list (4.0).
            if not check or not self._check_property_permission(
                actor_id, check, name, "write"
            ):
                self._forbid()
                return
            if "/" not in name and self._is_list(myself, name):
                self._append_item(actor_id, myself, check, name)
                return
            if self.response:
                self.response.set_status(400)
            return
        # What the posted names held, read before anything is applied and
        # only when a resource-level subscription needs it (4.0): a resource
        # that goes with its parent's overwrite is told.
        names = [n for n, _ in (self._post_entries() or [])]
        self._post_previous = (
            myself.previous_for_resource_subscribers(
                "properties",
                None,
                lambda: {n: myself.property[n] for n in names if myself.property},
            )
            if names
            else None
        )
        try:
            self._post_root(actor_id, myself, check)
        except ListNameTakenError as e:
            # A key over a list, or a list over a property (4.0: 500 or
            # 400): what was applied before it reaches the subscribers.
            self._register_post_diffs(myself, getattr(self, "_post_pair", {}))
            self._respond_name_taken(e)

    def _post_root(self, actor_id: str, myself: Any, check: Any) -> None:
        """``POST /properties``: the form, form arguments or a JSON body."""
        pair: dict[str, Any] = {}
        self._post_pair = pair
        # The list keys' diffs, kept apart from ``pair``, which is the
        # response body (4.0: it was the diff too).
        self._post_lists: dict[str, _PostListDiffs] = {}
        # Every name the request writes is validated and authorised before
        # anything is applied: one refusal is a 403 with nothing changed
        # (4.0, spec: a bulk POST is one operation).
        if not self._post_is_admissible(actor_id, check, myself):
            return
        # Handle the form with property type support
        if self.request.get("property"):
            prop_name = self.request.get("property")
            if self._reject_control_characters([prop_name]):
                return
            prop_type = (
                self.request.get("property_type") or "simple"
            )  # Default to simple

            # Handle list property creation
            if prop_type == "list":
                # Create empty list property
                if myself and hasattr(myself, "property_lists"):
                    existed = bool(myself.property_lists.exists(prop_name))
                    # Create empty list by accessing it (this initializes the ListProperty)
                    list_prop = getattr(myself.property_lists, prop_name)
                    # The ListProperty is now created with metadata, but no items

                    # Set description and explanation if provided
                    description = self.request.get("description") or ""
                    explanation = self.request.get("explanation") or ""
                    # The metadata hook for a new list too (verification
                    # V5): it ran only for one that existed.
                    if description or explanation:
                        answer = self._metadata_hook_answer(
                            myself,
                            check,
                            prop_name,
                            {
                                k: v
                                for k, v in (
                                    ("description", description),
                                    ("explanation", explanation),
                                )
                                if v
                            },
                        )
                        if answer is None:
                            if self.response:
                                self.response.set_status(
                                    400, "Metadata rejected by hooks"
                                )
                            return
                        description = answer.get("description", "")
                        explanation = answer.get("explanation", "")

                    # The post hook, after the metadata hook and before
                    # anything is written: a refused list leaves nothing
                    # behind (4.0).
                    if self.hooks:
                        actor_interface = self._get_actor_interface(myself)
                        if actor_interface:
                            auth_context = self._create_auth_context(check, "write")
                            transformed = self._run_hooks(
                                prop_name,
                                "post",
                                actor_interface,
                                [],
                                [prop_name],
                                auth_context,
                            )
                            if transformed is None:
                                if self.response:
                                    self.response.set_status(403)
                                return

                    if description:
                        list_prop.set_description(description)
                    if explanation:
                        list_prop.set_explanation(explanation)
                    if not description and not explanation and not existed:
                        # Persist the metadata, or the list does not exist (4.0:
                        # a form without a description created nothing). An
                        # existing list's metadata is left as it is.
                        list_prop.set_description("")

                    pair[prop_name] = "[Empty list property created]"
                    self._post_list(prop_name, list_prop).created()
                else:
                    if self.response:
                        self.response.set_status(500, "List properties not supported")
                    return

            # Handle simple property creation
            elif prop_type == "simple" and self.request.get("value"):
                # Execute property post hook if available
                val = self.request.get("value")
                if self.hooks:
                    actor_interface = self._get_actor_interface(myself)
                    if actor_interface:
                        auth_context = self._create_auth_context(check, "write")
                        transformed = self._run_hooks(
                            prop_name,
                            "post",
                            actor_interface,
                            val,
                            [prop_name],
                            auth_context,
                        )
                        if transformed is not None:
                            val = transformed
                        else:
                            if self.response:
                                self.response.set_status(403)
                            return
                if myself and myself.property:
                    myself.property[prop_name] = val
                # Recorded once written: a collision (409) announces nothing.
                pair[prop_name] = val

            else:
                # Missing value for simple property
                if self.response:
                    self.response.set_status(400, "Value required for simple property")
                return
        elif len(self.request.arguments()) > 0:
            if self._reject_control_characters(list(self.request.arguments())):
                return
            try:
                for name in self.request.arguments():
                    # Execute property post hook if available
                    val = self.request.get(name)
                    if self.hooks:
                        actor_interface = self._get_actor_interface(myself)
                        if actor_interface:
                            auth_context = self._create_auth_context(check, "write")
                            transformed = self._run_hooks(
                                name, "post", actor_interface, val, [], auth_context
                            )
                            if transformed is not None:
                                val = transformed
                            else:
                                continue
                    if myself and myself.property:
                        myself.property[name] = val
                    pair[name] = val
            except (DbError, _HookDenied):
                # As the JSON branch (4.0): the keys already written get
                # their diffs before the 503 (or a hook's 403).
                self._register_post_diffs(myself, pair)
                raise
        else:
            try:
                body = self.request.body
                if isinstance(body, bytes):
                    body = body.decode("utf-8", "ignore")
                elif body is None:
                    body = "{}"
                params = json.loads(body)
            except (TypeError, ValueError, KeyError, RecursionError):
                if self.response:
                    self.response.set_status(400, "Error in json body")
                return
            # Checked before any key is applied so a bad name never leaves a
            # half-applied batch behind.
            if self._reject_control_characters(list(params)):
                return
            try:
                self._apply_post_params(myself, check, params, pair)
            except (DbError, _HookDenied):
                # A storage fault, or a hook's PERMISSION_DENIED, after some
                # keys were applied: their diffs are registered (subscribers
                # learn what changed), then 503 or 403.
                self._register_post_diffs(myself, pair)
                raise
            if self.response and self.response.status_code not in (None, 200, 201):
                # Stopped part way (a 400, 413 or a hook's 403): what was
                # written before the stop still reaches the subscribers.
                self._register_post_diffs(myself, pair)
                return
        if not pair:
            if self.response:
                self.response.set_status(403, "No attributes accepted")
            return
        out = json.dumps(pair)
        self._register_post_diffs(myself, pair)
        if self.response:
            self.response.write(out)
            self.response.headers["Content-Type"] = "application/json"
            self.response.set_status(201, "Created")

    def _post_entries(self) -> list[tuple[str, Any]] | None:
        """What a POST writes, as (name, value) pairs, in the request's own
        shape: the form with ``property``, form arguments, or a JSON body.
        None when the JSON body cannot be parsed (the apply pass answers
        its 400)."""
        if self.request.get("property"):
            if (self.request.get("property_type") or "simple") == "list":
                return [(str(self.request.get("property")), None)]
            return [(str(self.request.get("property")), self.request.get("value"))]
        if len(self.request.arguments()) > 0:
            return [(str(n), self.request.get(n)) for n in self.request.arguments()]
        body = self.request.body
        if isinstance(body, bytes):
            body = body.decode("utf-8", "ignore")
        try:
            params = json.loads(body or "{}")
        except (TypeError, ValueError, RecursionError):
            return None
        if not isinstance(params, dict):
            return None
        return [(str(k), v) for k, v in params.items()]

    def _post_is_admissible(self, actor_id: str, check: Any, myself: Any) -> bool:
        """Validate every key of a POST and authorise it for a peer, before
        anything is applied (4.0). Answers the 400 or the 403 itself and
        returns False; True when the apply pass may run.

        A 403 lists the names refused (``refused``): a name the peer may not
        write, or a value that holds, or would replace one that holds, a
        part its grant excludes. One grant read serves every name."""
        entries = self._post_entries()
        if entries is None:
            if self._json_body_is_not_an_object():
                # Valid JSON that is not an object: a 400 here (the apply
                # pass indexed it as one and answered 500, 4.0).
                if self.response:
                    self.response.set_status(400, "The JSON body must be an object")
                return False
            return True
        # A control character in a name answers 400 for every caller, ahead
        # of any permission decision (its own refusal, as before).
        if self._reject_control_characters([name for name, _ in entries]):
            return False
        for name, value in entries:
            problem = _items_problem(name, value)
            if problem:
                if self.response:
                    self.response.set_status(400, problem)
                return False
        if peer_of(check) and not self._post_is_authorised(
            actor_id, check, myself, entries
        ):
            return False
        # Whether an ``items`` write names a list reads storage: only after
        # the names are authorised, so a peer learns nothing of a list it
        # may not write (4.0).
        for name, value in entries:
            if (
                isinstance(value, dict)
                and isinstance(value.get("items"), list)
                and value["items"]
                and not (
                    myself
                    and getattr(myself, "property_lists", None) is not None
                    and myself.property_lists.exists(name)
                )
            ):
                if self.response:
                    self.response.set_status(
                        400, f"Property '{name}' is not a list property"
                    )
                return False
        return True

    def _json_body_is_not_an_object(self) -> bool:
        body = self.request.body
        if isinstance(body, bytes):
            body = body.decode("utf-8", "ignore")
        try:
            parsed = json.loads(body or "{}")
        except (TypeError, ValueError, RecursionError):
            return False
        return not isinstance(parsed, dict)

    def _post_is_authorised(
        self,
        actor_id: str,
        check: Any,
        myself: Any,
        entries: list[tuple[str, Any]],
    ) -> bool:
        """A peer's POST, authorised whole: 403 listing the refused names."""
        refused: list[str] = []
        for name, value in entries:
            if not self._check_property_permission(actor_id, check, name, "write"):
                refused.append(name)
                continue
            is_spec = isinstance(value, dict) and (
                value.get("_type") == "list" or "items" in value
            )
            incoming = None if is_spec else _parsed(value)
            if self._touches_excluded(myself, [name], incoming):
                refused.append(name)
        if refused:
            self._forbid(refused=refused)
            return False
        return True

    def _apply_post_params(
        self, myself: Any, check: Any, params: dict[str, Any], pair: dict[str, Any]
    ) -> None:
        """Apply a JSON body's keys (validated and authorised already). A 400
        or a hook's refusal sets the response and returns."""
        for key in params:
            val = params[key]
            # Handle special list property creation with metadata
            if isinstance(val, dict) and val.get("_type") == "list":
                # This is a list property creation with metadata
                if myself and hasattr(myself, "property_lists"):
                    existed = bool(myself.property_lists.exists(key))
                    list_prop = getattr(myself.property_lists, key)

                    if "description" in val or "explanation" in val:
                        # The list's metadata is written: the metadata hook,
                        # as ``PUT .../metadata`` asks it (4.0), for a new
                        # list too (verification V5), and before the post
                        # hook, so a refusal never tells the post hook of a
                        # list that was not created.
                        answer = self._metadata_hook_answer(
                            myself,
                            check,
                            key,
                            {
                                k: val[k]
                                for k in ("description", "explanation")
                                if k in val
                            },
                        )
                        if answer is None:
                            if self.response:
                                self.response.set_status(
                                    400, "Metadata rejected by hooks"
                                )
                            return
                        val = {"_type": "list", **answer}
                    # The post hook, before anything is written: a refused
                    # list leaves nothing behind (4.0).
                    if self.hooks:
                        actor_interface = self._get_actor_interface(myself)
                        if actor_interface:
                            auth_context = self._create_auth_context(check, "write")
                            transformed = self._run_hooks(
                                key,
                                "post",
                                actor_interface,
                                [],
                                [key],
                                auth_context,
                            )
                            if transformed is None:
                                continue

                    # Set description and explanation if provided, or ensure metadata is persisted
                    description_set = False
                    if "description" in val:
                        list_prop.set_description(val["description"])
                        description_set = True
                    if "explanation" in val:
                        list_prop.set_explanation(val["explanation"])
                    elif not description_set and not existed:
                        # Ensure metadata is persisted even if no description/explanation
                        # provided; an existing list's metadata is left as it is.
                        list_prop.set_description("")
                    pair[key] = "[Empty list property created]"
                    self._post_list(key, list_prop).created()
                else:
                    # List properties not supported
                    continue

            # Handle items array for bulk list updates
            elif isinstance(val, dict) and "items" in val:
                # The shape of ``items`` (a list of objects, each with a
                # non-negative integer ``index``) was checked for the whole
                # request before anything was applied (``_items_problem``).
                if len(val["items"]) == 0:
                    logger.warning(
                        f"Empty 'items' array for property '{key}': no updates to perform"
                    )
                    pair[key] = "[No items to update]"
                    # Nothing changed: no diff (it was sent as a scalar).
                    self._post_lists[key] = _PostListDiffs(key)
                    continue

                # This is a bulk update for a list property
                if (
                    myself
                    and hasattr(myself, "property_lists")
                    and myself.property_lists is not None
                    and myself.property_lists.exists(key)
                ):
                    try:
                        list_prop = getattr(myself.property_lists, key)
                        items_updated = 0
                        items_deleted = 0

                        if list_prop.storage_format() == 2:
                            # v2: resolve the whole batch against ONE
                            # strongly-consistent snapshot (one range
                            # read via items_with_handles()) instead of
                            # positional access -- each positional read/
                            # write below cost its own whole-list query
                            # under v2 before Phases 7-10. Ordering
                            # semantics (updates first in given order,
                            # deletes last in descending index order)
                            # are unchanged from the v1 branch below and
                            # are preserved here even though a v2
                            # handle's validity doesn't depend on other
                            # handles -- so the two branches produce
                            # identical output for identical input, and
                            # a same-index update+delete now applies the
                            # update and reports the delete as
                            # concurrently modified (its handle's raw
                            # bytes were pinned before the update
                            # changed them) -- see CHANGELOG/migration
                            # notes for 3.14: 3.13.0 deleted the updated
                            # row instead.
                            pairs = list_prop.items_with_handles(resolve=False)
                            snapshot_length = len(pairs)
                            recorder = self._post_list(
                                key, list_prop, length=snapshot_length
                            )
                            pending_updates_v2: list[tuple[int, dict[str, Any]]] = []
                            pending_deletes_v2: list[int] = []
                            projected_length = snapshot_length

                            for i, item_spec in enumerate(val["items"]):
                                index = item_spec["index"]

                                if len(item_spec) == 1:  # Only "index" -- delete
                                    if (
                                        index < snapshot_length
                                        and not self._bulk_delete_allowed(
                                            myself,
                                            check,
                                            key,
                                            index,
                                            lambda index=index, lp=list_prop, hs=pairs: (
                                                self._v2_item(lp, hs[index])
                                            ),
                                        )
                                    ):
                                        return
                                    pending_deletes_v2.append(index)
                                else:
                                    # Same bound as the v1 branch, and
                                    # the same DoS rationale: reject an
                                    # out-of-bounds index during
                                    # validation, before anything is
                                    # written.
                                    if index > projected_length:
                                        logger.error(
                                            f"Index {index} in item at position {i} is beyond list length {projected_length}"
                                        )
                                        if self.response:
                                            self.response.set_status(
                                                400,
                                                f"Index {index} in item at position {i} is beyond list length {projected_length}",
                                            )
                                        return
                                    if index == projected_length:
                                        projected_length += 1

                                    item_data = self._bulk_item_hook(
                                        myself,
                                        check,
                                        key,
                                        index,
                                        {
                                            k: v
                                            for k, v in item_spec.items()
                                            if k != "index"
                                        },
                                    )
                                    if item_data is None:
                                        return
                                    # Size-check during validation, before any entry
                                    # is written: a 413 must mean nothing landed.
                                    list_prop.check_item_size(item_data)
                                    pending_updates_v2.append((index, item_data))

                            # The post hook, on the list as the batch
                            # will leave it, before anything is written.
                            if not self._bulk_post_hook_allows(
                                myself,
                                key,
                                check,
                                # The snapshot the writes are pinned to, not
                                # a second read (verification V3): a write
                                # in between would show the hook another
                                # list. A spanned item changed since is a
                                # 503 (_ConcurrentlyModified).
                                lambda lp=list_prop, hs=pairs: [
                                    self._v2_item(lp, pair) for pair in hs
                                ],
                                pending_updates_v2,
                                pending_deletes_v2,
                                once_per_index=True,
                            ):
                                return

                            # Resolve the final value for each targeted
                            # index before writing anything, and write
                            # each distinct index at most once. This
                            # mirrors what the v1 branch achieves for
                            # free via successive __setitem__ calls
                            # against a live, growing length: a later
                            # update in this batch always supersedes an
                            # earlier one at the same index. Without
                            # this, two updates at the same
                            # newly-created index would append two rows
                            # instead of one overwriting the other, and
                            # two updates at the same pre-existing
                            # index would have the second fail as
                            # "concurrently modified" against a handle
                            # the first one's own write had just
                            # invalidated -- not a real concurrent
                            # writer, just this batch's own earlier
                            # entry. See CHANGELOG/migration notes for
                            # 3.14.
                            final_value_by_index: dict[int, dict[str, Any]] = {}
                            for index, item_data in pending_updates_v2:
                                final_value_by_index[index] = item_data

                            # An index this batch both creates (>=
                            # snapshot_length, via an update above) and
                            # deletes nets to "never existed" -- the
                            # same final state a create-then-delete
                            # produces in the v1 branch. Skip writing
                            # it at all rather than appending it just
                            # to immediately delete it again.
                            skip_new_indices = {
                                index
                                for index in pending_deletes_v2
                                if index >= snapshot_length
                                and index in final_value_by_index
                            }

                            # Pass 1: updates, ascending index order --
                            # required for the append case, where each
                            # new index must land in the same order it
                            # was assigned in validation above. An
                            # index within the pre-batch snapshot
                            # resolves to that row's handle; an index
                            # at or beyond the snapshot length is the
                            # append-at-length case and still goes
                            # through append() (Phase 9B: one
                            # get_last_in_range read, not a second
                            # whole-list query) rather than a handle,
                            # since there is no pre-existing row to
                            # address.
                            changes = sum(
                                1
                                for index in final_value_by_index
                                if index not in skip_new_indices
                            ) + sum(
                                1
                                for index in pending_deletes_v2
                                if index < snapshot_length
                            )
                            recorder.resync = changes > BULK_LIST_DIFF_LIMIT
                            index_succeeded: dict[int, bool] = {}
                            for index in sorted(final_value_by_index):
                                if index in skip_new_indices:
                                    index_succeeded[index] = True
                                    continue
                                if index < snapshot_length:
                                    handle = pairs[index][0]
                                    old_fields = handle_old_item_fields(
                                        list_prop, handle
                                    )
                                    if list_prop.update_by_handle(
                                        handle, final_value_by_index[index]
                                    ):
                                        index_succeeded[index] = True
                                        recorder.updated(
                                            index,
                                            final_value_by_index[index],
                                            **old_fields,
                                        )
                                    else:
                                        logger.warning(
                                            f"Cannot update item at index {index}: concurrently modified since the batch snapshot was read"
                                        )
                                        index_succeeded[index] = False
                                        # Don't fail the entire operation -- report per item, matching Pass 2's existing style below.
                                else:
                                    list_prop.append(final_value_by_index[index])
                                    index_succeeded[index] = True
                                    recorder.appended(final_value_by_index[index])

                            # Reported per request entry, matching the
                            # v1 branch's accounting, even though a
                            # duplicate index only ever produces one
                            # actual write -- see final_value_by_index
                            # above.
                            items_updated = sum(
                                1
                                for index, _ in pending_updates_v2
                                if index_succeeded.get(index)
                            )

                            # Pass 2: deletes, highest index first --
                            # kept even though a v2 handle's validity
                            # doesn't depend on other handles, so the
                            # two branches produce identical output for
                            # identical input.
                            for index in sorted(pending_deletes_v2, reverse=True):
                                if index in skip_new_indices:
                                    items_deleted += 1
                                elif index in final_value_by_index:
                                    # Updated in this batch: the update wins.
                                    # Its handle was pinned before the update,
                                    # but an update that wrote the same bytes
                                    # left it valid, and the delete landed
                                    # where the post hook was told it would
                                    # not (4.0.0).
                                    logger.warning(
                                        f"Cannot delete item at index {index}: updated in the same batch, the update wins"
                                    )
                                elif index < snapshot_length:
                                    handle = pairs[index][0]
                                    old_fields = handle_old_item_fields(
                                        list_prop, handle
                                    )
                                    if list_prop.delete_by_handle(handle):
                                        items_deleted += 1
                                        recorder.deleted(index, old_fields)
                                    else:
                                        logger.warning(
                                            f"Cannot delete item at index {index}: concurrently modified since the batch snapshot was read"
                                        )
                                        # Don't fail the entire operation, just log warning
                                else:
                                    logger.warning(
                                        f"Cannot delete item at index {index}: index out of range (list length: {snapshot_length})"
                                    )
                                    # Don't fail the entire operation, just log warning

                            pair[key] = (
                                f"[Bulk update: {items_updated} items updated, "
                                f"{items_deleted} items deleted]"
                            )
                            continue

                        # v1: unchanged from before Phase 11 -- dense
                        # integer indices don't have the whole-list-read
                        # cost this phase exists to remove, and this
                        # release scopes every cost fix to v2.
                        #
                        # Batch semantics: every "index" in this batch is
                        # interpreted against the list as it stood BEFORE
                        # the batch. Updates (__setitem__) don't shift
                        # positions, so they're applied first, in the
                        # given order; deletes DO shift later indices
                        # down by one, so they run last, in descending
                        # index order -- each delete's target is still
                        # valid because only lower, not-yet-processed
                        # indices are ever affected by a higher delete.
                        pending_updates: list[tuple[int, dict[str, Any]]] = []
                        pending_deletes: list[int] = []
                        # Read once. Update indices are bounds-checked
                        # against this, advanced by each append the batch
                        # performs (see the check below); delete indices
                        # keep their pre-batch meaning per the ordering
                        # semantics documented above.
                        projected_length = len(list_prop)
                        # The items the list holds before the batch: an
                        # index-only entry's delete hook is given one of
                        # these (an index the batch creates nets to nothing).
                        pre_batch_length = projected_length
                        recorder = self._post_list(
                            key, list_prop, length=projected_length
                        )

                        for i, item_spec in enumerate(val["items"]):
                            # Shape checked for the whole request (``_items_problem``).
                            index = item_spec["index"]

                            # Check if this is a deletion (empty item data)
                            if (
                                len(item_spec) == 1
                            ):  # Only has "index" key, means delete
                                if (
                                    index < pre_batch_length
                                    and not self._bulk_delete_allowed(
                                        myself,
                                        check,
                                        key,
                                        index,
                                        lambda index=index, lp=list_prop: lp[index],
                                    )
                                ):
                                    return
                                pending_deletes.append(index)
                            else:
                                # Same bound as the PUT ?index=N path,
                                # projected across the batch: an update
                                # may address an existing item or append
                                # at exactly the current length, never
                                # beyond it. `projected_length` tracks
                                # what the list will be when this update
                                # runs, so a batch may still populate an
                                # empty list with indices 0,1,2,...
                                # Without this bound the update pass
                                # padded the gap with append(None) one
                                # row at a time, so a single request
                                # naming index 10**8 became 10**8
                                # database writes. Validating here (not
                                # in the update pass) means an
                                # out-of-bounds index rejects the batch
                                # before anything is written.
                                if index > projected_length:
                                    logger.error(
                                        f"Index {index} in item at position {i} is beyond list length {projected_length}"
                                    )
                                    if self.response:
                                        self.response.set_status(
                                            400,
                                            f"Index {index} in item at position {i} is beyond list length {projected_length}",
                                        )
                                    return
                                if index == projected_length:
                                    projected_length += 1

                                # Update/set item - the entire item_spec except "index" is the item data
                                item_data = self._bulk_item_hook(
                                    myself,
                                    check,
                                    key,
                                    index,
                                    {
                                        k: v
                                        for k, v in item_spec.items()
                                        if k != "index"
                                    },
                                )
                                if item_data is None:
                                    return
                                # Size-check during validation, before any entry
                                # is written: a 413 must mean nothing landed.
                                list_prop.check_item_size(item_data)
                                pending_updates.append((index, item_data))

                        if not self._bulk_post_hook_allows(
                            myself,
                            key,
                            check,
                            list_prop.to_list,
                            pending_updates,
                            pending_deletes,
                            once_per_index=False,
                        ):
                            return
                        recorder.resync = (
                            len(pending_updates) + len(pending_deletes)
                            > BULK_LIST_DIFF_LIMIT
                        )
                        # Pass 1: updates, in the given order.
                        for index, item_data in pending_updates:
                            try:
                                # Append-at-length case. Bounded to a
                                # single append by the index <=
                                # pre_batch_length check above: updates
                                # never shrink the list, so len() here
                                # is always >= pre_batch_length.
                                appends = False
                                while len(list_prop) <= index:
                                    list_prop.append(None)
                                    appends = True
                                # Store the complete object
                                list_prop[index] = item_data
                                items_updated += 1
                                if appends:
                                    recorder.appended(item_data)
                                else:
                                    recorder.updated(index, item_data)
                            except ListItemTooLargeError:
                                raise
                            except (IndexError, ValueError) as e:
                                logger.error(
                                    f"Error updating item at index {index}: {e}"
                                )
                                if self.response:
                                    self.response.set_status(
                                        500,
                                        f"Error updating item at index {index}",
                                    )
                                return

                        # Pass 2: deletes, highest index first, so each
                        # target is still the position it was specified
                        # against (a delete only shifts LOWER,
                        # not-yet-processed indices).
                        for index in sorted(pending_deletes, reverse=True):
                            try:
                                if index < len(list_prop):
                                    del list_prop[index]
                                    items_deleted += 1
                                    recorder.deleted(index)
                                else:
                                    logger.warning(
                                        f"Cannot delete item at index {index}: index out of range (list length: {len(list_prop)})"
                                    )
                                    # Don't fail the entire operation, just log warning
                            except IndexError as e:
                                logger.error(
                                    f"Error deleting item at index {index}: {e}"
                                )
                                # Don't fail the entire operation for delete errors

                        pair[key] = (
                            f"[Bulk update: {items_updated} items updated, "
                            f"{items_deleted} items deleted]"
                        )

                    except ListItemNewerFormatError as e:
                        _write_list_newer_format_response(self.response, key, e)
                        return
                    except ListCorruptionError as e:
                        self._respond_list_corrupted(key, e)
                        return
                    except ListMetadataContentionError as e:
                        self._respond_list_metadata_contended(e)
                        return
                    except ListItemTooLargeError as e:
                        self._respond_list_item_too_large(key, e)
                        return
                    except (DbError, _HookDenied):
                        raise
                    except _ConcurrentlyModified as e:
                        # An item an index-only entry names changed or went
                        # while its delete hook was asked: nothing written.
                        self._respond_list_metadata_contended(RuntimeError(str(e)))
                        return
                    except Exception as e:
                        logger.error(
                            f"Error in bulk update for list property '{key}': {e}"
                        )
                        if self.response:
                            self.response.set_status(500, "Error in bulk update")
                        return
                else:
                    # Not a list property or doesn't exist
                    if self.response:
                        self.response.set_status(
                            400, f"Property '{key}' is not a list property"
                        )
                    return
            else:
                # Regular property handling
                # Execute property post hook if available
                if self.hooks:
                    actor_interface = self._get_actor_interface(myself)
                    if actor_interface:
                        auth_context = self._create_auth_context(check, "write")
                        transformed = self._run_hooks(
                            key, "post", actor_interface, val, [], auth_context
                        )
                        if transformed is not None:
                            val = transformed
                        else:
                            continue
                if isinstance(val, dict):
                    text = json.dumps(val)
                else:
                    text = val
                if myself and myself.property:
                    myself.property[key] = text
                # Recorded once written: a fault on this key leaves it out of
                # the diffs registered for what was applied.
                pair[key] = val

    @_hook_denials_are_403
    def delete(self, actor_id, name):
        auth_result = self.authenticate_actor(actor_id, "properties", subpath=name)
        if not auth_result.success:
            return
        myself = auth_result.actor
        check = auth_result.auth_obj
        resource = None
        if not name:
            path = []
        else:
            path = name.split("/")
            name = path[0]
            if len(path) >= 2 and len(path[1]) > 0:
                resource = path[1]
        # Use unified access control system for permission checking
        property_path = "/".join(path) if path else ""
        if not self._check_property_permission(
            actor_id, check, property_path, "delete"
        ):
            self._forbid()
            return
        if not self._list_tail_allowed(actor_id, check, myself, path, "delete"):
            self._forbid()
            return
        if self._touches_excluded(myself, path, None):
            self._forbid()
            return
        if (
            len(path) == 2
            and item_index(path[1]) is not None
            and self._is_list(myself, name)
        ):
            self._delete_item(myself, check, name, item_index(path[1]) or 0)
            return
        if not name:
            # Get actor interface for property operations
            actor_interface = self._get_actor_interface(myself)
            if not actor_interface:
                if self.response:
                    self.response.set_status(500, "Internal error")
                return
            # A peer deletes everything only when it may delete every name
            # stored (4.0): the root is not decided as a whole.
            if peer_of(check) and not self._may_delete_every_name(
                actor_id, check, actor_interface
            ):
                self._forbid()
                return

            # Execute property delete hook if available
            if self.hooks:
                result = self._run_hooks(
                    "*",
                    "delete",
                    actor_interface,
                    actor_interface.properties.to_dict(),
                    path,
                )
                if result is None:
                    self.response.set_status(403)
                    return
            # One diff for every deleted name, registered before the deletes
            # (PropertyStore.clear, 4.0); lists are not cleared.
            actor_interface.properties.clear()
            self.response.set_status(204)
            return
        if len(path) == 1:
            # Check if this is a list property first
            if (
                myself
                and hasattr(myself, "property_lists")
                and myself.property_lists is not None
                and myself.property_lists.exists(name)
            ):
                # This is a list property - delete the entire list
                try:
                    list_prop = getattr(myself.property_lists, name)

                    # Execute property delete hook if available
                    if self.hooks:
                        actor_interface = self._get_actor_interface(myself)
                        if actor_interface:
                            # Pass current list data for hook validation
                            current_items = list_prop.to_list()
                            auth_context = self._create_auth_context(check, "delete")
                            result = self._run_hooks(
                                name,
                                "delete",
                                actor_interface,
                                current_items,
                                path,
                                auth_context,
                            )
                            if result is None:
                                self.response.set_status(403)
                                return

                    # Delete the entire list including metadata
                    list_prop.delete()
                    register_list_diff(
                        myself, self.config, name, "delete_all", length=0
                    )
                    self.response.set_status(204)
                    return

                except ListItemNewerFormatError as e:
                    _write_list_newer_format_response(self.response, name, e)
                    return
                except ListCorruptionError as e:
                    self._respond_list_corrupted(name, e)
                    return
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error deleting list property '{name}': {e}")
                    self.response.set_status(500, "Error deleting list property")
                    return

            # Regular property handling
            old_prop = myself.property[name] if myself and myself.property else None
            # Execute property delete hook if available
            if self.hooks:
                actor_interface = self._get_actor_interface(myself)
                if actor_interface and path:
                    property_name = path[0] if path else "*"
                    auth_context = self._create_auth_context(check, "delete")
                    result = self._run_hooks(
                        property_name,
                        "delete",
                        actor_interface,
                        old_prop or {},
                        path,
                        auth_context,
                    )
                    if result is None:
                        self.response.set_status(403)
                        return
            if myself and myself.property:
                myself.property[name] = None
            # The encoded ``""`` (4.0): a raw one was dropped, so a REST
            # delete reached no subscription on the name itself.
            with after_write(
                "diff registration after a write", getattr(myself, "id", None)
            ):
                myself.register_diffs(
                    target="properties",
                    subtarget=name,
                    blob=json.dumps(""),
                    **previous_kw(
                        myself.previous_for_resource_subscribers(
                            "properties", name, lambda: old_prop
                        )
                    ),
                )
            self.response.set_status(204)
            return
        orig = myself.property[name] if myself and myself.property else None
        old = orig
        # Read as every other path reads it (a byte-order mark, UTF-16 text);
        # a value with no parts has nothing to delete under it.
        orig = _parsed(orig) if orig else {}
        if not isinstance(orig, dict):
            self.response.set_status(404)
            return
        if not delete_dict(orig, path[1:]):
            self.response.set_status(404)
            return
        # Execute property delete hook if available
        if self.hooks:
            actor_interface = self._get_actor_interface(myself)
            if actor_interface and path:
                property_name = path[0] if path else "*"
                auth_context = self._create_auth_context(check, "delete")
                result = self._run_hooks(
                    property_name,
                    "delete",
                    actor_interface,
                    old or {},
                    path,
                    auth_context,
                )
                if result is None:
                    self.response.set_status(403)
                    return
        res = json.dumps(orig)
        if myself and myself.property:
            myself.property[name] = res
        with after_write(
            "diff registration after a write", getattr(myself, "id", None)
        ):
            myself.register_diffs(
                target="properties",
                subtarget=name,
                resource=resource,
                blob=_resource_blob(orig, path, ""),
                whole=res,
            )
        self.response.set_status(204)


class PropertyMetadataHandler(_PropertyHandlerBase):
    """Handler for list property metadata operations.

    Handles PUT /{actor_id}/properties/{name}/metadata
    for updating list property description and explanation fields.
    """

    @_hook_denials_are_403
    def get(self, actor_id: str, name: str):
        """Get list property metadata (description, explanation)."""
        auth_result = self.authenticate_actor(actor_id, "properties", subpath=name)
        if not auth_result.success:
            return
        myself = auth_result.actor
        check = auth_result.auth_obj

        # Check read permission
        if not self._check_property_permission(actor_id, check, name, "read"):
            self._forbid()
            return

        # Verify this is a list property
        if not (
            myself
            and hasattr(myself, "property_lists")
            and myself.property_lists is not None
            and myself.property_lists.exists(name)
        ):
            if self.response:
                self.response.set_status(
                    404, "Property not found or not a list property"
                )
            return

        # Get metadata
        list_prop = getattr(myself.property_lists, name)
        metadata = {
            "name": name,
            "_list": True,
            # Advisory under v2 (count_hint) -- see ListProperty's class
            # docstring for the drift bound.
            "count": list_prop.get_metadata()["length"],
            "description": list_prop.get_description(),
            "explanation": list_prop.get_explanation(),
        }

        if self.response:
            self.response.write(json.dumps(metadata))
            self.response.headers["Content-Type"] = "application/json"
            self.response.set_status(200)

    @_hook_denials_are_403
    def put(self, actor_id: str, name: str):
        """Update list property metadata (description, explanation)."""
        auth_result = self.authenticate_actor(actor_id, "properties", subpath=name)
        if not auth_result.success:
            return
        myself = auth_result.actor
        check = auth_result.auth_obj

        # Check write permission
        if not self._check_property_permission(actor_id, check, name, "write"):
            self._forbid()
            return

        # Verify this is a list property
        if not (
            myself
            and hasattr(myself, "property_lists")
            and myself.property_lists is not None
            and myself.property_lists.exists(name)
        ):
            if self.response:
                self.response.set_status(
                    404, "Property not found or not a list property"
                )
            return

        # Parse request body
        try:
            body = self.request.body
            if isinstance(body, bytes):
                body = body.decode("utf-8", "ignore")
            params = json.loads(body or "{}")
        except (TypeError, ValueError, KeyError, RecursionError):
            if self.response:
                self.response.set_status(400, "Invalid JSON body")
            return
        if not isinstance(params, dict):
            if self.response:
                self.response.set_status(400, "The body must be a JSON object")
            return

        # Validate that at least one field is provided
        if "description" not in params and "explanation" not in params:
            if self.response:
                self.response.set_status(
                    400, "Request must include 'description' and/or 'explanation'"
                )
            return

        # Update metadata
        list_prop = getattr(myself.property_lists, name)
        fields: dict[str, Any] = {
            key: params[key] for key in ("description", "explanation") if key in params
        }
        stored: dict[str, str] = {key: str(value) for key, value in fields.items()}
        if self.hooks:
            actor_interface = self._get_actor_interface(myself)
            if actor_interface:
                answer = hooked_metadata(
                    self.hooks,
                    actor_interface,
                    name,
                    fields,
                    self._create_auth_context(check, "write"),
                )
                if answer is None:
                    if self.response:
                        self.response.set_status(400, "Metadata rejected by hooks")
                    return
                stored = answer

        try:
            if "description" in stored:
                list_prop.set_description(stored["description"])
            if "explanation" in stored:
                list_prop.set_explanation(stored["explanation"])
        except ListMetadataContentionError as e:
            self._respond_list_metadata_contended(e)
            return

        # A metadata diff: the receiver keeps its own items.
        register_list_diff(
            myself, self.config, name, "metadata", length=list_length_hint(list_prop)
        )

        if self.response:
            self.response.set_status(204)

    def _respond_list_metadata_contended(self, error: Exception) -> None:
        """Write the structured 503 response for a ListMetadataContentionError."""
        _write_list_metadata_contention_response(self.response, error)


class PropertyListItemsHandler(_PropertyHandlerBase):
    """Handler for list property items operations.

    Handles GET/POST /{actor_id}/properties/{name}/items
    for reading all items and adding/updating/deleting items in list properties.
    """

    def _respond_list_corrupted(self, name: str, error: Exception) -> None:
        """Write the structured 409 response for a ListCorruptionError."""
        _write_list_corrupted_response(self.response, name, error)

    def _respond_list_metadata_contended(self, error: Exception) -> None:
        """Write the structured 503 response for a ListMetadataContentionError."""
        _write_list_metadata_contention_response(self.response, error)

    def _respond_list_item_too_large(
        self, name: str, error: ListItemTooLargeError
    ) -> None:
        """Write the structured 413 response for a ListItemTooLargeError."""
        _write_list_item_too_large_response(self.response, name, error)

    @_hook_denials_are_403
    def get(self, actor_id: str, name: str):
        """Get all items from a list property.

        Response shape: ``{"items": [{"index": i, "item": ...}], "count": n}``
        -- storage indices on both this response and the ``item_index``
        accepted by ``update``/``delete`` below, so the two are always
        consistent with each other. This is an implementation extension,
        not part of the ActingWeb spec (which addresses items by path
        index, e.g. ``/properties/{name}/{index}``).
        """
        auth_result = self.authenticate_actor(actor_id, "properties", subpath=name)
        if not auth_result.success:
            return
        myself = auth_result.actor
        check = auth_result.auth_obj

        # Check read permission
        if not self._check_property_permission(actor_id, check, name, "read"):
            self._forbid()
            return

        # Verify this is a list property
        if not (
            myself
            and hasattr(myself, "property_lists")
            and myself.property_lists is not None
            and myself.property_lists.exists(name)
        ):
            if self.response:
                self.response.set_status(
                    404, "Property not found or not a list property"
                )
            return

        # Get all items
        list_prop = getattr(myself.property_lists, name)
        try:
            indexed = list_prop.to_indexed_list()
        except ListItemNewerFormatError as e:
            _write_list_newer_format_response(self.response, name, e)
            return
        except ListCorruptionError as e:
            self._respond_list_corrupted(name, e)
            return

        # The whole-list get hook, as the path form asks it (4.0). Its
        # answer is what is served, each item with the storage index of the
        # item it shows (``_storage_indices``), or None for a made-up one.
        if self.hooks:
            actor_interface = self._get_actor_interface(myself)
            if actor_interface:
                shown = hooked_list_read(
                    self.hooks,
                    actor_interface,
                    name,
                    [item for _, item in indexed],
                    self._create_auth_context(check, "read"),
                )
                if shown is None:
                    if self.response:
                        self.response.set_status(404)
                    return
                indexed = _storage_indices(indexed, shown)

        if self.response:
            self.response.write(
                json.dumps(
                    {
                        "items": [{"index": i, "item": item} for i, item in indexed],
                        "count": len(indexed),
                    }
                )
            )
            self.response.headers["Content-Type"] = "application/json"
            self.response.set_status(200)

    @_hook_denials_are_403
    def post(self, actor_id: str, name: str):
        """Add, update, or delete items in a list property.

        Expects a JSON object with:
        - action: "add", "update", or "delete"
        - item_value: The value to add or update to (for add/update)
        - item_index: The index to update or delete (for update/delete)

        The property hook runs as on the path forms (4.0): ``put`` with the
        item and ``[name, str(index)]`` for an add (the index it will
        likely land at) or an update, its refusal a 400 with nothing
        stored; ``delete`` with the item, its refusal a 403. A delete asks
        for the ``delete`` grant, as ``DELETE /properties/<list>/<n>`` does.
        """
        auth_result = self.authenticate_actor(actor_id, "properties", subpath=name)
        if not auth_result.success:
            return
        myself = auth_result.actor
        check = auth_result.auth_obj

        # Parse request body. A caller that may neither write nor delete on
        # the list is 403 whatever it sent (verification N2: the body was
        # judged first, so an ungranted caller got 400 for a bad one).
        problem: str | None = None
        params: Any = None
        try:
            body = self.request.body
            if isinstance(body, bytes):
                body = body.decode("utf-8", "ignore")
            params = json.loads(body or "{}")
        except (TypeError, ValueError, KeyError, RecursionError):
            problem = "Invalid JSON body"
        if problem is None and not isinstance(params, dict):
            problem = "The body must be a JSON object"
        if problem is not None:
            if not (
                self._check_property_permission(actor_id, check, name, "write")
                or self._check_property_permission(actor_id, check, name, "delete")
            ):
                self._forbid()
                return
            if self.response:
                self.response.set_status(400, problem)
            return

        action = params.get("action")
        operation = "delete" if action == "delete" else "write"
        if not self._check_property_permission(actor_id, check, name, operation):
            self._forbid()
            return

        # Verify this is a list property
        if not (
            myself
            and hasattr(myself, "property_lists")
            and myself.property_lists is not None
            and myself.property_lists.exists(name)
        ):
            if self.response:
                self.response.set_status(
                    404, "Property not found or not a list property"
                )
            return

        if not action:
            if self.response:
                self.response.set_status(400, "Missing 'action' parameter")
            return

        list_prop = getattr(myself.property_lists, name)
        actor_interface = self._get_actor_interface(myself) if self.hooks else None
        auth_context = (
            self._create_auth_context(check, operation) if actor_interface else None
        )

        try:
            if action == "add":
                item_value = params.get("item_value")
                if item_value is None:
                    if self.response:
                        self.response.set_status(400, "Missing 'item_value' parameter")
                    return
                if actor_interface:
                    item_value = hooked_item(
                        self.hooks,
                        actor_interface,
                        name,
                        item_value,
                        # Advisory: the metadata's length, not a whole-list
                        # count (verification N5).
                        list_length_hint(list_prop),
                        auth_context,
                    )
                    if item_value is None:
                        if self.response:
                            self.response.set_status(400, "Item rejected by hooks")
                        return

                new_index = list_prop.append_indexed(item_value)
                if new_index is None:
                    # Stored, but its index could not be read: a resync of
                    # the list in place of a diff without a position, as the
                    # path form's append does.
                    try:
                        myself.request_resync("properties", name)
                    except DbError as e:  # folds DbError: the item is stored; a 503 would invite a duplicate retry
                        logger.error(
                            f"Resync of list {name!r} after an append faulted; "
                            f"its subscribers may be stale until the next change: {e}"
                        )
                    if self.response:
                        self.response.write(json.dumps({"success": True}))
                        self.response.headers["Content-Type"] = "application/json"
                        self.response.set_status(201)
                    return

                register_list_diff(
                    myself,
                    self.config,
                    name,
                    "append",
                    item=item_value,
                    index=new_index,
                    length=new_index + 1,
                )

                if self.response:
                    self.response.write(
                        json.dumps({"success": True, "index": new_index})
                    )
                    self.response.headers["Content-Type"] = "application/json"
                    self.response.set_status(201)

            elif action == "update":
                if params.get("item_index") is None:
                    if self.response:
                        self.response.set_status(400, "Missing 'item_index' parameter")
                    return
                item_value = params.get("item_value")
                if item_value is None:
                    if self.response:
                        self.response.set_status(400, "Missing 'item_value' parameter")
                    return
                index = body_index(params.get("item_index"))
                if index is None:
                    if self.response:
                        self.response.set_status(400, "Invalid 'item_index' value")
                    return

                # The bounds first, on both formats, so a hook never sees
                # an index that is not an item. Under v2 one handle read
                # serves the bounds and the conditional write.
                update_fields: dict[str, Any] = {}
                try:
                    pairs = (
                        list_prop.items_with_handles(resolve=False)
                        if list_prop.storage_format() == 2
                        else None
                    )
                    length = len(pairs) if pairs is not None else len(list_prop)
                    if index >= length:
                        if self.response:
                            self.response.set_status(400, f"Index {index} out of range")
                        return
                    if actor_interface:
                        item_value = hooked_item(
                            self.hooks,
                            actor_interface,
                            name,
                            item_value,
                            index,
                            auth_context,
                        )
                        if item_value is None:
                            if self.response:
                                self.response.set_status(400, "Item rejected by hooks")
                            return
                    if pairs is not None:
                        handle = pairs[index][0]
                        update_fields = {
                            "length": length,
                            **handle_old_item_fields(list_prop, handle),
                        }
                        if not list_prop.update_by_handle(handle, item_value):
                            self._respond_list_metadata_contended(
                                RuntimeError(
                                    f"list '{name}' item at index {index} was "
                                    f"concurrently modified"
                                )
                            )
                            return
                    else:
                        list_prop[index] = item_value
                        update_fields = {"length": list_length_hint(list_prop)}
                except ListItemNewerFormatError as e:
                    _write_list_newer_format_response(self.response, name, e)
                    return
                except ListItemSpanError as e:
                    # A ListCorruptionError, so an IndexError too: caught
                    # here, ahead of the out-of-range arm, so a broken span
                    # answers 409 with its remedy, not 400.
                    self._respond_list_corrupted(name, e)
                    return
                except IndexError:
                    if self.response:
                        self.response.set_status(400, f"Index {index} out of range")
                    return

                register_list_diff(
                    myself,
                    self.config,
                    name,
                    "update",
                    item=item_value,
                    index=index,
                    **update_fields,
                )

                if self.response:
                    self.response.set_status(204)

            elif action == "delete":
                if params.get("item_index") is None:
                    if self.response:
                        self.response.set_status(400, "Missing 'item_index' parameter")
                    return
                index = body_index(params.get("item_index"))
                if index is None:
                    if self.response:
                        self.response.set_status(400, "Invalid 'item_index' value")
                    return

                approve: Callable[[Any], bool] | None = None
                if actor_interface:
                    hooks = self.hooks
                    delete_index = index

                    def run_delete_hook(item: Any) -> bool:
                        return hooked_item_delete(
                            hooks,
                            actor_interface,
                            name,
                            item,
                            delete_index,
                            auth_context,
                        )

                    approve = run_delete_hook

                # Announced as ``delete`` by index, with the item
                # (``old_item``) when it was read: the receiver deletes the one
                # equal item, or the one at the index among equal ones, so
                # duplicates do not take the wrong row. The same helper serves
                # ``DELETE /properties/<list>/<n>`` (4.0).
                try:
                    delete_fields = delete_list_item(list_prop, index, approve)
                except _DeleteRefused:
                    if self.response:
                        self.response.set_status(403, "Delete rejected by hooks")
                    return
                except _ConcurrentlyModified as e:
                    self._respond_list_metadata_contended(RuntimeError(str(e)))
                    return
                except ListItemNewerFormatError as e:
                    _write_list_newer_format_response(self.response, name, e)
                    return
                except ListItemSpanError as e:
                    # A ListCorruptionError, so an IndexError too: caught
                    # here, so a broken span answers 409 with its remedy,
                    # not 400.
                    self._respond_list_corrupted(name, e)
                    return
                if delete_fields is None:
                    if self.response:
                        self.response.set_status(400, f"Index {index} out of range")
                    return

                register_list_diff(myself, self.config, name, "delete", **delete_fields)

                if self.response:
                    self.response.set_status(204)

            else:
                if self.response:
                    self.response.set_status(400, f"Unknown action: {action}")
                return

        except _HookDenied:
            # The hook's own permission check: a 403 (the decorator), never
            # the catch-all's 500.
            raise
        except ListItemNewerFormatError as e:
            _write_list_newer_format_response(self.response, name, e)
            return
        except ListCorruptionError as e:
            # Parity with /items GET and every other list-serving path: a
            # corrupted list is a structured 409 with a repair hint, never a
            # bare 500. The update/delete actions read item rows (the
            # handle read resolves spanned items) and catch a broken span
            # themselves; this is the arm for the rest.
            self._respond_list_corrupted(name, e)
            return
        except ListMetadataContentionError as e:
            self._respond_list_metadata_contended(e)
            return
        except ListItemTooLargeError as e:
            self._respond_list_item_too_large(name, e)
            return
        except DbError:
            raise
        except Exception as e:
            logger.error(f"Error in list item operation '{action}' for '{name}': {e}")
            if self.response:
                self.response.set_status(500, "Error processing list item")
