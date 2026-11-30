"""Tests for ``title`` and ``outputSchema`` serialisation on tools/list.

``@mcp_tool`` accepts ``title`` and ``output_schema``; both must round-trip
through the ``/mcp`` ``tools/list`` builder. Hosts that key on the MCP
2025-11-25 ``Tool.title`` (e.g. Claude Code's tool-permission dialog) need
``title``, and clients supporting structured output need ``outputSchema``
to validate against.
"""

import unittest
from typing import Any
from unittest.mock import Mock, patch

from actingweb.config import Config
from actingweb.handlers.mcp import MCPHandler
from actingweb.interface.hooks import HookRegistry
from actingweb.mcp.decorators import mcp_tool
from actingweb.permission_evaluator import PermissionResult

# A resolved (truthy) peer id. Since Phase 3, tools/list fails closed to an
# empty list when no trust relationship resolved, so this test -- about
# schema-field serialisation, not permissions -- needs a real peer id and an
# allow-everything evaluator to reach any tools at all.
_PEER_ID = "oauth2_client:client-1:client-1"


class FakeActor:
    def __init__(self, actor_id: str = "actor1") -> None:
        self.id = actor_id
        # Peer id, when needed, is supplied via a mocked RuntimeContext in
        # each test — the real auth path sets it there, not on the actor.


def _list_tools(
    handler: MCPHandler,
    actor: FakeActor,
    client_info: dict[str, Any] | None = None,
) -> list:
    evaluator = Mock()
    evaluator.evaluate_permission = Mock(return_value=PermissionResult.ALLOWED)
    with (
        patch.object(
            MCPHandler, "authenticate_and_get_actor_cached", return_value=actor
        ),
        patch("actingweb.handlers.mcp.RuntimeContext") as mock_rc,
        patch(
            "actingweb.permission_evaluator.get_permission_evaluator",
            return_value=evaluator,
        ),
        patch(
            "actingweb.runtime_context.get_client_info_from_context",
            return_value=client_info,
        ),
    ):
        mock_mcp_context = Mock()
        mock_mcp_context.peer_id = _PEER_ID
        mock_rc.return_value.get_mcp_context.return_value = mock_mcp_context
        resp = handler.post(
            {
                "jsonrpc": "2.0",
                "id": "1",
                "method": "tools/list",
                "params": {},
            }
        )
    return resp.get("result", {}).get("tools", [])


class TestToolSchemaFieldSerialisation(unittest.TestCase):
    def setUp(self) -> None:
        self.actor = FakeActor()
        self.handler = MCPHandler(config=Config(mcp=True, unique_creator=False))

    def test_title_and_output_schema_are_serialised(self) -> None:
        hooks = HookRegistry()
        output_schema = {
            "type": "object",
            "properties": {"result": {"type": "string"}},
        }

        @mcp_tool(
            description="x",
            title="Friendly Title",
            output_schema=output_schema,
        )
        def hook(actor, action_name, data):
            return {}

        hooks.register_action_hook("t", hook)
        self.handler.hooks = hooks

        tools = _list_tools(self.handler, self.actor)
        self.assertEqual(len(tools), 1)
        tool = tools[0]
        self.assertEqual(tool.get("title"), "Friendly Title")
        self.assertEqual(tool.get("outputSchema"), output_schema)

    def test_omitted_when_unset(self) -> None:
        hooks = HookRegistry()

        @mcp_tool(description="x")
        def hook(actor, action_name, data):
            return {}

        hooks.register_action_hook("t", hook)
        self.handler.hooks = hooks

        tools = _list_tools(self.handler, self.actor)
        self.assertEqual(len(tools), 1)
        tool = tools[0]
        self.assertNotIn("title", tool)
        self.assertNotIn("outputSchema", tool)

    def test_only_title_set(self) -> None:
        hooks = HookRegistry()

        @mcp_tool(description="x", title="T")
        def hook(actor, action_name, data):
            return {}

        hooks.register_action_hook("t", hook)
        self.handler.hooks = hooks

        tool = _list_tools(self.handler, self.actor)[0]
        self.assertEqual(tool.get("title"), "T")
        self.assertNotIn("outputSchema", tool)

    def test_only_output_schema_set(self) -> None:
        hooks = HookRegistry()
        schema = {"type": "object"}

        @mcp_tool(description="x", output_schema=schema)
        def hook(actor, action_name, data):
            return {}

        hooks.register_action_hook("t", hook)
        self.handler.hooks = hooks

        tool = _list_tools(self.handler, self.actor)[0]
        self.assertNotIn("title", tool)
        self.assertEqual(tool.get("outputSchema"), schema)


class TestToolMetaSerialisation(unittest.TestCase):
    """``@mcp_tool(meta=...)`` is listed as the tool's ``_meta`` (AC-13..15)."""

    def setUp(self) -> None:
        self.actor = FakeActor()
        self.handler = MCPHandler(config=Config(mcp=True, unique_creator=False))

    def _register(self, **kwargs: Any) -> None:
        hooks = HookRegistry()

        @mcp_tool(description="x", **kwargs)
        def hook(actor: Any, action_name: str, data: Any) -> dict[str, Any]:
            return {}

        hooks.register_action_hook("t", hook)
        self.handler.hooks = hooks

    def test_meta_is_listed_as__meta(self) -> None:
        declared: dict[str, Any] = {"example.com/hint": 1, "nested": {"a": [1, 2]}}
        self._register(meta=declared)

        tool = _list_tools(self.handler, self.actor)[0]
        self.assertEqual(
            tool.get("_meta"), {"example.com/hint": 1, "nested": {"a": [1, 2]}}
        )
        self.assertNotIn("meta", tool)

        # The listed dict is a copy: mutating either side leaves the other.
        declared["example.com/hint"] = 2
        declared["nested"]["a"].append(3)
        tool["_meta"]["added"] = True
        again = _list_tools(self.handler, self.actor)[0]
        self.assertEqual(
            again.get("_meta"), {"example.com/hint": 1, "nested": {"a": [1, 2]}}
        )

    def test_meta_survives_the_chatgpt_formatting(self) -> None:
        self._register(meta={"example.com/hint": 1})

        with self.assertLogs("actingweb.handlers.mcp", level="DEBUG") as logs:
            tool = _list_tools(
                self.handler,
                self.actor,
                client_info={"name": "ChatGPT", "version": "1"},
            )[0]
        # The ChatGPT branch was the one that answered.
        self.assertTrue(
            any("Applying ChatGPT formatting" in line for line in logs.output)
        )
        self.assertEqual(tool.get("_meta"), {"example.com/hint": 1})
        self.assertNotIn("meta", tool)

    def test_no_meta_or_empty_meta_means_no__meta_key(self) -> None:
        for kwargs in ({}, {"meta": {}}, {"meta": None}):
            with self.subTest(kwargs=kwargs):
                self._register(**kwargs)
                for client_info in (None, {"name": "chatgpt"}):
                    tool = _list_tools(
                        self.handler, self.actor, client_info=client_info
                    )[0]
                    self.assertNotIn("_meta", tool)
                    self.assertNotIn("meta", tool)

    def test_meta_must_be_a_serialisable_dict(self) -> None:
        for bad in (["not", "a", "dict"], "text", 1, {"k": object()}, {"k": {1, 2}}):
            with self.subTest(bad=bad):
                with self.assertRaises(TypeError):
                    mcp_tool(description="x", meta=bad)  # type: ignore[arg-type]

    def test_meta_is_not_in_the_actions_listing(self) -> None:
        hooks = HookRegistry()

        @mcp_tool(description="x", meta={"example.com/hint": 1})
        def hook(actor: Any, action_name: str, data: Any) -> dict[str, Any]:
            return {}

        hooks.register_action_hook("t", hook)
        for entry in hooks.get_action_metadata_list():
            self.assertNotIn("meta", entry)
            self.assertNotIn("_meta", entry)
            self.assertNotIn("example.com/hint", repr(entry))


if __name__ == "__main__":
    unittest.main()
