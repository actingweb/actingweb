"""The claim of a deferred begin and finish under faults and races (4.2).

thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, iterations
log batch 1 (verification of 2026-12-21, Issues 2, 3, 4, 8 and 9): AC-108 to
AC-112.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

from actingweb import deletion
from actingweb.actor import Actor
from actingweb.constants import CLIENT_INDEX_BUCKET, OAUTH2_SYSTEM_ACTOR
from actingweb.db import get_actor, get_attribute
from actingweb.db.creator_rules import is_parked
from actingweb.db.exceptions import DbError, DeletionInProgress
from actingweb.deletion_finish import REASON_DELETED, begin, finish_by_id
from tests._adoption_helpers import aid
from tests._deletion_helpers import UNIQUE, Env, env_for

pytestmark = pytest.mark.integration


@pytest.fixture(**UNIQUE)
def env(request: pytest.FixtureRequest) -> Iterator[Env]:
    yield from env_for(request)


def _marker(env: Env, actor_id: str) -> dict[str, Any]:
    _, data = deletion.read_tombstone(actor_id, env.config)
    assert data is not None
    return data


def _row(env: Env, actor_id: str) -> dict[str, Any] | None:
    return get_actor(env.config).get(actor_id=actor_id)


class _Clock:
    """``deletion._now`` shifted by ``offset`` seconds: time passing without
    a write, as when a hook or the application's callback is slow."""

    def __init__(self) -> None:
        self.offset = 0.0
        self._real = deletion._now

    def __call__(self) -> datetime.datetime:
        return self._real() + datetime.timedelta(seconds=self.offset)


class TestClaimReleased:
    def test_a_begin_that_meets_a_complete_begin_leaves_no_claim(
        self, env: Env
    ) -> None:
        """AC-108: two begins race; the second, whose first read saw no
        marker, finds the first one's complete begin and holds no claim."""
        actor = env.actor()
        actor_id = aid(actor)
        begin(actor, config=env.config, hooks=env.hooks)
        assert _marker(env, actor_id).get("begin_complete")
        real = deletion.read_tombstone
        calls: list[int] = []

        def first_read_sees_nothing(a: str, c: Any) -> Any:
            calls.append(1)
            if len(calls) == 1:
                return None, None
            return real(a, c)

        with patch(
            "actingweb.deletion.read_tombstone", side_effect=first_read_sees_nothing
        ):
            begin(actor, config=env.config, hooks=env.hooks)
        assert deletion.lease_remaining(_marker(env, actor_id)) == 0
        finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        assert _row(env, actor_id) is None

    def test_a_fault_right_after_the_claim_leaves_no_claim(self, env: Env) -> None:
        """AC-109: a stall begun before 4.2 (not deferred) whose first write
        after the claim faults: the begin raises, and the claim is free."""
        actor = env.actor()
        actor_id = aid(actor)
        stalled = deletion.create_leased_tombstone(
            actor_id,
            env.config,
            reason=REASON_DELETED,
            notify_peers=True,
            hook_kwargs={},
            client_ids=[],
        )
        deletion.release_lease(actor_id, env.config, stalled)
        with (
            patch("actingweb.deletion_finish._update", side_effect=DbError("update")),
            pytest.raises(DbError),
        ):
            begin(actor, config=env.config, hooks=env.hooks)
        assert deletion.lease_remaining(_marker(env, actor_id)) == 0

    def test_a_fault_right_after_a_finish_claims_leaves_no_claim(
        self, env: Env
    ) -> None:
        """AC-109, the finish: ``on_lease`` (the operator's record of its
        claim) faults right after the claim."""
        actor = env.actor()
        actor_id = aid(actor)
        begin(actor, config=env.config, hooks=env.hooks)

        def on_lease(lease_id: str) -> None:
            raise DbError("on_lease")

        with pytest.raises(DbError):
            finish_by_id(
                actor_id, config=env.config, hooks=env.hooks, on_lease=on_lease
            )
        assert deletion.lease_remaining(_marker(env, actor_id)) == 0


class TestClaimRenewed:
    def test_begin_renews_its_claim_after_a_slow_actor_deleted(self, env: Env) -> None:
        """AC-110: ``actor_deleted`` outlasts the claim; the begun hook's
        finish then still meets begin's claim."""
        actor = env.actor()
        actor_id = aid(actor)
        clock = _Clock()
        raised: list[BaseException] = []

        def slow(actor: Any, **kwargs: Any) -> None:
            clock.offset = 200.0

        def worker(actor: Any, **kwargs: Any) -> None:
            try:
                finish_by_id(actor_id, config=env.config, hooks=env.hooks)
            except DeletionInProgress as e:
                raised.append(e)

        env.hooks.register_lifecycle_hook("actor_deleted", slow)
        env.hooks.register_lifecycle_hook("actor_deletion_begun", worker)
        with patch("actingweb.deletion._now", side_effect=clock):
            begin(actor, config=env.config, hooks=env.hooks)
        assert len(raised) == 1
        assert _row(env, actor_id) is not None

    def test_a_finish_whose_claim_was_taken_during_before_wipe_wipes_nothing(
        self, env: Env
    ) -> None:
        """AC-110, the finish: ``before_wipe`` outlasts the claim and a second
        finisher takes it; the first stops before the wipe."""
        actor = env.actor()
        actor_id = aid(actor)
        begin(actor, config=env.config, hooks=env.hooks)
        clock = _Clock()

        def before_wipe(_: str) -> None:
            clock.offset = 200.0
            deletion.claim_lease(actor_id, env.config, _marker(env, actor_id))

        with (
            patch("actingweb.deletion._now", side_effect=clock),
            pytest.raises(DeletionInProgress),
        ):
            finish_by_id(
                actor_id,
                config=env.config,
                hooks=env.hooks,
                before_wipe=before_wipe,
            )
        assert _row(env, actor_id) is not None


class TestRepeat:
    def test_a_complete_begin_parks_again_when_the_row_is_not_parked(
        self, env: Env
    ) -> None:
        """AC-111: the marker says complete, the row is not parked (a 4.1
        rename, a hand edit): a repeated begin parks it again."""
        actor = env.actor()
        actor_id = aid(actor)
        begin(actor, config=env.config, hooks=env.hooks)
        assert _marker(env, actor_id).get("begin_complete")
        handle = get_actor(env.config)
        handle.get(actor_id=actor_id)
        assert handle.modify(creator=f"back-{actor_id}@example.com")
        again = Actor(actor_id, config=env.config)  # closed: internal
        begin(again, config=env.config, hooks=env.hooks)
        assert is_parked((_row(env, actor_id) or {})["creator"])
        assert deletion.lease_remaining(_marker(env, actor_id)) == 0


class TestClients:
    def test_a_client_registered_while_begin_runs_goes_with_the_account(
        self, env: Env
    ) -> None:
        """AC-112: a client registered after begin read the client ids (here
        from the hook that is asked first) is removed by the deletion."""
        from actingweb.oauth2_server.client_registry import MCPClientRegistry

        actor = env.actor()
        actor_id = aid(actor)
        registered: list[str] = []

        def register(actor: Any, **kwargs: Any) -> None:
            client = MCPClientRegistry(env.config).register_client(
                actor_id,
                {"client_name": "c", "redirect_uris": ["https://c.example/cb"]},
            )
            registered.append(client["client_id"])

        env.hooks.register_lifecycle_hook("actor_delete_requested", register)
        begin(actor, config=env.config, hooks=env.hooks)
        finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        assert registered
        assert not get_attribute(env.config).get_attr_strict(
            actor_id=OAUTH2_SYSTEM_ACTOR, bucket=CLIENT_INDEX_BUCKET, name=registered[0]
        )


# Every sweep lists the one tombstone bucket the tests share: a sweep on
# another worker would complete this test's stall first.
@pytest.mark.xdist_group(name="stalled_sweep")
class TestCompleteStalled:
    """AC-113 and AC-114: ``ActingWebApp.complete_stalled_deletions``."""

    def _app(self, env: Env, deferred: bool = True) -> Any:
        from actingweb.interface import ActingWebApp

        app = ActingWebApp(
            aw_type="urn:actingweb:test:deferred",
            fqdn="test.example.com",
            proto="https://",
        ).with_unique_creator(env.config.unique_creator)
        if deferred:
            app.with_deferred_deletion()
        return app

    def _stall(self, app: Any, env: Env, age: float) -> str:
        """A begin whose begun hook raised, ``age`` seconds ago."""
        actor = env.actor()
        actor_id = aid(actor)

        def queue_down(actor: Any, **kwargs: Any) -> None:
            raise RuntimeError("queue down")

        hooks = app.hooks
        hooks.register_lifecycle_hook("actor_deletion_begun", queue_down)
        app.begin_deletion(actor_id)
        hooks._lifecycle_hooks["actor_deletion_begun"].remove(queue_down)
        data = _marker(env, actor_id)
        assert not data.get("begin_complete")
        begun = deletion._now() - datetime.timedelta(seconds=age)
        assert deletion.update_tombstone(
            actor_id, env.config, data, {"begun_at": begun.isoformat()}
        )
        return actor_id

    def test_a_stalled_begin_is_completed_and_its_hook_runs_again(
        self, env: Env
    ) -> None:
        """AC-113"""
        app = self._app(env)
        stalled = self._stall(app, env, age=600)
        seen: list[str] = []
        app.lifecycle_hook("actor_deletion_begun")(
            lambda actor, **kw: seen.append(actor.id)
        )
        completed = app.complete_stalled_deletions()
        assert stalled in completed
        assert seen.count(stalled) == 1
        assert _marker(env, stalled).get("begin_complete")
        assert deletion.lease_remaining(_marker(env, stalled)) == 0
        assert _row(env, stalled) is not None  # wiped only by the finish

    def test_a_recent_stall_and_a_complete_begin_are_left_alone(self, env: Env) -> None:
        """AC-114"""
        app = self._app(env)
        recent = self._stall(app, env, age=5)
        done = env.actor()
        app.begin_deletion(aid(done))
        seen: list[str] = []
        app.lifecycle_hook("actor_deletion_begun")(
            lambda actor, **kw: seen.append(actor.id)
        )
        completed = app.complete_stalled_deletions()
        assert recent not in completed and aid(done) not in completed
        assert recent not in seen and aid(done) not in seen
        assert not _marker(env, recent).get("begin_complete")

    def test_with_the_setting_off_it_raises(self, env: Env) -> None:
        from actingweb.db.exceptions import DeferredDeletionNotConfigured

        with pytest.raises(DeferredDeletionNotConfigured):
            self._app(env, deferred=False).complete_stalled_deletions()


class TestSnapshotsAndFaults:
    """AC-119 to AC-121: the outside voice on iteration 1."""

    def test_the_sweeps_begin_leaves_a_deletion_finished_meanwhile(
        self, env: Env
    ) -> None:
        """AC-119: the sweep loaded the account, then a worker finished the
        deletion; the sweep's begin changes nothing."""
        actor = env.actor()
        actor_id = aid(actor)
        begin(actor, config=env.config, hooks=env.hooks)
        stale = Actor(actor_id, config=env.config)  # closed: internal
        finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        finished = _marker(env, actor_id)
        assert finished.get("finished_at")
        env.record("actor_deletion_begun")
        begin(stale, config=env.config, hooks=env.hooks, resume_only=True)
        assert _marker(env, actor_id) == finished
        assert env.events("actor_deletion_begun") == []

    def test_a_complete_begin_with_a_stale_copy_takes_no_claim(self, env: Env) -> None:
        """AC-119: a second DELETE authenticated before the park (its copy
        of the account is not parked) returns at once while a worker holds
        the claim."""
        actor = env.actor()
        actor_id = aid(actor)
        stale = Actor(actor_id, config=env.config)  # closed: internal
        begin(actor, config=env.config, hooks=env.hooks)
        deletion.claim_lease(actor_id, env.config, _marker(env, actor_id))
        begin(stale, config=env.config, hooks=env.hooks)  # no DeletionInProgress

    def test_an_unconfirmed_write_in_begin_leaves_no_claim(self, env: Env) -> None:
        """AC-120: a write under begin's claim that is not confirmed (a fault
        reads as a lost condition) gives the claim back."""
        actor = env.actor()
        actor_id = aid(actor)
        with patch(
            "actingweb.deletion_finish._park",
            side_effect=DeletionInProgress(actor_id, 1),
        ):
            begin(actor, config=env.config, hooks=env.hooks)
        assert deletion.lease_remaining(_marker(env, actor_id)) == 0

    def test_a_fault_loading_the_account_in_a_finish_leaves_no_claim(
        self, env: Env
    ) -> None:
        """AC-120: the finish's account read faults right after the claim."""
        actor = env.actor()
        actor_id = aid(actor)
        begin(actor, config=env.config, hooks=env.hooks)
        with (
            patch.object(Actor, "get", side_effect=DbError("actor read")),
            pytest.raises(DbError),
        ):
            finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        assert deletion.lease_remaining(_marker(env, actor_id)) == 0

    @pytest.mark.xdist_group(name="stalled_sweep")
    def test_one_account_that_raises_does_not_stop_the_sweep(self, env: Env) -> None:
        """AC-121"""
        app = TestCompleteStalled()._app(env)
        first = TestCompleteStalled()._stall(app, env, age=600)
        second = TestCompleteStalled()._stall(app, env, age=600)
        broken = min(first, second)
        real = begin

        def raise_for_one(a: Any, **kw: Any) -> None:
            if a.id == broken:
                raise RuntimeError("unexpected")
            real(a, **kw)

        with patch("actingweb.deletion_finish.begin", side_effect=raise_for_one):
            completed = app.complete_stalled_deletions()
        assert max(first, second) in completed and broken not in completed
