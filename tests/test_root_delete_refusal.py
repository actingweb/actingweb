"""HTTP ``DELETE /<id>`` without ``with_deferred_deletion()`` (4.2).

thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, Phase 2:
AC-24 (the wipe runs in the request, as in 4.1) and AC-100 (the hook that
can refuse is asked first, and a refusal writes nothing). Through the
handler in process on real rows, both backends, uniqueness on and off.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from typing import Any

import pytest

from actingweb import deletion
from actingweb.aw_web_request import AWWebObj
from actingweb.db import get_actor
from actingweb.db.exceptions import DeletionRefused
from actingweb.handlers.root import RootHandler
from tests._deletion_helpers import UNIQUE, Env, make_env

pytestmark = pytest.mark.integration


@pytest.fixture(**UNIQUE)
def env(request: pytest.FixtureRequest) -> Iterator[Env]:
    e = make_env(bool(request.param), deferred=False)
    yield e
    from actingweb.actor import Actor

    for actor_id in e.actors:
        leftover = Actor(actor_id, config=e.config)  # closed: internal
        if leftover.id:
            leftover.delete()
        deletion.clear_actor_tombstone(actor_id, e.config)


def _delete(env: Env, actor: Any, passphrase: str = "pw-0123456789") -> AWWebObj:
    token = base64.b64encode(f"{actor.creator}:{passphrase}".encode()).decode()
    web = AWWebObj(params={}, headers={"Authorization": f"Basic {token}"})
    RootHandler(web, env.config, hooks=env.hooks).delete(actor.id)
    return web


def test_delete_wipes_in_the_request(env: Env) -> None:
    """AC-24"""
    actor = env.actor()
    env.record("actor_deleted_complete")
    web = _delete(env, actor)
    assert web.response.status_code == 204
    assert get_actor(env.config).get(actor_id=actor.id) is None
    assert env.events("actor_deleted_complete") == [actor.id]


def test_a_refusal_writes_nothing(env: Env) -> None:
    """AC-100"""
    actor = env.actor()
    creator = actor.creator

    def refuse(actor: Any, **kwargs: Any) -> None:
        raise DeletionRefused("a subscription is still active")

    env.hooks.register_lifecycle_hook("actor_delete_requested", refuse)
    web = _delete(env, actor)
    assert web.response.status_code == 403
    body = json.loads(web.response.body)
    assert body["code"] == "deletion_refused"
    assert body["reason"] == "a subscription is still active"
    assert deletion.read_tombstone(actor.id, env.config)[1] is None
    row = get_actor(env.config).get(actor_id=actor.id)
    assert row is not None and row["creator"] == creator


def test_the_hook_is_asked_once_with_the_actor(env: Env) -> None:
    actor = env.actor()
    asked: list[str] = []
    env.hooks.register_lifecycle_hook(
        "actor_delete_requested", lambda actor, **kw: asked.append(actor.id)
    )
    assert _delete(env, actor).response.status_code == 204
    assert asked == [actor.id]


def test_a_retry_of_a_finished_deletion_asks_nothing(env: Env) -> None:
    """A finished deletion whose row is gone is done: no hook, no 403."""
    from actingweb.actor import Actor
    from actingweb.deletion_finish import finish_deletion

    actor = env.actor()
    stale = Actor(actor.id, config=env.config)  # closed: internal
    finish_deletion(actor, config=env.config, hooks=env.hooks, origin="delete")
    asked: list[str] = []
    env.hooks.register_lifecycle_hook(
        "actor_delete_requested", lambda actor, **kw: asked.append(actor.id)
    )
    assert (
        finish_deletion(stale, config=env.config, hooks=env.hooks, origin="delete") == 0
    )
    assert asked == []
