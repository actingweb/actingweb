# mypy: disable-error-code="unreachable,unused-ignore"
import json
import logging
from collections.abc import Callable
from typing import Any

from actingweb.actor import previous_kw
from actingweb.db import get_property
from actingweb.handlers import base_handler
from actingweb.property_list import (
    ListCorruptionError,
    ListItemNewerFormatError,
    ListItemSpanError,
    ListItemTooLargeError,
    ListMetadataContentionError,
    handle_old_item_fields,
)

from ..auth import WRONG_CREDENTIALS
from ..db.exceptions import DbError, after_write
from ..trust import is_valid_peer_baseuri
from .properties import (
    _HookDenied,
    hooked_item,
    hooked_item_delete,
    hooked_metadata,
    list_length_hint,
    register_list_diff,
)

logger = logging.getLogger(__name__)


def _items(count: int) -> str:
    """``1 item``, ``3 items``: the item count of a list as the page shows it."""
    return f"{count} item" if count == 1 else f"{count} items"


# What the trust pages say after a redirect. The redirect carries a code;
# the page shows the text for a code it knows and nothing for any other, so
# nothing from a request is ever rendered (a link from another site cannot
# put text on the page or prefill the form).
TRUST_FORM_MESSAGES = {
    "peer_url_required": "Enter the peer's URL.",
    "relationship_too_long": "The relationship name must be 100 characters or less.",
    "trust_type_required": "Choose a trust type.",
    # One text for every peer-side cause (unreachable, not an actor,
    # refused): separate ones would let the form be used to probe hosts.
    "create_failed": (
        "The trust could not be created. Check that the URL is the peer "
        "actor's own address and that the peer can be reached, then try again."
    ),
    "server_error": (
        "Something went wrong on this server and the trust was not created. "
        "Try again; if it keeps happening, the server's log has the cause."
    ),
}
TRUST_LIST_NOTICES = {
    "trust_repaired": (
        "A trust with that peer already existed. It was paired again with a "
        "new secret; nothing else was changed."
    ),
    "trust_exists": (
        "A trust with that peer already exists with another relationship; "
        "nothing was changed. Delete it first to pair with a new one."
    ),
}


def _same_peer_url(left: str, right: str) -> bool:
    """Whether two base URIs name one peer address: scheme and host compared
    without case, a default port and a trailing slash ignored. A URL with a
    port that is not a number, with userinfo, a query or a fragment (an
    empty one too), or that ``is_valid_peer_baseuri`` refuses, names no peer
    address and matches nothing."""
    from urllib.parse import urlsplit

    def key(url: str) -> tuple[str, str, int | None, str] | None:
        # What the library accepts as a peer's base URI, and nothing else:
        # no whitespace or control characters, no userinfo, and no query or
        # fragment, an empty one included.
        if not is_valid_peer_baseuri(url) or "?" in url or "#" in url:
            return None
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        try:
            port = parts.port
        except ValueError:
            return None
        if not parts.hostname or "@" in parts.netloc:
            return None
        if port == {"http": 80, "https": 443}.get(scheme):
            port = None
        return scheme, parts.hostname.lower(), port, parts.path.rstrip("/")

    left_key = key(left)
    return left_key is not None and left_key == key(right)


def trust_status_label(row: dict[str, Any], actor_id: str | None) -> str | None:
    """What a trust row's two sides have done, for the trust list, or None
    for a row whose peer has no side of its own (an OAuth2 client's row:
    the list keeps its approved and verified badges)."""
    from ..actor import _has_peer_endpoint  # pyright: ignore[reportPrivateUsage]
    from ..trust import as_flag

    if not _has_peer_endpoint(row, actor_id):
        return None
    approved = bool(as_flag(row.get("approved")))
    peer_approved = bool(as_flag(row.get("peer_approved")))
    verified = bool(as_flag(row.get("verified")))
    if approved:
        # Active only when the peer both approved and verified this actor.
        return "Active" if peer_approved and verified else "Waiting for peer"
    if not verified:
        # Anyone can send a request under this id; it cannot be approved.
        return "Unverified"
    return "Awaiting your approval" if peer_approved else "Awaiting both"


WRONG_CREDENTIALS_TEXT = (
    "Invalid username or password.\n\n"
    "Your browser keeps the credentials it sent and will not ask again: "
    "close the browser (or open a private window) and open this page again "
    "to sign in with the creator and passphrase.\n"
)
"""The body of the web UI's 403 for refused Basic credentials (4.0): the
browser shows it instead of a bare error page and will not prompt again."""


class WwwHandler(base_handler.BaseHandler):
    def require_authenticated_actor(
        self, actor_id: str, path: str, method: str = "GET", subpath: str = ""
    ) -> Any | None:
        """As the base handler's; a 403 for a wrong creator or passphrase
        gets a body that says how to retry (4.0), since a browser keeps the
        refused credentials and shows a bare error page on every reload.
        Only that refusal: another 403 (an actor with no passphrase, say)
        is not helped by retrying."""
        auth_result = self._authenticate_internal(actor_id, path, subpath)
        if not auth_result.success:
            auth_obj = auth_result.auth_obj
            response = self.response
            if (
                auth_obj is not None
                and auth_obj.response["code"] == 403
                and auth_obj.response["text"] == WRONG_CREDENTIALS
                and response is not None
                and response.status_code == 403
                and not response.body
            ):
                response.headers["Content-Type"] = "text/plain; charset=utf-8"
                response.write(WRONG_CREDENTIALS_TEXT)
            return None
        if not auth_result.authorize(method.upper(), path, subpath):
            return None
        return auth_result.actor

    def _list_action_error(self, status: int, message: str) -> None:
        """Answer a list item action with ``status`` and the reason on a
        small HTML page (phone-width viewport, a link back to the list), so
        a browser shows why instead of a blank page. The reason is escaped
        and never carries item content."""
        import html

        back = getattr(self, "_list_back", None)
        # "Your text is kept" only where the form had text: add and update.
        typed = self.request.get("action") in ("add", "update")
        link = (
            f'<p><a href="{html.escape(back)}" '
            'onclick="if (history.length > 1) { history.back(); return false; }">'
            f"Back</a>{' (your text is kept)' if typed else ''} or "
            f'<a href="{html.escape(back)}">go to the list</a></p>'
            if back
            else ""
        )
        self.response.set_status(status, message)
        self.response.headers["Content-Type"] = "text/html; charset=utf-8"
        self.response.write(
            '<!doctype html><html><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{status}</title><style>body{{font-family:system-ui,sans-serif;"
            "max-width:40rem;margin:2rem auto;padding:0 1rem;line-height:1.5}"
            f"</style></head><body><p>{html.escape(message)}</p>"
            f"{link}</body></html>"
        )

    def _list_page_items(
        self, list_prop: Any
    ) -> tuple[list[Any], list[dict[str, Any]], dict[str, Any] | None]:
        """The list page's items: ``(list_items, list_entries, edit_entry)``.

        A v2 list is read heads only (``resolve=False``): a spanned item's
        bodies are never read for the listing, and its slot in
        ``list_items`` holds ``UNRESOLVED``. Each entry carries the item's
        index, rank, a digest of its raw value (the forms post both, so a
        stale page cannot act on a different item), its size, whether it
        spans, and its JSON with key order and non-ASCII kept (``None`` for
        a spanned item). ``?edit=<rank>`` loads that one item fresh, whole,
        as ``edit_entry``. A v1 list is read as before, with positional
        entries (no rank).
        """
        from actingweb.property_list import UNRESOLVED
        from actingweb.property_list_span import encoded_size, value_digest

        def as_json(item: Any) -> str:
            return json.dumps(item, ensure_ascii=False)

        if list_prop.storage_format() != 2:
            items = list_prop.to_list()
            v1_entries = [
                {
                    "index": i,
                    "rank": None,
                    # A v1 item is addressed by position; the digest of its
                    # JSON lets an action refuse when the position now holds
                    # a different item.
                    "digest": value_digest(json.dumps(item)),
                    "spanned": False,
                    "bytes": encoded_size(json.dumps(item)),
                    "json": as_json(item),
                    "text": item if isinstance(item, str) else None,
                }
                for i, item in enumerate(items)
            ]
            # A v1 list has no ranks: an item is edited by its position,
            # which is what a v1 list's identity is.
            v1_edit: dict[str, Any] | None = None
            edit_index = self.request.get("edit_index")
            if (
                edit_index.isascii()
                and edit_index.isdigit()
                and int(edit_index) < len(v1_entries)
            ):
                v1_edit = dict(v1_entries[int(edit_index)])
            return items, v1_entries, v1_edit
        pairs = list_prop.items_with_handles(resolve=False)
        items = [item for _, item in pairs]
        entries = []
        edit_rank = self.request.get("edit") or None
        edit_entry: dict[str, Any] | None = None
        for i, (handle, item) in enumerate(pairs):
            unresolved = item is UNRESOLVED
            entry = {
                "index": i,
                "rank": handle.rank,
                "digest": value_digest(handle.raw_value),
                "spanned": handle.spanned,
                "bytes": handle.bytes
                if handle.spanned and handle.bytes is not None
                else encoded_size(json.dumps(item))
                if not unresolved
                else None,
                "json": None if unresolved else as_json(item),
                # A string item previews as its text, as its edit form shows it.
                "text": item if isinstance(item, str) else None,
            }
            entries.append(entry)
            if edit_rank is not None and handle.rank == edit_rank:
                fresh, full = list_prop.item_at(handle)
                edit_entry = {
                    **entry,
                    "digest": value_digest(fresh.raw_value),
                    "json": as_json(full),
                    # A string item is edited as its text, not as quoted
                    # JSON (the add form takes plain text too).
                    "text": full if isinstance(full, str) else None,
                }
        return items, entries, edit_entry

    def _list_is_read_only(
        self, myself: Any, prop_name: str, value: Any = None
    ) -> bool:
        """The read-only rule for a property page and its write actions: a
        put hook that rejects the property (probed with its current value,
        or ``{}``) makes it read-only. One rule for the page and the
        actions, so they cannot disagree."""
        if not self.hooks:
            return False
        actor_interface = self._get_actor_interface(myself)
        if not actor_interface:
            return False
        return (
            self.hooks.execute_property_hooks(
                prop_name, "put", actor_interface, value or {}, [prop_name]
            )
            is None
        )

    def _trust_uri(self, actor_id: str, relationship: str, peerid: str) -> str:
        """The trust row's URL, with the relationship and peer id quoted as
        path segments: a stored id from before 4.0 may hold characters
        (``/``, ``?``) that would point the link somewhere else. Empty for
        an id that is only dots."""
        from urllib.parse import quote

        # A segment that is all dots is resolved away by the browser, quoted
        # or not ("%2E" counts as "."): such a row gets no link at all.
        if str(relationship).strip(".") == "" or str(peerid).strip(".") == "":
            return ""
        return (
            f"{self.config.root}{actor_id}/trust/"
            f"{quote(str(relationship), safe='')}/{quote(str(peerid), safe=':@')}"
        )

    def _v1_item_changed(self, list_prop: Any, index: int) -> bool:
        """For a v1 list action that posted ``item_digest``: True when the
        item at ``index`` is no longer the one the page showed (a v1 list
        has no ranks; the digest is its stale-page guard), including when the
        position is now past the end. Best effort: the check and the write
        are two steps, and without ``item_digest`` there is no check."""
        from actingweb.property_list_span import value_digest

        digest = self.request.get("item_digest") or None
        if digest is None:
            return False
        try:
            current = list_prop[index]
        except IndexError:
            # The page showed an item at this position; it is gone now.
            return True
        return value_digest(json.dumps(current)) != digest

    def _list_target(self, list_prop: Any, index: int | None) -> tuple[Any, str | None]:
        """The handle a v2 item action writes through, and an error to
        answer instead. With ``item_rank`` (and ``item_digest``) posted, the
        item is the one the page showed: missing or changed since is a 409,
        never a different item at the same position. Without them, the
        position as before."""
        from actingweb.property_list_span import value_digest

        rank = self.request.get("item_rank") or None
        digest = self.request.get("item_digest") or None
        pairs = list_prop.items_with_handles(resolve=False)
        # The position the handle was found at, for the diff (a rank-addressed
        # action names no index).
        self._target_position: int | None = None
        # The item count the handle was read with: the diff's exact length.
        self._target_length = len(pairs)
        if rank is not None:
            for position, (handle, _) in enumerate(pairs):
                if handle.rank == rank:
                    if digest is not None and value_digest(handle.raw_value) != digest:
                        return None, "changed"
                    self._target_position = position
                    self._target_item = pairs[position][1]
                    return handle, None
            return None, "changed"
        if index is None or index < 0 or index >= len(pairs):
            return None, "range"
        self._target_position = index
        self._target_item = pairs[index][1]
        return pairs[index][0], None

    def _target_value(self, list_prop: Any, handle: Any) -> Any:
        """The item ``_list_target`` found, its body read when it spans."""
        from actingweb.list_core import UNRESOLVED

        item = getattr(self, "_target_item", UNRESOLVED)
        if item is UNRESOLVED:
            return list_prop.item_at(handle)[1]
        return item

    def _item_hook(self, myself: Any, prop_name: str, value: Any, position: int) -> Any:
        """The ``put`` hook for a web UI item write (4.0), with the real
        value and ``[name, str(position)]``: the value to store, or None
        when the application refused it. Runs after the read-only probe."""
        if not self.hooks:
            return value
        actor_interface = self._get_actor_interface(myself)
        if not actor_interface:
            return value
        return hooked_item(self.hooks, actor_interface, prop_name, value, position)

    def _delete_hook(
        self, myself: Any, prop_name: str, item: Callable[[], Any], position: int
    ) -> bool:
        """The ``delete`` hook for a web UI item delete (4.0), given the item."""
        if not self.hooks:
            return True
        actor_interface = self._get_actor_interface(myself)
        if not actor_interface:
            return True
        return hooked_item_delete(
            self.hooks, actor_interface, prop_name, item(), position
        )

    def _get_consistent_urls(self, actor_id: str) -> dict[str, str]:
        """
        Get consistent URL variables for templates using config.root.
        Returns a dictionary with standardized URL paths that work across all pages.

        The config.fqdn may contain a base path like "demo.actingweb.io/base",
        and config.root is constructed as proto + fqdn + "/".

        Returns:
            Dict containing:
            - 'actor_root': Actor root path like /base/actor_id (no trailing slash)
            - 'actor_www': Actor www path like /base/actor_id/www (no trailing slash)
            - 'url': Backwards compatible URL (typically actor_www)

        Raises:
            RuntimeError: If calculated base path doesn't match config.root
        """
        if not self.config or not hasattr(self.config, "root") or not self.config.root:
            raise RuntimeError("Config object with root property is required")

        # Extract base path from config.root
        # config.root format: "https://demo.actingweb.io/base/"
        from urllib.parse import urlparse

        parsed_root = urlparse(self.config.root)
        base_path = parsed_root.path.rstrip("/")  # Remove trailing slash: "/base" or ""

        # Validate against current request URL if available for debugging
        if hasattr(self.request, "url") and self.request.url:
            try:
                parsed_request = urlparse(self.request.url)
                request_parts = parsed_request.path.strip("/").split("/")

                # Find actor_id in request path to validate base path
                if actor_id in request_parts:
                    actor_index = request_parts.index(actor_id)
                    detected_base_parts = request_parts[:actor_index]
                    detected_base = (
                        "/" + "/".join(detected_base_parts)
                        if detected_base_parts
                        else ""
                    )

                    # Validate that detected base matches config
                    if detected_base != base_path:
                        logger.error(
                            f"Base path mismatch: config.root indicates '{base_path}' but request URL indicates '{detected_base}'. "
                            f"Config.fqdn='{self.config.fqdn}', config.root='{self.config.root}', request.url='{self.request.url}'"
                        )
                        raise RuntimeError(
                            f"Base path mismatch: config.fqdn '{self.config.fqdn}' should match request path. "
                            f"Expected base '{base_path}' but detected '{detected_base}'"
                        )

                    logger.debug(
                        f"Base path validation successful: '{base_path}' matches request URL"
                    )
            except (ValueError, IndexError, AttributeError) as e:
                logger.debug(f"Could not validate base path from request URL: {e}")

        # Build URLs using config-derived base path
        actor_root = f"{base_path}/{actor_id}" if base_path else f"/{actor_id}"

        return {
            "actor_root": actor_root,
            "actor_www": f"{actor_root}/www",
            "url": f"{actor_root}/www",  # Backwards compatible - points to www
        }

    def get(self, actor_id: str, path: str) -> None:
        myself = self.require_authenticated_actor(actor_id, "www", "GET", path)
        if not myself:
            return
        if not self.config.ui:
            if self.response:
                self.response.set_status(404, "Web interface is not enabled")
            return

        if not path or path == "":
            # Use consistent URL calculation
            urls = self._get_consistent_urls(actor_id)

            self.response.template_values = {
                "url": urls["url"],
                "actor_root": urls["actor_root"],
                "actor_www": urls["actor_www"],
                "id": actor_id,
                "creator": myself.creator,
                "passphrase": myself.passphrase,
            }
            return

        if path == "init":
            # Use consistent URL calculation
            urls = self._get_consistent_urls(actor_id)

            self.response.template_values = {
                "id": myself.id,
                "url": urls["url"],
                "actor_root": urls["actor_root"],
                "actor_www": urls["actor_www"],
            }
            return
        if path == "properties":
            properties = myself.get_properties()

            # Note: List properties are now automatically filtered out at the database level
            # using the "list:" prefix, so no manual filtering needed here

            # Execute property hooks for each individual property to filter hidden ones
            # and determine which are read-only (protected from editing)
            read_only_properties = set()
            list_properties = set()  # Track which properties are lists

            if self.hooks and properties:
                actor_interface = self._get_actor_interface(myself)
                if actor_interface:
                    filtered_properties = {}
                    for prop_name, prop_value in properties.items():
                        # Check GET access
                        hook_result = self.hooks.execute_property_hooks(
                            prop_name, "get", actor_interface, prop_value, [prop_name]
                        )
                        if hook_result is not None:
                            # Property is visible, now check if it's read-only
                            filtered_properties[prop_name] = hook_result

                            # Test if property allows PUT operations (editing)
                            put_test = self.hooks.execute_property_hooks(
                                prop_name,
                                "put",
                                actor_interface,
                                prop_value,
                                [prop_name],
                            )
                            if put_test is None:
                                # PUT operation is blocked, so this property is read-only
                                read_only_properties.add(prop_name)
                    properties = filtered_properties

            # Check for list properties and prepare special display values
            display_properties = {}
            all_properties = properties.copy() if properties else {}

            # Discover standalone list properties using the proper interface.
            # list_all_with_rows() pays for exactly one whole-partition dump
            # -- the same one list_all() alone already paid for and
            # discarded -- and the rows below serve every list's length
            # from that dump instead of a whole-list Query + an exists()
            # GetItem per list property.
            list_names: list[str] = []
            list_rows: dict[str, str] = {}
            if (
                myself
                and hasattr(myself, "property_lists")
                and myself.property_lists is not None
            ):
                list_names, list_rows = myself.property_lists.list_all_with_rows()
                logger.debug(f"Found list properties: {list_names}")
                for list_name in list_names:
                    if list_name not in all_properties:
                        # This is a standalone list property
                        all_properties[list_name] = None  # Placeholder value

            list_name_set = set(list_names)

            # Process all properties (regular + list)
            for prop_name, prop_value in all_properties.items():
                if prop_name in list_name_set:
                    # This is a list property
                    list_properties.add(prop_name)
                    try:
                        list_prop = getattr(myself.property_lists, prop_name)
                        list_prop.prime_from_rows(list_rows)
                        list_length = len(list_prop)
                        display_properties[prop_name] = (
                            f"[List with {_items(list_length)}]"
                        )
                    except DbError:
                        raise
                    except Exception as e:
                        logger.error(
                            f"Error getting length for list property '{prop_name}': {e}"
                        )
                        display_properties[prop_name] = "[List property]"
                else:
                    # Regular property - use original value
                    display_properties[prop_name] = prop_value

            # Debug logging
            final_properties = (
                display_properties if display_properties else (properties or {})
            )
            logger.debug(
                f"Template values - properties: {list(final_properties.keys())}"
            )
            logger.debug(f"Template values - list_properties: {list(list_properties)}")

            # Use consistent URL calculation
            urls = self._get_consistent_urls(actor_id)

            self.response.template_values = {
                "id": myself.id,
                "properties": final_properties,
                "read_only_properties": read_only_properties,
                "list_properties": list_properties,
                "url": urls["url"],
                "actor_root": urls["actor_root"],
                "actor_www": urls["actor_www"],
            }
            return
        elif "properties/" in path and "/items" in path:
            # Handle list item management routes like /properties/notes/items
            path_parts = path.split("/")
            if len(path_parts) >= 3 and path_parts[2] == "items":
                prop_name = path_parts[1]
                # This is handled in the POST method
                self.response.set_status(405, "Method not allowed for list items")
                return
            # Fall through to regular property handling
        elif "properties/" in path:
            prop_name = path.split("/")[1]
            lookup = (
                myself.property[prop_name] if prop_name and myself.property else None
            )
            method_override = (
                self.request.params.get("_method", None)
                if self.request.params
                else None
            )
            if method_override and self._refuse_cross_site_override():
                # A link or image on another site must not delete or change
                # anything: SameSite=Lax cookies ride along on a top-level
                # GET, and cached basic-auth credentials on any request.
                return
            if method_override and method_override.upper() == "DELETE":
                # Execute property delete hook first to check if deletion is allowed
                if self.hooks:
                    actor_interface = self._get_actor_interface(myself)
                    if actor_interface:
                        # A list's delete hook is given its items, as the
                        # path form gives them (4.0; it was given ``{}``).
                        doomed: Any = lookup or {}
                        if (
                            not lookup
                            and myself
                            and getattr(myself, "property_lists", None) is not None
                            and myself.property_lists.exists(prop_name)
                        ):
                            try:
                                doomed = getattr(
                                    myself.property_lists, prop_name
                                ).to_list()
                            except ListItemNewerFormatError:
                                # As the path form answers a list it cannot
                                # read: the hook is never given a guess.
                                self.response.set_status(
                                    409,
                                    "This list holds data a later library "
                                    "version stored",
                                )
                                return
                            except ListCorruptionError as e:
                                self.response.set_status(409, str(e))
                                return
                        hook_result = self.hooks.execute_property_hooks(
                            prop_name,
                            "delete",
                            actor_interface,
                            doomed,
                            [prop_name],
                        )
                        if hook_result is None:
                            # Hook rejected the deletion - return 403 Forbidden
                            self.response.set_status(
                                403, "Property deletion not allowed"
                            )
                            return

                # Delete property if hooks allow it
                deleted = False

                # Check if this is a list property first
                if (
                    myself
                    and hasattr(myself, "property_lists")
                    and myself.property_lists is not None
                    and myself.property_lists.exists(prop_name)
                ):
                    # This is a list property - delete the entire list
                    try:
                        list_prop = getattr(myself.property_lists, prop_name)
                        list_prop.delete()  # Delete entire list including metadata

                        register_list_diff(
                            myself, self.config, prop_name, "delete_all", length=0
                        )
                        deleted = True
                    except DbError:
                        raise
                    except Exception as e:
                        logger.error(f"Error deleting list property '{prop_name}': {e}")
                        self.response.set_status(
                            500, f"Error deleting list property: {str(e)}"
                        )
                        return

                elif lookup and myself.property:
                    # This is a regular property
                    myself.property[prop_name] = None
                    # Register diff for subscription callbacks: the encoded
                    # ``""`` every writer sends for a delete (4.0)
                    with after_write(
                        "diff registration after a write", getattr(myself, "id", None)
                    ):
                        myself.register_diffs(
                            target="properties",
                            subtarget=prop_name,
                            blob=json.dumps(""),
                            **previous_kw(
                                myself.previous_for_resource_subscribers(
                                    "properties", prop_name, lambda: lookup
                                )
                            ),
                        )
                    deleted = True

                if deleted:
                    # Redirect back to properties page
                    self.response.set_status(302, "Found")
                    self.response.set_redirect(self._www_path(actor_id, "/properties"))
                    return
                else:
                    self.response.set_status(404, "Property not found")
                    return

            # Execute property hook for specific property
            if self.hooks:
                actor_interface = self._get_actor_interface(myself)
                if actor_interface:
                    prop_path = [prop_name] if prop_name else []
                    hook_result = self.hooks.execute_property_hooks(
                        prop_name or "*",
                        "get",
                        actor_interface,
                        lookup or {},
                        prop_path,
                    )
                    if hook_result is None:
                        # Hook indicates property should not be accessible (hidden)
                        self.response.set_status(404, "Property not found")
                        return
                    else:
                        lookup = hook_result
            # Use consistent URL calculation
            urls = self._get_consistent_urls(actor_id)

            # Check if this property is read-only (protected from editing)
            is_read_only = False
            is_list_property = False
            if self._list_is_read_only(myself, prop_name, lookup):
                is_read_only = True

            # Check if this is a list property and prepare appropriate display value
            display_value = lookup
            list_items = None
            list_entries: list[dict[str, Any]] = []
            list_error = ""
            edit_entry: dict[str, Any] | None = None
            list_description = ""
            list_explanation = ""

            # Check if this is a list property using the new interface
            if (
                myself
                and hasattr(myself, "property_lists")
                and myself.property_lists is not None
                and myself.property_lists.exists(prop_name)
            ):
                is_list_property = True
                logger.debug(f"Property '{prop_name}' detected as list property")
                try:
                    list_prop = getattr(myself.property_lists, prop_name)
                    list_items, list_entries, edit_entry = self._list_page_items(
                        list_prop
                    )
                    list_length = len(list_items)

                    # Get description and explanation
                    list_description = list_prop.get_description()
                    list_explanation = list_prop.get_explanation()

                    # For display, show summary
                    display_value = f"List with {_items(list_length)}"

                except ListItemNewerFormatError as e:
                    logger.warning(f"List '{prop_name}': {e}")
                    display_value = "[List property stored by a later library version]"
                    list_error = "This list holds data a later library version stored"
                    list_items = []
                except ListCorruptionError as e:
                    logger.error(f"List '{prop_name}' is corrupted: {e}")
                    display_value = (
                        "[List property is corrupted -- run "
                        "verify()/compact() to repair]"
                    )
                    list_error = str(e)
                    list_items = []
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error loading list items for '{prop_name}': {e}")
                    display_value = "[List property - error loading items]"
                    list_error = "The list's items could not be loaded"
                    list_items = []

            elif lookup is not None:
                try:
                    # Check if this property is an old-style distributed list by looking for metadata
                    if (
                        myself.property
                        and hasattr(myself.property, "_config")
                        and myself.property._config is not None
                    ):
                        db = get_property(myself.property._config)
                        meta = db.get(actor_id=myself.id, name=f"{prop_name}-meta")
                        if meta is not None:
                            # This is an old-style list property
                            is_list_property = True
                            try:
                                meta_data = json.loads(meta)
                                list_length = meta_data.get("length", 0)
                                created_at = meta_data.get("created_at", "Unknown")

                                # For list properties, show metadata instead of raw value
                                display_value = f"List with {_items(list_length)} (Created: {created_at}) - Legacy Format"
                            except (json.JSONDecodeError, TypeError):
                                display_value = "[List property - metadata error]"
                except DbError:
                    raise
                except Exception:
                    # If anything goes wrong, use original value
                    pass

            # Always populate template values; handle list vs. simple explicitly
            if is_list_property:
                logger.debug(
                    f"Template variables for {prop_name}: is_list_property=True, list_items_count={len(list_items) if list_items is not None else 0}"
                )
                self.response.template_values = {
                    "id": myself.id,
                    "property": prop_name,
                    "value": display_value or "",
                    "raw_value": lookup or "",
                    "qual": "a",
                    "url": urls["actor_www"],
                    "actor_root": urls["actor_root"],
                    "actor_www": urls["actor_www"],
                    "is_read_only": is_read_only,
                    "is_list_property": True,
                    "list_items": list_items or [],
                    "list_entries": list_entries,
                    "list_error": list_error,
                    "edit_entry": edit_entry,
                    "list_description": list_description,
                    "list_explanation": list_explanation,
                }
            elif lookup is not None:
                logger.debug(
                    f"Template variables for {prop_name}: is_list_property=False"
                )
                self.response.template_values = {
                    "id": myself.id,
                    "property": prop_name,
                    "value": display_value,
                    "raw_value": lookup,
                    "qual": "a",
                    "url": urls["actor_www"],
                    "actor_root": urls["actor_root"],
                    "actor_www": urls["actor_www"],
                    "is_read_only": is_read_only,
                    "is_list_property": False,
                    "list_items": [],
                    "list_description": "",
                    "list_explanation": "",
                }
            else:
                # Property not found
                self.response.template_values = {
                    "id": myself.id,
                    "property": prop_name,
                    "value": "",
                    "raw_value": "",
                    "qual": "n",
                    "url": urls["actor_www"],
                    "actor_root": urls["actor_root"],
                    "actor_www": urls["actor_www"],
                    "is_read_only": is_read_only,
                    "is_list_property": False,
                    "list_items": [],
                    "list_description": "",
                    "list_explanation": "",
                }
            return
        if path == "trust":
            relationships = myself.get_trust_relationships()
            if not relationships:
                relationships = []

            # Sort by last_connected_at (most recent first), fallback to created_at if no last connection
            def get_sort_key(trust):
                if isinstance(trust, dict):
                    # Try last_connected_at, then last_accessed, then created_at, then empty string
                    return (
                        trust.get("last_connected_at")
                        or trust.get("last_accessed")
                        or trust.get("created_at")
                        or ""
                    )
                else:
                    # Object-like access
                    return (
                        getattr(trust, "last_connected_at", None)
                        or getattr(trust, "last_accessed", None)
                        or getattr(trust, "created_at", None)
                        or ""
                    )

            # Sort in descending order (most recent first)
            relationships = sorted(relationships, key=get_sort_key, reverse=True)

            # Build approve URIs and check for custom permissions
            connection_metadata: list[dict[str, str | None]] = []
            for t in relationships:
                if isinstance(t, dict):
                    rel = t.get("relationship", "")
                    peerid = t.get("peerid", "")
                    t["approveuri"] = self._trust_uri(myself.id or "", rel, peerid)
                    # A link to the peer only for a plain http(s) base URL:
                    # the value came from the peer.
                    baseuri = t.get("baseuri") or ""
                    t["peer_link"] = baseuri if is_valid_peer_baseuri(baseuri) else ""

                    # Check if this relationship has custom permissions
                    t["has_custom_permissions"] = self._has_custom_permissions(
                        myself.id or "", peerid, rel
                    )
                    # What both sides have done (4.0): the list showed this
                    # actor's side only.
                    try:
                        t["status_label"] = trust_status_label(t, myself.id)
                    except ValueError:
                        t["status_label"] = None  # a flag it cannot read

                    connection_metadata.append(
                        {
                            "peerid": peerid,
                            "established_via": t.get("established_via"),
                            "created_at": t.get("created_at"),
                            "last_connected_at": t.get("last_connected_at")
                            or t.get("last_accessed")
                            or t.get("created_at"),
                            "last_connected_via": t.get("last_connected_via"),
                        }
                    )
                else:
                    # Fallback for object-like items
                    rel = getattr(t, "relationship", "")
                    peerid = getattr(t, "peerid", "")
                    try:
                        t.approveuri = self._trust_uri(myself.id or "", rel, peerid)
                        baseuri = getattr(t, "baseuri", "") or ""
                        t.peer_link = baseuri if is_valid_peer_baseuri(baseuri) else ""
                        t.has_custom_permissions = self._has_custom_permissions(
                            myself.id or "", peerid, rel
                        )
                    except DbError:
                        raise
                    except Exception:
                        pass

                    connection_metadata.append(
                        {
                            "peerid": peerid,
                            "established_via": getattr(t, "established_via", None),
                            "created_at": getattr(t, "created_at", None),
                            "last_connected_at": getattr(t, "last_connected_at", None)
                            or getattr(t, "last_accessed", None)
                            or getattr(t, "created_at", None),
                            "last_connected_via": getattr(
                                t, "last_connected_via", None
                            ),
                        }
                    )

            # Get OAuth2 clients for this actor
            oauth_clients = self._get_oauth_clients_for_actor(actor_id)

            # Enrich OAuth2 client trust relationships with client metadata if missing
            if oauth_clients:
                client_index = {
                    client.get("client_id"): client
                    for client in oauth_clients
                    if client.get("client_id")
                }

                for rel in relationships:
                    if not isinstance(rel, dict):
                        continue

                    if rel.get("established_via") != "oauth2_client":
                        continue

                    peer_identifier = rel.get("peer_identifier")
                    stored_client_id = rel.get("oauth_client_id") or peer_identifier
                    client_info = client_index.get(stored_client_id)

                    if client_info:
                        if not rel.get("oauth_client_id"):
                            rel["oauth_client_id"] = client_info.get("client_id")

                        if not rel.get("client_name") and client_info.get(
                            "client_name"
                        ):
                            rel["client_name"] = client_info.get("client_name")

                        # Refresh description when it still references the raw identifier
                        desc = (rel.get("desc") or "").strip()
                        if desc.lower() == f"oauth2 client: {peer_identifier}".lower():
                            friendly = client_info.get("client_name")
                            if friendly:
                                rel["desc"] = f"OAuth2 client: {friendly}"

            # Use consistent URL calculation
            urls = self._get_consistent_urls(actor_id)

            self.response.template_values = {
                "id": myself.id,
                "trusts": relationships,
                "oauth_clients": oauth_clients,
                "trust_connections": connection_metadata,
                "url": f"{urls['actor_root']}/",
                "actor_root": urls["actor_root"],
                "actor_www": urls["actor_www"],
                # The fixed text for a code the new-trust POST redirected
                # with; None for anything else.
                "notice": TRUST_LIST_NOTICES.get(self.request.get("notice") or ""),
            }
            return

        if path == "trust/new":
            # Use consistent URL calculation
            urls = self._get_consistent_urls(actor_id)
            # Add new trust relationship form
            available_trust_types = self._get_available_trust_types()

            # Check if trust types are properly configured
            trust_types_error = None
            if not available_trust_types:
                trust_types_error = "Trust types are not properly configured. Cannot create trust relationships."

            self.response.template_values = {
                "id": myself.id,
                "url": f"{urls['actor_root']}/",
                "actor_root": urls["actor_root"],
                "actor_www": urls["actor_www"],
                "form_action": f"{urls['actor_root']}/www/trust/new",
                "form_method": "POST",
                "trust_types": available_trust_types,
                # A configuration error wins; else the fixed text for the
                # code a failed submit redirected with. Nothing else from
                # the query string is read.
                "error": trust_types_error
                or TRUST_FORM_MESSAGES.get(self.request.get("error") or ""),
                "default_relationship": self.config.default_relationship,
            }
            return
        # Execute callback hook for custom web paths. A path no ``www`` hook
        # is registered for, or one the hook does not handle (it returns
        # ``False`` or ``None``), is 404 (4.0; it answered 200 "False").
        output = None
        if self.hooks and self.hooks.has_callback_hook("www"):
            actor_interface = self._get_actor_interface(myself)
            if actor_interface:
                hook_result = self.hooks.execute_callback_hooks(
                    "www", actor_interface, {"path": path, "method": "GET"}
                )
                if hook_result is not None and hook_result is not False:
                    # Check if hook wants to render a template
                    if isinstance(hook_result, dict) and "template" in hook_result:
                        # Hook returned template rendering request
                        # Set template values for Flask integration to render
                        template_data = hook_result.get("data", {})
                        # Use consistent URL calculation
                        urls = self._get_consistent_urls(actor_id)
                        self.response.template_values = {
                            "id": actor_id,
                            "url": urls["url"],
                            "actor_root": urls["actor_root"],
                            "actor_www": urls["actor_www"],
                            **template_data,
                        }
                        # Store template name for integration to use
                        self.response.template_name = hook_result.get("template")
                        return
                    elif isinstance(hook_result, str):
                        output = hook_result  # type: ignore[unreachable]
                    elif isinstance(hook_result, dict):
                        output = json.dumps(hook_result)  # type: ignore[unreachable]
                    else:
                        output = str(hook_result)
        if output:
            self.response.write(output)
        else:
            self.response.set_status(404, "Not found")
        return

    def _has_custom_permissions(
        self, actor_id: str, peer_id: str, relationship: str = ""
    ) -> bool:
        """Check if a trust relationship has custom permission overrides."""
        if not actor_id or not peer_id:
            return False

        try:
            # Import permission system with fallback
            from ..trust_permissions import (
                get_trust_permission_store,
                override_applies,
            )

            permission_store = get_trust_permission_store(self.config)
            permissions = permission_store.get_permissions(actor_id, peer_id)
            # A client's override for another type is not applied (4.0).
            return override_applies(permissions, peer_id, relationship)
        except DbError:
            raise
        except Exception:
            # If permission system is not available or there's an error, assume no custom permissions
            return False

    def _get_available_trust_types(self) -> list[dict[str, str]]:
        """Get available trust types for trust relationship creation."""
        try:
            from ..trust_type_registry import get_registry

            registry = get_registry(self.config)
            trust_types = registry.list_types()

            # Convert to list of dicts for template use
            available_types = []
            for trust_type in trust_types:
                available_types.append(
                    {
                        "name": trust_type.name,
                        "display_name": trust_type.display_name,
                        "description": trust_type.description,
                    }
                )

            return available_types

        except DbError:
            raise
        except Exception as e:
            logger.error(f"Error accessing trust type registry: {e}")
            # No fallback - this is a configuration error that should be fixed
            return []

    def _get_oauth_clients_for_actor(self, actor_id: str) -> list[dict[str, str]]:
        """Get registered OAuth2 clients for an actor."""
        try:
            from ..interface.oauth_client_manager import OAuth2ClientManager

            # Use the high-level OAuth2ClientManager interface
            client_manager = OAuth2ClientManager(actor_id, self.config)
            clients = client_manager.list_clients()

            # OAuth2ClientManager provides pre-formatted data ready for templates
            # Just need to map the field names to match template expectations
            processed_clients = []
            for client in clients:
                processed_client = {
                    "client_id": client.get("client_id", ""),
                    "client_name": client.get("client_name", "Unknown Client"),
                    "trust_type": client.get("trust_type", "mcp_client"),
                    "created_at": client.get("created_at_formatted", "Recently"),
                    "status": client.get("status", "active"),
                }
                processed_clients.append(processed_client)

            return processed_clients

        except DbError:
            raise
        except Exception as e:
            logger.error(f"Error getting OAuth2 clients for actor {actor_id}: {e}")
            return []

    def _trust_form_failed(self, actor_id: str, code: str) -> None:
        """Back to the new-trust form with a code from
        ``TRUST_FORM_MESSAGES``. The redirect carries the code and nothing
        the request sent; the status is set explicitly (the Flask
        integration copies the handler's status)."""
        self.response.set_status(302, "Found")
        self.response.set_redirect(self._www_path(actor_id, f"/trust/new?error={code}"))

    def _handle_new_trust_relationship(self, myself, actor_id: str) -> None:
        """Handle creation of a new trust relationship. Every outcome is a
        redirect (4.0; a failure was a bare 400 or 500 page): to the trust
        list on success or when the peer already has a trust, to the form
        with a message code otherwise."""
        # Typed or pasted: surrounding whitespace is not part of the URL.
        peer_url = (self.request.get("peer_url") or "").strip()
        relationship = (
            self.request.get("relationship") or self.config.default_relationship
        )
        trust_type = self.request.get("trust_type") or ""
        description = self.request.get("description") or ""

        if not peer_url:
            self._trust_form_failed(actor_id, "peer_url_required")
            return

        # Validate relationship name length
        if (
            relationship and len(relationship) > 100
        ):  # Reasonable length limit for human-readable names
            self._trust_form_failed(actor_id, "relationship_too_long")
            return

        # Normalize URL (add https:// if missing)
        if not peer_url.startswith(("http://", "https://")):
            peer_url = "https://" + peer_url

        # Remove trailing slash
        peer_url = peer_url.rstrip("/")

        # Validate that trust type is provided
        if not trust_type:
            self._trust_form_failed(actor_id, "trust_type_required")
            return

        try:
            # A peer this actor already approved a trust with. Creating
            # again is a re-pair (a new secret, sent to the stored base URI)
            # when the relationship is the same, and is refused when it is
            # not; either way the answer looked like a new trust. Say which.
            # A row waiting for this actor's approval is neither: creating
            # toward its peer is how it is approved.
            existing = next(
                (
                    row
                    for row in (myself.get_trust_relationships() or [])
                    if isinstance(row, dict)
                    and str(row.get("approved")).lower() == "true"
                    and _same_peer_url(str(row.get("baseuri") or ""), peer_url)
                ),
                None,
            )
            if existing and (existing.get("relationship") or "") != trust_type:
                self.response.set_status(302, "Found")
                self.response.set_redirect(
                    self._www_path(actor_id, "/trust?notice=trust_exists")
                )
                return
            if existing:
                # The re-pair goes to the stored base URI only, compared as
                # text: send the stored form, not what was typed.
                peer_url = str(existing.get("baseuri") or "").rstrip("/")

            # Create reciprocal trust relationship
            # The 'relationship' parameter in create_reciprocal_trust is the trust type requested from peer
            secret = self.config.new_token()
            # Through TrustManager, so creating a trust toward a peer whose
            # verified request waits runs trust_fully_approved_local, as the
            # API does. The trust type requested from the peer goes in the URL;
            # any mini-application type is accepted.
            actor_interface = self._get_actor_interface(myself)
            new_trust_rel = (
                actor_interface.trust.create_relationship(
                    peer_url=peer_url,
                    relationship=trust_type,
                    secret=secret,
                    description=description,
                )
                if actor_interface
                else None
            )
            new_trust = new_trust_rel.to_dict() if new_trust_rel else None

            # TODO: Store human-readable relationship name separately if different from trust_type
            # For now, the relationship field will contain the trust type used in the protocol

            if new_trust:
                # Success - redirect back to trust page
                self.response.set_status(302, "Found")
                # "Paired again" only when the row that came back is the one
                # matched by URL: the library acts on the id the URL answers
                # now, and another id means a new trust was made.
                matched_peer = (existing or {}).get("peerid")
                repaired = (
                    bool(matched_peer)
                    and isinstance(new_trust, dict)
                    and new_trust.get("peerid") == matched_peer
                )
                self.response.set_redirect(
                    self._www_path(
                        actor_id,
                        "/trust?notice=trust_repaired" if repaired else "/trust",
                    )
                )
            else:
                self._trust_form_failed(actor_id, "create_failed")

        except DbError:
            raise
        except Exception as e:
            # Logged, never shown: the text can name hosts and paths.
            logger.error(f"Error creating trust relationship: {e}", exc_info=True)
            self._trust_form_failed(actor_id, "server_error")

    def _post_list_items(self, myself: Any, actor_id: str, prop_name: str) -> None:
        """``POST /<actor>/www/properties/<list>/items``: add, update or
        delete one item. The read-only probe first, then the property hook
        with the real item (4.0)."""
        action = self.request.get("action")
        self._list_back = self._www_path(actor_id, f"/properties/{prop_name}")

        if not action:
            self._list_action_error(400, "Missing action parameter")
            return

        try:
            read_only = action in (
                "add",
                "update",
                "delete",
            ) and self._list_is_read_only(myself, prop_name)
        except DbError:
            raise
        except Exception as e:  # folds DbError: re-raised above; a hook bug answers 500
            logger.error(f"Read-only check failed for '{prop_name}': {e}")
            self._list_action_error(500, "Error processing list item")
            return
        if read_only:
            self._list_action_error(403, f"List '{prop_name}' is read-only")
            return

        try:
            if action == "add":
                # Add new item to list
                # A textarea posts line breaks as CRLF; the web UI
                # stores them as LF, for add and update alike.
                item_value = self.request.get("item_value").replace("\r\n", "\n")
                logger.debug(
                    f"List item add request - prop_name: {prop_name}, item_value: {item_value}"
                )

                if not item_value or not item_value.strip():
                    self._list_action_error(400, "The item is empty; nothing was added")
                    return

                # Try to parse as JSON, fall back to string
                try:
                    parsed_value = json.loads(item_value)
                    logger.debug(f"Parsed item_value as JSON: {parsed_value}")
                except json.JSONDecodeError:
                    parsed_value = item_value
                    logger.debug(f"Using item_value as string: {parsed_value}")

                # Get the list property and append. No length
                # logging here: under v2 len() is a whole-list
                # range query, and Python evaluates an f-string's
                # interpolation before logger.debug() checks the
                # level, so those calls ran in production with
                # DEBUG off -- three whole-list reads for what
                # should be one point write.
                if myself and hasattr(myself, "property_lists"):
                    logger.debug(f"Getting list property: {prop_name}")
                    list_prop = getattr(myself.property_lists, prop_name)
                    if self.hooks:
                        # Advisory position: the metadata's length, not a
                        # whole-list count (verification N5).
                        parsed_value = self._item_hook(
                            myself, prop_name, parsed_value, list_length_hint(list_prop)
                        )
                        if parsed_value is None:
                            self._list_action_error(
                                400,
                                "The item was refused by the application; nothing was saved",
                            )
                            return
                    list_prop.append(parsed_value)
                    # 4.0: web-UI edits notify subscribers.
                    length = list_length_hint(list_prop)
                    register_list_diff(
                        myself,
                        self.config,
                        prop_name,
                        "append",
                        item=parsed_value,
                        index=max(length - 1, 0),
                        length=length,
                    )
                else:
                    logger.error("List properties not supported")
                    self._list_action_error(500, "List properties not supported")
                    return

            elif action == "update":
                # Update existing item
                item_index = self.request.get("item_index") or None
                # A textarea posts line breaks as CRLF; the web UI
                # stores them as LF, for add and update alike.
                item_value = self.request.get("item_value").replace("\r\n", "\n")

                # An empty value is refused like add's: an empty form
                # field must not silently blank the item.
                has_rank = bool(self.request.get("item_rank"))
                if item_index is None and not has_rank:
                    self._list_action_error(
                        400, "Missing item_index or item_rank parameter"
                    )
                    return
                if not (item_value and item_value.strip()):
                    self._list_action_error(400, "The item is empty; nothing was saved")
                    return

                try:
                    index = int(item_index) if item_index is not None else None
                except ValueError:
                    self._list_action_error(400, "Invalid item_index")
                    return

                # Try to parse as JSON, fall back to string -- except
                # when the form says the value is JSON (the edit
                # form): a typo there must not silently turn an
                # object into a string.
                item_format = self.request.get("item_format")
                try:
                    if item_format == "text":
                        # The edit form for a string item: the text
                        # is the item, never parsed as JSON.
                        parsed_value = item_value
                    else:
                        parsed_value = json.loads(item_value)
                except json.JSONDecodeError:
                    if item_format == "json":
                        self._list_action_error(
                            400, "The item is not valid JSON; nothing was saved"
                        )
                        return
                    parsed_value = item_value

                # Get the list property and update. No separate
                # length pre-check: under v1, __setitem__ already
                # raises IndexError on an out-of-range index at no
                # extra query cost. Under v2 (Phase 11:
                # thoughts/plans/2026-08-20-v2-positional-access-
                # cost.md), items_with_handles() below IS that
                # bounds check -- it's the same one read
                # __setitem__'s forced reload used to cost, just
                # surfaced here so this branch can also resolve a
                # handle to write through instead of an
                # unconditional overwrite.
                if myself and hasattr(myself, "property_lists"):
                    list_prop = getattr(myself.property_lists, prop_name)
                    try:
                        if list_prop.storage_format() == 2:
                            handle, problem = self._list_target(list_prop, index)
                            if problem == "changed":
                                self._list_action_error(
                                    409,
                                    "The item changed or was removed since "
                                    "the page was loaded; nothing was saved",
                                )
                                return
                            if handle is None:
                                self._list_action_error(
                                    400, f"Index {index} out of range"
                                )
                                return
                            parsed_value = self._item_hook(
                                myself,
                                prop_name,
                                parsed_value,
                                self._target_position or 0,
                            )
                            if parsed_value is None:
                                self._list_action_error(
                                    400,
                                    "The item was refused by the application; nothing was saved",
                                )
                                return
                            old_fields = handle_old_item_fields(list_prop, handle)
                            if not list_prop.update_by_handle(handle, parsed_value):
                                self._list_action_error(
                                    503, "List item concurrently modified"
                                )
                                self.response.headers["Retry-After"] = "1"
                                return
                            # The resolved position, rank-addressed
                            # too: a duplicated old value needs it.
                            update_fields: dict[str, Any] = {
                                **old_fields,
                                "index": self._target_position,
                                "length": self._target_length,
                            }
                        elif index is None:
                            self._list_action_error(400, "Missing item_index parameter")
                            return
                        else:
                            if self._v1_item_changed(list_prop, index):
                                self._list_action_error(
                                    409,
                                    "The item changed or was removed since "
                                    "the page was loaded; nothing was saved",
                                )
                                return
                            parsed_value = self._item_hook(
                                myself, prop_name, parsed_value, index
                            )
                            if parsed_value is None:
                                self._list_action_error(
                                    400,
                                    "The item was refused by the application; nothing was saved",
                                )
                                return
                            list_prop[index] = parsed_value
                            update_fields = {
                                "index": index,
                                "length": list_length_hint(list_prop),
                            }
                        register_list_diff(
                            myself,
                            self.config,
                            prop_name,
                            "update",
                            item=parsed_value,
                            **update_fields,
                        )
                    except ListItemSpanError:
                        raise
                    except IndexError:
                        self._list_action_error(400, f"Index {index} out of range")
                        return
                else:
                    self._list_action_error(500, "List properties not supported")
                    return

            elif action == "delete":
                # Delete item
                item_index = self.request.get("item_index") or None

                if item_index is None and not self.request.get("item_rank"):
                    self._list_action_error(400, "Missing item_index parameter")
                    return

                try:
                    index = int(item_index) if item_index is not None else None
                except ValueError:
                    self._list_action_error(400, "Invalid item_index")
                    return

                # Get the list property and delete -- see the
                # "update" branch above for the v1/v2 split
                # rationale.
                if myself and hasattr(myself, "property_lists"):
                    list_prop = getattr(myself.property_lists, prop_name)
                    try:
                        if list_prop.storage_format() == 2:
                            handle, problem = self._list_target(list_prop, index)
                            if problem == "changed":
                                self._list_action_error(
                                    409,
                                    "The item changed or was removed since "
                                    "the page was loaded; nothing was deleted",
                                )
                                return
                            if handle is None:
                                self._list_action_error(
                                    400, f"Index {index} out of range"
                                )
                                return
                            target = handle
                            try:
                                allowed = self._delete_hook(
                                    myself,
                                    prop_name,
                                    lambda: self._target_value(list_prop, target),
                                    self._target_position or 0,
                                )
                            except ListItemSpanError:
                                # A broken span is corruption, not a
                                # change (it subclasses IndexError): the
                                # handler below logs and reports it.
                                raise
                            except IndexError:
                                # A spanned item addressed by rank that
                                # another writer removed before its body
                                # was read: it changed, not out of range
                                # (verification N4).
                                self._list_action_error(
                                    409,
                                    "The item changed or was removed since "
                                    "the page was loaded; nothing was deleted",
                                )
                                return
                            if not allowed:
                                self._list_action_error(
                                    403,
                                    "The application refused the delete; "
                                    "nothing was deleted",
                                )
                                return
                            old_fields = handle_old_item_fields(list_prop, handle)
                            if not list_prop.delete_by_handle(handle):
                                self._list_action_error(
                                    503, "List item concurrently modified"
                                )
                                self.response.headers["Retry-After"] = "1"
                                return
                            # By the resolved position, with the
                            # item when it was read (the receiver
                            # tells duplicates apart by index).
                            delete_op = "delete"
                            delete_fields: dict[str, Any] = {
                                "index": self._target_position,
                                "length": self._target_length - 1,
                            }
                            if "old_item" in old_fields:
                                delete_fields["old_item"] = old_fields["old_item"]
                            elif self.request.get("item_rank"):
                                # A spanned item addressed by rank: its
                                # value was not read and its position
                                # may have moved; a reference (the
                                # replica rebuilds).
                                delete_fields["spanned_bytes"] = old_fields[
                                    "spanned_bytes"
                                ]
                        elif index is None:
                            self._list_action_error(400, "Missing item_index parameter")
                            return
                        else:
                            if self._v1_item_changed(list_prop, index):
                                self._list_action_error(
                                    409,
                                    "The item changed or was removed since "
                                    "the page was loaded; nothing was deleted",
                                )
                                return
                            v1_index = index
                            if not self._delete_hook(
                                myself,
                                prop_name,
                                lambda: list_prop[v1_index],
                                index,
                            ):
                                self._list_action_error(
                                    403,
                                    "The application refused the delete; "
                                    "nothing was deleted",
                                )
                                return
                            del list_prop[index]
                            delete_op = "delete"
                            delete_fields = {
                                "index": index,
                                "length": list_length_hint(list_prop),
                            }
                        register_list_diff(
                            myself,
                            self.config,
                            prop_name,
                            delete_op,
                            **delete_fields,
                        )
                    except ListItemSpanError:
                        raise
                    except IndexError:
                        self._list_action_error(400, f"Index {index} out of range")
                        return
                else:
                    self._list_action_error(500, "List properties not supported")
                    return

            else:
                self._list_action_error(400, f"Unknown action: {action}")
                return

            # Redirect back to the property page
            self.response.set_status(302, "Found")
            self.response.set_redirect(self._list_back)
            return

        except _HookDenied:
            self._list_action_error(403, "Not allowed")
            return
        except ListItemTooLargeError as e:
            logger.warning(f"List item refused for '{prop_name}': {e}")
            self._list_action_error(413, str(e))
            return
        except ListItemNewerFormatError as e:
            logger.warning(f"List '{prop_name}': {e}")
            self._list_action_error(
                409, "This list holds data a later library version stored"
            )
            return
        except ListItemSpanError as e:
            logger.error(f"List '{prop_name}' has a broken span: {e}")
            self._list_action_error(409, str(e))
            return
        except ListMetadataContentionError as e:
            logger.warning(f"List metadata contended for '{prop_name}': {e}")
            self._list_action_error(503, "List metadata contended -- retry")
            self.response.headers["Retry-After"] = "1"
            return
        except DbError:
            raise
        except Exception as e:
            logger.error(f"Error in list item management: {e}")
            self._list_action_error(500, "Error processing list item")
            return

    def delete(self, actor_id: str, path: str) -> None:
        """``DELETE /<actor_id>/www`` (4.2): delete the account from the web
        UI, as ``DELETE /<actor_id>`` does (the same authentication, hooks
        and answers; with deferred deletion, a begin). A browser signed in
        with basic auth sends its credentials only below the page's path,
        so the web UI's own delete goes here. A cross-site request is
        refused as for every web UI mutation."""
        if path:
            self.response.set_status(404, "Not found")
            return
        if not self.config.ui:
            self.response.set_status(404, "Web interface is not enabled")
            return
        if self._refuse_cross_site():
            return
        from .root import RootHandler

        root = RootHandler(config=self.config, hooks=self.hooks)
        root.request, root.response = self.request, self.response
        root.delete(actor_id)

    def post(self, actor_id: str, path: str) -> None:
        """Handle POST requests for web UI property operations."""
        myself = self.require_authenticated_actor(actor_id, "www", "POST", path)
        if not myself:
            return
        if not self.config.ui:
            if self.response:
                self.response.set_status(404, "Web interface is not enabled")
            return
        # Every web UI mutation: refuse a cross-site form post (see
        # _cross_site_refused).
        if self._refuse_cross_site():
            return

        # Handle trust relationship creation
        if path == "trust/new":
            self._handle_new_trust_relationship(myself, actor_id)
            return

        # Handle list metadata updates (description/explanation)
        if "properties/" in path and "/metadata" in path:
            path_parts = path.split("/")
            if len(path_parts) >= 3 and path_parts[2] == "metadata":
                prop_name = path_parts[1]
                action = self.request.get("action")

                self._list_back = self._www_path(actor_id, f"/properties/{prop_name}")
                if action == "update":
                    # Update list metadata
                    description = self.request.get("description")
                    explanation = self.request.get("explanation")

                    if (
                        myself
                        and hasattr(myself, "property_lists")
                        and myself.property_lists is not None
                        and myself.property_lists.exists(prop_name)
                    ):
                        try:
                            list_prop = getattr(myself.property_lists, prop_name)
                            fields = {
                                k: v
                                for k, v in (
                                    ("description", description),
                                    ("explanation", explanation),
                                )
                                if v is not None
                            }
                            actor_interface = (
                                self._get_actor_interface(myself)
                                if self.hooks
                                else None
                            )
                            if actor_interface:
                                answer = hooked_metadata(
                                    self.hooks, actor_interface, prop_name, fields
                                )
                                if answer is None:
                                    self._list_action_error(
                                        400,
                                        "The application refused the change; "
                                        "nothing was saved",
                                    )
                                    return
                                description = answer.get("description")
                                explanation = answer.get("explanation")

                            if description is not None:
                                list_prop.set_description(description)
                            if explanation is not None:
                                list_prop.set_explanation(explanation)
                            # 4.0: subscribers are told (nothing was sent).
                            register_list_diff(
                                myself,
                                self.config,
                                prop_name,
                                "metadata",
                                length=list_length_hint(list_prop),
                            )

                            # Redirect back to the property page
                            self.response.set_status(302, "Found")
                            self.response.set_redirect(
                                self._www_path(actor_id, f"/properties/{prop_name}")
                            )
                            return

                        except DbError:
                            raise
                        except Exception as e:
                            logger.error(
                                f"Error updating list metadata for '{prop_name}': {e}"
                            )
                            self.response.set_status(
                                500, f"Error updating list metadata: {str(e)}"
                            )
                            return
                    else:
                        self.response.set_status(404, "List property not found")
                        return
                else:
                    self.response.set_status(400, f"Unknown metadata action: {action}")
                    return

        # Handle list item management first (before regular property handling)
        if "properties/" in path and "/items" in path:
            path_parts = path.split("/")
            if len(path_parts) >= 3 and path_parts[2] == "items":
                self._post_list_items(myself, actor_id, path_parts[1])
                return

        # Initialize variables to avoid unbound issues
        property_name: str | None = None
        property_value: str | None = None
        property_type: str = "simple"

        if path == "properties":
            # Get form parameters
            property_name = self.request.get("property_name") or self.request.get(
                "property"
            )
            property_value = self.request.get("property_value") or self.request.get(
                "value"
            )
            property_type = (
                self.request.get("property_type") or "simple"
            )  # Default to simple

        elif "properties/" in path:
            property_name = path.split("/")[1]
            property_value = self.request.get("property_value") or self.request.get(
                "value"
            )
            # A textarea posts line breaks as CRLF; store them as LF.
            property_value = property_value.replace("\r\n", "\n")
            property_type = "simple"  # Individual property updates are always simple
        # Handle property operations
        if property_name:
            try:
                # Handle list property creation
                if property_type == "list":
                    # Create empty list property
                    if (
                        myself
                        and hasattr(myself, "property_lists")
                        and myself.property_lists is not None
                    ):
                        # Check if list already exists using the proper interface
                        exists = myself.property_lists.exists(property_name)
                        if exists:
                            self.response.set_status(
                                400, f"List property '{property_name}' already exists"
                            )
                            return

                        # Create empty list by accessing it (this initializes the ListProperty)
                        list_prop = getattr(myself.property_lists, property_name)

                        # Initialize the list by ensuring metadata exists (this creates the list in the database).
                        # Load-bearing, and deliberately left as a real len() call: this list is empty by
                        # construction (just created above), so the range query it issues reads zero items --
                        # there is no N+1 here to fix. See Phase 3 of
                        # thoughts/plans/2026-08-20-v2-positional-access-cost.md.
                        _ = len(
                            list_prop
                        )  # This will trigger metadata creation if it doesn't exist

                        description = self.request.get("description") or ""
                        explanation = self.request.get("explanation") or ""
                        actor_interface = (
                            self._get_actor_interface(myself) if self.hooks else None
                        )
                        # The metadata hook for the new list's description
                        # and explanation (re-verification: this form wrote
                        # them unhooked), before the post hook, so a refusal
                        # never tells the post hook of a list not created.
                        if actor_interface and (description or explanation):
                            answer = hooked_metadata(
                                self.hooks,
                                actor_interface,
                                property_name,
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
                                self._list_action_error(
                                    400,
                                    "The application refused the change; "
                                    "nothing was saved",
                                )
                                return
                            description = answer.get("description", "")
                            explanation = answer.get("explanation", "")

                        # The post hook: a refused list leaves nothing behind (4.0)
                        if actor_interface and self.hooks:
                            hook_result = self.hooks.execute_property_hooks(
                                property_name,
                                "post",
                                actor_interface,
                                [],
                                [property_name],
                            )
                            if hook_result is None:
                                self.response.set_status(
                                    403,
                                    "List property creation not allowed by hooks",
                                )
                                return

                        if description:
                            list_prop.set_description(description)
                        if explanation:
                            list_prop.set_explanation(explanation)
                        if not description and not explanation:
                            # Persist the metadata, or the list does not exist (4.0:
                            # a form without a description created nothing).
                            list_prop.set_description("")
                        # 4.0: subscribers learn of the new list.
                        register_list_diff(
                            myself,
                            self.config,
                            property_name,
                            "extend",
                            items=[],
                            length=0,
                        )
                    else:
                        self.response.set_status(500, "List properties not supported")
                        return

                # Handle simple property operations
                elif property_type == "simple":
                    if not property_value:
                        # Missing value for simple property
                        self.response.set_status(
                            400, "Property value is required for simple properties"
                        )
                        return

                    # Create or update property
                    old_value = (
                        myself.property[property_name] if myself.property else None
                    )
                    is_new_property = old_value is None

                    # Execute property hooks before setting the property
                    final_value = property_value
                    if self.hooks:
                        actor_interface = self._get_actor_interface(myself)
                        if actor_interface:
                            hook_action = "post" if is_new_property else "put"
                            hook_result = self.hooks.execute_property_hooks(
                                property_name,
                                hook_action,
                                actor_interface,
                                property_value,
                                [property_name],
                            )
                            if hook_result is None:
                                self.response.set_status(
                                    403, "Property value not accepted by hooks"
                                )
                                return
                            final_value = hook_result

                    # Set the property with the potentially transformed value
                    if not myself.property:
                        self.response.set_status(
                            500, "PropertyStore is not initialized"
                        )
                        return
                    previous = myself.previous_for_resource_subscribers(
                        "properties",
                        property_name,
                        lambda: myself.property[property_name],
                    )
                    myself.property[property_name] = final_value
                    # 4.0: as the REST PUT registers it (nothing was sent).
                    with after_write(
                        "diff registration after a write", getattr(myself, "id", None)
                    ):
                        myself.register_diffs(
                            target="properties",
                            subtarget=property_name,
                            blob=final_value
                            if isinstance(final_value, str)
                            else json.dumps(final_value),
                            **previous_kw(previous),
                        )

                else:
                    # Unknown property type
                    self.response.set_status(
                        400, f"Unknown property type: {property_type}"
                    )
                    return

                # Redirect back to properties page or init page after successful creation
                self.response.set_status(302, "Found")
                # redirect_to may only name a page of this actor's own web
                # UI: anything else (another site, another actor) would make
                # the form an open redirect.
                www_root = self._www_path(actor_id)
                redirect_path = self.request.get("redirect_to") or ""
                if (
                    not (
                        redirect_path == www_root
                        or redirect_path.startswith(www_root + "/")
                    )
                    or "//" in redirect_path
                    or "\\" in redirect_path
                    # No dot segment, raw or encoded: the browser resolves
                    # "/<id>/www/../../<other>" out of this actor's UI.
                    or "%" in redirect_path
                    # Browsers strip tab and newline from a URL: "\t.." is "..".
                    or any(c.isspace() or ord(c) < 32 for c in redirect_path)
                    or any(seg in (".", "..") for seg in redirect_path.split("/"))
                ):
                    redirect_path = self._www_path(actor_id, "/properties")
                self.response.set_redirect(redirect_path)
                return

            except DbError:
                raise
            except Exception as e:
                self.response.set_status(500, f"Error processing property: {str(e)}")
                return

        # Handle other POST operations or custom web paths (404 when no
        # ``www`` hook is registered or it does not handle the path, 4.0)
        output = None
        if self.hooks and self.hooks.has_callback_hook("www"):
            actor_interface = self._get_actor_interface(myself)
            if actor_interface:
                hook_result = self.hooks.execute_callback_hooks(
                    "www", actor_interface, {"path": path, "method": "POST"}
                )
                if hook_result is not None and hook_result is not False:
                    if isinstance(hook_result, str):
                        output = hook_result  # type: ignore[unreachable]
                    elif isinstance(hook_result, dict):
                        output = json.dumps(hook_result)  # type: ignore[unreachable]
                    else:
                        output = str(hook_result)

        if output:
            self.response.write(output)
        else:
            self.response.set_status(404, "Not found")
        return
