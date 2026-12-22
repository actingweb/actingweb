"""
Hook system for ActingWeb applications.

Provides a clean decorator-based system for registering hooks that respond
to various ActingWeb events.
"""

import asyncio
import contextvars
import inspect
import logging
import types
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import (
    Any,
    Union,
    get_args,
    get_origin,
    get_type_hints,
    is_typeddict,
)

from ..access_decision import PERMISSION_DENIED, decide
from ..db.exceptions import DbError
from ..mcp.errors import ToolError

# Import permission system for transparent permission checking
try:
    from ..permission_evaluator import get_permission_evaluator

    PERMISSION_SYSTEM_AVAILABLE = True
except ImportError:
    # Fallback definitions for when permission system is not available
    get_permission_evaluator = None
    PERMISSION_SYSTEM_AVAILABLE = False  # pyright: ignore[reportConstantRedefinition]


def _python_type_to_json_schema(python_type: Any) -> dict[str, Any]:
    """Convert a Python type annotation to JSON schema.

    Args:
        python_type: A Python type or type annotation (int, str, list, TypedDict,
                    Union types, etc.)

    Returns:
        JSON schema dict representing the type
    """
    # Handle None type
    if python_type is type(None):
        return {"type": "null"}

    # Handle basic types
    type_mapping: dict[type, dict[str, Any]] = {
        str: {"type": "string"},
        int: {"type": "integer"},
        float: {"type": "number"},
        bool: {"type": "boolean"},
        list: {"type": "array"},
        dict: {"type": "object"},
    }

    if python_type in type_mapping:
        return type_mapping[python_type]

    # Handle generic types (list[str], dict[str, int], etc.)
    origin = get_origin(python_type)
    args = get_args(python_type)

    # Handle Union types (including X | None for Optional)
    # Note: types.UnionType is used for X | Y syntax in Python 3.10+
    if origin is Union or isinstance(python_type, types.UnionType):
        # Check if it's Optional (Union with None)
        non_none_types = [t for t in args if t is not type(None)]
        has_none = len(non_none_types) < len(args)

        if len(non_none_types) == 1:
            # Simple Optional[X] case
            schema = _python_type_to_json_schema(non_none_types[0])
            if has_none:
                # Make nullable
                if "type" in schema:
                    current_type = schema["type"]
                    if isinstance(current_type, list):
                        if "null" not in current_type:
                            schema["type"] = current_type + ["null"]
                    else:
                        schema["type"] = [current_type, "null"]
            return schema
        else:
            # Multiple types - use anyOf
            schemas = [_python_type_to_json_schema(t) for t in args]
            return {"anyOf": schemas}

    # Handle list[X]
    if origin is list:
        schema: dict[str, Any] = {"type": "array"}
        if args:
            schema["items"] = _python_type_to_json_schema(args[0])
        return schema

    # Handle dict[K, V]
    if origin is dict:
        schema = {"type": "object"}
        if len(args) >= 2:
            schema["additionalProperties"] = _python_type_to_json_schema(args[1])
        return schema

    # Handle TypedDict
    if is_typeddict(python_type):
        return _typeddict_to_json_schema(python_type)

    # Default fallback
    return {"type": "object"}


def _typeddict_to_json_schema(typed_dict_class: type) -> dict[str, Any]:
    """Convert a TypedDict class to JSON schema.

    Args:
        typed_dict_class: A TypedDict class

    Returns:
        JSON schema dict representing the TypedDict structure
    """
    try:
        hints = get_type_hints(typed_dict_class)
    except Exception:  # folds DbError: no DB access (type-hint introspection)
        return {"type": "object"}

    properties: dict[str, Any] = {}
    required: list[str] = []

    # Get required keys - TypedDict has __required_keys__ and __optional_keys__
    required_keys = getattr(typed_dict_class, "__required_keys__", frozenset())
    optional_keys = getattr(typed_dict_class, "__optional_keys__", frozenset())

    for field_name, field_type in hints.items():
        properties[field_name] = _python_type_to_json_schema(field_type)

        # Determine if field is required
        if required_keys and field_name in required_keys:
            required.append(field_name)
        elif not optional_keys or field_name not in optional_keys:
            # If no explicit optional/required info, assume required (total=True default)
            if not optional_keys and not required_keys:
                required.append(field_name)

    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required

    return schema


def _get_auto_schemas(
    func: Callable[..., Any],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Extract input and output schemas from function type hints.

    Inspects the function's type hints to auto-generate JSON schemas:
    - input_schema: From the 'data' parameter if it's a TypedDict
    - output_schema: From the return type if it's a TypedDict

    Args:
        func: The hook function to inspect

    Returns:
        Tuple of (input_schema, output_schema), either may be None
    """
    input_schema: dict[str, Any] | None = None
    output_schema: dict[str, Any] | None = None

    try:
        hints = get_type_hints(func)
    except Exception:  # folds DbError: no DB access (type-hint introspection)
        # Type hints may fail to resolve in some cases
        return None, None

    # Check the 'data' parameter for input schema
    # Hook signature is: func(actor, method_name, data) or func(actor, action_name, data)
    sig = inspect.signature(func)
    params = list(sig.parameters.keys())

    # The data parameter is typically the 3rd parameter
    if len(params) >= 3:
        data_param = params[2]  # Usually 'data'
        if data_param in hints:
            data_type = hints[data_param]
            if is_typeddict(data_type):
                input_schema = _typeddict_to_json_schema(data_type)

    # Check return type for output schema
    if "return" in hints:
        return_type = hints["return"]
        if is_typeddict(return_type):
            output_schema = _typeddict_to_json_schema(return_type)

    return input_schema, output_schema


def _declares_property_name(func: Callable[..., Any]) -> bool:
    """Whether a property hook takes ``property_name`` by keyword: a
    keyword-only parameter, or a positional one after ``actor, operation,
    value, path``. ``**kwargs`` alone does not count (the name is opt-in),
    and a parameter in one of the first four places is the positional
    argument it has always been given.

    ``functools.wraps`` wrappers are unwrapped one level at a time, and
    only through a wrapper that can pass a keyword on (it takes
    ``**kwargs``): the first level that lists its own parameters decides.
    So ``(actor, operation, value, path)`` and ``(*args)`` wrappers are not
    given the name (they could not take it; verification V6 and its
    re-review), and ``(*args, **kwargs)`` around a hook that declares it is
    (the re-review found it refused)."""
    level: Any = func
    for _ in range(100):  # a __wrapped__ cycle is not followed forever
        try:
            own = inspect.signature(level, follow_wrapped=False)
        except (TypeError, ValueError):
            return False
        # This level's own ``property_name`` decides first: a wrapper that
        # declares it (and also takes ``**kwargs``) needs it (the final
        # check: it was unwrapped past and raised).
        for position, param in enumerate(own.parameters.values()):
            if param.name != "property_name":
                continue
            if param.kind is inspect.Parameter.KEYWORD_ONLY:
                return True
            return (
                param.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD and position >= 4
            )
        kinds = {p.kind for p in own.parameters.values()}
        if inspect.Parameter.VAR_KEYWORD in kinds and hasattr(level, "__wrapped__"):
            level = level.__wrapped__
            continue
        return False
    return False


_trust_approved_warned = False


def _warn_trust_approved_deprecated() -> None:
    """Registering ``trust_approved`` logs one deprecation warning per
    process (4.0)."""
    global _trust_approved_warned
    if _trust_approved_warned:
        return
    _trust_approved_warned = True
    logger.warning(
        "The trust_approved hook is deprecated: register "
        "trust_fully_approved_local (it fires on every approving route); "
        "trust_approved runs only when no trust_fully_approved_local hook is "
        "registered"
    )


class HookType(Enum):
    """Types of hooks available."""

    PROPERTY = "property"
    CALLBACK = "callback"
    SUBSCRIPTION = "subscription"
    LIFECYCLE = "lifecycle"
    METHOD = "method"
    ACTION = "action"


class PropertyOperation(Enum):
    """Property operations that can be hooked."""

    GET = "get"
    PUT = "put"
    POST = "post"
    DELETE = "delete"


class LifecycleEvent(Enum):
    """Lifecycle events that can be hooked."""

    ACTOR_CREATED = "actor_created"
    ACTOR_DELETED = "actor_deleted"
    # Fired after the wipe completes. Receives actor=None and actor_id=<id>:
    # there is no live actor left to hand over, which is the point — see
    # actingweb.deletion.
    ACTOR_DELETED_COMPLETE = "actor_deleted_complete"
    # Fired once per adoption of an actor nobody vouched for, after a sign-in
    # proved the address and the actor was replaced or cleaned.
    ACTOR_ADOPTED = "actor_adopted"
    OAUTH_SUCCESS = "oauth_success"
    # An OAuth2/MCP client is about to get a trust (4.0): the application
    # may decline or lower the type. Its own fail-closed dispatcher,
    # HookRegistry.decide_oauth2_trust.
    OAUTH2_TRUST_REQUESTED = "oauth2_trust_requested"
    # The user asks for the account's deletion (4.2): the application may
    # refuse (False or DeletionRefused). Asked before an HTTP DELETE and by
    # begin_deletion; its own fail-closed dispatcher,
    # HookRegistry.decide_actor_delete_requested.
    ACTOR_DELETE_REQUESTED = "actor_delete_requested"
    # A deferred deletion's begin is complete (4.2): the account is closed
    # and its tokens are gone; start the worker that calls finish_deletion.
    # HookRegistry.fire_actor_deletion_begun reports a failure.
    ACTOR_DELETION_BEGUN = "actor_deletion_begun"
    TRUST_APPROVED = "trust_approved"
    TRUST_DELETED = "trust_deleted"
    SUBSCRIPTION_DELETED = "subscription_deleted"


@dataclass
class HookMetadata:
    """Metadata for method/action hooks.

    This metadata is used to describe hooks for API discovery via
    GET /<actor_id>/methods and GET /<actor_id>/actions endpoints.

    Attributes:
        description: Human-readable description of what the hook does
        input_schema: JSON schema describing expected input parameters
        output_schema: JSON schema describing the expected return value.
            This describes the ActingWeb ``/actions`` / ``/methods``
            discovery surface only. It is NOT forwarded to MCP: a tool's
            ``outputSchema`` comes solely from
            ``@mcp_tool(output_schema=...)``. And neither one causes
            ``structuredContent`` to be emitted -- only a
            ``structuredContent`` key in the returned dict does that.
        annotations: Safety/behavior hints (e.g., readOnlyHint, destructiveHint)
    """

    description: str = ""
    input_schema: dict[str, Any] | None = None
    output_schema: dict[str, Any] | None = None
    annotations: dict[str, Any] | None = None


def get_hook_metadata(func: Callable[..., Any]) -> HookMetadata:
    """Get hook metadata from a decorated function.

    Priority order:
    1. Explicit _hook_metadata (from decorator parameters)
    2. MCP metadata (_mcp_metadata from @mcp_tool decorator)
    3. Auto-generated schemas from TypedDict type hints

    For each source, if input_schema or output_schema is not provided,
    attempts to auto-generate from function type hints (TypedDict only).

    Args:
        func: The hook function to get metadata from

    Returns:
        HookMetadata instance with the function's metadata
    """
    # Get auto-generated schemas from type hints (used as fallback)
    auto_input, auto_output = _get_auto_schemas(func)

    # MCP metadata from @mcp_tool / @mcp_prompt, if the hook also carries it.
    mcp_meta: dict[str, Any] = getattr(func, "_mcp_metadata", None) or {}

    # Check for explicit hook metadata
    if hasattr(func, "_hook_metadata"):
        metadata: HookMetadata = getattr(func, "_hook_metadata")  # noqa: B009
        # Explicit @action_hook / @method_hook metadata takes precedence, but
        # fall back to @mcp_tool metadata for any field the explicit decorator
        # left unset. This matters because the mandatory registration decorator
        # ``@app.action_hook("name")`` attaches an *empty* HookMetadata
        # (description="", schemas=None); without this merge that empty metadata
        # would shadow the populated @mcp_tool metadata and leave GET /actions
        # blank for MCP tools.
        return HookMetadata(
            description=metadata.description or mcp_meta.get("description", "") or "",
            input_schema=metadata.input_schema
            if metadata.input_schema is not None
            else (mcp_meta.get("input_schema") or auto_input),
            output_schema=metadata.output_schema
            if metadata.output_schema is not None
            else (mcp_meta.get("output_schema") or auto_output),
            annotations=metadata.annotations
            if metadata.annotations is not None
            else mcp_meta.get("annotations"),
        )

    # Fall back to MCP metadata if available
    if mcp_meta:
        return HookMetadata(
            description=mcp_meta.get("description", "") or "",
            input_schema=mcp_meta.get("input_schema") or auto_input,
            output_schema=mcp_meta.get("output_schema") or auto_output,
            annotations=mcp_meta.get("annotations"),
        )

    # Return defaults with auto-generated schemas
    return HookMetadata(
        input_schema=auto_input,
        output_schema=auto_output,
    )


logger = logging.getLogger(__name__)


def _run_hook_coroutine(
    hook: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]
) -> Any:
    """Create and run the hook's coroutine on this (worker) thread: created
    here, it is never left un-awaited when the worker cannot start."""
    return asyncio.run(hook(*args, **kwargs))


class HookRegistry:
    """
    Registry for managing application hooks.

    Hooks allow applications to customize ActingWeb behavior at key points
    without modifying the core library.
    """

    def __init__(self) -> None:
        self._property_hooks: dict[str, dict[str, list[Callable[..., Any]]]] = {}
        # Property hooks that declare a ``property_name`` keyword (4.0.0),
        # by id: they are given the name the request addresses.
        self._property_hooks_named: set[int] = set()
        self._callback_hooks: dict[str, list[Callable[..., Any]]] = {}
        # Hooks registered with ``allow_anonymous=True`` (4.0), by name: the
        # only hooks an unauthenticated POST to that name runs.
        self._anonymous_callback_hooks: dict[str, list[Callable[..., Any]]] = {}
        self._app_callback_hooks: dict[
            str, list[Callable[..., Any]]
        ] = {}  # New: for application-level callbacks
        self._subscription_hooks: list[Callable[..., Any]] = []
        self._lifecycle_hooks: dict[str, list[Callable[..., Any]]] = {}
        self._method_hooks: dict[
            str, list[Callable[..., Any]]
        ] = {}  # New: for method hooks
        self._action_hooks: dict[
            str, list[Callable[..., Any]]
        ] = {}  # New: for action hooks

    def _check_hook_permission(
        self,
        hook_type: str,
        resource_name: str,
        actor: Any,
        auth_context: dict[str, Any] | None = None,
    ) -> bool:
        """
        Check if hook execution is permitted based on unified access control.

        This provides transparent permission checking for hooks, so developers
        don't need to add explicit permission checks in their hook functions.

        Args:
            hook_type: Type of hook ('property', 'method', 'action')
            resource_name: Name of resource being accessed
            actor: Actor instance
            auth_context: Authentication context with peer information

        Returns:
            True if access is permitted, False otherwise
        """
        if not auth_context or not auth_context.get("peer_id"):
            # No peer context - this is likely basic/oauth auth, allow access
            return True

        if hook_type == "property":
            return self._check_property_hook_permission(
                resource_name, actor, auth_context
            )

        if hook_type not in ("method", "action"):
            logger.warning(f"Unknown hook type for permission check: {hook_type}")
            return True

        # Methods and actions (4.0): the shared decision, as their routes
        # ask it; a stated rule that does not match denies, an error or a
        # missing actor or configuration denies (it allowed).
        actor_id = getattr(actor, "id", None) or getattr(actor, "actor_id", None)
        peer_id = str(auth_context.get("peer_id") or "")
        config = auth_context.get("config")
        if not actor_id or not config or get_permission_evaluator is None:
            logger.warning(
                f"{hook_type} hook refused: no actor, configuration or evaluator"
            )
            return False
        try:
            evaluator = get_permission_evaluator(config)
            allowed = decide(
                config,
                str(actor_id),
                peer_id,
                "methods" if hook_type == "method" else "actions",
                resource_name,
                "call" if hook_type == "method" else "execute",
                # The request's own verb (the handler passes it), as its
                # route was decided with.
                method=str(auth_context.get("method") or "POST"),
                evaluator=evaluator,
            ).allowed
        except DbError:
            raise
        except Exception as e:
            logger.error(f"Error in hook permission check: {e}")
            return False
        if not allowed:
            logger.info(
                f"Hook access denied: {hook_type}:{resource_name} for {actor_id} -> {peer_id}"
            )
        return allowed

    def _check_property_hook_permission(
        self, property_path: str, actor: Any, auth_context: dict[str, Any]
    ) -> bool:
        """A peer's property hook runs only where the shared access decision
        allows the operation (4.0).

        The handler's own decision for the request rides in the context
        (``decision``) and is used as it is; otherwise the decision is made
        on ``permission_path`` (the property's true path), else on the path
        built from the hook's arguments. A grant that does not mention
        properties leaves it to the access table; an error, a peer with no
        actor id or no configuration denies. A storage fault raises.
        """
        decision = auth_context.get("decision")
        if decision is not None:
            return bool(decision.allowed)
        actor_id = getattr(actor, "id", None) or getattr(actor, "actor_id", None)
        peer_id = str(auth_context.get("peer_id") or "")
        config = auth_context.get("config")
        if not actor_id or not config:
            logger.warning(
                "Property hook refused: the actor or the configuration is unknown"
            )
            return False
        operation = {
            "get": "read",
            "put": "write",
            "post": "write",
            "delete": "delete",
        }.get(str(auth_context.get("operation", "get")), "read")
        path = str(auth_context.get("permission_path") or property_path)
        try:
            if get_permission_evaluator is None:
                return False
            # Resolved here, as the handlers resolve theirs (a patch on this
            # module applies).
            evaluator = get_permission_evaluator(config)
            return decide(
                config,
                str(actor_id),
                peer_id,
                "properties",
                path,
                operation,
                evaluator=evaluator,
            ).allowed
        except DbError:
            raise
        except Exception as e:
            logger.error(f"Error in property hook permission check: {e}")
            return False

    def _property_hook_kwargs(
        self, hook: Callable[..., Any], property_name: str
    ) -> dict[str, str]:
        """``{"property_name": ...}`` for a hook that declared it, else
        ``{}``: a hook with the four-argument signature is called as
        before."""
        if id(hook) in self._property_hooks_named:
            return {"property_name": property_name}
        return {}

    def register_property_hook(
        self, property_name: str, func: Callable[..., Any]
    ) -> None:
        """
        Register a property hook function.

        Args:
            property_name: Name of property to hook ("*" for all properties)
            func: Function with signature (actor, operation, value, path) -> Any;
                one that also declares a keyword-only ``property_name``
                parameter (or one after the four positional ones) is given
                the name the request addresses on every call (4.0.0)
        """
        if _declares_property_name(func):
            self._property_hooks_named.add(id(func))
        if property_name not in self._property_hooks:
            self._property_hooks[property_name] = {
                "get": [],
                "put": [],
                "post": [],
                "delete": [],
            }

        # Register for all operations unless function specifies otherwise
        operations = getattr(func, "_operations", ["get", "put", "post", "delete"])
        for op in operations:
            if op in self._property_hooks[property_name]:
                self._property_hooks[property_name][op].append(func)

    def register_callback_hook(
        self,
        callback_name: str,
        func: Callable[..., Any],
        *,
        allow_anonymous: bool = False,
    ) -> None:
        """
        Register a callback hook function.

        Args:
            callback_name: Name of callback to hook ("*" for all callbacks)
            func: Function with signature (actor, name, data) -> bool
            allow_anonymous: Also run this hook for a ``POST`` to
                ``/<actor>/callbacks/<callback_name>`` that carries no
                credentials (4.0), for a third party's webhook. The hook
                then authenticates its caller itself: its ``data`` carries
                ``anonymous: True``, the request's ``headers`` and its
                ``raw_body``. Refused (``ValueError``) for ``"*"`` and for
                the library's own callback names.
        """
        if allow_anonymous:
            from ..handlers.callbacks import is_reserved_callback_name

            if callback_name == "*" or is_reserved_callback_name(callback_name):
                raise ValueError(
                    f"allow_anonymous is refused for the callback name "
                    f"{callback_name!r}: the wildcard and the library's own "
                    f"callback paths are never reached without credentials"
                )
            self._anonymous_callback_hooks.setdefault(callback_name, []).append(func)
        if callback_name not in self._callback_hooks:
            self._callback_hooks[callback_name] = []
        self._callback_hooks[callback_name].append(func)

    def has_callback_hook(self, callback_name: str) -> bool:
        """Whether any hook would run for ``callback_name``: one registered
        for it, or for ``"*"`` (4.0). Tells "nothing handles this name"
        apart from "a hook ran and returned a falsy value", which
        :meth:`execute_callback_hooks` answers alike."""
        return bool(
            self._callback_hooks.get(callback_name) or self._callback_hooks.get("*")
        )

    def allows_anonymous_callback(self, callback_name: str) -> bool:
        """Whether a hook for ``callback_name`` was registered with
        ``allow_anonymous=True``."""
        return bool(self._anonymous_callback_hooks.get(callback_name))

    def register_app_callback_hook(
        self, callback_name: str, func: Callable[..., Any]
    ) -> None:
        """
        Register an application-level callback hook function.

        Args:
            callback_name: Name of callback to hook (e.g., "bot", "oauth")
            func: Function with signature (data) -> Any (no actor parameter)
        """
        if callback_name not in self._app_callback_hooks:
            self._app_callback_hooks[callback_name] = []
        self._app_callback_hooks[callback_name].append(func)

    def register_subscription_hook(self, func: Callable[..., Any]) -> None:
        """
        Register a subscription hook function.

        Args:
            func: Function with signature (actor, subscription, peer_id, data) -> bool
        """
        self._subscription_hooks.append(func)

    def register_lifecycle_hook(self, event: str, func: Callable[..., Any]) -> None:
        """
        Register a lifecycle hook function.

        Args:
            event: Lifecycle event name
            func: Function with signature ``(actor, **kwargs) -> Any``
        """
        if event == "trust_approved":
            _warn_trust_approved_deprecated()
        if event not in self._lifecycle_hooks:
            self._lifecycle_hooks[event] = []
        self._lifecycle_hooks[event].append(func)

    def decide_oauth2_trust(
        self, actor: Any, trust_type: str, config: Any, **kwargs: Any
    ) -> str | None:
        """The type an OAuth2/MCP client gets after the application's
        ``oauth2_trust_requested`` hooks, or None when it is declined (4.0).

        Each hook is called as ``hook(actor, trust_type=..., client_id=...,
        client_name=..., redirect_uri=..., provider=..., email=...,
        confirmed=..., **kwargs)`` and returns None (accept), a type name
        (use it) or False (decline). Fail closed, unlike the other lifecycle
        hooks: any False declines, an exception declines (logged), two hooks
        naming different types decline, and a type the client list does not
        accept declines. A storage fault (``DbError``) propagates.
        """
        from ..permission_integration import client_trust_type_acceptable

        chosen: str | None = None
        for hook in self._lifecycle_hooks.get(
            LifecycleEvent.OAUTH2_TRUST_REQUESTED.value, []
        ):
            try:
                result = self._execute_hook_in_sync_context(
                    hook, actor, trust_type=trust_type, **kwargs
                )
            except DbError:
                raise
            except Exception as e:
                logger.error(
                    f"oauth2_trust_requested hook {getattr(hook, '__name__', hook)} "
                    f"raised; the authorisation is declined: {e}"
                )
                return None
            if result is False:
                return None
            if result is None:
                continue
            if not isinstance(result, str) or (chosen and chosen != result):
                logger.warning("oauth2_trust_requested hooks disagree; declined")
                return None
            chosen = result
        effective = chosen or trust_type
        if not client_trust_type_acceptable(config, effective):
            logger.warning(
                f"oauth2_trust_requested chose {effective!r}, which the client "
                "list does not accept; declined"
            )
            return None
        return effective

    def decide_actor_delete_requested(self, actor: Any) -> None:
        """Ask the application's ``actor_delete_requested`` hooks whether the
        account may be deleted (4.2); return when every hook accepts.

        Each hook is called as ``hook(actor)`` and returns None or True
        (accept) or False (refuse), or raises
        :class:`~actingweb.db.exceptions.DeletionRefused` with a ``reason``.
        The first refusal stops the others. Fail closed: any other exception
        is not a refusal, it is logged and propagates, so the caller answers
        an error and nothing has changed. A storage fault (``DbError``)
        propagates.

        Raises:
            DeletionRefused: a hook refused (``False`` gives an empty reason).
        """
        from ..db.exceptions import DeletionRefused

        for hook in self._lifecycle_hooks.get(
            LifecycleEvent.ACTOR_DELETE_REQUESTED.value, []
        ):
            name = getattr(hook, "__name__", repr(hook))
            try:
                result = self._execute_hook_in_sync_context(hook, actor)
            except (DbError, DeletionRefused):
                raise
            except Exception as e:
                logger.error(
                    f"actor_delete_requested hook {name} raised; the deletion "
                    f"is not begun: {type(e).__name__}: {e}"
                )
                raise
            if result is False:
                raise DeletionRefused("")

    def fire_actor_deletion_begun(self, actor: Any) -> bool:
        """Run the ``actor_deletion_begun`` hooks (4.2); whether every one
        returned. Unlike the other lifecycle hooks a failure is reported:
        an exception (a ``DbError`` too) is logged and the next hook still
        runs, and the begin is left incomplete so a repeated begin
        (``begin_deletion``, ``complete_stalled_deletions``) calls the hooks
        again."""
        ok = True
        for hook in self._lifecycle_hooks.get(
            LifecycleEvent.ACTOR_DELETION_BEGUN.value, []
        ):
            name = getattr(hook, "__name__", repr(hook))
            try:
                self._execute_hook_in_sync_context(hook, actor)
            except Exception as e:  # folds DbError: begin left incomplete
                logger.error(
                    f"actor_deletion_begun hook {name} failed: {type(e).__name__}: {e}"
                )
                ok = False
        return ok

    def has_lifecycle_hooks(self, event: str) -> bool:
        """Whether a hook is registered for ``event``."""
        return bool(self._lifecycle_hooks.get(event))

    def register_method_hook(self, method_name: str, func: Callable[..., Any]) -> None:
        """
        Register a method hook function.

        Args:
            method_name: Name of method to hook ("*" for all methods)
            func: Function with signature (actor, method_name, data) -> Any
        """
        if method_name not in self._method_hooks:
            self._method_hooks[method_name] = []
        self._method_hooks[method_name].append(func)

    def register_action_hook(self, action_name: str, func: Callable[..., Any]) -> None:
        """
        Register an action hook function.

        Args:
            action_name: Name of action to hook ("*" for all actions)
            func: Function with signature (actor, action_name, data) -> Any
        """
        if action_name not in self._action_hooks:
            self._action_hooks[action_name] = []
        self._action_hooks[action_name].append(func)

    def _execute_hook_in_sync_context(
        self, hook: Callable[..., Any], *args: Any, **kwargs: Any
    ) -> Any:
        """Execute a hook in sync context, handling both sync and async hooks.

        For use in sync contexts only. In async contexts, use the _async methods.

        - Sync hooks: Called directly
        - Async hooks: Executed via asyncio.run() if no event loop exists,
                       or via thread pool if already in an async context

        Args:
            hook: The hook function to execute
            *args: Positional arguments to pass to the hook
            **kwargs: Keyword arguments to pass to the hook

        Returns:
            Result from the hook execution
        """
        if not inspect.iscoroutinefunction(hook):
            return hook(*args, **kwargs)
        try:
            # Only the probe: a RuntimeError the hook raises is its own.
            asyncio.get_running_loop()
        except RuntimeError:
            running = False
        else:
            running = True
        name = getattr(hook, "__name__", repr(hook))
        try:
            if not running:
                # No running loop (Flask, a script): one loop for this call.
                return asyncio.run(hook(*args, **kwargs))
            # We're in an async context - caller should use _async variant
            logger.warning(
                f"Async hook {name} called from sync method in async context. "
                "Consider using execute_*_hooks_async() for better performance."
            )
            # Run in a thread pool to avoid event loop conflicts.
            # Capture the calling thread's context (e.g. the MCP
            # RuntimeContext set for this request) and run asyncio.run
            # under it on the worker thread: a bare ThreadPoolExecutor
            # does not inherit ContextVars automatically, and wrapping
            # only the coroutine would be too late -- the coroutine's
            # Task binds its context at creation, inside the worker
            # thread, where the caller's context is not yet visible.
            import concurrent.futures

            ctx = contextvars.copy_context()
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(
                    ctx.run, _run_hook_coroutine, hook, args, kwargs
                )
                return future.result()
        except asyncio.CancelledError as e:
            # Cancelled inside its own loop (the caller's task is not
            # waiting on that loop): an ordinary exception, so the callers'
            # ``except Exception`` answers it (4.0).
            raise RuntimeError(f"Async hook {name} was cancelled") from e

    def execute_property_hooks(
        self,
        property_name: str,
        operation: str,
        actor: Any,
        value: Any,
        path: list[str] | None = None,
        auth_context: dict[str, Any] | None = None,
    ) -> Any:
        """Execute property hooks with transparent permission checking.

        A peer's hooks run only where its grant allows the operation; a
        denial returns ``PERMISSION_DENIED`` (4.0), distinct from ``None``.

        Note: If you have async hooks and are in an async context,
        use execute_property_hooks_async() instead for proper async execution.
        Async hooks in this method will be executed via asyncio.run() which
        may cause issues if already in an event loop.
        """
        path = path or []

        # Check permission before executing hooks
        if auth_context:
            auth_context["operation"] = operation  # Add operation to context

        property_path = "/".join([property_name] + (path or []))
        if not self._check_hook_permission(
            "property", property_path, actor, auth_context
        ):
            logger.debug(f"Property hook permission denied for {property_path}")
            # Distinct from None (a hook hiding a value or rejecting a
            # write): the caller answers 403 (4.0).
            return PERMISSION_DENIED

        # Execute hooks for specific property
        if property_name in self._property_hooks:
            hooks = self._property_hooks[property_name].get(operation, [])
            for hook in hooks:
                try:
                    value = self._execute_hook_in_sync_context(
                        hook,
                        actor,
                        operation,
                        value,
                        path,
                        **self._property_hook_kwargs(hook, property_name),
                    )
                    if value is None and operation in ["put", "post"]:
                        # Hook rejected the operation
                        return None
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error in property hook for {property_name}: {e}")
                    if operation in ["put", "post"]:
                        return None

        # Execute hooks for all properties; for the whole collection
        # (``property_name == "*"``) they ran above, as its own hooks, and
        # ran twice before 4.0.0.
        if "*" in self._property_hooks and property_name != "*":
            hooks = self._property_hooks["*"].get(operation, [])
            for hook in hooks:
                try:
                    value = self._execute_hook_in_sync_context(
                        hook,
                        actor,
                        operation,
                        value,
                        path,
                        **self._property_hook_kwargs(hook, property_name),
                    )
                    if value is None and operation in ["put", "post"]:
                        return None
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error in wildcard property hook: {e}")
                    if operation in ["put", "post"]:
                        return None

        return value

    def execute_callback_hooks(
        self,
        callback_name: str,
        actor: Any,
        data: Any,
        *,
        anonymous: bool = False,
    ) -> bool | dict[str, Any]:
        """Execute callback hooks and return whether callback was processed or result data.

        ``anonymous=True`` runs only the hooks registered for this exact name
        with ``allow_anonymous=True``, never the ``"*"`` hooks (4.0).

        Note: If you have async hooks and are in an async context,
        use execute_callback_hooks_async() instead for proper async execution.
        Async hooks in this method will be executed via asyncio.run() which
        may cause issues if already in an event loop.
        """
        processed = False
        result_data: dict[str, Any] | None = None
        named = self._anonymous_callback_hooks if anonymous else self._callback_hooks

        # Execute hooks for specific callback
        if callback_name in named:
            for hook in named[callback_name]:
                try:
                    hook_result = self._execute_hook_in_sync_context(
                        hook, actor, callback_name, data
                    )
                    if hook_result:
                        processed = True
                        if isinstance(hook_result, dict):
                            result_data = hook_result
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error in callback hook for {callback_name}: {e}")

        # Execute hooks for all callbacks
        if "*" in self._callback_hooks and not anonymous:
            for hook in self._callback_hooks["*"]:
                try:
                    hook_result = self._execute_hook_in_sync_context(
                        hook, actor, callback_name, data
                    )
                    if hook_result:
                        processed = True
                        if isinstance(hook_result, dict):
                            result_data = hook_result
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error in wildcard callback hook: {e}")

        # Return result data if available, otherwise return processed status
        if result_data is not None:
            return result_data
        return processed

    def execute_app_callback_hooks(
        self, callback_name: str, data: Any
    ) -> bool | dict[str, Any]:
        """Execute application-level callback hooks (no actor context).

        Note: If you have async hooks and are in an async context,
        use execute_app_callback_hooks_async() instead for proper async execution.
        Async hooks in this method will be executed via asyncio.run() which
        may cause issues if already in an event loop.
        """
        processed = False
        result_data: dict[str, Any] | None = None

        # Execute hooks for specific callback
        if callback_name in self._app_callback_hooks:
            for hook in self._app_callback_hooks[callback_name]:
                try:
                    hook_result = self._execute_hook_in_sync_context(hook, data)
                    if hook_result:
                        processed = True
                        if isinstance(hook_result, dict):
                            result_data = hook_result
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error in app callback hook '{callback_name}': {e}")

        # Return result data if available, otherwise return processed status
        if result_data is not None:
            return result_data
        return processed

    def execute_subscription_hooks(
        self, actor: Any, subscription: dict[str, Any], peer_id: str, data: Any
    ) -> bool:
        """Execute subscription hooks and return whether subscription was processed.

        Note: If you have async hooks and are in an async context,
        use execute_subscription_hooks_async() instead for proper async execution.
        Async hooks in this method will be executed via asyncio.run() which
        may cause issues if already in an event loop.
        """
        processed = False

        for hook in self._subscription_hooks:
            try:
                hook_result = self._execute_hook_in_sync_context(
                    hook, actor, subscription, peer_id, data
                )
                if hook_result:
                    processed = True
            except DbError:
                raise
            except Exception as e:
                logger.error(f"Error in subscription hook: {e}")

        return processed

    def execute_lifecycle_hooks(self, event: str, actor: Any, **kwargs: Any) -> Any:
        """Execute lifecycle hooks.

        Note: If you have async hooks and are in an async context,
        use execute_lifecycle_hooks_async() instead for proper async execution.
        Async hooks in this method will be executed via asyncio.run() which
        may cause issues if already in an event loop.
        """
        return self._each_lifecycle_hook(
            event,
            lambda hook: self._execute_hook_in_sync_context(hook, actor, **kwargs),
        )

    def _each_lifecycle_hook(
        self, event: str, run: Callable[[Callable[..., Any]], Any]
    ) -> Any:
        """Run ``event``'s lifecycle hooks with ``run(hook)``, in order, with
        the one error policy (a ``DbError`` propagates, a bad signature is
        reported once, anything else is logged and the next hook runs). The
        result of the last hook that returned something."""
        result = None
        for hook in self._lifecycle_hooks.get(event, []):
            try:
                hook_result = run(hook)
                if hook_result is not None:
                    result = hook_result
            except DbError:
                raise
            except TypeError as e:
                self._report_signature_error(event, hook, e)
            except Exception as e:
                logger.error(f"Error in lifecycle hook for {event}: {e}")
        return result

    _signature_errors_reported: set[tuple[str, str]] = set()

    @classmethod
    def _report_signature_error(cls, event: str, hook: Any, error: TypeError) -> None:
        """A lifecycle hook that raised ``TypeError``, most often one written
        without ``**kwargs`` that is handed an argument it does not name
        (4.0: ``trust_deleted`` gets ``initiated_by_peer`` on every route).
        The first one per hook and event, per process, is logged with the
        hook's name and the hint; every later one as any hook error."""
        name = getattr(hook, "__qualname__", None) or repr(hook)
        if (event, name) in cls._signature_errors_reported:
            logger.error(f"Error in lifecycle hook for {event}: {error}")
            return
        cls._signature_errors_reported.add((event, name))
        logger.error(
            f"Lifecycle hook {name} for {event} raised TypeError ({error}); "
            "if it does not take **kwargs, add it (a lifecycle hook must "
            "accept **kwargs)"
        )

    def execute_method_hooks(
        self,
        method_name: str,
        actor: Any,
        data: Any,
        auth_context: dict[str, Any] | None = None,
    ) -> Any:
        """Execute method hooks with transparent permission checking.

        Note: If you have async hooks and are in an async context,
        use execute_method_hooks_async() instead for proper async execution.
        Async hooks in this method will be executed via asyncio.run() which
        may cause issues if already in an event loop.
        """
        # Check permission before executing hooks
        if not self._check_hook_permission("method", method_name, actor, auth_context):
            logger.debug(f"Method hook permission denied for {method_name}")
            return None

        result = None

        # Execute hooks for specific method
        if method_name in self._method_hooks:
            for hook in self._method_hooks[method_name]:
                try:
                    hook_result = self._execute_hook_in_sync_context(
                        hook, actor, method_name, data
                    )
                    if hook_result is not None:
                        result = hook_result
                        break  # First successful hook wins
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error in method hook for {method_name}: {e}")

        # Execute hooks for all methods if no specific hook handled it
        if result is None and "*" in self._method_hooks:
            for hook in self._method_hooks["*"]:
                try:
                    hook_result = self._execute_hook_in_sync_context(
                        hook, actor, method_name, data
                    )
                    if hook_result is not None:
                        result = hook_result
                        break  # First successful hook wins
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error in wildcard method hook: {e}")

        return result

    def execute_action_hooks(
        self,
        action_name: str,
        actor: Any,
        data: Any,
        auth_context: dict[str, Any] | None = None,
    ) -> Any:
        """Execute action hooks with transparent permission checking.

        Note: If you have async hooks and are in an async context,
        use execute_action_hooks_async() instead for proper async execution.
        Async hooks in this method will be executed via asyncio.run() which
        may cause issues if already in an event loop.

        Raises:
            ToolError: a hook raised it to refuse the call with a message
                (4.0). No later hook runs. Any other exception from a hook
                is logged and the next hook is tried.
            DbError: a hook's store fault.
        """
        # Check permission before executing hooks
        if not self._check_hook_permission("action", action_name, actor, auth_context):
            logger.debug(f"Action hook permission denied for {action_name}")
            return None

        result = None

        # Execute hooks for specific action
        if action_name in self._action_hooks:
            for hook in self._action_hooks[action_name]:
                try:
                    hook_result = self._execute_hook_in_sync_context(
                        hook, actor, action_name, data
                    )
                    if hook_result is not None:
                        result = hook_result
                        break  # First successful hook wins
                except DbError:
                    raise
                except ToolError:
                    # The author's refusal, with a message for the caller: it
                    # ends the call, and no later hook acts on what this one
                    # refused.
                    raise
                except Exception as e:
                    logger.error(f"Error in action hook for {action_name}: {e}")

        # Execute hooks for all actions if no specific hook handled it
        if result is None and "*" in self._action_hooks:
            for hook in self._action_hooks["*"]:
                try:
                    hook_result = self._execute_hook_in_sync_context(
                        hook, actor, action_name, data
                    )
                    if hook_result is not None:
                        result = hook_result
                        break  # First successful hook wins
                except DbError:
                    raise
                except ToolError:
                    # The author's refusal, with a message for the caller: it
                    # ends the call, and no later hook acts on what this one
                    # refused.
                    raise
                except Exception as e:
                    logger.error(f"Error in wildcard action hook: {e}")

        return result

    # Async execution methods for native async/await support

    async def execute_method_hooks_async(
        self,
        method_name: str,
        actor: Any,
        data: Any,
        auth_context: dict[str, Any] | None = None,
    ) -> Any:
        """Execute method hooks with native async support.

        Use this method when calling from an async context (FastAPI handlers).
        Supports both sync and async hooks:
        - Async hooks are awaited directly
        - Sync hooks are called directly (sync-compatible)

        Args:
            method_name: Name of the method hook to execute
            actor: ActorInterface instance
            data: Request data/parameters
            auth_context: Optional authentication context

        Returns:
            Result from the first successful hook, or None
        """
        # Permission check (sync - fast operation)
        if not self._check_hook_permission("method", method_name, actor, auth_context):
            logger.debug(f"Method hook permission denied for {method_name}")
            return None

        result = None

        # Execute hooks for specific method
        if method_name in self._method_hooks:
            for hook in self._method_hooks[method_name]:
                try:
                    if inspect.iscoroutinefunction(hook):
                        hook_result = await hook(actor, method_name, data)
                    else:
                        hook_result = hook(actor, method_name, data)

                    if hook_result is not None:
                        result = hook_result
                        break  # First successful hook wins
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error in method hook for {method_name}: {e}")

        # Execute wildcard hooks if no specific hook handled it
        if result is None and "*" in self._method_hooks:
            for hook in self._method_hooks["*"]:
                try:
                    if inspect.iscoroutinefunction(hook):
                        hook_result = await hook(actor, method_name, data)
                    else:
                        hook_result = hook(actor, method_name, data)

                    if hook_result is not None:
                        result = hook_result
                        break
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error in wildcard method hook: {e}")

        return result

    async def execute_action_hooks_async(
        self,
        action_name: str,
        actor: Any,
        data: Any,
        auth_context: dict[str, Any] | None = None,
    ) -> Any:
        """Execute action hooks with native async support.

        See execute_method_hooks_async for details.

        Args:
            action_name: Name of the action hook to execute
            actor: ActorInterface instance
            data: Request data/parameters
            auth_context: Optional authentication context

        Returns:
            Result from the first successful hook, or None

        Raises:
            ToolError: a hook raised it to refuse the call with a message
                (4.0). No later hook runs.
            DbError: a hook's store fault.
        """
        if not self._check_hook_permission("action", action_name, actor, auth_context):
            logger.debug(f"Action hook permission denied for {action_name}")
            return None

        result = None

        if action_name in self._action_hooks:
            for hook in self._action_hooks[action_name]:
                try:
                    if inspect.iscoroutinefunction(hook):
                        hook_result = await hook(actor, action_name, data)
                    else:
                        hook_result = hook(actor, action_name, data)

                    if hook_result is not None:
                        result = hook_result
                        break
                except DbError:
                    raise
                except ToolError:
                    # The author's refusal, with a message for the caller: it
                    # ends the call, and no later hook acts on what this one
                    # refused.
                    raise
                except Exception as e:
                    logger.error(f"Error in action hook for {action_name}: {e}")

        if result is None and "*" in self._action_hooks:
            for hook in self._action_hooks["*"]:
                try:
                    if inspect.iscoroutinefunction(hook):
                        hook_result = await hook(actor, action_name, data)
                    else:
                        hook_result = hook(actor, action_name, data)

                    if hook_result is not None:
                        result = hook_result
                        break
                except DbError:
                    raise
                except ToolError:
                    # The author's refusal, with a message for the caller: it
                    # ends the call, and no later hook acts on what this one
                    # refused.
                    raise
                except Exception as e:
                    logger.error(f"Error in wildcard action hook: {e}")

        return result

    async def execute_property_hooks_async(
        self,
        property_name: str,
        operation: str,
        actor: Any,
        value: Any,
        path: list[str] | None = None,
        auth_context: dict[str, Any] | None = None,
    ) -> Any:
        """Execute property hooks asynchronously with transparent permission checking.

        Args:
            property_name: Name of the property
            operation: Operation being performed (get, put, post, delete)
            actor: ActorInterface instance
            value: Property value
            path: Optional path components for nested properties
            auth_context: Optional authentication context

        Returns:
            Modified property value or None if operation was rejected;
            ``PERMISSION_DENIED`` when the caller's grant does not allow the
            operation (4.0; the caller answers 403)
        """
        path = path or []

        # Check permission before executing hooks
        if auth_context:
            auth_context["operation"] = operation  # Add operation to context

        property_path = "/".join([property_name] + (path or []))
        if not self._check_hook_permission(
            "property", property_path, actor, auth_context
        ):
            logger.debug(f"Property hook permission denied for {property_path}")
            # Distinct from None (a hook hiding a value or rejecting a
            # write): the caller answers 403 (4.0).
            return PERMISSION_DENIED

        # Execute hooks for specific property
        if property_name in self._property_hooks:
            hooks = self._property_hooks[property_name].get(operation, [])
            for hook in hooks:
                try:
                    named = self._property_hook_kwargs(hook, property_name)
                    if inspect.iscoroutinefunction(hook):
                        value = await hook(actor, operation, value, path, **named)
                    else:
                        value = hook(actor, operation, value, path, **named)

                    if value is None and operation in ["put", "post"]:
                        # Hook rejected the operation
                        return None
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error in property hook for {property_name}: {e}")
                    if operation in ["put", "post"]:
                        return None

        # Execute hooks for all properties; for the whole collection
        # (``property_name == "*"``) they ran above, as its own hooks, and
        # ran twice before 4.0.0.
        if "*" in self._property_hooks and property_name != "*":
            hooks = self._property_hooks["*"].get(operation, [])
            for hook in hooks:
                try:
                    named = self._property_hook_kwargs(hook, property_name)
                    if inspect.iscoroutinefunction(hook):
                        value = await hook(actor, operation, value, path, **named)
                    else:
                        value = hook(actor, operation, value, path, **named)

                    if value is None and operation in ["put", "post"]:
                        return None
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error in wildcard property hook: {e}")
                    if operation in ["put", "post"]:
                        return None

        return value

    async def execute_callback_hooks_async(
        self, callback_name: str, actor: Any, data: Any
    ) -> bool | dict[str, Any]:
        """Execute callback hooks asynchronously.

        Runs every hook for the name and the ``"*"`` hooks, so it is not for
        an anonymous webhook: the library dispatches those with
        :meth:`execute_callback_hooks` and ``anonymous=True``.

        Args:
            callback_name: Name of the callback
            actor: ActorInterface instance
            data: Callback data

        Returns:
            True if processed, or result data dict
        """
        processed = False
        result_data: dict[str, Any] | None = None

        # Execute hooks for specific callback
        if callback_name in self._callback_hooks:
            for hook in self._callback_hooks[callback_name]:
                try:
                    if inspect.iscoroutinefunction(hook):
                        hook_result = await hook(actor, callback_name, data)
                    else:
                        hook_result = hook(actor, callback_name, data)

                    if hook_result:
                        processed = True
                        if isinstance(hook_result, dict):
                            result_data = hook_result
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error in callback hook for {callback_name}: {e}")

        # Execute hooks for all callbacks
        if "*" in self._callback_hooks:
            for hook in self._callback_hooks["*"]:
                try:
                    if inspect.iscoroutinefunction(hook):
                        hook_result = await hook(actor, callback_name, data)
                    else:
                        hook_result = hook(actor, callback_name, data)

                    if hook_result:
                        processed = True
                        if isinstance(hook_result, dict):
                            result_data = hook_result
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error in wildcard callback hook: {e}")

        # Return result data if available, otherwise return processed status
        if result_data is not None:
            return result_data
        return processed

    async def execute_app_callback_hooks_async(
        self, callback_name: str, data: Any
    ) -> bool | dict[str, Any]:
        """Execute application-level callback hooks asynchronously (no actor context).

        Args:
            callback_name: Name of the callback
            data: Callback data

        Returns:
            True if processed, or result data dict
        """
        processed = False
        result_data: dict[str, Any] | None = None

        # Execute hooks for specific callback
        if callback_name in self._app_callback_hooks:
            for hook in self._app_callback_hooks[callback_name]:
                try:
                    if inspect.iscoroutinefunction(hook):
                        hook_result = await hook(data)
                    else:
                        hook_result = hook(data)

                    if hook_result:
                        processed = True
                        if isinstance(hook_result, dict):
                            result_data = hook_result
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error in app callback hook '{callback_name}': {e}")

        # Return result data if available, otherwise return processed status
        if result_data is not None:
            return result_data
        return processed

    async def execute_subscription_hooks_async(
        self, actor: Any, subscription: dict[str, Any], peer_id: str, data: Any
    ) -> bool:
        """Execute subscription hooks asynchronously.

        Args:
            actor: ActorInterface instance
            subscription: Subscription information
            peer_id: ID of the peer sending the subscription event
            data: Event data

        Returns:
            True if subscription was processed
        """
        processed = False

        for hook in self._subscription_hooks:
            try:
                if inspect.iscoroutinefunction(hook):
                    if await hook(actor, subscription, peer_id, data):
                        processed = True
                else:
                    if hook(actor, subscription, peer_id, data):
                        processed = True
            except DbError:
                raise
            except Exception as e:
                logger.error(f"Error in subscription hook: {e}")

        return processed

    LOOP_HOOK_TIMEOUT_SECONDS = 120.0
    """How long a worker thread waits for a coroutine hook it scheduled on
    the caller's loop (``execute_lifecycle_hooks_for_loop``)."""

    def execute_lifecycle_hooks_for_loop(
        self, event: str, loop: asyncio.AbstractEventLoop, actor: Any, **kwargs: Any
    ) -> Any:
        """``execute_lifecycle_hooks`` from a worker thread that an async
        caller on ``loop`` is waiting on (4.0): a coroutine hook is awaited
        on ``loop``, so its loop-bound resources work, and a sync hook runs
        here, off the loop. Same error policy; a coroutine hook that does not
        finish within ``LOOP_HOOK_TIMEOUT_SECONDS`` (or a loop that stopped)
        is cancelled and logged, and the next hook runs. Cancelling asks the
        task to stop; a hook that catches ``CancelledError`` keeps running
        on ``loop`` while the caller goes on. Never call it on ``loop``'s
        own thread: it would wait on itself."""

        def run(hook: Callable[..., Any]) -> Any:
            if not inspect.iscoroutinefunction(hook):
                return hook(actor, **kwargs)
            future = asyncio.run_coroutine_threadsafe(hook(actor, **kwargs), loop)
            try:
                return future.result(timeout=self.LOOP_HOOK_TIMEOUT_SECONDS)
            except TimeoutError:
                future.cancel()
                raise RuntimeError(
                    f"hook did not finish within {self.LOOP_HOOK_TIMEOUT_SECONDS}s"
                ) from None

        return self._each_lifecycle_hook(event, run)

    async def execute_lifecycle_hooks_async(
        self, event: str, actor: Any, **kwargs: Any
    ) -> Any:
        """Execute lifecycle hooks asynchronously.

        Args:
            event: Lifecycle event name
            actor: ActorInterface instance
            **kwargs: Additional event-specific arguments

        Returns:
            Result from the last hook, or None
        """
        result = None

        if event in self._lifecycle_hooks:
            for hook in self._lifecycle_hooks[event]:
                try:
                    if inspect.iscoroutinefunction(hook):
                        hook_result = await hook(actor, **kwargs)
                    else:
                        hook_result = hook(actor, **kwargs)

                    if hook_result is not None:
                        result = hook_result
                except DbError:
                    raise
                except TypeError as e:
                    self._report_signature_error(event, hook, e)
                except Exception as e:
                    logger.error(f"Error in lifecycle hook for {event}: {e}")

        return result

    def get_method_metadata_list(self) -> list[dict[str, Any]]:
        """Get list of all registered methods with their metadata.

        Returns a list of dictionaries containing name and metadata for each method.
        Wildcard (*) hooks are excluded from listing.

        Returns:
            List of dicts with name, description, input_schema, output_schema, annotations
        """
        result = []
        for method_name, hook_list in self._method_hooks.items():
            if method_name == "*":
                continue  # Don't list wildcard hooks

            # Get metadata from first hook (primary hook)
            if hook_list:
                metadata = get_hook_metadata(hook_list[0])
                result.append(
                    {
                        "name": method_name,
                        "description": metadata.description,
                        "input_schema": metadata.input_schema,
                        "output_schema": metadata.output_schema,
                        "annotations": metadata.annotations,
                    }
                )
        return result

    def get_action_metadata_list(self) -> list[dict[str, Any]]:
        """Get list of all registered actions with their metadata.

        Returns a list of dictionaries containing name and metadata for each action.
        Wildcard (*) hooks are excluded from listing.

        Returns:
            List of dicts with name, description, input_schema, output_schema, annotations
        """
        result = []
        for action_name, hook_list in self._action_hooks.items():
            if action_name == "*":
                continue  # Don't list wildcard hooks

            # Get metadata from first hook (primary hook)
            if hook_list:
                metadata = get_hook_metadata(hook_list[0])
                result.append(
                    {
                        "name": action_name,
                        "description": metadata.description,
                        "input_schema": metadata.input_schema,
                        "output_schema": metadata.output_schema,
                        "annotations": metadata.annotations,
                    }
                )
        return result


# Global hook registry instance
_hook_registry = HookRegistry()


def property_hook(
    property_name: str = "*", operations: list[str] | None = None
) -> Callable[..., Any]:
    """
    Decorator for registering property hooks.

    Args:
        property_name: Name of property to hook ("*" for all)
        operations: List of operations to hook (default: all)

    Example:
        .. code-block:: python

            @property_hook("email", ["get", "put"])
            def handle_email(actor, operation, value, path):
                if operation == "get":
                    return value if actor.is_owner() else None
                elif operation == "put":
                    return value.lower() if "@" in value else None
                return value
    """

    def decorator(func: Callable[..., Any]) -> Callable:
        setattr(func, "_operations", operations or ["get", "put", "post", "delete"])  # noqa: B010
        _hook_registry.register_property_hook(property_name, func)
        return func

    return decorator


def callback_hook(
    callback_name: str = "*", *, allow_anonymous: bool = False
) -> Callable[..., Any]:
    """
    Decorator for registering actor-level callback hooks.

    Args:
        callback_name: Name of callback to hook ("*" for all)
        allow_anonymous: See :meth:`HookRegistry.register_callback_hook`

    Example:
        .. code-block:: python

            @callback_hook("ping")
            def handle_ping_callback(actor, name, data):
                # Process actor-level callback
                return True
    """

    def decorator(func: Callable[..., Any]) -> Callable:
        _hook_registry.register_callback_hook(
            callback_name, func, allow_anonymous=allow_anonymous
        )
        return func

    return decorator


def app_callback_hook(callback_name: str) -> Callable[..., Any]:
    """
    Decorator for registering application-level callback hooks (no actor context).

    Args:
        callback_name: Name of callback to hook (e.g., "bot", "oauth")

    Example:
        .. code-block:: python

            @app_callback_hook("bot")
            def handle_bot_callback(data):
                # Process bot callback (no actor context)
                return True
    """

    def decorator(func: Callable[..., Any]) -> Callable:
        _hook_registry.register_app_callback_hook(callback_name, func)
        return func

    return decorator


def subscription_hook(func: Callable[..., Any]) -> Callable:
    """
    Decorator for registering subscription hooks.

    Example:
        .. code-block:: python

            @subscription_hook
            def handle_subscription(actor, subscription, peer_id, data):
                # Process subscription callback
                return True
    """
    _hook_registry.register_subscription_hook(func)
    return func


def lifecycle_hook(event: str) -> Callable[..., Any]:
    """
    Decorator for registering lifecycle hooks.

    Args:
        event: Lifecycle event name

    Example:
        .. code-block:: python

            @lifecycle_hook("actor_created")
            def on_actor_created(actor, **kwargs):
                # Initialize actor
                actor.properties.created_at = datetime.now()
    """

    def decorator(func: Callable[..., Any]) -> Callable:
        _hook_registry.register_lifecycle_hook(event, func)
        return func

    return decorator


def method_hook(
    method_name: str = "*",
    description: str = "",
    input_schema: dict[str, Any] | None = None,
    output_schema: dict[str, Any] | None = None,
    annotations: dict[str, Any] | None = None,
) -> Callable[..., Any]:
    """
    Decorator for registering method hooks with optional metadata.

    Args:
        method_name: Name of method to hook ("*" for all methods)
        description: Human-readable description of what the method does
        input_schema: JSON schema describing expected input parameters
        output_schema: JSON schema describing the expected return value.
            This describes the ActingWeb ``/actions`` / ``/methods``
            discovery surface only. It is NOT forwarded to MCP: a tool's
            ``outputSchema`` comes solely from
            ``@mcp_tool(output_schema=...)``. And neither one causes
            ``structuredContent`` to be emitted -- only a
            ``structuredContent`` key in the returned dict does that.
        annotations: Safety/behavior hints (e.g., readOnlyHint, idempotentHint)

    Example:
        .. code-block:: python

            @method_hook(
                "calculate",
                description="Perform a mathematical calculation",
                input_schema={
                    "type": "object",
                    "properties": {"x": {"type": "number"}},
                    "required": ["x"]
                },
                annotations={"readOnlyHint": True}
            )
            def handle_calculate_method(actor, method_name, data):
                # Execute RPC-style method
                result = perform_calculation(data)
                return {"result": result}
    """

    def decorator(func: Callable[..., Any]) -> Callable:
        # Store metadata on function
        metadata = HookMetadata(
            description=description,
            input_schema=input_schema,
            output_schema=output_schema,
            annotations=annotations,
        )
        setattr(func, "_hook_metadata", metadata)  # noqa: B010

        _hook_registry.register_method_hook(method_name, func)
        return func

    return decorator


def action_hook(
    action_name: str = "*",
    description: str = "",
    input_schema: dict[str, Any] | None = None,
    output_schema: dict[str, Any] | None = None,
    annotations: dict[str, Any] | None = None,
) -> Callable[..., Any]:
    """
    Decorator for registering action hooks with optional metadata.

    Args:
        action_name: Name of action to hook ("*" for all actions)
        description: Human-readable description of what the action does
        input_schema: JSON schema describing expected input parameters
        output_schema: JSON schema describing the expected return value.
            This describes the ActingWeb ``/actions`` / ``/methods``
            discovery surface only. It is NOT forwarded to MCP: a tool's
            ``outputSchema`` comes solely from
            ``@mcp_tool(output_schema=...)``. And neither one causes
            ``structuredContent`` to be emitted -- only a
            ``structuredContent`` key in the returned dict does that.
        annotations: Safety/behavior hints (e.g., destructiveHint, readOnlyHint)

    Example:
        .. code-block:: python

            @action_hook(
                "delete_record",
                description="Permanently delete a record",
                input_schema={
                    "type": "object",
                    "properties": {"record_id": {"type": "string"}},
                    "required": ["record_id"]
                },
                annotations={"destructiveHint": True, "readOnlyHint": False}
            )
            def handle_delete(actor, action_name, data):
                # Execute trigger-based action
                delete_record(data.get("record_id"))
                return {"status": "deleted"}
    """

    def decorator(func: Callable[..., Any]) -> Callable:
        # Store metadata on function
        metadata = HookMetadata(
            description=description,
            input_schema=input_schema,
            output_schema=output_schema,
            annotations=annotations,
        )
        setattr(func, "_hook_metadata", metadata)  # noqa: B010

        _hook_registry.register_action_hook(action_name, func)
        return func

    return decorator


def get_hook_registry() -> HookRegistry:
    """Get the global hook registry."""
    return _hook_registry
