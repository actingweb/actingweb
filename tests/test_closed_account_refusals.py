"""A closed account refuses every path, with or without a credential (4.2).

thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, Phase 2:
AC-43, AC-58 to AC-61, AC-99. Driven through the handlers in process on
real rows (both backends, uniqueness on and off): each path answers before
the park and refuses after it; the peer's trust stays.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

from actingweb import trust as trust_module
from actingweb.auth import check_and_verify_auth
from actingweb.aw_web_request import AWWebObj
from actingweb.db import get_subscription_diff_list
from actingweb.handlers.callbacks import CallbacksHandler
from actingweb.handlers.meta import MetaHandler
from actingweb.handlers.methods import MethodsHandler
from actingweb.handlers.trust import TrustPeerHandler, TrustRelationshipHandler
from tests._adoption_helpers import aid
from tests._deletion_helpers import UNIQUE, Env, env_for

pytestmark = pytest.mark.integration


@pytest.fixture(**UNIQUE)
def env(request: pytest.FixtureRequest) -> Iterator[Env]:
    yield from env_for(request)


def _web(headers: dict[str, str] | None = None, body: str | None = None) -> AWWebObj:
    return AWWebObj(params={}, headers=headers or {}, body=body)


def _trust(env: Env, actor_id: str, peer: str = "peer-1") -> str:
    secret = secrets.token_hex(20)
    assert trust_module.Trust(actor_id=actor_id, peerid=peer, config=env.config).create(
        baseuri=f"https://peer.example.com/{peer}",
        peer_type="urn:actingweb:test:peer",
        relationship="friend",
        secret=secret,
        approved=True,
        verified=True,
        peer_approved=True,
    )
    return secret


def _trust_rows(env: Env, actor_id: str) -> list[Any]:
    return trust_module.Trusts(actor_id=actor_id, config=env.config).fetch() or []


def test_a_trust_secret_is_refused(env: Env) -> None:
    """AC-43: the peer keeps its trust."""
    actor = env.actor()
    secret = _trust(env, actor.id or "")
    headers = {"Authorization": f"Bearer {secret}"}
    assert check_and_verify_auth(_web(headers), actor.id, config=env.config)[
        "authenticated"
    ]
    actor._park_creator()
    result = check_and_verify_auth(_web(headers), actor.id, config=env.config)
    assert not result["authenticated"]
    assert result["response"]["code"] == 403
    assert len(_trust_rows(env, actor.id or "")) == 1


def test_a_trust_request_is_refused(env: Env) -> None:
    """AC-58: an unauthenticated trust request stores nothing."""
    actor = env.actor()
    actor._park_creator()
    body = json.dumps(
        {
            "baseuri": "https://peer.example.com/peer-2",
            "id": "peer-2",
            "type": "urn:actingweb:test:peer",
            "secret": secrets.token_hex(20),
            "desc": "a request",
            "verify": "v",
        }
    )
    web = _web({"Content-Type": "application/json"}, body)
    with patch("requests.get", side_effect=AssertionError("a peer call")):
        TrustRelationshipHandler(web, env.config, hooks=env.hooks).post(
            actor.id, "friend"
        )
    assert web.response.status_code == 403
    assert _trust_rows(env, actor.id or "") == []


def test_the_trust_delete_probe_is_refused(env: Env) -> None:
    """A path the access rows open: 403, not 404, and no relationship
    read."""
    actor = env.actor()
    _trust(env, actor.id or "")
    actor._park_creator()
    web = _web()
    TrustPeerHandler(web, env.config, hooks=env.hooks).delete(
        actor.id, "friend", "peer-1"
    )
    assert web.response.status_code == 403
    assert len(_trust_rows(env, actor.id or "")) == 1


def test_an_anonymous_webhook_is_refused(env: Env) -> None:
    """AC-59"""
    seen: list[str] = []

    def hook(actor: Any, name: str, data: Any) -> Any:
        seen.append(name)
        return {"ok": True}

    env.hooks.register_callback_hook("closed_hook", hook, allow_anonymous=True)
    actor = env.actor()
    web = _web(body="{}")
    CallbacksHandler(web, env.config, hooks=env.hooks).post(aid(actor), "closed_hook")
    assert web.response.status_code == 200 and seen == ["closed_hook"]
    actor._park_creator()
    web = _web(body="{}")
    CallbacksHandler(web, env.config, hooks=env.hooks).post(aid(actor), "closed_hook")
    assert web.response.status_code == 403
    assert seen == ["closed_hook"]


def test_a_callback_without_a_credential_is_403(env: Env) -> None:
    actor = env.actor()
    actor._park_creator()
    web = _web(body="{}")
    CallbacksHandler(web, env.config, hooks=env.hooks).post(aid(actor), "anything")
    assert web.response.status_code == 403


def test_meta_is_refused(env: Env) -> None:
    """AC-60"""
    actor = env.actor()
    web = _web()
    MetaHandler(web, env.config, hooks=env.hooks).get(aid(actor), "")
    assert web.response.status_code == 200
    actor._park_creator()
    web = _web()
    MetaHandler(web, env.config, hooks=env.hooks).get(aid(actor), "")
    assert web.response.status_code == 403


def test_an_open_method_is_refused(env: Env) -> None:
    """AC-99: a method the access rows open to a caller with no credential."""
    env.config.access = [("", "methods", "", "a"), *env.config.access]
    seen: list[str] = []

    def method(actor: Any, name: str, data: Any) -> Any:
        seen.append(name)
        return {"done": True}

    env.hooks.register_method_hook("open_one", method)
    actor = env.actor()
    web = _web()
    MethodsHandler(web, env.config, hooks=env.hooks).get(aid(actor), "open_one")
    assert web.response.status_code == 200 and seen == ["open_one"]
    actor._park_creator()
    web = _web()
    MethodsHandler(web, env.config, hooks=env.hooks).get(aid(actor), "open_one")
    assert web.response.status_code == 403
    assert seen == ["open_one"]


def test_a_write_sends_no_callback(env: Env) -> None:
    """AC-61: no diff is registered and the resync sender sends nothing."""
    actor = env.actor()
    actor.create_subscription(
        peerid="peer-1",
        target="properties",
        granularity="high",
        subid="sub-closed",
        callback=False,
    )
    diffs = get_subscription_diff_list(env.config)
    actor.register_diffs(target="properties", subtarget="colour", blob='"red"')
    before = len(diffs.fetch(actor_id=actor.id) or [])
    assert before == 1
    actor._park_creator()
    with patch("actingweb.callback_sender.deliver") as deliver:
        actor.register_diffs(target="properties", subtarget="colour", blob='"blue"')
        assert actor.resume_subscriptions("properties") == 0
    assert len(diffs.fetch(actor_id=actor.id) or []) == before
    assert deliver.call_count == 0
