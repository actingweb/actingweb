"""A programmatic create returns the creator as it is stored (4.1.0rc2,
thoughts/plans/2026-12-07-4-1-0rc2-fixes.md, Phase 2), with
``unique_creator`` off. The run's backend; the ``unique_creator`` case is
``tests/integration/test_create_returns_stored_creator_unique.py``.
"""

from __future__ import annotations

import base64
import os
import uuid
from collections.abc import Iterator
from typing import Any
from unittest.mock import Mock

import pytest

from actingweb.actor import Actor
from actingweb.auth import Auth
from actingweb.constants import DEFAULT_CREATOR
from actingweb.db import get_actor
from actingweb.interface.actor_interface import ActorInterface
from actingweb.interface.hooks import HookRegistry
from tests._adoption_helpers import make_config

BACKEND = os.environ.get("DATABASE_BACKEND", "dynamodb")


@pytest.fixture
def config() -> Any:
    return make_config(database=BACKEND)


@pytest.fixture
def made(config: Any) -> Iterator[list[Actor]]:
    """Actors a test created, deleted after it."""
    actors: list[Actor] = []
    yield actors
    for actor in actors:
        if actor.id:
            Actor(actor_id=actor.id, config=config).delete()


def _mixed() -> str:
    return f"Mixed.{uuid.uuid4().hex[:12]}@Example.COM"


def _loaded_creator(config: Any, actor_id: str | None) -> str | None:
    loaded = Actor(actor_id=actor_id, config=config)
    return loaded.creator


def _core_create(config: Any, creator: str, **kw: Any) -> Actor:
    actor = Actor(config=config)
    assert actor.create(
        url="https://test.example.com/", creator=creator, passphrase="pw", **kw
    )
    return actor


def test_the_backend_stores_an_at_value_lowercased(
    config: Any, made: list[Actor]
) -> None:
    """The baseline: what a load returns is the stored row's spelling."""
    creator = _mixed()
    actor = _core_create(config, creator)
    made.append(actor)
    row = get_actor(config).get(actor_id=actor.id)
    assert row is not None and row["creator"] == creator.lower()
    assert _loaded_creator(config, actor.id) == creator.lower()


def test_create_returns_what_a_load_returns(config: Any, made: list[Actor]) -> None:
    """AC-14, ``unique_creator`` off: ``Actor.create`` and
    ``ActorInterface.create``."""
    actor = _core_create(config, _mixed())
    made.append(actor)
    assert actor.creator == _loaded_creator(config, actor.id)

    iface = ActorInterface.create(creator=_mixed(), config=config)
    made.append(iface.core_actor)
    assert iface.creator == _loaded_creator(config, iface.id)


def test_actor_created_sees_the_stored_spelling(config: Any, made: list[Actor]) -> None:
    """AC-15"""
    hooks = HookRegistry()
    seen: list[str | None] = []
    hooks.register_lifecycle_hook("actor_created", lambda a: seen.append(a.creator))
    iface = ActorInterface.create(creator=_mixed(), config=config, hooks=hooks)
    made.append(iface.core_actor)
    assert seen == [_loaded_creator(config, iface.id)]


def test_basic_auth_accepts_the_returned_creator(
    config: Any, made: list[Actor]
) -> None:
    """AC-16: the creator a programmatic create returned, with its
    passphrase, signs in with Basic auth."""
    iface = ActorInterface.create(creator=_mixed(), config=config, passphrase="pw-16")
    made.append(iface.core_actor)
    token = base64.b64encode(f"{iface.creator}:pw-16".encode()).decode()
    appreq = Mock()
    appreq.request.headers = {"Authorization": f"Basic {token}"}
    auth = Auth(iface.id, auth_type="basic", config=config)
    auth.check_authentication(appreq, "/")
    assert auth.acl["authenticated"] is True
    assert auth.acl["relationship"] == "creator"


def test_a_creator_without_an_at_is_returned_as_passed(
    config: Any, made: list[Actor]
) -> None:
    """AC-17"""
    creator = f"Handle-{uuid.uuid4().hex[:12]}"
    actor = _core_create(config, creator)
    made.append(actor)
    assert actor.creator == creator == _loaded_creator(config, actor.id)


def test_an_empty_creator_is_the_default(config: Any, made: list[Actor]) -> None:
    """AC-17"""
    actor = _core_create(config, "")
    made.append(actor)
    assert actor.creator == DEFAULT_CREATOR == _loaded_creator(config, actor.id)
