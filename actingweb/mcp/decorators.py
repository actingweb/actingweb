"""
MCP decorators for exposing ActingWeb functionality through the Model Context Protocol.

These decorators are used to mark ActingWeb hooks as MCP-exposed functionality:
- @mcp_tool: Expose actions as MCP tools
- @mcp_resource: Expose resources as MCP resources
- @mcp_prompt: Expose methods as MCP prompts
"""

import json
from collections.abc import Callable
from typing import Any


def _copy_tool_meta(meta: Any) -> dict[str, Any] | None:
    """Validate ``@mcp_tool(meta=...)`` and return a deep copy of it.

    ``None`` and ``{}`` mean no ``_meta``. Anything else must be a dict that
    serialises to JSON (no ``NaN``/``Infinity``); otherwise ``TypeError`` is
    raised where the tool is declared. The JSON round trip is the copy, so the
    application's dict and the stored one never share a nested object.
    """
    if meta is None:
        return None
    if not isinstance(meta, dict):
        raise TypeError(f"mcp_tool(meta=...) must be a dict, not {type(meta).__name__}")
    if not meta:
        return None
    try:
        copied: dict[str, Any] = json.loads(json.dumps(meta, allow_nan=False))
    except (TypeError, ValueError) as e:
        raise TypeError(f"mcp_tool(meta=...) must be JSON-serialisable: {e}") from e
    return copied


def mcp_tool(
    name: str | None = None,
    description: str | None = None,
    input_schema: dict[str, Any] | None = None,
    allowed_clients: list[str] | None = None,
    client_descriptions: dict[str, str] | None = None,
    title: str | None = None,
    output_schema: dict[str, Any] | None = None,
    annotations: dict[str, Any] | None = None,
    visibility_predicate: Callable[[Any], bool] | None = None,
    description_predicate: Callable[[Any], str | None] | None = None,
    meta: dict[str, Any] | None = None,
) -> Callable[..., Any]:
    """
    Decorator to expose an ActingWeb action as an MCP tool.

    Args:
        name: Override name for the tool (defaults to action name)
        description: Human-readable description of what the tool does
        input_schema: JSON schema describing expected parameters
        allowed_clients: List of client types that can access this tool.
                        If None, tool is available to all clients.
                        Example: ["chatgpt", "claude", "cursor"]
        client_descriptions: Client-specific descriptions for safety/clarity.
                           Example: {"chatgpt": "Search your personal notes", "claude": "Search and store information"}
        title: Human-readable title for the tool (optional)
        output_schema: JSON schema describing the tool's output (optional).
                    Advertised as ``outputSchema`` in tools/list. It does **not**
                    cause ``structuredContent`` to be emitted — only a
                    ``structuredContent`` key in the hook's return value does
                    that. Declaring a schema and returning no
                    ``structuredContent`` is rejected by spec-conforming
                    clients, so ActingWeb logs a warning when it sees that.
        annotations: Safety and behavior annotations for the tool.
                    IMPORTANT: ChatGPT uses these for safety evaluation.
                    Example: {
                        "destructiveHint": True,  # Tool can cause destructive changes
                        "readOnlyHint": False,    # Tool modifies data
                        "idempotentHint": False,  # Repeated calls have different effects
                        "openWorldHint": False    # Tool doesn't interact with outside world
                    }
        visibility_predicate: Optional callable that takes the resolved ActorInterface
                    for the request and returns True if the tool should appear in
                    tools/list for that actor, False to omit it. Tools omitted from
                    listing can still be called by name; gated tools should also
                    enforce access at call time. Predicate exceptions are logged
                    and treated as False (fail-closed).
        description_predicate: Optional callable that takes the resolved ActorInterface
                    for the request and returns a per-actor description override (or
                    None to fall back to the static ``description`` / ``client_descriptions``).
                    Useful for feature-flagged tools whose description should mention
                    the feature only to actors who have it enabled, avoiding
                    information leakage to actors without the feature. Predicate
                    exceptions are logged and treated as None (fall back to default).
        meta: Optional JSON-serialisable dict, listed as the tool's ``_meta`` in
                    MCP ``tools/list`` (and nowhere else: not in ``/actions``).
                    The dict is copied when the tool is declared. ``None`` or
                    ``{}`` lists no ``_meta``. A non-dict, or a dict that does
                    not serialise to JSON, raises ``TypeError`` here.

    Return shape:
        The canonical return value is a dict with a ``content`` list, plus an
        optional ``isError`` and an optional ``structuredContent``. Anything
        else is wrapped as a single text block containing ``str(result)``,
        which is rarely what you want.

        When you return ``structuredContent``, also serialize the same object
        into a text ``content`` block: some clients ignore
        ``structuredContent``, and others discard text blocks whenever it is
        present, so only sending both reaches every client.

    Errors:
        To tell the model what went wrong, raise ``actingweb.mcp.ToolError``:
        its message is the text of an ``isError`` result. Any other exception
        answers a fixed text and is logged; its own text is never sent.

    Example:
        import json

        @action_hook("delete_note")
        @mcp_tool(
            description="Delete a note permanently",
            annotations={"destructiveHint": True, "readOnlyHint": False}
        )
        def handle_delete(actor, action_name, data):
            return {
                "content": [{"type": "text", "text": "Note deleted."}],
                "isError": False,
            }

        @action_hook("search")
        @mcp_tool(
            description="Search your notes",
            annotations={"readOnlyHint": True, "destructiveHint": False}
        )
        def handle_search(actor, action_name, data):
            payload = {"results": [...]}
            return {
                "structuredContent": payload,
                "content": [{"type": "text", "text": json.dumps(payload)}],
                "isError": False,
            }
    """

    tool_meta = _copy_tool_meta(meta)

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        func._mcp_type = "tool"  # type: ignore[attr-defined]
        func._mcp_metadata = {  # type: ignore[attr-defined]
            "name": name,
            "description": description,
            "input_schema": input_schema,
            "allowed_clients": allowed_clients,
            "client_descriptions": client_descriptions or {},
            "title": title,
            "output_schema": output_schema,
            "annotations": annotations,
            "visibility_predicate": visibility_predicate,
            "description_predicate": description_predicate,
            "meta": tool_meta,
        }
        return func

    return decorator


def mcp_resource(
    uri_template: str | None = None,
    name: str | None = None,
    description: str | None = None,
    mime_type: str = "application/json",
) -> Callable[..., Any]:
    """
    Decorator to expose an ActingWeb resource as an MCP resource.

    Args:
        uri_template: URI template for the resource (e.g., "config://{path}")
        name: Override name for the resource
        description: Human-readable description of the resource
        mime_type: MIME type of the resource content

    Example:
        @app.method_hook("config")
        @mcp_resource(uri_template="config://{path}")
        def get_config(actor, method_name, data):
            return {"setting": "value"}
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        func._mcp_type = "resource"  # type: ignore[attr-defined]
        func._mcp_metadata = {  # type: ignore[attr-defined]
            "uri_template": uri_template,
            "name": name,
            "description": description,
            "mime_type": mime_type,
        }
        return func

    return decorator


def mcp_prompt(
    name: str | None = None,
    description: str | None = None,
    arguments: list[dict[str, Any]] | None = None,
) -> Callable[..., Any]:
    """
    Decorator to expose an ActingWeb method as an MCP prompt.

    Args:
        name: Override name for the prompt
        description: Human-readable description of the prompt
        arguments: List of argument definitions for the prompt

    Example:
        @method_hook("generate_report")
        @mcp_prompt(
            description="Generate a report",
            arguments=[
                {"name": "report_type", "description": "Type of report", "required": True},
                {"name": "date_range", "description": "Date range for report", "required": False}
            ]
        )
        def generate_report_prompt(actor, method_name, data):
            return f"Generate a {data.get('report_type')} report"
    """

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        func._mcp_type = "prompt"  # type: ignore[attr-defined]
        func._mcp_metadata = {  # type: ignore[attr-defined]
            "name": name,
            "description": description,
            "arguments": arguments or [],
        }
        return func

    return decorator


def get_mcp_metadata(func: Callable[..., Any]) -> dict[str, Any] | None:
    """Get MCP metadata from a decorated function."""
    if hasattr(func, "_mcp_type") and hasattr(func, "_mcp_metadata"):
        mcp_type = getattr(func, "_mcp_type")  # noqa: B009
        mcp_metadata = getattr(func, "_mcp_metadata")  # noqa: B009
        return {"type": mcp_type, **mcp_metadata}
    return None


def is_mcp_exposed(func: Callable[..., Any]) -> bool:
    """Check if a function is exposed through MCP."""
    return hasattr(func, "_mcp_type")
