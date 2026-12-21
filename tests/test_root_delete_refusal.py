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


def test_an_unexpected_fault_after_begin_marked_is_not_answered_as_not_begun(
    env: Env,
) -> None:
    """AC-117: with the setting on, an exception that is no store fault and
    comes after the marker (here from the park) is not answered as "the
    deletion could not be started"; it propagates to the framework's 500."""
    from unittest.mock import patch

    env.config.deferred_deletion = True
    actor = env.actor()
    with (
        patch("actingweb.deletion_finish._park", side_effect=RuntimeError("bug")),
        pytest.raises(RuntimeError, match="bug"),
    ):
        _delete(env, actor)
    assert deletion.read_tombstone(actor.id, env.config)[1] is not None


def test_a_hook_that_raises_is_still_answered_as_not_begun(env: Env) -> None:
    """AC-117, the other side: the refusing hook's own fault answers the
    fixed 500 and nothing is written."""
    env.config.deferred_deletion = True
    actor = env.actor()

    def broken(actor: Any, **kwargs: Any) -> None:
        raise RuntimeError("hook bug")

    env.hooks.register_lifecycle_hook("actor_delete_requested", broken)
    web = _delete(env, actor)
    assert web.response.status_code == 500
    assert json.loads(web.response.body)["message"] == (
        "The deletion could not be started"
    )
    assert deletion.read_tombstone(actor.id, env.config)[1] is None


def _www_delete(
    env: Env, actor: Any, headers: dict[str, str] | None = None
) -> AWWebObj:
    from actingweb.handlers.www import WwwHandler

    token = base64.b64encode(f"{actor.creator}:pw-0123456789".encode()).decode()
    web = AWWebObj(
        params={}, headers={"Authorization": f"Basic {token}", **(headers or {})}
    )
    WwwHandler(web, env.config, hooks=env.hooks).delete(actor.id, "")
    return web


def test_the_web_ui_deletes_the_account_below_its_own_path(env: Env) -> None:
    """AC-118: ``DELETE /<id>/www`` deletes the account as ``DELETE /<id>``
    does (here: begins it, with the setting on), so the web UI's button
    works where the browser sends its credentials."""
    from actingweb.db.creator_rules import is_parked

    env.config.deferred_deletion = True
    env.config.ui = True
    actor = env.actor()
    web = _www_delete(env, actor)
    assert web.response.status_code == 204
    assert is_parked((get_actor(env.config).get(actor_id=actor.id) or {})["creator"])


def test_the_web_ui_delete_refuses_a_cross_site_request(env: Env) -> None:
    """AC-118: the web UI's mutation rule applies."""
    env.config.deferred_deletion = True
    env.config.ui = True
    actor = env.actor()
    web = _www_delete(
        env, actor, {"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"}
    )
    assert web.response.status_code == 403
    assert deletion.read_tombstone(actor.id, env.config)[1] is None


def test_a_hook_fault_is_answered_when_the_marker_read_faults_too(
    env: Env,
) -> None:
    """AC-117: the marker read after the hook's fault faults as well; the
    hook's fault is still what is answered."""
    from unittest.mock import patch

    from actingweb.db.exceptions import DbError

    env.config.deferred_deletion = True
    actor = env.actor()

    def broken(actor: Any, **kwargs: Any) -> None:
        raise RuntimeError("hook bug")

    env.hooks.register_lifecycle_hook("actor_delete_requested", broken)
    real = deletion.read_tombstone
    calls: list[int] = []

    def second_read_faults(*a: Any, **k: Any) -> Any:
        calls.append(1)
        if len(calls) > 1:
            raise DbError("tombstone read")
        return real(*a, **k)

    with patch.object(deletion, "read_tombstone", side_effect=second_read_faults):
        web = _delete(env, actor)
    assert web.response.status_code == 500
