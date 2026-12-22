"""No lookup returns a closed account (4.2).

thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, Phase 2:
AC-89 (and AC-41 for the in-process calls): by an indexed property and by
creator, by the old value and by the parked value, both backends,
uniqueness on and off. The account stays loadable by id.
"""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import patch

import pytest

from actingweb.actor import Actor
from actingweb.interface.actor_interface import ActorInterface
from tests._adoption_helpers import uuid_email
from tests._deletion_helpers import UNIQUE, Env, env_for

pytestmark = pytest.mark.integration


@pytest.fixture(**UNIQUE)
def env(request: pytest.FixtureRequest) -> Iterator[Env]:
    yield from env_for(request)


def _closed(env: Env) -> tuple[Actor, str, str]:
    email = uuid_email()
    actor = env.actor(creator=email)
    assert actor.property is not None
    actor.property.oauthId = f"oid-{actor.id}"
    found = Actor(config=env.config)
    assert found.get_from_creator(email) and found.id == actor.id
    actor._park_creator()
    return actor, email, actor.creator or ""


def test_no_lookup_returns_a_parked_account(env: Env) -> None:
    """AC-89"""
    actor, email, parked = _closed(env)
    for value in (email, parked):
        core = Actor(config=env.config)
        assert not core.get_from_creator(value)
        assert core.id is None and core.actor is None
        assert ActorInterface.get_by_creator(value, env.config) is None
    core = Actor(config=env.config)
    core.get_from_property(name="oauthId", value=f"oid-{actor.id}")
    assert core.id is None and core.actor is None
    assert (
        ActorInterface.get_by_property("oauthId", f"oid-{actor.id}", env.config) is None
    )
    # Still loadable by id.
    assert Actor(actor.id, config=env.config).id == actor.id  # closed: internal
    assert ActorInterface.get_by_id(actor.id or "", env.config) is not None


def test_the_parked_value_is_refused_before_any_read(env: Env) -> None:
    """AC-41: no store read for a parked value."""
    _, _, parked = _closed(env)
    from actingweb.db import get_actor

    handle_cls = type(get_actor(env.config))
    with (
        patch.object(handle_cls, "get", side_effect=AssertionError("read")),
        patch.object(handle_cls, "get_by_creator", side_effect=AssertionError("read")),
        patch.object(
            handle_cls, "get_creator_holder", side_effect=AssertionError("read")
        ),
    ):
        assert not Actor(config=env.config).get_from_creator(parked)


def test_a_row_parked_after_the_listing_is_not_returned(env: Env) -> None:
    """The row the index listed is parked by the time it is loaded."""
    email = uuid_email()
    actor = env.actor(creator=email)
    real_get = Actor.get
    parked = [False]

    def get_then_park(self: Actor, actor_id: str | None = None) -> object:
        if not parked[0] and actor_id == actor.id:
            parked[0] = True
            Actor(actor.id, config=env.config)._park_creator()  # closed: internal
        return real_get(self, actor_id=actor_id)

    core = Actor(config=env.config)
    with patch.object(Actor, "get", get_then_park):
        found = core.get_from_creator(email)
    assert not found and core.id is None and core.actor is None
