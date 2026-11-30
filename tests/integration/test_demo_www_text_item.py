"""The demo application's ``"*"`` property hook and the web UI's list items
(4.0.0, list-hooks plan Phase 2, AC-41).

Since 4.0.0 the web UI's list actions call the property hook with the real
item. The demo's wildcard hook parses JSON text on ``put``; it leaves list
item and metadata paths (``len(path) > 1``) alone, so a text item the edit
form saves as text stays text.
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from actingweb.aw_web_request import AWWebObj
from actingweb.config import Config
from actingweb.interface import ActingWebApp

DEMO_DIR = Path(__file__).resolve().parent.parent.parent / "examples" / "demo"


@pytest.fixture
def live() -> Any:
    if os.getenv("DATABASE_BACKEND", "dynamodb") != "dynamodb":
        pytest.skip("DynamoDB-only test")
    from actingweb.actor import Actor

    config = Config(unique_creator=False, database="dynamodb")
    actor_id = f"demo-text-{uuid.uuid4()}"
    a = Actor(config=config)
    assert a.create(
        url=f"https://example.com/{actor_id}",
        creator="tester@example.com",
        passphrase="testpass",
        actor_id=actor_id,
    )
    yield a, config
    a.delete()


def _demo_hooks() -> Any:
    sys.path.insert(0, str(DEMO_DIR))
    try:
        from shared_hooks.app.property_hooks import (  # pyright: ignore[reportMissingImports]
            register_property_hooks,
        )
    finally:
        sys.path.remove(str(DEMO_DIR))
    app = ActingWebApp(
        aw_type="urn:actingweb:test:demo_text",
        database="dynamodb",
        fqdn="demo-text.example.com",
        proto="http://",
    )
    register_property_hooks(app)
    return app.hooks


def test_a_text_item_stays_text(live: Any) -> None:
    from actingweb.handlers.www import WwwHandler

    myself, config = live
    lst = myself.property_lists.texts
    lst.append("first")
    webobj = AWWebObj(
        params={
            "action": "update",
            "item_index": "0",
            "item_format": "text",
            "item_value": "123",
        }
    )
    handler = WwwHandler(webobj, config, hooks=_demo_hooks())
    with mock.patch.object(handler, "require_authenticated_actor", return_value=myself):
        handler.post(myself.id, "properties/texts/items")
    assert webobj.response.status_code == 302, webobj.response.body
    assert lst.to_list() == ["123"]
