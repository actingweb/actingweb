"""HTTP ``DELETE /<id>`` with ``with_deferred_deletion()`` (4.2).

thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, Phase 2:
AC-23, AC-56, AC-101 (over HTTP), the ``deletion_refused`` answer and the
fixed 500 of a hook that fails. The setting-off side (AC-24, AC-100) is in
``tests/test_root_delete_refusal.py``.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
import requests

from actingweb import deletion
from actingweb.actor import Actor
from actingweb.constants import ERROR_CODE_HEADER
from actingweb.db import get_actor
from actingweb.db.creator_rules import is_parked
from actingweb.deletion import DeletionState

from .test_harness import DELETION_BEGUN

pytestmark = [pytest.mark.integration, pytest.mark.xdist_group(name="deferred")]


def _create(url: str) -> tuple[str, str, str]:
    creator = f"deferred-{uuid.uuid4().hex[:12]}@example.com"
    response = requests.post(f"{url}/", json={"creator": creator}, timeout=10)
    assert response.status_code == 201, response.text
    body = response.json()
    return body["id"], creator, body["passphrase"]


def _set(aw_app: Any, actor_id: str, name: str, value: str) -> None:
    actor = Actor(actor_id, config=aw_app.get_config())  # closed: internal
    assert actor.property is not None
    actor.property[name] = value


def _row(aw_app: Any, actor_id: str) -> dict[str, Any] | None:
    return get_actor(aw_app.get_config()).get(actor_id=actor_id)


def _marker(aw_app: Any, actor_id: str) -> dict[str, Any] | None:
    return deletion.read_tombstone(actor_id, aw_app.get_config())[1]


def _cleanup(aw_app: Any, actor_id: str) -> None:
    config = aw_app.get_config()
    leftover = Actor(actor_id, config=config)  # closed: internal
    if leftover.id:
        leftover.delete()
    deletion.clear_actor_tombstone(actor_id, config)


def test_delete_begins_and_wipes_nothing(deferred_app: Any) -> None:
    """AC-23: 204 once the account is marked; the begun hook ran; the data
    is still there until the finish. AC-56: a repeated DELETE with the old
    email is 403 and wipes nothing."""
    url, aw_app = deferred_app
    actor_id, creator, passphrase = _create(url)
    try:
        _set(aw_app, actor_id, "note", "kept")
        response = requests.delete(
            f"{url}/{actor_id}", auth=(creator, passphrase), timeout=10
        )
        assert response.status_code == 204, response.text
        row = _row(aw_app, actor_id)
        assert row is not None and is_parked(row["creator"])
        data = _marker(aw_app, actor_id) or {}
        assert data.get("deferred") and data.get("begin_complete")
        assert DELETION_BEGUN.count(actor_id) == 1
        loaded = Actor(actor_id, config=aw_app.get_config())  # closed: internal
        assert loaded.property is not None and loaded.property["note"] == "kept"
        record = aw_app.get_deletion_record(actor_id)
        assert record.state is DeletionState.PENDING

        # AC-56: the old email no longer authenticates; nothing is wiped.
        again = requests.delete(
            f"{url}/{actor_id}", auth=(creator, passphrase), timeout=10
        )
        assert again.status_code == 403
        assert _row(aw_app, actor_id) is not None
        assert not (_marker(aw_app, actor_id) or {}).get("finished_at")

        finished = aw_app.finish_deletion(actor_id)
        assert finished.state is DeletionState.GONE
        assert _row(aw_app, actor_id) is None
    finally:
        _cleanup(aw_app, actor_id)


def test_a_refusal_answers_403_deletion_refused(deferred_app: Any) -> None:
    url, aw_app = deferred_app
    actor_id, creator, passphrase = _create(url)
    try:
        _set(aw_app, actor_id, "delete_policy", "refuse")
        response = requests.delete(
            f"{url}/{actor_id}", auth=(creator, passphrase), timeout=10
        )
        assert response.status_code == 403
        assert response.headers.get(ERROR_CODE_HEADER) == "deletion_refused"
        body = response.json()
        assert body["code"] == "deletion_refused"
        assert body["reason"] == "open invoices"
        assert _marker(aw_app, actor_id) is None
        row = _row(aw_app, actor_id)
        assert row is not None and row["creator"] == creator
    finally:
        _cleanup(aw_app, actor_id)


def test_false_answers_403_without_a_reason(deferred_app: Any) -> None:
    """AC-101, over HTTP."""
    url, aw_app = deferred_app
    actor_id, creator, passphrase = _create(url)
    try:
        _set(aw_app, actor_id, "delete_policy", "false")
        response = requests.delete(
            f"{url}/{actor_id}", auth=(creator, passphrase), timeout=10
        )
        assert response.status_code == 403
        body = response.json()
        assert body["code"] == "deletion_refused" and "reason" not in body
        assert _marker(aw_app, actor_id) is None
    finally:
        _cleanup(aw_app, actor_id)


def test_a_hook_that_fails_answers_a_fixed_500(deferred_app: Any) -> None:
    url, aw_app = deferred_app
    actor_id, creator, passphrase = _create(url)
    try:
        _set(aw_app, actor_id, "delete_policy", "boom")
        response = requests.delete(
            f"{url}/{actor_id}", auth=(creator, passphrase), timeout=10
        )
        assert response.status_code == 500
        assert "billing" not in response.text
        assert response.json()["code"] == "internal_error"
        assert _marker(aw_app, actor_id) is None
    finally:
        _cleanup(aw_app, actor_id)
