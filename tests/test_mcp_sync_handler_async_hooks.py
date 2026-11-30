"""An ``async def`` tool, prompt or resource hook through the synchronous
MCP handler runs to completion (Flask's ``/mcp``)
(thoughts/plans/2026-11-30-span-format-cross-version-guarantee.md, Phase 2:
AC-20 to AC-24, AC-37).

The tests are plain ``def`` tests that call ``MCPHandler.post`` with no event
loop running: that is the Flask path, where the bridge runs the hook with
``asyncio.run``. One test calls it with a loop running, the bridge's
worker-thread branch. Each answer is compared with the one a synchronous
twin of the hook gets.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from unittest.mock import Mock, patch

import pytest

from actingweb.handlers.mcp import MCPHandler
from actingweb.interface import ActingWebApp
from actingweb.interface.actor_interface import ActorInterface
from actingweb.mcp import mcp_prompt, mcp_resource, mcp_tool
from actingweb.permission_evaluator import PermissionResult
from actingweb.runtime_context import RuntimeContext
from tests.mcp_helpers import make_mcp_config, make_mcp_webobj
from tests.test_mcp_tool_failure_results import (
    CASES,
    HEADERS,
    _ActorObj,  # pyright: ignore[reportPrivateUsage]
)
from tests.test_mcp_tool_failure_results import (
    _app as _failing_app,  # pyright: ignore[reportPrivateUsage]
)

VALUE = {"answer": 42, "text": "done"}


def _app(ran: list[str]) -> ActingWebApp:
    app = ActingWebApp(
        aw_type="urn:actingweb:test:sync_handler_async_hooks",
        database="dynamodb",
        fqdn="test.example.com",
    ).with_devtest(enable=True)

    @app.action_hook("sync_tool")
    @mcp_tool(description="A tool")
    def sync_tool(actor: Any, action_name: str, data: Any) -> Any:
        return VALUE

    @app.action_hook("async_tool")
    @mcp_tool(description="A tool")
    async def async_tool(actor: Any, action_name: str, data: Any) -> Any:
        await asyncio.sleep(0)
        ran.append("tool")
        return VALUE

    @app.action_hook("context_tool")
    @mcp_tool(description="A tool that reads the MCP context")
    async def context_tool(actor: Any, action_name: str, data: Any) -> Any:
        await asyncio.sleep(0)
        ctx = RuntimeContext(actor).get_mcp_context()
        return {"client": ctx.client_id if ctx else None}

    @app.action_hook("cancelled_tool")
    @mcp_tool(description="A tool cancelled inside its own loop")
    async def cancelled_tool(actor: Any, action_name: str, data: Any) -> Any:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        await asyncio.sleep(0)
        ran.append("never")
        return VALUE

    @app.method_hook("sync_prompt")
    @mcp_prompt(description="A prompt")
    def sync_prompt(actor: Any, method_name: str, data: Any) -> Any:
        return {"prompt": "Say hello"}

    @app.method_hook("async_prompt")
    @mcp_prompt(description="A prompt")
    async def async_prompt(actor: Any, method_name: str, data: Any) -> Any:
        await asyncio.sleep(0)
        ran.append("prompt")
        return {"prompt": "Say hello"}

    @app.method_hook("sync_resource")
    @mcp_resource(uri_template="test://sync", description="A resource")
    def sync_resource(actor: Any, method_name: str, data: Any) -> Any:
        return VALUE

    @app.method_hook("async_resource")
    @mcp_resource(uri_template="test://async", description="A resource")
    async def async_resource(actor: Any, method_name: str, data: Any) -> Any:
        await asyncio.sleep(0)
        ran.append("resource")
        return VALUE

    return app


def _post(
    app: ActingWebApp,
    method: str,
    params: dict[str, Any],
    *,
    context: bool = False,
) -> dict[str, Any]:
    """One request through the synchronous handler, with no loop running
    unless the caller has one."""
    actor = ActorInterface(_ActorObj())  # type: ignore[arg-type]
    evaluator = Mock()
    evaluator.evaluate_permission = Mock(return_value=PermissionResult.ALLOWED)
    handler = MCPHandler(make_mcp_webobj(HEADERS), make_mcp_config(), hooks=app.hooks)

    def authenticate() -> ActorInterface:
        if context:
            # The handler's own setter, as authentication runs it.
            trust = Mock()
            trust.peerid = "test-peer"
            handler._set_mcp_runtime_context(  # pyright: ignore[reportPrivateUsage]
                actor, actor.id or "", "client-from-request", {}, trust
            )
        else:
            RuntimeContext(actor).set_mcp_context(
                client_id="test-client", trust_relationship=None, peer_id="test-peer"
            )
        return actor

    handler.authenticate_and_get_actor_cached = authenticate  # type: ignore[method-assign]
    with patch(
        "actingweb.permission_evaluator.get_permission_evaluator",
        return_value=evaluator,
    ):
        return handler.post(
            {"jsonrpc": "2.0", "id": 7, "method": method, "params": params}
        )


def _tool(name: str) -> dict[str, Any]:
    return {"name": name, "arguments": {}}


def test_an_async_tool_runs_and_answers_like_a_sync_one() -> None:
    """AC-20, no loop running (Flask)."""
    ran: list[str] = []
    app = _app(ran)
    answer = _post(app, "tools/call", _tool("async_tool"))
    assert ran == ["tool"]
    assert answer == _post(app, "tools/call", _tool("sync_tool"))
    assert "isError" not in answer["result"] or answer["result"]["isError"] is False


@pytest.mark.asyncio
async def test_an_async_tool_runs_with_a_loop_running() -> None:
    """AC-20, the bridge's worker-thread branch: the synchronous handler
    called from a coroutine."""
    ran: list[str] = []
    app = _app(ran)
    answer = _post(app, "tools/call", _tool("async_tool"))
    assert ran == ["tool"]
    assert answer == _post(app, "tools/call", _tool("sync_tool"))


def test_an_async_prompt_runs_and_answers_like_a_sync_one() -> None:
    """AC-21."""
    ran: list[str] = []
    app = _app(ran)
    answer = _post(app, "prompts/get", {"name": "async_prompt", "arguments": {}})
    assert ran == ["prompt"]
    assert answer == _post(app, "prompts/get", {"name": "sync_prompt", "arguments": {}})
    assert "Say hello" in repr(answer["result"])


def test_an_async_resource_runs_and_answers_like_a_sync_one() -> None:
    """AC-22: the same value read through two URIs answers the same
    contents, the URI aside."""
    ran: list[str] = []
    app = _app(ran)
    answer = _post(app, "resources/read", {"uri": "test://async"})
    assert ran == ["resource"]
    twin = _post(app, "resources/read", {"uri": "test://sync"})
    assert repr(answer).replace("test://async", "U") == repr(twin).replace(
        "test://sync", "U"
    )
    assert "coroutine" not in repr(answer)


@pytest.mark.parametrize(("name", "exc", "text"), CASES, ids=[c[0] for c in CASES])
def test_a_raising_async_tool_answers_and_logs_like_a_sync_one(
    name: str, exc: BaseException, text: str, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-23: the tool-failure result and its one line, as for the
    synchronous tool raising the same exception."""
    app = _failing_app(f"sync_bridge_failure_{name}", exc)
    caplog.set_level(logging.DEBUG)
    answer = _post(app, "tools/call", _tool("failing_async"))
    async_lines = [
        r
        for r in caplog.records
        if r.name.startswith("actingweb.handlers")
        and "Tool 'failing_async'" in r.getMessage()
    ]
    caplog.clear()
    twin = _post(app, "tools/call", _tool("failing"))
    sync_lines = [
        r
        for r in caplog.records
        if r.name.startswith("actingweb.handlers")
        and "Tool 'failing'" in r.getMessage()
    ]
    assert answer == twin
    assert answer["result"]["isError"] is True
    assert answer["result"]["content"] == [{"type": "text", "text": text}]
    assert len(async_lines) == 1 and len(sync_lines) == 1
    assert async_lines[0].levelno == sync_lines[0].levelno
    assert "asyncio.run() cannot be called" not in async_lines[0].getMessage()


def test_an_async_tool_sees_the_requests_mcp_context() -> None:
    """AC-24: the context the handler set for the request reaches the
    hook inside the bridge's loop."""
    app = _app([])
    answer = _post(app, "tools/call", _tool("context_tool"), context=True)
    assert "client-from-request" in repr(answer["result"])


def test_a_cancelled_async_tool_is_a_tool_failure() -> None:
    """AC-37 through the handler: an ordinary tool-failure result, not a
    ``CancelledError`` out of the handler."""
    ran: list[str] = []
    answer = _post(_app(ran), "tools/call", _tool("cancelled_tool"))
    assert ran == []
    assert answer["result"]["isError"] is True
    assert answer["result"]["content"] == [
        {"type": "text", "text": "The tool failed. The error was logged."}
    ]
