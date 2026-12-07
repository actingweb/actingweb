"""A programmatic create returns the creator as it is stored, with
``unique_creator`` on (4.1.0rc2, AC-14). Runs on the isolated store, in the
``unique_creator`` group, on both backends.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from actingweb.actor import Actor
from actingweb.db import get_actor
from actingweb.interface.actor_interface import ActorInterface

pytestmark = pytest.mark.xdist_group(name="unique_creator")


def _mixed() -> str:
    return f"Mixed.{uuid.uuid4().hex[:12]}@Example.COM"


def _loaded(config: Any, actor_id: str | None) -> str | None:
    row = get_actor(config).get(actor_id=actor_id)
    return row["creator"] if row else None


def test_create_returns_what_a_load_returns(enforced_store: Any) -> None:
    """AC-14, ``unique_creator`` on: ``Actor.create`` and
    ``ActorInterface.create``; the creator record is the stored spelling."""
    config = enforced_store
    assert config.unique_creator
    actor = Actor(config=config)
    assert actor.create(
        url="https://test.example.com/", creator=_mixed(), passphrase="pw"
    )
    assert actor.creator == _loaded(config, actor.id)
    assert get_actor(config).get_creator_holder(actor.creator) == actor.id

    iface = ActorInterface.create(creator=_mixed(), config=config)
    assert iface.creator == _loaded(config, iface.id)
    assert get_actor(config).get_creator_holder(iface.creator) == iface.id


def test_delete_existing_with_another_spelling_replaces_that_holder(
    enforced_store: Any,
) -> None:
    """``delete_existing=True`` with a mixed-case spelling of a held
    creator deletes that holder and the new actor holds the creator (the
    lookup is by the stored spelling)."""
    config = enforced_store
    address = f"held.{uuid.uuid4().hex[:12]}@example.com"
    first = ActorInterface.create(creator=address, config=config)
    second = ActorInterface.create(
        creator=address.upper(),
        config=config,
        delete_existing=True,
    )
    assert second.creator == address
    assert get_actor(config).get(actor_id=first.id) is None
    assert get_actor(config).get_creator_holder(address) == second.id
