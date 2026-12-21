"""The deletion record (4.2): what an application reads by account id.

thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, Phase 2:
AC-47, AC-70 to AC-73, AC-91.
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Iterator
from unittest.mock import patch

import pytest

from actingweb import deletion
from actingweb.db import get_actor
from actingweb.db.exceptions import DbError
from actingweb.deletion import DeletionRecord, DeletionState, read_record
from actingweb.deletion_finish import begin, finish_by_id
from actingweb.interface import ActorInterface
from tests._adoption_helpers import aid
from tests._deletion_helpers import UNIQUE, Env, env_for

pytestmark = pytest.mark.integration


@pytest.fixture(**UNIQUE)
def env(request: pytest.FixtureRequest) -> Iterator[Env]:
    yield from env_for(request)


def _drop_row(env: Env, actor_id: str) -> None:
    handle = get_actor(env.config)
    handle.get(actor_id=actor_id)
    assert handle.delete()


class TestStates:
    def test_pending_then_gone(self, env: Env) -> None:
        """AC-47"""
        actor = env.actor()
        actor_id = aid(actor)
        assert read_record(actor_id, env.config).state is DeletionState.LIVE
        begin(actor, config=env.config, hooks=env.hooks)
        pending = read_record(actor_id, env.config)
        assert pending.state is DeletionState.PENDING
        assert pending.row_exists is True
        finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        gone = read_record(actor_id, env.config)
        assert gone.state is DeletionState.GONE and gone.row_exists is False
        assert gone.finished_at is not None
        assert ActorInterface.get_deletion_record(actor_id, env.config) == gone

    @pytest.mark.parametrize("marker", ["finished", "unfinished", "none"])
    def test_a_gone_row_reads_gone_whatever_the_marker(
        self, env: Env, marker: str
    ) -> None:
        """AC-70"""
        actor = env.actor()
        actor_id = aid(actor)
        if marker != "none":
            begin(actor, config=env.config, hooks=env.hooks)
        if marker == "finished":
            finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        else:
            _drop_row(env, actor_id)
        record = read_record(actor_id, env.config)
        assert record.state is DeletionState.GONE
        if marker == "unfinished":
            assert record.finished_at is None

    def test_an_expired_marker_and_a_gone_row_read_gone(self, env: Env) -> None:
        """AC-70, expired"""
        actor = env.actor()
        actor_id = aid(actor)
        deletion.mark_actor_deleted(actor_id, env.config, ttl_seconds=60)
        _drop_row(env, actor_id)
        later = time.time() + 30 * 86400
        with patch("time.time", return_value=later):
            assert deletion.read_tombstone(actor_id, env.config)[1] is None
            assert read_record(actor_id, env.config).state is DeletionState.GONE

    def test_a_reasonless_marker_reads_live(self, env: Env) -> None:
        """AC-71"""
        actor = env.actor()
        deletion.mark_actor_deleted(actor.id, env.config)
        assert read_record(actor.id, env.config).state is DeletionState.LIVE

    def test_a_finished_marker_of_an_earlier_account_reads_live(self, env: Env) -> None:
        """AC-71"""
        actor = env.actor()
        deletion.mark_actor_deleted(
            actor.id, env.config, reason="deleted", hook_fired=True
        )
        _, data = deletion.read_tombstone(actor.id, env.config)
        assert deletion.update_tombstone(
            aid(actor),
            env.config,
            data or {},
            {"finished_at": "2020-01-01T00:00:00+00:00"},
        )
        record = read_record(actor.id, env.config)
        assert record.state is DeletionState.LIVE
        assert record.begun_at is None and record.finished_at is None

    def test_the_fields_and_no_reason(self, env: Env) -> None:
        """AC-72"""
        actor = env.actor()
        actor_id = aid(actor)
        begin(actor, config=env.config, hooks=env.hooks)
        record = read_record(actor_id, env.config)
        assert record.begin_complete and record.deferred
        assert record.begun_at is not None and record.lease_seconds == 0
        names = {f.name for f in dataclasses.fields(DeletionRecord)}
        assert names == {
            "state",
            "row_exists",
            "deferred",
            "begin_complete",
            "begun_at",
            "finished_at",
            "lease_seconds",
        }
        _, data = deletion.read_tombstone(actor_id, env.config)
        deletion.claim_lease(actor_id, env.config, data or {})
        held = read_record(actor_id, env.config)
        assert held.state is DeletionState.IN_PROGRESS
        assert 0 < held.lease_seconds <= 120

    def test_an_unreadable_marker_store_is_unknown(self, env: Env) -> None:
        """AC-73"""
        actor = env.actor()
        with patch.object(deletion, "read_tombstone", side_effect=DbError("x")):
            record = read_record(actor.id, env.config)
        assert record.state is DeletionState.UNKNOWN and record.row_exists is None

    def test_a_parked_row_without_a_marker_is_pending(self, env: Env) -> None:
        """AC-91"""
        actor = env.actor()
        actor._park_creator()
        assert read_record(actor.id, env.config).state is DeletionState.PENDING
