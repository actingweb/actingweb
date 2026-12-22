"""A DynamoDB bulk delete paces itself through a throttle
(thoughts/plans/2026-11-26-version-history-and-restore.md, AC-100;
thoughts/research/2026-12-04-emm-version-history-purge-throttling.md).

DynamoDB Local never throttles, so the throttle is put in at PynamoDB's
table connection: a ``PutError`` carrying the service's code, or keys
returned as unprocessed.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError
from pynamodb.connection.table import TableConnection
from pynamodb.exceptions import DeleteError, PutError, UpdateError

import actingweb.db.dynamodb.property as dynamo_property
from actingweb import pacing
from actingweb.db import get_property
from actingweb.db.exceptions import DbError
from tests._adoption_helpers import aid
from tests._versions_helpers import new_actor, versions_config

BACKEND = os.environ.get("DATABASE_BACKEND", "dynamodb")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(BACKEND != "dynamodb", reason="DynamoDB batch writes"),
]

NAMES = [f"pace/{i:02d}" for i in range(30)]


def _throttle(code: str = "ThrottlingException") -> PutError:
    cause = ClientError(
        {"Error": {"Code": code, "Message": "slow down"}}, "BatchWriteItem"
    )
    return PutError(f"Failed to batch write items: {cause}", cause)


@pytest.fixture(params=["$ver", "$aux"])
def partition(request: pytest.FixtureRequest) -> Iterator[tuple[Any, str]]:
    """A hidden partition with rows: versions, and a list's side rows."""
    config = versions_config()
    actor = new_actor(config)
    db = get_property(config)
    side = aid(actor) + str(request.param)
    for name in NAMES:
        db.set(actor_id=side, name=name, value="x")
    yield db, side
    db.batch_delete(actor_id=side, names=NAMES)
    actor.delete()


@pytest.fixture
def pauses() -> Iterator[list[float]]:
    slept: list[float] = []
    with patch.object(dynamo_property, "_pause", slept.append):
        yield slept


def _left(db: Any, side: str) -> list[str]:
    return sorted(db.get_range(actor_id=side, lower="pace/", upper="pace0") or {})


def test_a_throttled_request_is_sent_again_after_a_pause(
    partition: tuple[Any, str], pauses: list[float]
) -> None:
    """AC-100"""
    db, side = partition
    real = TableConnection.batch_write_item
    calls: list[int] = []

    def throttled_four_times(self: Any, *a: Any, **k: Any) -> Any:
        calls.append(1)
        if len(calls) <= 4:
            raise _throttle()
        return real(self, *a, **k)

    with patch.object(TableConnection, "batch_write_item", throttled_four_times):
        db.batch_delete(actor_id=side, names=NAMES)
    assert _left(db, side) == []
    assert len(pauses) == 4
    assert pauses == sorted(pauses) and pauses[-1] > pauses[0]


def test_unprocessed_keys_are_sent_again_until_none_is_left(
    partition: tuple[Any, str], pauses: list[float]
) -> None:
    """AC-100: more rounds than PynamoDB's own three."""
    db, side = partition
    real = TableConnection.batch_write_item
    sizes: list[int] = []

    def two_at_a_time(
        self: Any, put_items: Any = None, delete_items: Any = None, **k: Any
    ) -> Any:
        sizes.append(len(delete_items))
        done, rest = delete_items[:2], delete_items[2:]
        real(self, delete_items=done)
        return {
            "UnprocessedItems": {
                self.table_name: [
                    {
                        "DeleteRequest": {
                            "Key": {"id": {"S": key["id"]}, "name": {"S": key["name"]}}
                        }
                    }
                    for key in rest
                ]
            }
            if rest
            else {}
        }

    with patch.object(TableConnection, "batch_write_item", two_at_a_time):
        db.batch_delete(actor_id=side, names=NAMES)
    assert _left(db, side) == []
    assert len(sizes) > 6 and max(sizes) <= 25


def test_a_throttle_past_the_budget_raises_and_keeps_what_was_deleted(
    partition: tuple[Any, str], pauses: list[float]
) -> None:
    """AC-100"""
    db, side = partition
    real = TableConnection.batch_write_item
    calls: list[int] = []

    def first_page_then_throttled(self: Any, *a: Any, **k: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            return real(self, *a, **k)
        raise _throttle("ProvisionedThroughputExceededException")

    with (
        patch.object(pacing, "_budget_seconds", 3.0),
        patch.object(TableConnection, "batch_write_item", first_page_then_throttled),
        pytest.raises(DbError),
    ):
        db.batch_delete(actor_id=side, names=NAMES)
    assert len(_left(db, side)) == 5
    assert pauses and sum(pauses) <= 3.0


def test_a_fault_that_is_no_throttle_raises_at_once(
    partition: tuple[Any, str], pauses: list[float]
) -> None:
    db, side = partition
    calls: list[int] = []

    def refused(self: Any, *a: Any, **k: Any) -> Any:
        calls.append(1)
        raise _throttle("AccessDeniedException")

    with (
        patch.object(TableConnection, "batch_write_item", refused),
        pytest.raises(DbError),
    ):
        db.batch_delete(actor_id=side, names=NAMES)
    assert calls == [1] and pauses == []
    assert len(_left(db, side)) == 30


def test_a_delete_that_keeps_getting_rows_through_does_not_run_out(
    partition: tuple[Any, str], pauses: list[float]
) -> None:
    """AC-101: only pauses with nothing getting through count."""
    db, side = partition
    real = TableConnection.batch_write_item

    def one_at_a_time(
        self: Any, put_items: Any = None, delete_items: Any = None, **k: Any
    ) -> Any:
        real(self, delete_items=delete_items[:1])
        rest = delete_items[1:]
        return {
            "UnprocessedItems": {
                self.table_name: [
                    {
                        "DeleteRequest": {
                            "Key": {"id": {"S": key["id"]}, "name": {"S": key["name"]}}
                        }
                    }
                    for key in rest
                ]
            }
            if rest
            else {}
        }

    with (
        patch.object(pacing, "_budget_seconds", 0.3),
        patch.object(TableConnection, "batch_write_item", one_at_a_time),
    ):
        db.batch_delete(actor_id=side, names=NAMES)
    assert _left(db, side) == []
    assert sum(pauses) > 0.3


def test_running_out_is_logged_with_what_is_left(
    partition: tuple[Any, str], pauses: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    """AC-101"""
    db, side = partition

    def throttled(self: Any, *a: Any, **k: Any) -> Any:
        raise _throttle()

    with (
        caplog.at_level("WARNING", logger="actingweb.db.dynamodb.property"),
        patch.object(pacing, "_budget_seconds", 1.0),
        patch.object(TableConnection, "batch_write_item", throttled),
        pytest.raises(DbError),
    ):
        db.batch_delete(actor_id=side, names=NAMES)
    line = next(r.getMessage() for r in caplog.records if "THROTTLED" in r.getMessage())
    assert "30 rows left" in line and side in line


# --- Single writes to the version partition (AC-102) ---------------------------


def _single_throttle(
    kind: type[Exception], code: str = "ThrottlingException"
) -> Exception:
    cause = ClientError({"Error": {"Code": code, "Message": "slow down"}}, "X")
    return kind(f"throttled: {cause}", cause)  # type: ignore[call-arg]


def _throttle_first(method: str, kind: type[Exception], times: int) -> Any:
    real = getattr(TableConnection, method)
    calls: list[int] = []

    def flaky(self: Any, *a: Any, **k: Any) -> Any:
        calls.append(1)
        if len(calls) <= times:
            raise _single_throttle(kind)
        return real(self, *a, **k)

    return patch.object(TableConnection, method, flaky)


SINGLE_WRITES = [
    ("put_item", PutError, lambda db, p: db.set(actor_id=p, name="pace/s", value="v")),
    (
        "put_item",
        PutError,
        lambda db, p: db.create_if_not_exists(actor_id=p, name="pace/new", value="v"),
    ),
    (
        "update_item",
        UpdateError,
        lambda db, p: db.set_if_value_equals(
            actor_id=p, name="pace/00", expected="x", value="y"
        ),
    ),
    (
        "delete_item",
        DeleteError,
        lambda db, p: db.delete_if_value_equals(actor_id=p, name="pace/01", value="x"),
    ),
]


@pytest.mark.parametrize("method,kind,write", SINGLE_WRITES)
def test_a_throttled_write_to_the_version_partition_is_sent_again(
    partition: tuple[Any, str],
    pauses: list[float],
    method: str,
    kind: type[Exception],
    write: Any,
) -> None:
    """AC-102"""
    db, side = partition
    with _throttle_first(method, kind, 5):
        assert write(type(db)(indexed_properties=[]), side) is True
    assert len(pauses) == 5
    db.batch_delete(actor_id=side, names=["pace/s", "pace/new"])


@pytest.mark.parametrize("method,kind,write", SINGLE_WRITES)
def test_a_throttled_write_elsewhere_raises_at_once(
    partition: tuple[Any, str],
    pauses: list[float],
    method: str,
    kind: type[Exception],
    write: Any,
) -> None:
    """AC-102: an actor's own partition is not paced."""
    db, side = partition
    own = side[: -len("$ver")]
    with _throttle_first(method, kind, 1), pytest.raises(DbError):
        write(type(db)(indexed_properties=[]), own)
    assert pauses == []


def test_a_single_write_still_throttled_at_the_budget_raises(
    partition: tuple[Any, str], pauses: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    """AC-102"""
    db, side = partition
    with (
        caplog.at_level("WARNING", logger="actingweb.db.dynamodb.property"),
        patch.object(pacing, "_budget_seconds", 1.0),
        _throttle_first("update_item", UpdateError, 10_000),
        pytest.raises(DbError),
    ):
        db.set_if_value_equals(actor_id=side, name="pace/00", expected="x", value="y")
    assert pauses and sum(pauses) <= 1.0
    assert any("THROTTLED" in r.getMessage() for r in caplog.records)


def test_a_condition_that_fails_is_still_an_answer(
    partition: tuple[Any, str], pauses: list[float]
) -> None:
    db, side = partition
    assert not db.set_if_value_equals(
        actor_id=side, name="pace/00", expected="other", value="y"
    )
    assert pauses == []


# --- A take on a throttled table (AC-102) --------------------------------------


def test_a_take_whose_marker_advance_is_throttled_is_stored_and_listed(
    pauses: list[float],
) -> None:
    from actingweb.interface.actor_interface import ActorInterface
    from actingweb.versions import VersionStore

    config = versions_config()
    actor = new_actor(config)
    try:
        el = ActorInterface(actor).versions.list_element("k")
        with _throttle_first("update_item", UpdateError, 4):
            info = el.take("v")
        assert len(pauses) == 4
        listed = ActorInterface(actor).versions.list_elements()
        assert [e.newest.id for e in listed] == [info.id]
    finally:
        VersionStore(aid(actor), config).purge()
        actor.delete()


def test_a_take_whose_body_write_stands_still_raises_and_stores_no_head(
    pauses: list[float],
) -> None:
    from actingweb.interface.actor_interface import ActorInterface
    from actingweb.versions import VersionStore

    config = versions_config()
    actor = new_actor(config)
    try:
        el = ActorInterface(actor).versions.list_element("k")
        el.take("small")
        real = TableConnection.put_item

        def bodies_throttled(
            self: Any, hash_key: Any, range_key: Any = None, **k: Any
        ) -> Any:
            if "/c/" in str(range_key):
                raise _single_throttle(PutError)
            return real(self, hash_key, range_key, **k)

        with (
            patch.object(pacing, "_budget_seconds", 1.0),
            patch.object(TableConnection, "put_item", bodies_throttled),
            pytest.raises(DbError),
        ):
            el.take("x" * 6000)
        assert pauses and [v.content for v in el] == ["small"]
    finally:
        VersionStore(aid(actor), config).purge()
        actor.delete()


# --- What a caller tells the pacing (actingweb.pacing) ----------------------


def test_the_progress_hook_runs_after_every_request_and_pause(
    partition: tuple[Any, str], pauses: list[float]
) -> None:
    """AC-103"""

    db, side = partition
    real = TableConnection.batch_write_item
    calls: list[int] = []
    reports: list[int] = []

    def throttled_twice(self: Any, *a: Any, **k: Any) -> Any:
        calls.append(1)
        if len(calls) <= 2:
            raise _throttle()
        return real(self, *a, **k)

    with (
        pacing.progress_hook(lambda: reports.append(1)),
        patch.object(TableConnection, "batch_write_item", throttled_twice),
    ):
        db.batch_delete(actor_id=side, names=NAMES)
    assert len(calls) == 4 and len(pauses) == 2
    assert len(reports) == len(calls) + len(pauses)


def test_a_hook_that_loses_its_lease_stops_the_delete_as_itself(
    partition: tuple[Any, str], pauses: list[float]
) -> None:
    """AC-103"""
    from actingweb.db.exceptions import DeletionInProgress

    db, side = partition
    reports: list[int] = []

    def lost() -> None:
        reports.append(1)
        if len(reports) == 2:
            raise DeletionInProgress("actor", 5)

    with pacing.progress_hook(lost), pytest.raises(DeletionInProgress):
        db.batch_delete(actor_id=side, names=NAMES)
    assert _left(db, side) == []  # both pages went; the hook spoke after the second


def test_an_impatient_caller_gets_the_first_throttle(
    partition: tuple[Any, str], pauses: list[float]
) -> None:
    """AC-104"""

    db, side = partition
    calls: list[int] = []

    def throttled(self: Any, *a: Any, **k: Any) -> Any:
        calls.append(1)
        raise _throttle()

    with (
        pacing.impatient(),
        patch.object(TableConnection, "batch_write_item", throttled),
        pytest.raises(DbError),
    ):
        db.batch_delete(actor_id=side, names=NAMES)
    assert calls == [1] and pauses == []
    with (
        pacing.impatient(),
        _throttle_first("update_item", UpdateError, 1),
        pytest.raises(DbError),
    ):
        db.set_if_value_equals(actor_id=side, name="pace/00", expected="x", value="y")
    assert pauses == []


def test_a_replaced_large_item_does_not_wait_for_its_old_bodies(
    pauses: list[float],
) -> None:
    """AC-104: the best-effort body cleanup is tried once."""
    from actingweb.interface.actor_interface import ActorInterface

    config = versions_config()
    actor = new_actor(config)
    try:
        items = ActorInterface(actor).property_lists.docs
        items.append("a" * 400_000)

        def throttled(self: Any, *a: Any, **k: Any) -> Any:
            raise _throttle()

        with patch.object(TableConnection, "batch_write_item", throttled):
            items[0] = "b" * 400_000
        assert pauses == []
        assert items[0] == "b" * 400_000
    finally:
        actor.delete()


def test_the_pause_grows_to_its_cap_and_comes_down_on_progress(
    partition: tuple[Any, str], pauses: list[float]
) -> None:
    """AC-100"""
    db, side = partition
    real = TableConnection.batch_write_item
    calls: list[int] = []

    def eight_throttles_then_one_row_a_request(
        self: Any, put_items: Any = None, delete_items: Any = None, **k: Any
    ) -> Any:
        calls.append(1)
        if len(calls) <= 8:
            raise _throttle()
        real(self, delete_items=delete_items[:1])
        rest = delete_items[1:]
        return {
            "UnprocessedItems": {
                self.table_name: [
                    {
                        "DeleteRequest": {
                            "Key": {"id": {"S": key["id"]}, "name": {"S": key["name"]}}
                        }
                    }
                    for key in rest
                ]
            }
            if rest
            else {}
        }

    with patch.object(
        TableConnection, "batch_write_item", eight_throttles_then_one_row_a_request
    ):
        db.batch_delete(actor_id=side, names=NAMES[:10])
    assert max(pauses) <= 2.0 and max(pauses[:8]) > 1.0
    assert pauses[-1] <= 0.1


def test_the_delete_of_a_property_partition_is_paced(pauses: list[float]) -> None:
    """AC-100: ``DbPropertyList.delete``."""
    from actingweb.db import get_property_list

    config = versions_config()
    actor = new_actor(config)
    db = get_property(config)
    for i in range(5):
        db.set(actor_id=aid(actor), name=f"plain{i}", value="x")
    real = TableConnection.batch_write_item
    calls: list[int] = []

    def throttled_three_times(self: Any, *a: Any, **k: Any) -> Any:
        calls.append(1)
        if len(calls) <= 3:
            raise _throttle()
        return real(self, *a, **k)

    plist = get_property_list(config)
    plist.fetch(actor_id=aid(actor))
    with patch.object(TableConnection, "batch_write_item", throttled_three_times):
        plist.delete()
    assert len(pauses) == 3
    assert not (db.get_range(actor_id=aid(actor), lower="plain", upper="plaio") or {})
    actor.delete()


def test_a_large_list_item_is_written_through_a_throttle(pauses: list[float]) -> None:
    """AC-105: the body rows of a large item, in the list side partition."""
    from actingweb.interface.actor_interface import ActorInterface

    config = versions_config()
    actor = new_actor(config)
    try:
        items = ActorInterface(actor).property_lists.docs
        real = TableConnection.put_item
        throttled: list[str] = []

        def bodies_throttled_twice_each(
            self: Any, hash_key: Any, range_key: Any = None, **k: Any
        ) -> Any:
            if str(hash_key).endswith("$aux") and throttled.count(str(range_key)) < 2:
                throttled.append(str(range_key))
                raise _single_throttle(PutError)
            return real(self, hash_key, range_key, **k)

        with patch.object(TableConnection, "put_item", bodies_throttled_twice_each):
            items.append("a" * 800_000)
        assert throttled and len(pauses) == len(throttled)
        assert items[0] == "a" * 800_000
    finally:
        actor.delete()


# --- Iterations 32 and 33 ------------------------------------------------------


@pytest.fixture
def budget() -> Iterator[None]:
    before = pacing.throttle_budget()
    yield
    pacing.set_throttle_budget(before)


def test_the_builder_sets_the_budget(budget: None) -> None:
    """AC-106"""
    from actingweb.interface import ActingWebApp

    app = ActingWebApp(aw_type="urn:test:pacing", fqdn="pacing.example.test")
    assert pacing.throttle_budget() == 20.0
    assert app.with_throttle_pacing(budget_seconds=90) is app
    assert pacing.throttle_budget() == 90.0
    app.with_throttle_pacing()
    assert pacing.throttle_budget() == 20.0


@pytest.mark.parametrize("bad", [-1, True, "20", None, float("inf"), float("nan")])
def test_the_builder_refuses_what_is_no_budget(budget: None, bad: Any) -> None:
    """AC-106"""
    from actingweb.interface import ActingWebApp

    app = ActingWebApp(aw_type="urn:test:pacing", fqdn="pacing.example.test")
    with pytest.raises(ValueError, match="budget_seconds"):
        app.with_throttle_pacing(budget_seconds=bad)
    assert pacing.throttle_budget() == 20.0


def test_the_budget_is_what_a_standstill_is_given(
    partition: tuple[Any, str], pauses: list[float], budget: None
) -> None:
    """AC-106"""
    db, side = partition

    def throttled(self: Any, *a: Any, **k: Any) -> Any:
        raise _throttle()

    def stood_still_for(seconds: float) -> float:
        pauses.clear()
        pacing.set_throttle_budget(seconds)
        with (
            patch.object(TableConnection, "batch_write_item", throttled),
            pytest.raises(DbError),
        ):
            db.batch_delete(actor_id=side, names=NAMES)
        return sum(pauses)

    short, long = stood_still_for(2.0), stood_still_for(8.0)
    assert short <= 2.0 < long <= 8.0


def test_a_budget_of_zero_does_not_wait(
    partition: tuple[Any, str], pauses: list[float], budget: None
) -> None:
    """AC-106"""
    db, side = partition
    pacing.set_throttle_budget(0)
    calls: list[int] = []

    def throttled(self: Any, *a: Any, **k: Any) -> Any:
        calls.append(1)
        raise _throttle()

    with (
        patch.object(TableConnection, "batch_write_item", throttled),
        pytest.raises(DbError),
    ):
        db.batch_delete(actor_id=side, names=NAMES)
    with _throttle_first("put_item", PutError, 1), pytest.raises(DbError):
        db.set(actor_id=side, name="pace/s", value="v")
    assert calls == [1] and pauses == []


def test_an_impatient_delete_resends_unprocessed_keys_as_before_pacing(
    partition: tuple[Any, str], pauses: list[float]
) -> None:
    """AC-104: every page is sent and unprocessed keys are sent again at
    once, as PynamoDB's batch write did in 4.0."""
    db, side = partition
    real = TableConnection.batch_write_item
    calls: list[int] = []

    def half_unprocessed_twice(
        self: Any, put_items: Any = None, delete_items: Any = None, **k: Any
    ) -> Any:
        calls.append(len(delete_items))
        if len(calls) > 2:
            return real(self, delete_items=delete_items, **k)
        keep = len(delete_items) // 2
        real(self, delete_items=delete_items[:keep])
        return {
            "UnprocessedItems": {
                self.table_name: [
                    # PynamoDB hands its keys over already typed.
                    {"DeleteRequest": {"Key": key}}
                    for key in delete_items[keep:]
                ]
            }
        }

    with (
        pacing.impatient(),
        patch.object(TableConnection, "batch_write_item", half_unprocessed_twice),
    ):
        db.batch_delete(actor_id=side, names=NAMES)
    assert len(calls) >= 3 and pauses == []
    assert _left(db, side) == []


def test_a_name_given_twice_is_deleted_once(
    partition: tuple[Any, str], pauses: list[float]
) -> None:
    """AC-100: DynamoDB refuses a batch that names a key twice."""
    db, side = partition
    db.batch_delete(actor_id=side, names=NAMES + NAMES[:3])
    assert _left(db, side) == []
    for name in NAMES[:3]:
        db.set(actor_id=side, name=name, value="x")
    with pacing.impatient():
        db.batch_delete(actor_id=side, names=NAMES[:3] + NAMES[:3])
    assert _left(db, side) == []


def test_a_range_read_reports_progress_and_passes_a_lost_lease(
    partition: tuple[Any, str],
) -> None:
    """AC-103: an enumeration between two deletes keeps the lease too."""
    from actingweb.db.exceptions import DeletionInProgress

    db, side = partition
    reports: list[int] = []
    with pacing.progress_hook(lambda: reports.append(1)):
        rows = db.get_range(actor_id=side, lower="pace/", upper="pace0")
        assert len(reports) == len(rows) == len(NAMES)
        db.get_prefix(actor_id=side, prefix="pace/", keys_only=True)
        assert len(reports) == 2 * len(NAMES)

    def lost() -> None:
        raise DeletionInProgress("actor", 5)

    with pacing.progress_hook(lost), pytest.raises(DeletionInProgress):
        db.get_range(actor_id=side, lower="pace/", upper="pace0")


def test_key_row_upkeep_does_not_wait() -> None:
    """AC-104: ``_best_effort`` writes are impatient."""
    from actingweb.list_core import ListCore

    seen: list[bool] = []
    stub: Any = type("Stub", (), {"name": "n", "actor_id": "a"})()
    ListCore._best_effort(stub, "probe", lambda: seen.append(pacing.is_patient()))
    assert seen == [False] and pacing.is_patient()


def test_the_real_lease_keeper_stops_a_paced_delete_whose_lease_was_taken(
    partition: tuple[Any, str], pauses: list[float]
) -> None:
    """SFT-23 with the real keeper: ``deletion_finish._lease_keeper`` as the
    progress hook of a throttled bulk delete. While the lease is this
    finisher's, a renewal is due and the delete finishes; once another
    finisher took it over, the renewal due at the pause stops the delete
    with ``DeletionInProgress`` as itself, before the request is sent again.

    ``time.monotonic`` is frozen for the whole process inside the patches;
    nothing on the bulk delete's path but the keeper reads it."""
    import uuid

    from actingweb import deletion, deletion_finish
    from actingweb.db.exceptions import DeletionInProgress

    db, side = partition
    config = versions_config()
    owner = "lease" + uuid.uuid4().hex
    data = deletion.create_leased_tombstone(
        owner,
        config,
        reason="deleted",
        notify_peers=False,
        hook_kwargs={},
        client_ids=[],
    )
    assert data is not None
    real = TableConnection.batch_write_item
    calls: list[int] = []

    def throttled_once_per_delete(self: Any, *a: Any, **k: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise _throttle()
        return real(self, *a, **k)

    try:
        # Control: the lease is ours; the due renewal succeeds.
        keep = deletion_finish._lease_keeper(owner, config, data)
        start = deletion_finish.time.monotonic()
        with (
            pacing.progress_hook(keep),
            patch.object(
                TableConnection, "batch_write_item", throttled_once_per_delete
            ),
            patch.object(deletion_finish.time, "monotonic", return_value=start + 60),
            patch.object(
                deletion, "renew_lease", wraps=deletion.renew_lease
            ) as renewed,
        ):
            db.batch_delete(actor_id=side, names=NAMES[:10])
        assert renewed.call_count == 1  # control: the keeper did renew
        assert pauses and _left(db, side) == NAMES[10:]

        # Another finisher takes the lease over.
        _, current = deletion.read_tombstone(owner, config)
        assert current is not None
        assert deletion.update_tombstone(
            owner, config, current, {"lease_id": "someone-else"}
        )
        calls.clear()
        paused_before = len(pauses)
        keeper = deletion_finish._lease_keeper(owner, config, data)
        hook_calls: list[int] = []

        def keep_from_the_pause() -> None:
            # The hook after the throttled request passes; the one after
            # the pause is the keeper's.
            hook_calls.append(1)
            if len(hook_calls) > 1:
                keeper()

        start = deletion_finish.time.monotonic()
        with (
            pacing.progress_hook(keep_from_the_pause),
            patch.object(
                TableConnection, "batch_write_item", throttled_once_per_delete
            ),
            patch.object(deletion_finish.time, "monotonic", return_value=start + 60),
            pytest.raises(DeletionInProgress),
        ):
            db.batch_delete(actor_id=side, names=NAMES[10:])
        # Stopped at the pause: one request (throttled), one pause, nothing
        # sent again and nothing deleted.
        assert len(hook_calls) == 2 and len(calls) == 1
        assert len(pauses) == paused_before + 1
        assert _left(db, side) == NAMES[10:]
    finally:
        deletion.clear_actor_tombstone(owner, config)


def test_a_callers_exception_leaves_the_block_as_raised(
    partition: tuple[Any, str],
) -> None:
    """thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md
    (finding 14, AC-98): an exception the caller's hook raises that is no
    ``DbError`` stops a paced batch and a range read and leaves the block as
    the exception raised, not folded into a ``DbError``."""

    class Stop(Exception):
        pass

    db, side = partition

    def stop() -> None:
        raise Stop()

    with pytest.raises(Stop), pacing.progress_hook(stop):
        db.batch_delete(actor_id=side, names=NAMES)
    with pytest.raises(Stop), pacing.progress_hook(stop):
        db.get_range(actor_id=side, lower="pace/", upper="pace0")
    # A fold that turns the stop into a DbError, or swallows it, still
    # leaves the block as the stop.
    with pytest.raises(Stop), pacing.progress_hook(stop):
        try:
            db.get_range(actor_id=side, lower="pace/", upper="pace0")
        except DbError:
            pass  # folds DbError: the test's own fold
