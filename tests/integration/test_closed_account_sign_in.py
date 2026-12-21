"""Signing in with the address of a closed account (4.2).

thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, Phase 2:
AC-33, AC-36, AC-37 (through sign-in), AC-38, AC-57, AC-104. On the
``wire_oauth`` app (the stand-in provider; the setting is off there, which
AC-77 says changes nothing for a closed account); the deletion is begun in
process. Each test checks that the old row still exists, its marker is
unfinished and nothing was wiped.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from actingweb import deletion
from actingweb.actor import Actor
from actingweb.db import get_actor
from actingweb.db.creator_rules import is_parked
from actingweb.db.exceptions import DbError
from actingweb.deletion_finish import begin
from actingweb.interface.hooks import HookRegistry

from .test_oauth2_trust_binding import Flow

pytestmark = [pytest.mark.wire, pytest.mark.xdist_group(name="wire_peer_paths")]


def _owner(flow: Flow) -> str | None:
    core = Actor(config=flow.host.config)
    return core.id if core.get_from_creator(flow.email) else None


def _begin(flow: Flow, actor_id: str) -> None:
    actor = Actor(actor_id, config=flow.host.config)  # closed: internal
    assert actor.id
    actor.property["kept"] = "until the finish"  # type: ignore[index]
    begin(actor, config=flow.host.config, hooks=HookRegistry())


def _assert_waiting(flow: Flow, actor_id: str) -> None:
    config = flow.host.config
    row = get_actor(config).get(actor_id=actor_id)
    assert row is not None and is_parked(row["creator"])
    data = deletion.read_tombstone(actor_id, config)[1] or {}
    assert data.get("begin_complete") and not data.get("finished_at")
    kept = Actor(actor_id, config=config)  # closed: internal
    assert kept.property is not None and kept.property["kept"] == "until the finish"


def _cleanup(flow: Flow, *ids: str | None) -> None:
    for actor_id in ids:
        if not actor_id:
            continue
        leftover = Actor(actor_id, config=flow.host.config)  # closed: internal
        if leftover.id:
            leftover.delete()
        deletion.clear_actor_tombstone(actor_id, flow.host.config)


def test_a_sign_in_after_begin_creates_a_new_account(wire_oauth: Any) -> None:
    """AC-33, AC-37, AC-38, AC-36"""
    flow = Flow(wire_oauth)
    code = flow.code_of(flow.honest())
    assert code
    tokens = flow.token(code)
    assert tokens.status_code == 200, tokens.text
    refresh = tokens.json()["refresh_token"]
    old_id = _owner(flow)
    assert old_id
    new_id: str | None = None
    try:
        _begin(flow, old_id)
        assert _owner(flow) is None  # AC-33: the address finds no account
        again = flow.code_of(flow.honest())
        assert again, "the sign-in did not complete"
        new_id = _owner(flow)
        assert new_id and new_id != old_id
        assert flow.token(again).status_code == 200  # AC-38
        _assert_waiting(flow, old_id)
        # AC-36: the old account's refresh token is refused.
        refused = __import__("requests").post(
            f"{flow.host.url}/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": flow.client_id,
                "client_secret": flow.client_secret,
            },
        )
        assert refused.status_code in (400, 401), refused.text
    finally:
        _cleanup(flow, old_id, new_id)


def test_a_half_begun_deletion_is_completed_by_the_sign_in(wire_oauth: Any) -> None:
    """AC-57: marked deferred, not yet parked; the sign-in completes the
    begin and creates a new account; it does not wipe."""
    flow = Flow(wire_oauth)
    assert flow.code_of(flow.honest())
    old_id = _owner(flow)
    assert old_id
    new_id: str | None = None
    try:
        with patch("actingweb.deletion_finish._park", side_effect=DbError("stop")):
            _begin(flow, old_id)
        assert _owner(flow) == old_id  # not parked: still found
        assert flow.code_of(flow.honest())
        new_id = _owner(flow)
        assert new_id and new_id != old_id
        _assert_waiting(flow, old_id)
    finally:
        _cleanup(flow, old_id, new_id)


def test_a_park_that_faults_in_the_sign_in_creates_nothing(wire_oauth: Any) -> None:
    """AC-104"""
    flow = Flow(wire_oauth)
    assert flow.code_of(flow.honest())
    old_id = _owner(flow)
    assert old_id
    try:
        with patch("actingweb.deletion_finish._park", side_effect=DbError("stop")):
            _begin(flow, old_id)
        with patch.object(Actor, "_park_creator", side_effect=DbError("park")):
            response = flow.honest()
        assert flow.code_of(response) is None
        assert response.status_code >= 400 or flow.error_of(response)
        assert _owner(flow) == old_id
        rows = get_actor(flow.host.config).get_by_creator(creator=flow.email) or []
        assert [r["id"] for r in rows] == [old_id]
        row = get_actor(flow.host.config).get(actor_id=old_id)
        assert row is not None and not is_parked(row["creator"])
    finally:
        _cleanup(flow, old_id)
