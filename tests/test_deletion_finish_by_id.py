"""Finishing a deletion by account id (4.2).

thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, Phase 2:
AC-26, AC-28 to AC-32, AC-74, AC-80, AC-85, AC-86, AC-88, AC-91, AC-92,
AC-98, AC-102.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

from actingweb import deletion, deletion_finish
from actingweb.db import get_actor, get_attribute, get_property
from actingweb.db.creator_rules import is_parked
from actingweb.db.exceptions import DbError, DeletionInProgress, DeletionNotBegun
from actingweb.deletion_finish import begin, finish_by_id
from tests._adoption_helpers import aid
from tests._deletion_helpers import BACKEND, UNIQUE, Env, env_for, make_env

pytestmark = pytest.mark.integration


@pytest.fixture(**UNIQUE)
def env(request: pytest.FixtureRequest) -> Iterator[Env]:
    yield from env_for(request)


class Stop(Exception):
    pass


def _marker(env: Env, actor_id: str | None) -> dict[str, Any] | None:
    assert actor_id
    _, data = deletion.read_tombstone(actor_id, env.config)
    return data


def _row(env: Env, actor_id: str | None) -> dict[str, Any] | None:
    assert actor_id
    return get_actor(env.config).get(actor_id=actor_id)


def _leftovers(env: Env, actor_id: str) -> dict[str, Any]:
    """What the store still holds for the account (properties, buckets)."""
    props = get_property(env.config).get_range(
        actor_id=actor_id, lower="!", upper="\U0010ffff"
    )
    buckets = get_attribute(env.config).get_bucket(
        actor_id=actor_id, bucket="notes", strict=True
    )
    return {"props": dict(props or {}), "notes": dict(buckets or {})}


def _begun(env: Env, rows: int = 0) -> str:
    actor = env.actor()
    for n in range(rows):
        actor.set_property(f"p{n:03d}", "x")
    begin(actor, config=env.config, hooks=env.hooks)
    assert actor.id
    return actor.id


class TestFinish:
    def test_a_half_begun_deletion_is_completed_first(self, env: Env) -> None:
        """AC-26, AC-88"""
        actor = env.actor()
        actor_id = aid(actor)
        with patch("actingweb.deletion_finish._park", side_effect=DbError("stop")):
            begin(actor, config=env.config, hooks=env.hooks)
        env.record("actor_delete_requested")
        env.record("actor_deletion_begun")
        env.record("actor_deleted")
        parked_before_wipe: list[bool] = []
        finish_by_id(
            actor_id,
            config=env.config,
            hooks=env.hooks,
            before_wipe=lambda aid: parked_before_wipe.append(
                is_parked((_row(env, aid) or {}).get("creator"))
            ),
        )
        assert parked_before_wipe == [True]
        assert env.events("actor_delete_requested") == []
        assert env.events("actor_deletion_begun") == []
        assert env.events("actor_deleted") == []  # ran in the first begin
        assert _row(env, actor_id) is None

    def test_nothing_remains_and_complete_has_run(self, env: Env) -> None:
        """AC-27, AC-28"""
        actor = env.actor()
        actor.set_property("note", "x")
        actor_id = aid(actor)
        begin(actor, config=env.config, hooks=env.hooks)
        env.record("actor_deleted_complete")
        finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        assert _row(env, actor_id) is None
        assert _leftovers(env, actor_id) == {"props": {}, "notes": {}}
        assert env.events("actor_deleted_complete") == [actor_id]
        assert (_marker(env, actor_id) or {}).get("finished_at")

    def test_one_info_line_gives_the_seconds(
        self, env: Env, caplog: pytest.LogCaptureFixture
    ) -> None:
        """AC-74"""
        actor_id = _begun(env)
        with caplog.at_level(logging.INFO, logger="actingweb.deletion_finish"):
            finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        lines = [
            r.getMessage()
            for r in caplog.records
            if "finished" in r.getMessage() and "after it began" in r.getMessage()
        ]
        assert len(lines) == 1

    def test_progress_is_called_during_the_wipe(self, env: Env) -> None:
        """AC-29: more calls than the wipe's step boundaries."""
        actor_id = _begun(env, rows=30)
        calls: list[int] = []
        with patch.object(deletion_finish, "PROGRESS_INTERVAL", 0.0):
            finish_by_id(
                actor_id,
                config=env.config,
                hooks=env.hooks,
                progress=lambda: calls.append(1),
            )
        assert len(calls) > (8 if BACKEND == "dynamodb" else 0)

    def test_a_stop_from_progress_is_raised_and_a_later_finish_completes(
        self, env: Env
    ) -> None:
        """AC-30, AC-98"""
        actor_id = _begun(env, rows=5)

        def stop() -> None:
            raise Stop()

        with patch.object(deletion_finish, "PROGRESS_INTERVAL", 0.0):
            with pytest.raises(Stop):
                finish_by_id(
                    actor_id, config=env.config, hooks=env.hooks, progress=stop
                )
        data = _marker(env, actor_id) or {}
        assert deletion.lease_remaining(data) == 0 and data.get("deferred")
        finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        assert _row(env, actor_id) is None

    def test_before_wipe_runs_once_begin_is_complete(self, env: Env) -> None:
        """AC-86"""
        actor = env.actor()
        actor.set_property("note", "x")
        actor_id = aid(actor)
        begin(actor, config=env.config, hooks=env.hooks)
        seen: list[str] = []

        def refuse(aid: str) -> None:
            seen.append(aid)
            raise Stop()

        with pytest.raises(Stop):
            finish_by_id(
                actor_id, config=env.config, hooks=env.hooks, before_wipe=refuse
            )
        assert _leftovers(env, actor_id)["props"]
        assert (_marker(env, actor_id) or {}).get("begin_complete")
        with pytest.raises(Stop):
            finish_by_id(
                actor_id, config=env.config, hooks=env.hooks, before_wipe=refuse
            )
        assert seen == [actor_id, actor_id]

    def test_the_sweep_is_repeated_before_the_wipe(self, env: Env) -> None:
        actor_id = _begun(env)
        with patch("actingweb.deletion_finish._sweep_tokens", return_value=0) as sweep:
            finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        assert sweep.call_count == 1

    def test_a_non_deferred_marker_is_finished_without_a_park(self, env: Env) -> None:
        actor = env.actor()
        actor_id = aid(actor)
        creator = actor.creator
        deletion.mark_actor_deleted(
            actor_id, env.config, reason="deleted", hook_fired=True
        )
        parked: list[str | None] = []
        finish_by_id(
            actor_id,
            config=env.config,
            hooks=env.hooks,
            before_wipe=lambda aid: parked.append(
                (_row(env, aid) or {}).get("creator")
            ),
        )
        assert parked == [creator]
        assert _row(env, actor_id) is None


class TestById:
    def test_a_gone_row_with_an_unfinished_marker_is_completed(self, env: Env) -> None:
        """AC-31"""
        actor_id = _begun(env)
        handle = get_actor(env.config)
        handle.get(actor_id=actor_id)
        assert handle.delete()
        env.record("actor_deleted_complete")
        finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        assert (_marker(env, actor_id) or {}).get("finished_at")
        assert env.events("actor_deleted_complete") == [actor_id]

    def test_a_finished_deletion_writes_nothing(self, env: Env) -> None:
        """AC-32"""
        actor_id = _begun(env)
        finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        before = _marker(env, actor_id)
        env.record("actor_deleted_complete")
        with patch.object(deletion, "update_tombstone") as update:
            finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        assert update.call_count == 0
        assert _marker(env, actor_id) == before
        assert env.events("actor_deleted_complete") == []

    def test_a_live_account_raises_and_nothing_is_removed(self, env: Env) -> None:
        """AC-102"""
        actor = env.actor()
        actor.set_property("note", "x")
        with pytest.raises(DeletionNotBegun):
            finish_by_id(aid(actor), config=env.config, hooks=env.hooks)
        assert _row(env, actor.id) is not None
        assert _marker(env, actor.id) is None
        assert _leftovers(env, aid(actor))["props"]

    def test_a_parked_row_without_a_marker_is_finished(self, env: Env) -> None:
        """AC-91"""
        actor = env.actor()
        actor_id = aid(actor)
        actor._park_creator()
        assert _marker(env, actor_id) is None
        finish_by_id(actor_id, config=env.config, hooks=env.hooks)
        assert _row(env, actor_id) is None

    def test_with_the_setting_off_finish_works(self) -> None:
        """AC-92"""
        on = make_env(False)
        actor = on.actor()
        actor_id = aid(actor)
        begin(actor, config=on.config, hooks=on.hooks)
        off = make_env(False, deferred=False)
        finish_by_id(actor_id, config=off.config, hooks=off.hooks)
        assert _row(off, actor_id) is None

    def test_a_held_claim_is_in_progress(self, env: Env) -> None:
        actor_id = _begun(env)
        data = _marker(env, actor_id) or {}
        deletion.claim_lease(actor_id, env.config, data)
        with pytest.raises(DeletionInProgress):
            finish_by_id(actor_id, config=env.config, hooks=env.hooks)


@pytest.mark.skipif(BACKEND != "postgresql", reason="PostgreSQL has no native TTL")
def test_a_finish_removes_expired_markers_on_postgresql(env: Env) -> None:
    """AC-85"""
    from actingweb.constants import DELETED_ACTORS_BUCKET, DELETED_ACTORS_STORE

    db = get_attribute(env.config)
    assert db.set_attr(
        actor_id=DELETED_ACTORS_STORE,
        bucket=DELETED_ACTORS_BUCKET,
        name="expired-marker-of-another",
        data={"actor_id": "x"},
        ttl_seconds=60,
    )
    from actingweb.db.postgresql.connection import get_connection

    # set_attr adds an hour of clock-skew buffer: expire the row by hand.
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE attributes SET ttl_timestamp = 1 WHERE id = %s AND "
            "bucket = %s AND name = %s",
            (DELETED_ACTORS_STORE, DELETED_ACTORS_BUCKET, "expired-marker-of-another"),
        )
        conn.commit()
    actor_id = _begun(env)
    finish_by_id(actor_id, config=env.config, hooks=env.hooks)
    rows = db.get_bucket(
        actor_id=DELETED_ACTORS_STORE, bucket=DELETED_ACTORS_BUCKET, strict=True
    )
    assert "expired-marker-of-another" not in (rows or {})


@pytest.mark.skipif(BACKEND != "dynamodb", reason="the per-row attribute loops")
class TestAttributeLoops:
    def _with_notes(self, env: Env, n: int = 6) -> str:
        actor = env.actor()
        for i in range(n):
            get_attribute(env.config).set_attr(
                actor_id=actor.id, bucket="notes", name=f"n{i}", data={"i": i}
            )
        begin(actor, config=env.config, hooks=env.hooks)
        assert actor.id
        return actor.id

    def test_progress_between_attribute_rows(self, env: Env) -> None:
        """AC-80: the progress hook is called between consecutive row
        deletes of the per-row loops (the bucket list and bucket deletes)."""
        from actingweb.db.dynamodb.attribute import Attribute

        actor_id = self._with_notes(env)
        calls: list[int] = []
        seen: list[int] = []
        real = Attribute.delete

        def counting(self: Any, *a: Any, **k: Any) -> Any:
            if self.id == actor_id:
                seen.append(len(calls))
            return real(self, *a, **k)

        with (
            patch.object(deletion_finish, "PROGRESS_INTERVAL", 0.0),
            patch.object(Attribute, "delete", counting),
        ):
            finish_by_id(
                actor_id,
                config=env.config,
                hooks=env.hooks,
                progress=lambda: calls.append(1),
            )
        assert len(seen) >= 6
        assert all(b > a for a, b in zip(seen, seen[1:], strict=False))

    def test_a_lost_lease_inside_an_attribute_loop_is_deletion_in_progress(
        self, env: Env
    ) -> None:
        actor_id = self._with_notes(env)

        from actingweb.db.dynamodb.attribute import Attribute

        real = Attribute.delete
        armed: list[bool] = []

        def arm(self: Any, *a: Any, **k: Any) -> Any:
            if self.id == actor_id:
                armed.append(True)
            return real(self, *a, **k)

        def lost() -> None:
            # Raised from inside the attribute loop: after its first row.
            if armed:
                raise DeletionInProgress(actor_id, 30)

        with (
            patch.object(deletion_finish, "PROGRESS_INTERVAL", 0.0),
            patch.object(Attribute, "delete", arm),
            pytest.raises(DeletionInProgress),
        ):
            finish_by_id(actor_id, config=env.config, hooks=env.hooks, progress=lost)
        assert len(armed) == 1
        assert _row(env, actor_id) is not None

    def test_a_stop_inside_an_attribute_loop_reaches_the_caller(self, env: Env) -> None:
        """AC-98, inside the per-row loop: the caller's own exception."""
        from actingweb.db.dynamodb.attribute import Attribute

        actor_id = self._with_notes(env)
        real = Attribute.delete
        armed: list[bool] = []

        def arm(self: Any, *a: Any, **k: Any) -> Any:
            if self.id == actor_id:
                armed.append(True)
            return real(self, *a, **k)

        def stop() -> None:
            if armed:
                raise Stop()

        with (
            patch.object(deletion_finish, "PROGRESS_INTERVAL", 0.0),
            patch.object(Attribute, "delete", arm),
            pytest.raises(Stop),
        ):
            finish_by_id(actor_id, config=env.config, hooks=env.hooks, progress=stop)
        assert len(armed) == 1
