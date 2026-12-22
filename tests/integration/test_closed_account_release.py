"""The address of a closed account is free at begin (4.2), with creator
uniqueness enforced.

thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, Phase 2:
AC-37 (through the factory), AC-40, AC-41, AC-64. On the isolated store
with enforcement on (``unique_creator_app``); the deletion is begun in
process, as the application's worker would.
"""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import patch

import pytest
import requests

from actingweb import deletion
from actingweb.actor import Actor
from actingweb.db import get_actor
from actingweb.db.creator_rules import is_parked
from actingweb.db.exceptions import DbError
from actingweb.deletion_finish import begin
from actingweb.interface.hooks import HookRegistry

pytestmark = [pytest.mark.integration, pytest.mark.xdist_group(name="unique_creator")]


def _email() -> str:
    return f"closed-{uuid.uuid4().hex[:12]}@example.com"


def _factory(url: str, creator: str) -> requests.Response:
    return requests.post(
        f"{url}/", json={"creator": creator, "passphrase": "pw-0123456789"}, timeout=10
    )


def _begin(config: Any, actor_id: str) -> None:
    actor = Actor(actor_id, config=config)  # closed: internal
    assert actor.id
    begin(actor, config=config, hooks=HookRegistry())


def _holder(config: Any, creator: str) -> str | None:
    return get_actor(config).get_creator_holder(creator)


def test_the_factory_creates_a_new_account_after_begin(
    unique_creator_app: str, enforced_store: Any
) -> None:
    """AC-37, through the factory: before begin the address is taken."""
    creator = _email()
    first = _factory(unique_creator_app, creator)
    assert first.status_code == 201, first.text
    old_id = first.json()["id"]
    assert _factory(unique_creator_app, creator).status_code in (403, 409)
    _begin(enforced_store, old_id)
    second = _factory(unique_creator_app, creator)
    assert second.status_code == 201, second.text
    new_id = second.json()["id"]
    assert new_id != old_id
    row = get_actor(enforced_store).get(actor_id=old_id)
    assert row is not None and is_parked(row["creator"])
    assert not (deletion.read_tombstone(old_id, enforced_store)[1] or {}).get(
        "finished_at"
    )
    if enforced_store.database == "dynamodb":
        assert _holder(enforced_store, creator) == new_id


def test_an_interrupted_release_is_completed_by_a_repeat(
    unique_creator_app: str, enforced_store: Any
) -> None:
    """AC-40"""
    creator = _email()
    created = _factory(unique_creator_app, creator)
    assert created.status_code == 201, created.text
    old_id = created.json()["id"]
    with patch.object(Actor, "_release_creator_record", side_effect=DbError("release")):
        _begin(enforced_store, old_id)
    data = deletion.read_tombstone(old_id, enforced_store)[1] or {}
    assert not data.get("begin_complete")
    _begin(enforced_store, old_id)
    data = deletion.read_tombstone(old_id, enforced_store)[1] or {}
    assert data.get("begin_complete") and not data.get("releasing")
    again = _factory(unique_creator_app, creator)
    assert again.status_code == 201, again.text


def test_no_lookup_by_the_parked_value(
    unique_creator_app: str, enforced_store: Any
) -> None:
    """AC-41"""
    created = _factory(unique_creator_app, _email())
    old_id = created.json()["id"]
    _begin(enforced_store, old_id)
    parked = (get_actor(enforced_store).get(actor_id=old_id) or {})["creator"]
    assert is_parked(parked)
    assert not Actor(config=enforced_store).get_from_creator(parked)
    if enforced_store.database == "dynamodb":
        assert _holder(enforced_store, parked) is None


@pytest.mark.parametrize("creator", ["creator", "trustee"])
def test_an_exempt_creator_is_parked_and_refused(
    unique_creator_app: str, enforced_store: Any, creator: str
) -> None:
    """AC-64"""
    actor = Actor(config=enforced_store)
    assert actor.create(
        url="https://test.example.com/",
        creator=creator,
        passphrase="pw-0123456789",
        auth_method="oauth2",
    )
    assert actor.id
    _begin(enforced_store, actor.id)
    row = get_actor(enforced_store).get(actor_id=actor.id)
    assert row is not None and is_parked(row["creator"])
    response = requests.get(
        f"{unique_creator_app}/{actor.id}/properties",
        auth=(creator, "pw-0123456789"),
        timeout=10,
    )
    assert response.status_code == 403
