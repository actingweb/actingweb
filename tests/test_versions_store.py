"""Version history of properties and attributes: taking, reading, limits,
pins, removal and marker upkeep
(thoughts/plans/2026-11-26-version-history-and-restore.md, Phase 1).

Runs on the backend ``DATABASE_BACKEND`` selects (the Full tier runs both).
Call counts are DynamoDB's.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest

import actingweb.versions as versions_module
from actingweb.attribute import Attributes
from actingweb.db import get_attribute, get_property
from actingweb.db.exceptions import DbContention, DbError
from actingweb.interface.actor_interface import ActorInterface
from actingweb.interface.hooks import HookRegistry
from actingweb.list_core import ListNameTakenError
from actingweb.property import PropertyStore as CoreStore
from actingweb.versions import (
    NothingToVersion,
    VersioningNotConfigured,
    VersionNotFound,
    VersionStore,
    VersionTooLarge,
    content_digest,
)
from tests._adoption_helpers import aid
from tests._read_counters import count_dynamodb_operations
from tests._versions_helpers import (
    BACKEND,
    diff_blobs,
    new_actor,
    property_fault,
    record_partitions,
    stored,
    subscribe,
    versions_config,
)

pytestmark = pytest.mark.integration
dynamodb_only = pytest.mark.skipif(BACKEND != "dynamodb", reason="DynamoDB call counts")
BUCKET = "notes"
# A take at a limit of 2 that trims one inline version, counted on 4.1.0rc1
# (AC-19 of thoughts/plans/2026-12-07-4-1-0rc2-fixes.md), plus the floor
# read of 4.2 (AC-69 of thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md).
AT_LIMIT_COST = {
    "DeleteItem": 1,
    "GetItem": 3,
    "PutItem": 2,
    "Query": 2,
    "UpdateItem": 1,
}


@pytest.fixture
def config() -> Any:
    return versions_config()


@pytest.fixture
def actor(config: Any) -> Iterator[Any]:
    actor = new_actor(config)
    yield actor
    VersionStore(aid(actor), config).purge()
    actor.delete()


def _v(actor: Any) -> Any:
    return ActorInterface(actor).versions


def _props(actor: Any) -> Any:
    return ActorInterface(actor).properties


def _attrs(config: Any, actor: Any) -> Attributes:
    return Attributes(actor_id=aid(actor), bucket=BUCKET, config=config)


def _ver_rows(
    config: Any, actor: Any, lower: str = "v", upper: str = "w"
) -> dict[str, str]:
    return dict(
        get_property(config).get_range(
            actor_id=aid(actor) + "$ver", lower=lower, upper=upper
        )
        or {}
    )


def _is_marker(name: str) -> bool:
    return name.startswith("vn/")


def _head_or_marker(*_a: Any, **k: Any) -> bool:
    name = str(k.get("name", ""))
    return "/h/" in name or name.startswith("vn/")


# --- Taking -------------------------------------------------------------------


class TestTake:
    def test_take_holds_passed_or_current_value(self, config: Any, actor: Any) -> None:
        """AC-4"""
        _props(actor)["p"] = "now"
        _attrs(config, actor).set_attr("a", {"x": 1})
        v = _v(actor)
        current = v.property("p").take(metadata={"why": "test"})
        passed = v.property("p").take({"given": True})
        assert v.property("p").get(current.id).content == "now"
        assert v.property("p").get(passed.id).content == {"given": True}
        assert current.metadata == {"why": "test"}
        assert current.id < passed.id
        assert isinstance(current.timestamp, datetime)
        attr = v.attribute(BUCKET, "a").take()
        assert v.attribute(BUCKET, "a").get(attr.id).content == {"x": 1}

    def test_two_takes_of_an_unchanged_item_are_two_versions(self, actor: Any) -> None:
        """AC-5"""
        _props(actor)["p"] = "same"
        item = _v(actor).property("p")
        a, b = item.take(), item.take()
        assert a.id != b.id
        assert [i.id for i in item.all()] == [b.id, a.id]

    def test_take_of_a_missing_item_is_refused(self, config: Any, actor: Any) -> None:
        """AC-8"""
        with pytest.raises(NothingToVersion):
            _v(actor).property("missing").take()
        with pytest.raises(NothingToVersion):
            _v(actor).attribute(BUCKET, "missing").take()
        assert _ver_rows(config, actor, "v/", "v0") == {}

    def test_explicit_none_is_content_not_current(self, actor: Any) -> None:
        _props(actor)["p"] = "now"
        with pytest.raises(ValueError):
            _v(actor).property("p").take(None)
        assert _v(actor).property("p").all() == []

    def test_content_a_write_would_delete_is_refused(
        self, config: Any, actor: Any
    ) -> None:
        """AC-68 (per kind)"""
        v = _v(actor)
        for value in (None, ""):
            with pytest.raises(ValueError):
                v.property("p").take(value)
        for value in (None, "", 0, False, [], {}):
            with pytest.raises(ValueError):
                v.attribute(BUCKET, "a").take(value)
        assert _ver_rows(config, actor, "v/", "v0") == {}

    def test_zero_false_and_empty_containers_are_kept_for_a_property(
        self, actor: Any
    ) -> None:
        """AC-68"""
        item = _v(actor).property("p")
        for value in (0, False, [], {}):
            info = item.take(value)
            assert item.get(info.id).content == value
            assert type(item.get(info.id).content) is type(value)

    def test_content_json_cannot_encode_is_refused(self, actor: Any) -> None:
        item = _v(actor).property("p")
        for value in ({1, 2}, object(), float("nan")):
            with pytest.raises(ValueError):
                item.take(value)
        assert item.all() == []

    def test_content_with_a_lone_surrogate_reads_back_as_a_write_stores_it(
        self, config: Any, actor: Any
    ) -> None:
        props = _props(actor)
        props["s"] = "a \ud800 b"
        item = _v(actor).property("s")
        info = item.take()
        assert item.get(info.id).content == stored(config, aid(actor), "s")
        passed = item.take({"k": "x \udfff"})
        props["t"] = {"k": "x \udfff"}
        written = stored(config, aid(actor), "t")
        assert written is not None
        assert item.get(passed.id).content == __import__("json").loads(written)

    def test_two_takes_in_one_millisecond_are_both_kept_in_order(
        self, actor: Any
    ) -> None:
        item = _v(actor).property("p")
        with patch.object(
            versions_module, "new_gen", return_value="1796083200000-ffffffffffffffff"
        ):
            a = item.take("one")
            b = item.take("two")
            c = item.take("three")
        assert a.id < b.id < c.id
        assert b.id.startswith("1796083200001-")  # above a, its random part kept
        assert [i.id for i in item.all()] == [c.id, b.id, a.id]
        assert item.get(-1).content == "three"

    def test_take_reads_current_from_the_store_not_the_instance(
        self, config: Any, actor: Any
    ) -> None:
        props = _props(actor)
        props["p"] = "old"
        assert props["p"] == "old"  # cached on this store object
        CoreStore(actor_id=aid(actor), config=config)["p"] = "new"
        info = _v(actor).property("p").take()
        assert _v(actor).property("p").get(info.id).content == "new"
        attrs = _attrs(config, actor)
        attrs.get_bucket()  # a loaded bucket that has no "late"
        _attrs(config, actor).set_attr("late", "here")
        info = _v(actor).attribute(BUCKET, "late").take()
        assert _v(actor).attribute(BUCKET, "late").get(info.id).content == "here"

    def test_an_expired_attribute_is_absent(self, config: Any, actor: Any) -> None:
        db = get_attribute(config)
        assert db.set_attr(
            actor_id=aid(actor),
            bucket=BUCKET,
            name="gone",
            data="x",
            ttl_seconds=1,
        )
        with patch(
            "time.time", return_value=datetime.now(UTC).timestamp() + 30 * 86400
        ):
            row = db.get_attr_strict(actor_id=aid(actor), bucket=BUCKET, name="gone")
        assert row is None  # both backends hide an expired row at read time
        later = datetime.now(UTC).timestamp() + 30 * 86400
        with patch("time.time", return_value=later), pytest.raises(NothingToVersion):
            _v(actor).attribute(BUCKET, "gone").take()

    def test_a_fault_in_take_raises_and_lists_nothing(
        self, config: Any, actor: Any
    ) -> None:
        """AC-9: the bodies fault, then the head."""
        _props(actor)["p"] = "x" * 6000
        item = _v(actor).property("p")
        # Bodies are written with set, the head is created conditionally.
        for method, part in (("set", "/c/"), ("create_if_not_exists", "/h/")):
            with (
                property_fault(
                    config,
                    method,
                    lambda *a, part=part, **k: part in str(k.get("name")),
                ) as hits,
                pytest.raises(DbError),
            ):
                item.take()
            assert hits[0] == 1
            assert item.all() == []
            assert _v(actor).properties() == []
        assert stored(config, aid(actor), "p") == "x" * 6000

    def test_a_marker_fault_after_the_head_is_repaired_by_the_next_read(
        self, config: Any, actor: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        """AC-9"""
        item = _v(actor).property("p")
        with property_fault(
            config,
            "set_if_value_equals",
            lambda *a, **k: str(k.get("name")).startswith("vn/"),
        ):
            info = item.take("v1")
        assert [i.id for i in item.all()] == [info.id]
        assert [i.newest.id for i in _v(actor).properties()] == [info.id]

    def test_a_head_never_exceeds_the_row_cap(self, config: Any, actor: Any) -> None:
        key = "é" * 512
        item = _v(actor).property(key)
        info = item.take('"' * 4000, metadata={"m": "q" * 4000})
        rows = _ver_rows(config, actor)
        head = next(v for k, v in rows.items() if "/h/" in k)
        cap = getattr(type(get_property(config)), "MAX_ROW_BYTES", None) or 409_600
        assert len(head.encode("utf-8")) < cap
        assert item.get(info.id).content == '"' * 4000


# --- Limits and pins ----------------------------------------------------------


class TestLimits:
    def test_a_thousand_versions_are_listed_without_a_limit(self, actor: Any) -> None:
        """AC-6: 2 KB metadata each, past a 1 MB page."""
        item = _v(actor).property("p")
        meta = {"pad": "m" * 2000}
        for i in range(1000):
            item.take(i + 1, metadata=meta)
        listed = item.all()
        assert len(listed) == 1000
        assert item.get(-1000).content == 1

    def test_the_oldest_goes_at_the_limit(self) -> None:
        """AC-7"""
        config = versions_config(max_versions=3)
        actor = new_actor(config)
        try:
            item = _v(actor).property("p")
            ids = [item.take(i + 1).id for i in range(4)]
            assert [i.id for i in item.all()] == ids[:0:-1]
        finally:
            VersionStore(aid(actor), config).purge()
            actor.delete()

    def test_a_take_never_trims_itself(self) -> None:
        """AC-72"""
        config = versions_config(max_versions=1)
        actor = new_actor(config)
        try:
            item = _v(actor).property("p")
            for i in range(3):
                info = item.take(i + 1)
                assert [v.id for v in item.all()] == [info.id]
            old = item.take("x", timestamp=datetime(2000, 1, 1, tzinfo=UTC))
            assert [v.id for v in item.all()] == [old.id]
        finally:
            VersionStore(aid(actor), config).purge()
            actor.delete()

    def test_a_lowered_limit_trims_at_the_next_take(
        self, config: Any, actor: Any
    ) -> None:
        """AC-52"""
        item = _v(actor).property("p")
        for i in range(5):
            item.take(i + 1)
        config.configure_versioning(max_versions=2)
        assert len(item.all()) == 5  # kept until the item's next take
        item.take(6)
        assert [v.content for v in item] == [6, 5]

    def test_a_take_can_carry_its_own_limit(self, actor: Any) -> None:
        """AC-75: with none app-wide, and below and above an app-wide one."""
        item = _v(actor).property("p")
        for i in range(4):
            item.take(i + 1)
        item.take(5, max_versions=2)
        assert [v.content for v in item] == [5, 4]
        config = versions_config(max_versions=2)
        other = new_actor(config)
        try:
            it = _v(other).property("p")
            for i in range(2):
                it.take(i + 1)
            it.take(3, max_versions=3)
            assert [v.content for v in it] == [3, 2, 1]
            it.take(4, max_versions=1)
            assert [v.content for v in it] == [4]
        finally:
            VersionStore(aid(other), config).purge()
            other.delete()

    def test_a_per_take_limit_below_one_is_refused(self, actor: Any) -> None:
        """AC-75"""
        item = _v(actor).property("p")
        for bad in (0, -1):
            with pytest.raises(ValueError):
                item.take("x", max_versions=bad)
        assert item.all() == []

    def test_a_per_take_limit_that_is_a_bool_is_refused(self, actor: Any) -> None:
        item = _v(actor).property("p")
        with pytest.raises(ValueError):
            item.take("x", max_versions=True)
        assert item.all() == []

    def test_a_take_without_its_limit_falls_back_to_the_app_wide_one(self) -> None:
        """AC-75"""
        config = versions_config(max_versions=2)
        actor = new_actor(config)
        try:
            item = _v(actor).property("p")
            for i in range(4):
                item.take(i + 1, max_versions=10)
            assert len(item.all()) == 4
            item.take(5)
            assert [v.content for v in item] == [5, 4]
        finally:
            VersionStore(aid(actor), config).purge()
            actor.delete()

    def test_a_per_take_limit_trims_no_other_item(self, actor: Any) -> None:
        v = _v(actor)
        for i in range(3):
            v.property("a").take(i + 1)
            v.property("b").take(i + 1)
        v.property("a").take(9, max_versions=1)
        assert len(v.property("a").all()) == 1
        assert len(v.property("b").all()) == 3

    def test_a_trim_fault_is_logged_and_the_next_take_trims(
        self, config: Any, actor: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        item = _v(actor).property("p")
        for i in range(3):
            item.take(i + 1)
        with (
            property_fault(config, "delete_if_value_equals") as hits,
            caplog.at_level(logging.ERROR, logger="actingweb.versions"),
        ):
            info = item.take(4, max_versions=1)
        assert hits[0] >= 1
        assert "Trimming" in caplog.text
        assert len(item.all()) == 4 and item.all()[0].id == info.id
        item.take(5, max_versions=1)
        assert [v.content for v in item] == [5]

    def test_concurrent_takes_at_the_limit_end_at_the_limit(self) -> None:
        config = versions_config(max_versions=2)
        actor = new_actor(config)
        try:
            item = _v(actor).property("p")
            item.take(1)
            item.take(2)
            other = VersionStore(aid(actor), config).property("p")
            real = versions_module._History._trim
            calls = [0]

            def interleaved(self: Any, *a: Any, **k: Any) -> None:
                calls[0] += 1
                if calls[0] == 1:
                    other.take(4)  # lands and trims before the first trims
                real(self, *a, **k)

            with patch.object(versions_module._History, "_trim", interleaved):
                item.take(3)
            assert [v.content for v in item] == [4, 3]
        finally:
            VersionStore(aid(actor), config).purge()
            actor.delete()


class TestPins:
    def test_a_pinned_version_survives_every_trim(self, actor: Any) -> None:
        """AC-84: app-wide and per-take limits."""
        item = _v(actor).property("p")
        pinned = item.take("keep", pinned=True)
        for i in range(4):
            item.take(i + 1, max_versions=2)
        listed = item.all()
        assert pinned.id in [v.id for v in listed]
        assert next(v for v in listed if v.id == pinned.id).pinned is True
        assert [v.content for v in item] == [4, 3, "keep"]

    def test_pin_and_unpin_change_one_version(self, actor: Any) -> None:
        """AC-85"""
        item = _v(actor).property("p")
        a, b = item.take(1), item.take(2)
        item.pin(a.id)
        assert {v.id: v.pinned for v in item.all()} == {a.id: True, b.id: False}
        item.unpin(a.id)
        assert {v.id: v.pinned for v in item.all()} == {a.id: False, b.id: False}
        assert item.get(a.id).content == 1

    def test_an_unpinned_old_version_goes_at_the_next_limited_take(
        self, actor: Any
    ) -> None:
        """AC-85"""
        item = _v(actor).property("p")
        a = item.take(1, pinned=True)
        item.take(2)
        item.take(3, max_versions=1)
        assert [v.content for v in item] == [3, 1]
        item.unpin(a.id)
        item.take(4, max_versions=1)
        assert [v.content for v in item] == [4]

    def test_pin_of_an_unknown_id_or_an_index_is_refused(self, actor: Any) -> None:
        """AC-85"""
        item = _v(actor).property("p")
        item.take(1)
        with pytest.raises(VersionNotFound):
            item.pin("1796083200000-0000000000000001")
        for ref in (-1, 0, True, "nope"):
            with pytest.raises(ValueError):
                item.pin(ref)  # type: ignore[arg-type]

    def test_a_pin_that_keeps_losing_raises_contention_and_changes_nothing(
        self, config: Any, actor: Any
    ) -> None:
        """AC-89: five losses raise; four, then a win, succeed."""
        item = _v(actor).property("p")
        info = item.take(1)
        cls = type(get_property(config))
        real = cls.set_if_value_equals
        for losses, wins in ((5, False), (4, True)):
            left = [losses]

            def losing(self: Any, *a: Any, left: list[int] = left, **k: Any) -> Any:
                if "/h/" in str(k.get("name")) and left[0] > 0:
                    left[0] -= 1
                    return False
                return real(self, *a, **k)

            with patch.object(cls, "set_if_value_equals", losing):
                if wins:
                    item.pin(info.id)
                else:
                    with pytest.raises(DbContention):
                        item.pin(info.id)
            assert item.all()[0].pinned is wins
        with patch.object(cls, "set_if_value_equals", lambda *_a, **_k: False):
            with pytest.raises(DbContention):
                item.unpin(info.id)
        assert item.all()[0].pinned is True

    def test_a_store_fault_in_pin_is_a_db_error_after_one_try(
        self, config: Any, actor: Any
    ) -> None:
        """AC-89"""
        item = _v(actor).property("p")
        info = item.take(1)
        with (
            property_fault(config, "set_if_value_equals") as hits,
            pytest.raises(DbError) as exc,
        ):
            item.pin(info.id)
        assert not isinstance(exc.value, DbContention)
        assert hits[0] == 1

    def test_a_trim_reads_one_head_per_old_pinned_version(
        self, actor: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        if BACKEND != "dynamodb":
            pytest.skip("DynamoDB call counts")
        item = _v(actor).property("p")
        for i in range(3):
            item.take(i, pinned=True)
        item.take("a")
        item.take("b")
        counts = count_dynamodb_operations(monkeypatch)
        item.take("c", max_versions=2)
        without = dict(counts)
        assert without.get("GetItem", 0) >= 3
        # Each old pinned version is one more point read: three pins, so
        # three GetItems beyond the unpinned case (measured below).
        item2 = _v(actor).property("q")
        item2.take("a")
        item2.take("b")
        counts.clear()
        item2.take("c", max_versions=2)
        assert without["GetItem"] - counts["GetItem"] == 3

    def test_remove_and_remove_all_remove_a_pinned_version(self, actor: Any) -> None:
        item = _v(actor).property("p")
        a = item.take(1, pinned=True)
        item.take(2, pinned=True)
        item.remove(a.id)
        assert len(item.all()) == 1
        assert item.remove_all() == 1
        assert item.all() == []

    def test_pin_racing_a_remove_raises_version_not_found(
        self, config: Any, actor: Any
    ) -> None:
        item = _v(actor).property("p")
        info = item.take(1)
        cls = type(get_property(config))
        real = cls.set_if_value_equals

        def removed_first(self: Any, *a: Any, **k: Any) -> Any:
            if "/h/" in str(k.get("name")):
                VersionStore(aid(actor), config).property("p").remove(info.id)
            return real(self, *a, **k)

        with (
            patch.object(cls, "set_if_value_equals", removed_first),
            pytest.raises(VersionNotFound),
        ):
            item.pin(info.id)
        assert item.all() == []

    def test_a_pin_survives_a_marker_repair(self, config: Any, actor: Any) -> None:
        item = _v(actor).property("p")
        a = item.take(1, pinned=True)
        b = item.take(2)
        get_property(config).set(
            actor_id=aid(actor) + "$ver",
            name="vn/p/p",
            value='{"item":["p"],"newest":null}',
        )
        assert [(v.id, v.pinned) for v in item.all()] == [(b.id, False), (a.id, True)]
        assert _v(actor).properties()[0].newest.id == b.id


# --- Reading ------------------------------------------------------------------


class TestRead:
    def test_all_is_newest_first_and_reads_no_body_row(
        self, config: Any, actor: Any
    ) -> None:
        """AC-17"""
        item = _v(actor).property("p")
        a = item.take("x" * 6000)
        b = item.take("small", metadata={"m": 1})
        cls = type(get_property(config))
        real = cls.get_range
        bounds: list[str] = []

        def recording(self: Any, *args: Any, **k: Any) -> Any:
            bounds.append(str(k.get("lower")))
            return real(self, *args, **k)

        with patch.object(cls, "get_range", recording):
            listed = item.all()
        assert [v.id for v in listed] == [b.id, a.id]
        assert listed[0].metadata == {"m": 1}
        assert listed[0].position is None and listed[0].list_name is None
        assert bounds and not any("/c/" in b for b in bounds)

    def test_get_by_id_and_by_negative_index(self, actor: Any) -> None:
        """AC-18"""
        item = _v(actor).property("p")
        a, b = item.take("a"), item.take("b")
        assert item.get(a.id).content == "a"
        assert item.get(-1).content == "b" and item.get(-1).id == b.id
        assert item.get(-2).id == a.id

    def test_get_rejects_zero_positive_and_bool_refs(self, actor: Any) -> None:
        """AC-18"""
        item = _v(actor).property("p")
        item.take("a")
        for ref in (0, 1, True, False, "bad-id"):
            with pytest.raises(ValueError):
                item.get(ref)

    def test_iter_returns_every_version_one_content_at_a_time(self, actor: Any) -> None:
        """AC-19"""
        item = _v(actor).property("p")
        for value in ("a", {"b": 1}, "x" * 6000):
            item.take(value)
        assert [v.content for v in item] == ["x" * 6000, {"b": 1}, "a"]

    def test_an_unknown_id_is_refused(self, actor: Any) -> None:
        """AC-20"""
        item = _v(actor).property("p")
        item.take("a")
        with pytest.raises(VersionNotFound):
            item.get("1796083200000-0000000000000001")
        assert len(item.all()) == 1

    def test_an_index_past_the_history_is_refused(self, actor: Any) -> None:
        """AC-21"""
        item = _v(actor).property("p")
        item.take("a")
        with pytest.raises(VersionNotFound):
            item.get(-2)

    def test_an_item_without_versions_lists_empty(self, actor: Any) -> None:
        """AC-22"""
        item = _v(actor).property("p")
        assert item.all() == []
        assert list(item) == []
        with pytest.raises(VersionNotFound):
            item.get(-1)

    def test_all_reports_content_bytes(self, actor: Any) -> None:
        """AC-53"""
        item = _v(actor).property("p")
        item.take("é")
        item.take({"a": 1})
        assert [v.bytes for v in item.all()] == [7, 4]

    def test_a_large_version_reads_back_intact(self, actor: Any) -> None:
        """AC-49: two body rows on both backends, a non-ASCII boundary."""
        item = _v(actor).property("p")
        value = "x" * 300_000 + "é" * 40_000
        info = item.take(value)
        assert info.bytes == 380_002
        assert item.get(info.id).content == value
        if BACKEND == "postgresql":
            big = "y" * (2 * 1024 * 1024 - 2)
            info = item.take(big)
            assert item.get(info.id).content == big

    def test_a_version_over_max_bytes_is_refused(self) -> None:
        """AC-49"""
        config = versions_config(max_bytes=1000)
        actor = new_actor(config)
        try:
            item = _v(actor).property("p")
            item.take("x" * 998)
            with pytest.raises(VersionTooLarge):
                item.take("x" * 999)
            assert len(item.all()) == 1
        finally:
            VersionStore(aid(actor), config).purge()
            actor.delete()

    def test_content_needing_too_many_body_rows_is_too_large(self, actor: Any) -> None:
        """Iteration 21: the split's ValueError is a VersionTooLarge."""
        el = _v(actor).list_element("k")
        with patch.object(
            versions_module, "split_parts", side_effect=ValueError("too many")
        ):
            with pytest.raises(VersionTooLarge):
                el.take("x" * 5000)
        assert el.all() == []

    def test_content_the_row_cannot_hold_is_refused_at_take(
        self, config: Any, actor: Any
    ) -> None:
        """AC-60"""
        cap = getattr(type(get_property(config)), "MAX_ROW_BYTES", None)
        value = "x" * 409_000
        if not isinstance(cap, int):
            info = _v(actor).property("p").take(value)
            assert _v(actor).property("p").get(info.id).content == value
            return
        with pytest.raises(VersionTooLarge):
            _v(actor).property("p").take(value)
        with pytest.raises(VersionTooLarge):
            _v(actor).attribute(BUCKET, "a").take(value)
        assert _v(actor).property("p").all() == []

    def test_key_and_metadata_bounds(self, actor: Any) -> None:
        """AC-50"""
        v = _v(actor)
        for bad in ("k" * 513, "a\x00b", "a\x85b", ""):
            with pytest.raises(ValueError):
                v.property(bad)
        item = v.property("p")
        for meta in ([1], "text", {"m": "x" * 4100}, {"s": {1, 2}}):
            with pytest.raises(ValueError):
                item.take("x", metadata=meta)  # type: ignore[arg-type]
        assert item.all() == []

    def test_a_long_non_ascii_key_works(self, actor: Any) -> None:
        """AC-50"""
        name = "ø" * 512
        item = _v(actor).property(name)
        info = item.take("v")
        assert item.get(info.id).content == "v"
        assert [i.name for i in _v(actor).properties()] == [name]

    def test_empty_none_and_list_prefixed_names_are_refused(self, actor: Any) -> None:
        v = _v(actor)
        for bad in ("", None, "list:things", 5):
            with pytest.raises(ValueError):
                v.property(bad)  # type: ignore[arg-type]

    def test_names_with_slash_percent_and_tilde_do_not_collide(
        self, actor: Any
    ) -> None:
        import hashlib

        v = _v(actor)
        long_name = "n" * 300
        digest_name = "~" + hashlib.sha256(long_name.encode()).hexdigest()
        names = ["a/b", "a%2Fb", "x", "x/y", long_name, digest_name]
        for name in names:
            v.property(name).take(name)
        for name in names:
            assert [x.content for x in v.property(name)] == [name]
        assert sorted(i.name for i in v.properties()) == sorted(names)

    def test_a_get_racing_a_remove_raises_version_not_found(
        self, config: Any, actor: Any
    ) -> None:
        item = _v(actor).property("p")
        info = item.take("x" * 6000)
        cls = type(get_property(config))
        real = cls.get_range

        def removed_between(self: Any, *a: Any, **k: Any) -> Any:
            if "/c/" in str(k.get("lower")):
                VersionStore(aid(actor), config).property("p").remove(info.id)
            return real(self, *a, **k)

        with (
            patch.object(cls, "get_range", removed_between),
            pytest.raises(VersionNotFound),
        ):
            item.get(info.id)


# --- Listings -----------------------------------------------------------------


class TestListings:
    def test_names_include_deleted_items(self, config: Any, actor: Any) -> None:
        """AC-45"""
        props = _props(actor)
        props["a"] = "1"
        props["b"] = "2"
        v = _v(actor)
        v.property("a").take()
        v.property("b").take()
        del props["a"]
        assert [i.name for i in v.properties()] == ["a", "b"]

    def test_names_carry_the_newest_version_and_read_no_version_row(
        self, config: Any, actor: Any
    ) -> None:
        """AC-69"""
        v = _v(actor)
        v.property("note-1").take("a")
        newest = v.property("note-1").take("b", metadata={"n": 2})
        v.property("other").take("c")
        cls = type(get_property(config))
        real_range, real_get = cls.get_range, cls.get
        lowers: list[str] = []

        def ranges(self: Any, *a: Any, **k: Any) -> Any:
            lowers.append(str(k.get("lower")))
            return real_range(self, *a, **k)

        def gets(self: Any, *a: Any, **k: Any) -> Any:
            lowers.append("GET " + str(k.get("name")))
            return real_get(self, *a, **k)

        with patch.object(cls, "get_range", ranges), patch.object(cls, "get", gets):
            listed = v.properties(prefix="note")
        assert [(i.name, i.newest.id, i.newest.metadata) for i in listed] == [
            ("note-1", newest.id, {"n": 2})
        ]
        assert listed[0].newest.timestamp == newest.timestamp
        assert lowers and all(low.startswith("vn/") for low in lowers)

    def test_buckets_with_versions_are_listed(self, config: Any, actor: Any) -> None:
        """AC-69"""
        v = _v(actor)
        _attrs(config, actor).set_attr("a", "x")
        Attributes(actor_id=aid(actor), bucket="other", config=config).set_attr(
            "b", "y"
        )
        v.attribute(BUCKET, "a").take()
        v.attribute("other", "b").take()
        assert v.buckets() == [BUCKET, "other"]
        assert [i.name for i in v.attributes(BUCKET)] == ["a"]

    def test_a_take_racing_remove_all_stays_listed(
        self, config: Any, actor: Any
    ) -> None:
        """AC-74"""
        item = _v(actor).property("p")
        item.take("a")
        cls = type(get_property(config))
        real = cls.batch_delete
        late: list[Any] = []

        def take_between(self: Any, *a: Any, **k: Any) -> Any:
            out = real(self, *a, **k)
            if not late:
                late.append(VersionStore(aid(actor), config).property("p").take("late"))
            return out

        with patch.object(cls, "batch_delete", take_between):
            item.remove_all()
        assert [i.id for i in item.all()] == [late[0].id]
        assert [i.newest.id for i in _v(actor).properties()] == [late[0].id]

    def test_concurrent_takes_leave_the_newest_in_the_listing(
        self, config: Any, actor: Any
    ) -> None:
        """AC-74"""
        item = _v(actor).property("p")
        real = versions_module._History._advance_marker
        second: list[Any] = []

        started: list[bool] = []

        def overtaken(self: Any, *a: Any, **k: Any) -> None:
            if not started:
                started.append(True)
                second.append(VersionStore(aid(actor), config).property("p").take("b"))
            real(self, *a, **k)

        with patch.object(versions_module._History, "_advance_marker", overtaken):
            first = item.take("a")
        assert first.id < second[0].id
        assert _v(actor).properties()[0].newest.id == second[0].id

    def test_removing_the_only_version_unlists_the_item(self, actor: Any) -> None:
        """AC-74"""
        v = _v(actor)
        info = v.property("p").take("a")
        v.property("q").take("b")
        v.property("p").remove(info.id)
        assert [i.name for i in v.properties()] == ["q"]


# --- Removal ------------------------------------------------------------------


class TestRemove:
    def test_remove_one_closes_the_gap(self, actor: Any) -> None:
        """AC-35"""
        item = _v(actor).property("p")
        a, b, c = item.take("a"), item.take("b"), item.take("c")
        item.remove(b.id)
        assert [v.id for v in item.all()] == [c.id, a.id]
        assert item.get(-2).id == a.id

    def test_remove_all_leaves_the_value(self, config: Any, actor: Any) -> None:
        """AC-36"""
        _props(actor)["p"] = "value"
        item = _v(actor).property("p")
        item.take()
        item.take("x" * 6000)
        assert item.remove_all() == 2
        assert item.all() == []
        assert stored(config, aid(actor), "p") == "value"
        assert _ver_rows(config, actor) == {}

    def test_remove_by_negative_index_is_refused(self, actor: Any) -> None:
        """AC-56"""
        item = _v(actor).property("p")
        item.take("a")
        with pytest.raises(ValueError):
            item.remove(-1)  # type: ignore[arg-type]
        assert len(item.all()) == 1

    def test_remove_of_an_unknown_id_raises_version_not_found(self, actor: Any) -> None:
        """AC-56"""
        item = _v(actor).property("p")
        item.take("a")
        with pytest.raises(VersionNotFound):
            item.remove("1796083200000-0000000000000001")
        assert len(item.all()) == 1

    def test_orphan_bodies_are_invisible_and_removed_by_remove_all(
        self, config: Any, actor: Any
    ) -> None:
        item = _v(actor).property("p")
        with (
            property_fault(
                config,
                "create_if_not_exists",
                lambda *a, **k: "/h/" in str(k.get("name")),
            ),
            pytest.raises(DbError),
        ):
            item.take("x" * 6000)
        assert any("/c/" in n for n in _ver_rows(config, actor))
        assert item.all() == []
        # Within the grace an orphan may be a take in flight: kept.
        item.remove_all()
        assert any("/c/" in n for n in _ver_rows(config, actor))
        with patch.object(versions_module, "ORPHAN_BODY_GRACE_SECONDS", -1):
            item.remove_all()
        assert _ver_rows(config, actor) == {}

    def test_a_removal_whose_marker_write_keeps_losing_is_logged_and_repaired(
        self, config: Any, actor: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        item = _v(actor).property("p")
        a = item.take("a")
        b = item.take("b")
        cls = type(get_property(config))
        with (
            patch.object(cls, "set_if_value_equals", lambda *_a, **_k: False),
            caplog.at_level(logging.WARNING, logger="actingweb.versions"),
        ):
            item.remove(b.id)
        assert "VERSION_MARKER_CONTENTION" in caplog.text
        assert _v(actor).properties()[0].newest.id == b.id  # lags
        assert [v.id for v in item.all()] == [a.id]
        assert _v(actor).properties()[0].newest.id == a.id  # repaired


# --- Contention ---------------------------------------------------------------


class TestContention:
    def test_a_marker_advance_that_keeps_losing_is_logged_and_repaired(
        self, config: Any, actor: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        """AC-90"""
        item = _v(actor).property("p")
        first = item.take("a")
        cls = type(get_property(config))
        with (
            patch.object(cls, "set_if_value_equals", lambda *_a, **_k: False),
            caplog.at_level(logging.WARNING, logger="actingweb.versions"),
        ):
            info = item.take("b")
        assert "VERSION_MARKER_CONTENTION" in caplog.text
        assert _v(actor).properties()[0].newest.id == first.id
        assert [v.id for v in item.all()] == [info.id, first.id]
        assert _v(actor).properties()[0].newest.id == info.id

    def test_a_lost_compare_pauses_before_the_next_try(
        self, config: Any, actor: Any
    ) -> None:
        """AC-90"""
        item = _v(actor).property("p")
        item.take("a")
        pauses: list[float] = []
        cls = type(get_property(config))
        with (
            patch.object(cls, "set_if_value_equals", lambda *_a, **_k: False),
            patch.object(versions_module.time, "sleep", pauses.append),
        ):
            item.take("b")
        assert len(pauses) == 4
        assert all(0 < p <= 0.025 for p in pauses)


# --- Digest and timestamp -----------------------------------------------------


class TestDigestAndTimestamp:
    def test_all_reports_the_canonical_digest_and_reads_no_body_row(
        self, actor: Any
    ) -> None:
        """AC-82"""
        item = _v(actor).property("p")
        item.take({"b": 1, "a": [1, "é"]})
        assert item.all()[0].digest == content_digest({"a": [1, "é"], "b": 1})

    def test_key_order_does_not_change_the_digest(self, actor: Any) -> None:
        """AC-82"""
        item = _v(actor).property("p")
        a = item.take({"x": 1, "y": 2})
        b = item.take({"y": 2, "x": 1})
        assert item.get(a.id).digest == item.get(b.id).digest
        assert content_digest(1) != content_digest(1.0)
        assert content_digest("1") != content_digest(1)

    def test_content_digest_matches_a_stored_version(self, actor: Any) -> None:
        """AC-82: a property's default take included."""
        _props(actor)["p"] = {"k": [1, 2]}
        item = _v(actor).property("p")
        info = item.take()
        assert info.digest == content_digest('{"k": [1, 2]}')
        assert info.digest == content_digest(item.get(info.id).content)

    def test_the_digest_of_spanned_content_is_in_the_head(self, actor: Any) -> None:
        item = _v(actor).property("p")
        item.take("z" * 6000)
        assert item.all()[0].digest == content_digest("z" * 6000)

    def test_a_take_can_carry_its_timestamp_and_is_still_newest(
        self, actor: Any
    ) -> None:
        """AC-83"""
        item = _v(actor).property("p")
        item.take("now")
        then = datetime(2020, 5, 6, 7, 8, 9, 123456, tzinfo=UTC)
        info = item.take("then", timestamp=then)
        assert item.get(-1).id == info.id
        assert info.timestamp == then.replace(microsecond=123000)
        local = datetime(2020, 5, 6, 9, 8, 9, tzinfo=UTC).astimezone(
            __import__("datetime").timezone(timedelta(hours=2))
        )
        other = item.take("tz", timestamp=local)
        assert other.timestamp.tzinfo == UTC
        assert other.timestamp == local

    def test_a_naive_or_non_datetime_timestamp_is_refused(self, actor: Any) -> None:
        """AC-83"""
        item = _v(actor).property("p")
        for bad in (datetime(2020, 1, 1), "2020-01-01T00:00:00Z", 1_600_000_000):
            with pytest.raises(ValueError):
                item.take("x", timestamp=bad)  # type: ignore[arg-type]
        assert item.all() == []

    def test_an_import_oldest_first_lists_in_timestamp_order(self, actor: Any) -> None:
        item = _v(actor).property("p")
        days = [datetime(2020, 1, d, tzinfo=UTC) for d in (1, 2, 3)]
        for day in days:
            item.take(day.isoformat(), timestamp=day, metadata={"author": "a"})
        assert [v.timestamp for v in item.all()] == days[::-1]

    def test_a_later_take_with_an_earlier_timestamp_is_still_minus_one(
        self, actor: Any
    ) -> None:
        item = _v(actor).property("p")
        item.take("new")
        info = item.take("old", timestamp=datetime(1999, 1, 1, tzinfo=UTC))
        assert item.get(-1).id == info.id


# --- Writing back -------------------------------------------------------------


class TestWriteBack:
    def test_a_property_default_take_written_back_stores_the_same_string(
        self, config: Any, actor: Any
    ) -> None:
        """AC-76 (control: the hook and diff of a write fire)"""
        hooks = HookRegistry()
        seen: list[Any] = []
        hooks.register_property_hook(
            "p", lambda _a, op, value, _p: seen.append((op, value)) or value
        )
        actor.config._hooks = hooks
        subscribe(config, actor)
        props = _props(actor)
        props["p"] = {"k": 1}
        raw = stored(config, aid(actor), "p")
        info = _v(actor).property("p").take()
        props["p"] = "changed"
        props["p"] = _v(actor).property("p").get(info.id).content
        assert stored(config, aid(actor), "p") == raw
        assert seen[-1] == ("put", raw)
        assert len(diff_blobs(config, actor)) == 3

    def test_a_written_back_default_take_registers_the_stored_string(
        self, config: Any, actor: Any
    ) -> None:
        subscribe(config, actor)
        props = _props(actor)
        props["p"] = {"k": 1}
        content = _v(actor).property("p").take()
        version = _v(actor).property("p").get(content.id)
        props["p"] = version.content
        props["p"] = __import__("json").loads(version.content)
        blobs = [b for _s, b in diff_blobs(config, actor)]
        assert blobs == [{"p": {"k": 1}}, {"p": '{"k": 1}'}, {"p": {"k": 1}}]

    def test_an_attribute_version_written_back_equals_the_data_taken(
        self, config: Any, actor: Any
    ) -> None:
        """AC-76"""
        attrs = _attrs(config, actor)
        attrs.set_attr("a", {"x": [1, 2]})
        info = _v(actor).attribute(BUCKET, "a").take()
        attrs.set_attr("a", "other")
        attrs.set_attr("a", _v(actor).attribute(BUCKET, "a").get(info.id).content)
        row = get_attribute(config).get_attr(
            actor_id=aid(actor), bucket=BUCKET, name="a"
        )
        assert row is not None and row["data"] == {"x": [1, 2]}

    def test_a_deleted_item_is_written_back(self, config: Any, actor: Any) -> None:
        """AC-76"""
        props = _props(actor)
        props["p"] = "v"
        p = _v(actor).property("p").take()
        del props["p"]
        props["p"] = _v(actor).property("p").get(p.id).content
        assert stored(config, aid(actor), "p") == "v"
        attrs = _attrs(config, actor)
        attrs.set_attr("a", {"d": 1})
        a = _v(actor).attribute(BUCKET, "a").take()
        attrs.delete_attr("a")
        attrs.set_attr("a", _v(actor).attribute(BUCKET, "a").get(a.id).content)
        row = get_attribute(config).get_attr(
            actor_id=aid(actor), bucket=BUCKET, name="a"
        )
        assert row is not None and row["data"] == {"d": 1}

    def test_an_attribute_written_back_carries_no_ttl(
        self, config: Any, actor: Any
    ) -> None:
        attrs = _attrs(config, actor)
        attrs.set_attr("a", "v", ttl_seconds=3600)
        info = _v(actor).attribute(BUCKET, "a").take()
        assert set(_v(actor).attribute(BUCKET, "a").get(info.id).__dict__) >= {
            "content"
        }
        attrs.delete_attr("a")
        attrs.set_attr("a", _v(actor).attribute(BUCKET, "a").get(info.id).content)
        row = get_attribute(config).get_attr(
            actor_id=aid(actor), bucket=BUCKET, name="a"
        )
        assert row is not None and not row.get("ttl_timestamp")

    def test_a_write_back_onto_a_name_a_list_took_raises_list_name_taken(
        self, actor: Any
    ) -> None:
        props = _props(actor)
        props["n"] = "v"
        info = _v(actor).property("n").take()
        del props["n"]
        ActorInterface(actor).property_lists.n.append("x")
        with pytest.raises(ListNameTakenError):
            props["n"] = _v(actor).property("n").get(info.id).content

    def test_an_attribute_take_then_conditional_update_loses_no_value(
        self, config: Any, actor: Any
    ) -> None:
        attrs = _attrs(config, actor)
        attrs.set_attr("a", {"v": 1})
        read = attrs.get_attr("a")
        assert read is not None
        info = _v(actor).attribute(BUCKET, "a").take(read["data"])
        _attrs(config, actor).set_attr("a", {"v": 2})  # a second writer
        assert (
            attrs.conditional_update_attr(
                "a", old_data=read["data"], new_data={"v": 3}, strict=True
            )
            is False
        )
        _v(actor).attribute(BUCKET, "a").remove(info.id)
        row = get_attribute(config).get_attr(
            actor_id=aid(actor), bucket=BUCKET, name="a"
        )
        assert row is not None and row["data"] == {"v": 2}

    def test_a_store_fault_in_the_strict_attribute_write_back_raises_and_keeps_the_version(
        self, config: Any, actor: Any
    ) -> None:
        from tests._adoption_helpers import seam_fault

        attrs = _attrs(config, actor)
        attrs.set_attr("a", {"v": 1})
        info = _v(actor).attribute(BUCKET, "a").take()
        with seam_fault(config, "attribute", "Attribute", "update"):
            with pytest.raises(DbError):
                _attrs(config, actor).conditional_update_attr(
                    "a", old_data={"v": 1}, new_data={"v": 9}, strict=True
                )
            # Control: without strict the same fault answers False.
            assert (
                _attrs(config, actor).conditional_update_attr(
                    "a", old_data={"v": 1}, new_data={"v": 9}
                )
                is False
            )
        assert [v.id for v in _v(actor).attribute(BUCKET, "a").all()] == [info.id]

    def test_a_deleted_attribute_is_written_back_with_create_attr_if_absent(
        self, config: Any, actor: Any
    ) -> None:
        attrs = _attrs(config, actor)
        attrs.set_attr("a", {"v": 1})
        info = _v(actor).attribute(BUCKET, "a").take()
        attrs.delete_attr("a")
        content = _v(actor).attribute(BUCKET, "a").get(info.id).content
        assert _attrs(config, actor).create_attr_if_absent("a", content) is True
        assert _attrs(config, actor).create_attr_if_absent("a", {"v": 2}) is False

    def test_a_property_take_then_replace_if_equal_loses_no_value(
        self, config: Any, actor: Any
    ) -> None:
        props = _props(actor)
        props["p"] = "one"
        read = props["p"]
        info = _v(actor).property("p").take(read)
        CoreStore(actor_id=aid(actor), config=config)["p"] = "two"
        assert props.replace_if_equal("p", read, "three") is False
        _v(actor).property("p").remove(info.id)
        assert stored(config, aid(actor), "p") == "two"
        assert _v(actor).property("p").all() == []

    def test_a_deleted_property_is_written_back_with_set_if_absent(
        self, config: Any, actor: Any
    ) -> None:
        props = _props(actor)
        props["p"] = "v"
        info = _v(actor).property("p").take()
        del props["p"]
        assert props.set_if_absent("p", _v(actor).property("p").get(info.id).content)
        assert stored(config, aid(actor), "p") == "v"


# --- Hooks --------------------------------------------------------------------


class TestHooks:
    def test_a_take_inside_a_put_hook_holds_the_replaced_value(
        self, config: Any, actor: Any
    ) -> None:
        """AC-86: through ``properties[name] = v`` and ``replace_if_equal``."""
        hooks = HookRegistry()

        def version_first(actor_view: Any, op: str, value: Any, path: list[str]) -> Any:
            if op == "put" and stored(config, actor_view.id, path[0]) is not None:
                VersionStore(actor_view.id, config).property(path[0]).take()
            return value

        hooks.register_property_hook("p", version_first)
        actor.config._hooks = hooks
        props = _props(actor)
        props["p"] = "first"
        props["p"] = "second"
        assert props.replace_if_equal("p", "second", "third") is True
        assert [v.content for v in _v(actor).property("p")] == ["second", "first"]

    def test_a_python_delete_runs_no_hook(self, actor: Any) -> None:
        hooks = HookRegistry()
        ops: list[str] = []
        hooks.register_property_hook("*", lambda _a, op, v, _p: ops.append(op) or v)
        actor.config._hooks = hooks
        props = _props(actor)
        props["p"] = "x"
        ops.clear()
        del props["p"]
        assert ops == []

    def test_version_calls_fire_no_hook_and_register_no_diff_here(
        self, config: Any, actor: Any
    ) -> None:
        hooks = HookRegistry()
        ops: list[str] = []
        hooks.register_property_hook("*", lambda _a, op, v, _p: ops.append(op) or v)
        actor.config._hooks = hooks
        subscribe(config, actor)
        _props(actor)["p"] = "x"
        before = (list(ops), diff_blobs(config, actor))
        item = _v(actor).property("p")
        info = item.take()
        item.all()
        item.get(info.id)
        item.pin(info.id)
        item.remove(info.id)
        assert (ops, diff_blobs(config, actor)) == before


# --- Cost ---------------------------------------------------------------------


def test_a_take_reads_the_floor_once(config: Any, actor: Any) -> None:
    """AC-69 (thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md),
    both backends: one read of the floor row per take, also when the mint
    loop goes round again."""
    cls = type(get_property(config))
    real_get = cls.get
    real_create = cls.create_if_not_exists
    floor_reads: list[int] = []
    lost: list[int] = []

    def counting_get(self: Any, *a: Any, **k: Any) -> Any:
        if k.get("name") == "v/f/floor":
            floor_reads.append(1)
        return real_get(self, *a, **k)

    def lose_first_head(self: Any, *a: Any, **k: Any) -> Any:
        if "/h/" in str(k.get("name")) and not lost:
            lost.append(1)
            return False
        return real_create(self, *a, **k)

    store = VersionStore(aid(actor), config)
    with patch.object(cls, "get", counting_get):
        store.property("p").take("a")
        assert floor_reads == [1]
        floor_reads.clear()
        with patch.object(cls, "create_if_not_exists", lose_first_head):
            store.property("p").take("b")
    assert lost == [1] and floor_reads == [1]
    assert [v.content for v in store.property("p")] == ["b", "a"]


@dynamodb_only
class TestCost:
    def test_take_cost_per_kind(
        self, config: Any, actor: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The store calls of a store's first take and of a later one."""
        _props(actor)["p"] = "v"
        _attrs(config, actor).set_attr("a", "v")
        counts = count_dynamodb_operations(monkeypatch)
        store = VersionStore(aid(actor), config)
        store.property("p").take()
        first = dict(counts)
        counts.clear()
        store.property("p").take()
        later = dict(counts)
        counts.clear()
        store.attribute(BUCKET, "a").take()
        attribute_later = dict(counts)
        counts.clear()
        store.property("p").take("passed")
        passed = dict(counts)
        counts.clear()
        store.list_element("k").take("v")
        element = dict(counts)
        # 4.2: each take reads the actor's floor row once (AC-69).
        assert first == {"GetItem": 4, "PutItem": 2, "Query": 1, "UpdateItem": 1}
        assert later == {"GetItem": 3, "PutItem": 2, "Query": 1, "UpdateItem": 1}
        assert attribute_later == later
        # Passed content skips the value read; an element take reads the
        # marker once more instead (the pending-rename check).
        assert passed == {"GetItem": 2, "PutItem": 2, "Query": 1, "UpdateItem": 1}
        assert element == later

    def test_take_cost_under_a_configured_limit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AC-5 (thoughts/plans/2026-12-07-4-1-0rc2-fixes.md): with a limit
        configured and the item below it, a later take makes the calls of a
        take with no limit."""
        config = versions_config(max_versions=5)
        actor = new_actor(config)
        try:
            store = VersionStore(aid(actor), config)
            store.property("p").take("one")
            store.attribute(BUCKET, "a").take("one")
            store.list_element("k").take("one")
            counts = count_dynamodb_operations(monkeypatch)
            _props(actor)["p"] = "v"
            counts.clear()
            store.property("p").take()
            prop = dict(counts)
            _attrs(config, actor).set_attr("a", "v")
            counts.clear()
            store.attribute(BUCKET, "a").take()
            attribute = dict(counts)
            counts.clear()
            store.list_element("k").take("v")
            element = dict(counts)
            expected = {"GetItem": 3, "PutItem": 2, "Query": 1, "UpdateItem": 1}
            assert prop == expected
            assert attribute == expected
            assert element == expected
        finally:
            VersionStore(aid(actor), config).purge()
            actor.delete()

    def test_take_cost_at_the_limit(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """AC-19: a take at its limit that trims one inline version makes
        the store calls rc1 makes for it (counted on rc1)."""
        config = versions_config(max_versions=2)
        actor = new_actor(config)
        try:
            item = VersionStore(aid(actor), config).property("p")
            item.take("one")
            item.take("two")
            counts = count_dynamodb_operations(monkeypatch)
            item.take("three")
            at_limit = dict(counts)
            assert [v.content for v in item] == ["three", "two"]
            assert at_limit == AT_LIMIT_COST
        finally:
            VersionStore(aid(actor), config).purge()
            actor.delete()

    def test_a_limited_take_reads_no_body_row(
        self, config: Any, actor: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        item = _v(actor).property("p")
        item.take("x" * 6000)
        item.take("x" * 6000)
        with record_partitions(config):
            cls = type(get_property(config))
            real = cls.get_range
            lowers: list[str] = []

            def rec(self: Any, *a: Any, **k: Any) -> Any:
                lowers.append(str(k.get("lower")))
                return real(self, *a, **k)

            with patch.object(cls, "get_range", rec):
                item.take("y", max_versions=1)
        assert lowers and not any("/c/" in low for low in lowers)
        assert [v.content for v in item] == ["y"]


def _record_head_reads(config: Any) -> tuple[Any, list[str], list[int]]:
    """Patch the backend class: the ``lower`` of every full range read, and
    the ``limit`` of every page read."""
    cls = type(get_property(config))
    real_range = cls.get_range
    real_page = cls.get_range_page
    lowers: list[str] = []
    limits: list[int] = []

    def rng(self: Any, *a: Any, **k: Any) -> Any:
        lowers.append(str(k.get("lower")))
        return real_range(self, *a, **k)

    def page(self: Any, *a: Any, **k: Any) -> Any:
        limits.append(int(k["limit"]))
        return real_page(self, *a, **k)

    patcher = patch.multiple(cls, get_range=rng, get_range_page=page)
    return patcher, lowers, limits


def _plant_head(config: Any, actor: Any, version_id: str, raw: str) -> None:
    """A head row the store did not write (a malformed one)."""
    get_property(config).set(
        actor_id=versions_module.ver_partition(aid(actor)),
        name=versions_module.head_name("p/p", version_id),
        value=raw,
    )


class TestLimitedTake:
    """A take under a version limit, on both backends
    (thoughts/plans/2026-12-07-4-1-0rc2-fixes.md)."""

    def test_a_take_over_the_limit_trims_in_the_same_call(self) -> None:
        """AC-6"""
        config = versions_config(max_versions=2)
        actor = new_actor(config)
        try:
            item = VersionStore(aid(actor), config).property("p")
            item.take("one")
            item.take("two")
            info = item.take("three")
            assert [v.content for v in item] == ["three", "two"]
            assert item.all()[0].id == info.id
            old = item.take("old", timestamp=datetime(2000, 1, 1, tzinfo=UTC))
            assert [v.id for v in item.all()][0] == old.id
            assert len(item.all()) == 2
        finally:
            VersionStore(aid(actor), config).purge()
            actor.delete()

    @pytest.mark.parametrize("max_versions", [None, 5])
    def test_a_limited_take_mints_above_a_planted_head(
        self, max_versions: int | None
    ) -> None:
        """AC-7: a well-formed id above the clock, its value unreadable; the
        take's id sorts above it with and without a limit."""
        config = versions_config(max_versions=max_versions)
        actor = new_actor(config)
        try:
            item = VersionStore(aid(actor), config).property("p")
            item.take("one")
            planted = "9999999999990-ffffffffffffffff"
            _plant_head(config, actor, planted, "garbage")
            info = item.take("two")
            assert info.id > planted
            assert item.get(-1).id == info.id
        finally:
            VersionStore(aid(actor), config).purge()
            actor.delete()


class TestBoundedListing:
    """The bounded read plan, AC-30 to AC-37."""

    def _five(self, actor: Any) -> tuple[Any, list[str]]:
        item = _v(actor).property("p")
        ids = [item.take(str(i)).id for i in range(5)]
        return item, ids

    def test_a_limited_listing_is_the_newest_n(self, actor: Any) -> None:
        """AC-30"""
        item, ids = self._five(actor)
        assert [v.id for v in item.all(limit=2)] == [ids[4], ids[3]]
        assert [v.id for v in item.all(limit=10)] == list(reversed(ids))

    def test_before_pages_older_versions(self, actor: Any) -> None:
        """AC-31; a short page is the end."""
        item, ids = self._five(actor)
        page = item.all(limit=2, before=ids[3])
        assert [v.id for v in page] == [ids[2], ids[1]]
        last = item.all(limit=2, before=ids[1])
        assert [v.id for v in last] == [ids[0]]
        assert item.all(limit=2, before=ids[0]) == []

    def test_before_a_removed_version(self, actor: Any) -> None:
        """AC-31"""
        item, ids = self._five(actor)
        item.remove(ids[2])
        assert [v.id for v in item.all(limit=2, before=ids[2])] == [ids[1], ids[0]]

    def test_all_without_arguments_is_unchanged(self, actor: Any) -> None:
        """AC-32"""
        item, ids = self._five(actor)
        assert [v.id for v in item.all()] == list(reversed(ids))

    def test_get_minus_x_reads_x_heads(self, config: Any, actor: Any) -> None:
        """AC-33: no full read of the heads; one page of x."""
        item, ids = self._five(actor)
        patcher, lowers, limits = _record_head_reads(config)
        with patcher:
            assert item.get(-2).id == ids[3]
            assert item.all(limit=3)[0].id == ids[4]
        assert not any("/h/" in low for low in lowers), lowers
        assert limits[:1] == [2]
        assert 3 in limits

    def test_a_limited_listing_repairs_a_lagging_marker(
        self, config: Any, actor: Any
    ) -> None:
        """AC-34: repaired without reading every head."""
        item, ids = self._five(actor)
        cls = type(get_property(config))
        with patch.object(cls, "set_if_value_equals", lambda *_a, **_k: False):
            item.remove(ids[4])
        assert _v(actor).properties()[0].newest.id == ids[4]  # lags
        patcher, lowers, _limits = _record_head_reads(config)
        with patcher:
            assert [v.id for v in item.all(limit=1)] == [ids[3]]
        assert not any("/h/" in low for low in lowers), lowers
        assert _v(actor).properties()[0].newest.id == ids[3]  # repaired

    def test_paging_past_the_end_keeps_the_marker(
        self, config: Any, actor: Any
    ) -> None:
        """AC-34: a listing with ``before`` never touches the marker."""
        item, ids = self._five(actor)
        cls = type(get_property(config))
        writes: list[str] = []
        for name in ("set_if_value_equals", "delete_if_value_equals", "set"):
            real = getattr(cls, name)

            def rec(self: Any, *a: Any, _real: Any = real, **k: Any) -> Any:
                writes.append(str(k.get("name")))
                return _real(self, *a, **k)

            patch.object(cls, name, rec).start()
        try:
            assert item.all(limit=3, before=ids[0]) == []
        finally:
            patch.stopall()
        assert writes == []
        assert _v(actor).properties()[0].newest.id == ids[4]

    @pytest.mark.parametrize(
        "limit,before",
        [(0, None), (1001, None), (True, None), (2.0, None), (5, "nope"), (None, "x")],
    )
    def test_bad_limit_or_before_is_refused(
        self, config: Any, actor: Any, limit: Any, before: Any
    ) -> None:
        """AC-35: before any read."""
        item, _ids = self._five(actor)
        patcher, lowers, limits = _record_head_reads(config)
        with patcher, pytest.raises(ValueError):
            item.all(limit=limit, before=before)
        assert lowers == [] and limits == []

    def test_a_malformed_newest_head_is_skipped(self, config: Any, actor: Any) -> None:
        """AC-36"""
        item, ids = self._five(actor)
        _plant_head(config, actor, "9999999999999-ffffffffffffffff", "garbage")
        assert [v.id for v in item.all(limit=1)] == [ids[4]]
        assert item.get(-1).id == ids[4]
        assert item.get(-2).id == ids[3]

    def test_a_run_of_malformed_heads_past_the_cap_hides_nothing(
        self, config: Any, actor: Any
    ) -> None:
        """Outside voice on Phase 1: a run of malformed newest heads longer
        than the pass cap neither shortens a listing nor lets the marker
        sync delete the marker."""
        item, ids = self._five(actor)
        for n in range(versions_module.HEAD_PAGE_PASSES + 5):
            _plant_head(config, actor, f"99999999{n:05d}-ffffffffffffffff", "bad")
        assert item.get(-1).id == ids[4]  # the pages grow past a bad run
        assert [v.id for v in item.all(limit=2)] == [ids[4], ids[3]]
        item._upkeep(*item._ready()[1:])  # pyright: ignore[reportPrivateUsage]
        assert _v(actor).properties()[0].newest.id == ids[4]

    def test_past_the_cap_the_read_stays_bounded_and_keeps_the_marker(
        self, config: Any, actor: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AC-38 (iteration 1): past the pass cap a bounded read raises
        VersionHeadsUnreadable instead of answering short, reads no
        further, and the marker sync deletes nothing."""
        item, ids = self._five(actor)
        monkeypatch.setattr(versions_module, "HEAD_PAGE_PASSES", 1)
        monkeypatch.setattr(versions_module, "HEAD_PAGE_GROW", 1)
        for n in range(5):
            _plant_head(config, actor, f"99999999{n:05d}-ffffffffffffffff", "bad")
        patcher, lowers, _limits = _record_head_reads(config)
        with patcher:
            with pytest.raises(versions_module.VersionHeadsUnreadable):
                item.all(limit=1)
            with pytest.raises(versions_module.VersionHeadsUnreadable):
                item.get(-1)
            item._upkeep(*item._ready()[1:])  # pyright: ignore[reportPrivateUsage]
        assert not any("/h/" in low for low in lowers)
        assert _v(actor).properties()[0].newest.id == ids[4]

    def test_minus_x_past_the_history_is_still_not_found(self, actor: Any) -> None:
        """AC-38: under the cap a -x past the history is VersionNotFound,
        not VersionHeadsUnreadable."""
        item, _ids = self._five(actor)
        with pytest.raises(versions_module.VersionNotFound):
            item.get(-6)

    def test_pinned_versions_are_listed(self, actor: Any) -> None:
        """AC-37"""
        item, ids = self._five(actor)
        item.pin(ids[3])
        assert [(v.id, v.pinned) for v in item.all(limit=2)] == [
            (ids[4], False),
            (ids[3], True),
        ]

    def test_before_from_another_history(self, actor: Any) -> None:
        """AC-37: an id is a position in take order."""
        item, ids = self._five(actor)
        other = _v(actor).property("q").take("z").id
        assert other > ids[4]
        assert [v.id for v in item.all(limit=2, before=other)] == [ids[4], ids[3]]

    @dynamodb_only
    def test_a_limited_listing_reads_n_heads(
        self, actor: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """AC-30: rows scanned are about N, not the history."""
        item = _v(actor).property("p")
        for i in range(60):
            item.take(str(i))
        counts = count_dynamodb_operations(monkeypatch)
        assert len(item.all(limit=5)) == 5
        assert counts.scanned <= 5


class TestOff:
    def test_version_calls_raise_when_off(self) -> None:
        config = versions_config(versioning=False)
        actor = new_actor(config)
        try:
            with pytest.raises(VersioningNotConfigured):
                _v(actor).property("p").take("x")
        finally:
            actor.delete()
