"""Beginning a deferred deletion (4.2).

thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, Phase 2:
AC-13 to AC-15, AC-17, AC-19 to AC-22, AC-75, AC-76, AC-87, AC-97, AC-101,
AC-103.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

from actingweb import deletion
from actingweb.db import get_actor
from actingweb.db.creator_rules import is_parked
from actingweb.db.exceptions import (
    DbError,
    DeferredDeletionNotConfigured,
    DeletionInProgress,
    DeletionRefused,
)
from actingweb.deletion import DeletionStatus
from actingweb.deletion_finish import begin, finish_by_id
from actingweb.interface import ActingWebApp
from tests._adoption_helpers import aid
from tests._deletion_helpers import UNIQUE, Env, env_for

pytestmark = pytest.mark.integration


@pytest.fixture(**UNIQUE)
def env(request: pytest.FixtureRequest) -> Iterator[Env]:
    yield from env_for(request)


def _marker(env: Env, actor_id: str | None) -> dict[str, Any] | None:
    assert actor_id
    _, data = deletion.read_tombstone(actor_id, env.config)
    return data


def _row(env: Env, actor_id: str | None) -> dict[str, Any] | None:
    assert actor_id
    return get_actor(env.config).get(actor_id=actor_id)


def _with_property(env: Env) -> Any:
    actor = env.actor()
    actor.set_property("note", "kept until the finish")
    return actor


class TestRefuse:
    def test_a_hook_exception_refuses_and_changes_nothing(self, env: Env) -> None:
        """AC-13"""
        actor = env.actor()
        creator = actor.creator

        def refuse(actor: Any, **kwargs: Any) -> None:
            raise DeletionRefused("open invoices")

        env.hooks.register_lifecycle_hook("actor_delete_requested", refuse)
        with pytest.raises(DeletionRefused) as raised:
            begin(actor, config=env.config, hooks=env.hooks)
        assert raised.value.reason == "open invoices"
        assert _marker(env, actor.id) is None
        assert (_row(env, actor.id) or {})["creator"] == creator
        assert deletion.get_deletion_status(actor.id, env.config) == (
            DeletionStatus.NOT_DELETED
        )

    def test_false_refuses_as_a_refusal_does(self, env: Env) -> None:
        """AC-101"""
        actor = env.actor()
        env.hooks.register_lifecycle_hook(
            "actor_delete_requested", lambda actor, **kw: False
        )
        with pytest.raises(DeletionRefused) as raised:
            begin(actor, config=env.config, hooks=env.hooks)
        assert raised.value.reason == ""
        assert _marker(env, actor.id) is None

    def test_an_exception_that_is_no_refusal_propagates_and_changes_nothing(
        self, env: Env
    ) -> None:
        actor = env.actor()

        def broken(actor: Any, **kwargs: Any) -> None:
            raise RuntimeError("bug")

        env.hooks.register_lifecycle_hook("actor_delete_requested", broken)
        with pytest.raises(RuntimeError):
            begin(actor, config=env.config, hooks=env.hooks)
        assert _marker(env, actor.id) is None
        assert not is_parked((_row(env, actor.id) or {})["creator"])

    def test_a_db_error_from_the_hook_propagates(self, env: Env) -> None:
        actor = env.actor()

        def faults(actor: Any, **kwargs: Any) -> None:
            raise DbError("hook store")

        env.hooks.register_lifecycle_hook("actor_delete_requested", faults)
        with pytest.raises(DbError):
            begin(actor, config=env.config, hooks=env.hooks)
        assert _marker(env, actor.id) is None

    def test_a_strict_read_fault_writes_nothing(self, env: Env) -> None:
        """AC-14"""
        actor = env.actor()
        with (
            patch("actingweb.deletion_finish._pre_read", side_effect=DbError("x")),
            pytest.raises(DbError),
        ):
            begin(actor, config=env.config, hooks=env.hooks)
        assert _marker(env, actor.id) is None
        assert not is_parked((_row(env, actor.id) or {})["creator"])


class TestBegin:
    def test_the_accounts_mcp_and_spa_tokens_are_revoked(self, env: Env) -> None:
        """AC-16: revoked in the store at begin, not only refused."""
        import secrets

        from actingweb.oauth2_server.token_manager import get_actingweb_token_manager
        from actingweb.oauth_session import get_oauth2_session_manager

        actor = env.actor()
        manager = get_actingweb_token_manager(env.config)
        issued = manager.create_access_token(aid(actor), client_id="client-ac16")
        assert issued
        mcp = issued["access_token"]
        spa = secrets.token_hex(16)
        sessions = get_oauth2_session_manager(env.config)
        sessions.store_access_token(spa, aid(actor), actor.creator or "")
        assert manager.validate_access_token(mcp)
        assert sessions.validate_access_token(spa)
        begin(actor, config=env.config, hooks=env.hooks)
        assert not manager.validate_access_token(mcp)
        assert not sessions.validate_access_token(spa)

    def test_begin_marks_parks_and_wipes_nothing(self, env: Env) -> None:
        """AC-15, AC-17"""
        actor = _with_property(env)
        begin(actor, config=env.config, hooks=env.hooks)
        assert deletion.get_deletion_status(actor.id, env.config) == (
            DeletionStatus.DELETED
        )
        row = _row(env, actor.id)
        assert row is not None and is_parked(row["creator"])
        data = _marker(env, actor.id)
        assert data and data["deferred"] and data["parked"] and data["swept"]
        assert data["begin_complete"] and data.get("begun_at")
        from actingweb.actor import Actor

        loaded = Actor(actor.id, config=env.config)  # closed: internal
        assert loaded.get_property("note").value == "kept until the finish"

    def test_the_first_marker_write_is_deferred(self, env: Env) -> None:
        actor = env.actor()
        with (
            patch(
                "actingweb.deletion_finish._fire_deleted",
                side_effect=DbError("stop after the marker"),
            ),
        ):
            begin(actor, config=env.config, hooks=env.hooks)
        data = _marker(env, actor.id)
        assert data and data["deferred"] is True and data.get("begun_at")
        assert not data.get("begin_complete")

    def test_the_marker_holds_no_email_after_the_park(self, env: Env) -> None:
        """AC-105, the marker side."""
        email = f"no-trace-{id(env)}@example.com"
        actor = env.actor(creator=email)
        begin(actor, config=env.config, hooks=env.hooks)
        assert email not in repr(_marker(env, actor.id))

    def test_a_fault_after_the_marker_answers_success(self, env: Env) -> None:
        """AC-18 (the in-process side)"""
        actor = env.actor()
        with patch(
            "actingweb.deletion_finish._sweep_tokens", side_effect=DbError("sweep")
        ):
            begin(actor, config=env.config, hooks=env.hooks)
        data = _marker(env, actor.id)
        assert data and not data.get("begin_complete")
        assert deletion.lease_remaining(data) == 0

    def test_the_begun_hook_sees_the_account_closed(self, env: Env) -> None:
        """AC-21"""
        actor = env.actor()
        seen: list[bool] = []
        env.hooks.register_lifecycle_hook(
            "actor_deletion_begun", lambda actor, **kw: seen.append(actor.closed)
        )
        begin(actor, config=env.config, hooks=env.hooks)
        assert seen == [True]

    def test_a_finish_right_after_begin_is_not_in_progress(self, env: Env) -> None:
        """AC-22"""
        actor = env.actor()
        actor_id = aid(actor)
        begin(actor, config=env.config, hooks=env.hooks)
        finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        assert _row(env, actor_id) is None

    def test_a_begun_hook_that_raises_leaves_it_stalled(self, env: Env) -> None:
        """AC-87"""
        actor = env.actor()
        calls: list[int] = []

        def worker(actor: Any, **kwargs: Any) -> None:
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("queue down")

        env.hooks.register_lifecycle_hook("actor_deletion_begun", worker)
        begin(actor, config=env.config, hooks=env.hooks)
        data = _marker(env, actor.id)
        assert data and not data.get("begin_complete")
        assert deletion.lease_remaining(data) == 0
        begin(actor, config=env.config, hooks=env.hooks)
        assert calls == [1, 1]
        assert (_marker(env, actor.id) or {}).get("begin_complete")

    def test_a_finish_from_the_begun_hook_is_told_to_retry_soon(self, env: Env) -> None:
        """AC-122 (added in iteration 28): the begin holds its claim through
        actor_deletion_begun, so a worker started inline is refused; it is
        told to retry within seconds, not after the whole claim."""
        actor = env.actor()
        actor_id = aid(actor)
        hints: list[int] = []

        def worker(actor: Any, **kwargs: Any) -> None:
            with pytest.raises(DeletionInProgress) as caught:
                finish_by_id(actor_id, config=env.config, hooks=env.hooks)
            hints.append(caught.value.retry_after)

        env.hooks.register_lifecycle_hook("actor_deletion_begun", worker)
        begin(actor, config=env.config, hooks=env.hooks)
        assert len(hints) == 1 and 1 <= hints[0] <= 2
        finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        assert _row(env, actor_id) is None

    def test_a_marker_of_an_earlier_finished_deletion_runs_every_step(
        self, env: Env
    ) -> None:
        """AC-103"""
        actor = env.actor()
        deletion.mark_actor_deleted(
            actor.id, env.config, reason="deleted", hook_fired=True
        )
        old = _marker(env, actor.id) or {}
        assert deletion.update_tombstone(
            aid(actor), env.config, old, {"finished_at": "2020-01-01T00:00:00+00:00"}
        )
        env.record("actor_delete_requested")
        env.record("actor_deleted")
        env.record("actor_deletion_begun")
        begin(actor, config=env.config, hooks=env.hooks)
        assert env.events("actor_delete_requested") == [actor.id]
        assert env.events("actor_deleted") == [actor.id]
        assert env.events("actor_deletion_begun") == [actor.id]
        data = _marker(env, actor.id) or {}
        assert not data.get("finished_at") and data.get("begin_complete")


class TestRepeat:
    def _stop_at(self, env: Env, actor: Any, target: str) -> None:
        with patch(f"actingweb.deletion_finish.{target}", side_effect=DbError(target)):
            begin(actor, config=env.config, hooks=env.hooks)

    @pytest.mark.parametrize("target", ["_fire_deleted", "_park", "_sweep_tokens"])
    def test_a_repeat_completes_without_the_refusing_hook(
        self, env: Env, target: str
    ) -> None:
        """AC-19"""
        actor = env.actor()
        self._stop_at(env, actor, target)
        env.record("actor_delete_requested")
        begin(actor, config=env.config, hooks=env.hooks)
        assert env.events("actor_delete_requested") == []
        data = _marker(env, actor.id) or {}
        assert data.get("begin_complete") and data.get("parked")
        assert is_parked((_row(env, actor.id) or {})["creator"])

    def test_actor_deleted_runs_once(self, env: Env) -> None:
        """AC-20"""
        actor = env.actor()
        env.record("actor_deleted")
        self._stop_at(env, actor, "_park")
        begin(actor, config=env.config, hooks=env.hooks)
        assert env.events("actor_deleted") == [actor.id]

    def test_the_begun_hook_runs_once(self, env: Env) -> None:
        """AC-75"""
        actor = env.actor()
        env.record("actor_deletion_begun")
        begin(actor, config=env.config, hooks=env.hooks)
        begin(actor, config=env.config, hooks=env.hooks)
        assert env.events("actor_deletion_begun") == [actor.id]

    def test_the_generation_is_bumped_once(self, env: Env) -> None:
        actor = env.actor()
        with patch("actingweb.session_generation.bump", return_value="g") as bump:
            begin(actor, config=env.config, hooks=env.hooks)
            begin(actor, config=env.config, hooks=env.hooks)
        assert bump.call_count == 1

    def test_a_repeat_parks_again_when_the_row_is_not_parked(self, env: Env) -> None:
        actor = env.actor()
        begin(actor, config=env.config, hooks=env.hooks)
        data = _marker(env, actor.id) or {}
        # The marker says parked and complete, but the row is not (a write
        # lost, a hand edit): a repeat that is not complete parks again.
        data = deletion.update_tombstone(
            aid(actor), env.config, data, {"begin_complete": None}
        )
        assert data is not None
        row_handle = get_actor(env.config)
        row_handle.get(actor_id=actor.id)
        assert row_handle.modify(creator=f"back-{actor.id}@example.com")
        from actingweb.actor import Actor

        again = Actor(actor.id, config=env.config)  # closed: internal
        begin(again, config=env.config, hooks=env.hooks)
        assert is_parked((_row(env, actor.id) or {})["creator"])

    def test_a_stop_after_the_releasing_write_is_completed(self, env: Env) -> None:
        """AC-40, in process: the record the marker names is released."""
        email = f"rel-{id(env)}@example.com"
        actor = env.actor(creator=email)
        with patch(
            "actingweb.actor.Actor._release_creator_record",
            side_effect=DbError("release"),
        ):
            begin(actor, config=env.config, hooks=env.hooks)
        begin(actor, config=env.config, hooks=env.hooks)
        data = _marker(env, actor.id) or {}
        assert data.get("parked") and not data.get("releasing")
        assert env.actor(creator=email).id != actor.id

    def test_a_finish_that_claims_while_begin_runs_is_in_progress(
        self, env: Env
    ) -> None:
        actor = env.actor()
        actor_id = aid(actor)
        raised: list[BaseException] = []

        def worker(actor: Any, **kwargs: Any) -> None:
            try:
                finish_by_id(actor_id, config=env.config, hooks=env.hooks)
            except DeletionInProgress as e:
                raised.append(e)

        env.hooks.register_lifecycle_hook("actor_deletion_begun", worker)
        begin(actor, config=env.config, hooks=env.hooks)
        assert len(raised) == 1
        assert _row(env, actor_id) is not None


class TestApp:
    def _app(self, deferred: bool) -> ActingWebApp:
        app = ActingWebApp(
            aw_type="urn:actingweb:test:deferred",
            fqdn="test.example.com",
            proto="https://",
        ).with_unique_creator(False)
        if deferred:
            app.with_deferred_deletion()
        return app

    def test_begin_with_the_setting_off_raises_and_changes_nothing(
        self, env: Env
    ) -> None:
        """AC-76"""
        actor = env.actor()
        app = self._app(False)
        with pytest.raises(
            DeferredDeletionNotConfigured, match="with_deferred_deletion"
        ):
            app.begin_deletion(aid(actor))
        assert _marker(env, actor.id) is None

    def test_no_begun_hook_logs_one_warning(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """AC-97"""
        app = self._app(True)
        with caplog.at_level(logging.WARNING):
            app._warn_deferred_deletion_without_worker()
        warned = [r for r in caplog.records if "actor_deletion_begun" in r.getMessage()]
        assert len(warned) == 1

    def test_a_begun_hook_silences_the_warning(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        app = self._app(True)
        app.lifecycle_hook("actor_deletion_begun")(lambda actor, **kw: None)
        with caplog.at_level(logging.WARNING):
            app._warn_deferred_deletion_without_worker()
        assert not [
            r for r in caplog.records if "actor_deletion_begun" in r.getMessage()
        ]
