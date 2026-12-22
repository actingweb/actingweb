"""Concurrent version calls lose nothing a call reported as stored
(verification 2026-12-01 of thoughts/plans/2026-11-26-version-history-and-restore.md,
Issues 1 to 6; iterations log entries 1 to 6).

Each test interleaves a second call at the step the finding names. Runs on
the backend ``DATABASE_BACKEND`` selects.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

import actingweb.versions as versions_module
from actingweb.actor import Actor
from actingweb.db import get_property
from actingweb.db.exceptions import DbError
from actingweb.interface.actor_interface import ActorInterface
from actingweb.versions import (
    VersionKeyExists,
    VersionRenamePending,
    VersionStore,
    next_id_above,
)
from tests._adoption_helpers import aid, uuid_email
from tests._versions_helpers import new_actor, property_fault, versions_config

pytestmark = pytest.mark.integration
BIG = "x" * 6000 + "é" * 100


@pytest.fixture
def config() -> Any:
    return versions_config()


@pytest.fixture
def actor(config: Any) -> Iterator[Any]:
    actor = new_actor(config)
    yield actor
    VersionStore(aid(actor), config).purge()
    actor.delete()


def _store(config: Any, actor: Any) -> VersionStore:
    return VersionStore(aid(actor), config)


class TestIds:
    def test_ids_minted_below_the_newest_are_distinct(self) -> None:
        """Issue 1: two fresh ids that do not sort above the newest stored
        one give two different ids above it."""
        newest = "1796083200005-0000000000000005"
        a = next_id_above(newest, "1796083200001-aaaaaaaaaaaaaaaa")
        b = next_id_above(newest, "1796083200001-bbbbbbbbbbbbbbbb")
        assert a > newest and b > newest
        assert a != b

    def test_two_takes_that_read_one_newest_id_are_both_kept(
        self, config: Any, actor: Any
    ) -> None:
        """Issue 1: a second take reads the same newest id while the first
        is between that read and its head write; both versions stay."""
        item = _store(config, actor).property("p")
        item.take("first")
        cls = type(get_property(config))
        real = cls.get_last_in_range
        started: list[bool] = []
        second: list[Any] = []

        def overlapped(self: Any, *a: Any, **k: Any) -> Any:
            out = real(self, *a, **k)
            if not started:
                started.append(True)
                second.append(_store(config, actor).property("p").take(BIG))
            return out

        # A clock far behind, as on a host whose clock lags: both fresh ids
        # sort below the newest stored one (their random parts differ).
        lows = iter(
            ["0000000000001-00000000000000a1", "0000000000001-00000000000000b2"]
        )
        with (
            patch.object(cls, "get_last_in_range", overlapped),
            patch.object(versions_module, "new_gen", side_effect=lambda: next(lows)),
        ):
            mine = item.take("mine " + BIG)
        assert mine.id != second[0].id
        contents = sorted(v.content for v in item)
        assert contents == sorted(["first", BIG, "mine " + BIG])


def _after_first_head_read(
    config: Any, prefix: str, during: Any
) -> tuple[Any, list[Any]]:
    """Patch the backend's ``get_range``: after the first read of the head
    names under ``prefix`` returns, run ``during()`` once."""
    cls = type(get_property(config))
    real = cls.get_range
    ran: list[Any] = []

    def overlapped(self: Any, *a: Any, **k: Any) -> Any:
        out = real(self, *a, **k)
        if not ran and k.get("lower") == prefix:
            ran.append(None)
            ran[0] = during()
        return out

    return patch.object(cls, "get_range", overlapped), ran


def test_takes_overlapping_below_the_limit_are_trimmed_by_the_next_take() -> None:
    """AC-8 (thoughts/plans/2026-12-07-4-1-0rc2-fixes.md): two takes that
    each read N - 1 versions both store theirs and trim nothing; the next
    take leaves N."""
    config = versions_config(max_versions=3)
    actor = new_actor(config)
    try:
        item = _store(config, actor).property("p")
        item.take("one")
        item.take("two")
        patcher, ran = _after_first_head_read(
            config,
            versions_module.head_prefix("p/p"),
            lambda: _store(config, actor).property("p").take("other"),
        )
        with patcher:
            item.take("mine")
        assert ran and ran[0] is not None
        assert sorted(v.content for v in item) == sorted(
            ["one", "two", "other", "mine"]
        )
        item.take("next")
        assert len(item.all()) == 3
    finally:
        VersionStore(aid(actor), config).purge()
        actor.delete()


def test_limited_takes_reading_the_same_newest_id_get_two_ids() -> None:
    """AC-18: the twin of the overlap test above on the limited read path;
    a clock far behind makes both fresh ids sort below the newest."""
    config = versions_config(max_versions=10)
    actor = new_actor(config)
    try:
        item = _store(config, actor).property("p")
        first = item.take("first")
        patcher, ran = _after_first_head_read(
            config,
            versions_module.head_prefix("p/p"),
            lambda: _store(config, actor).property("p").take(BIG),
        )
        lows = iter(
            ["0000000000001-00000000000000a1", "0000000000001-00000000000000b2"]
        )
        with (
            patcher,
            patch.object(versions_module, "new_gen", side_effect=lambda: next(lows)),
        ):
            mine = item.take("mine " + BIG)
        assert ran and mine.id != ran[0].id
        # Both were minted above the newest id read, not from the clock.
        assert mine.id > first.id and ran[0].id > first.id
        assert sorted(v.content for v in item) == sorted(["first", BIG, "mine " + BIG])
    finally:
        VersionStore(aid(actor), config).purge()
        actor.delete()


class TestInFlightBodies:
    def test_remove_all_during_a_spanned_take_leaves_it_readable(
        self, config: Any, actor: Any
    ) -> None:
        """Issue 2: the take wrote its bodies, not yet its head, when
        ``remove_all`` ran; the version it then reports reads back."""
        item = _store(config, actor).property("p")
        item.take("old")
        cls = type(get_property(config))
        real = cls.set
        ran: list[int] = []

        def sweep_between(self: Any, *a: Any, **k: Any) -> Any:
            out = real(self, *a, **k)
            if "/c/" in str(k.get("name")) and not ran:
                ran.append(_store(config, actor).property("p").remove_all())
            return out

        with patch.object(cls, "set", sweep_between):
            info = item.take(BIG)
        assert ran == [1]
        assert item.get(info.id).content == BIG

    def test_a_rename_during_a_spanned_take_loses_nothing(
        self, config: Any, actor: Any
    ) -> None:
        """Issue 2: a take that passed the rename check writes its bodies,
        the rename runs, the take writes its head: the version is readable
        under one of the two keys."""
        old = _store(config, actor).list_element("old")
        old.take("first")
        cls = type(get_property(config))
        real = cls.set
        ran: list[int] = []

        def rename_between(self: Any, *a: Any, **k: Any) -> Any:
            out = real(self, *a, **k)
            if "/c/" in str(k.get("name")) and not ran:
                ran.append(_store(config, actor).list_element("old").rename("new"))
            return out

        with patch.object(cls, "set", rename_between):
            info = old.take(BIG)
        found = []
        for key in ("old", "new"):
            el = _store(config, actor).list_element(key)
            if info.id in [v.id for v in el.all()]:
                found.append(el.get(info.id).content)
        assert found == [BIG]


class TestTrimAndPin:
    def test_a_pin_that_lands_during_a_trim_keeps_the_version(
        self, config: Any, actor: Any
    ) -> None:
        """Issue 3"""
        item = _store(config, actor).property("p")
        old = item.take("old")
        item.take("newer")
        real_trim = versions_module._History._trim
        real_read = versions_module._History._read_head
        armed: list[bool] = []
        done: list[bool] = []

        def trim(self: Any, *a: Any, **k: Any) -> None:
            armed.append(True)
            real_trim(self, *a, **k)

        def read(self: Any, db: Any, partition: str, vid: str) -> Any:
            found = real_read(self, db, partition, vid)
            if armed and not done and vid == old.id:
                done.append(True)
                _store(config, actor).property("p").pin(old.id)
            return found

        with (
            patch.object(versions_module._History, "_trim", trim),
            patch.object(versions_module._History, "_read_head", read),
        ):
            item.take("newest", max_versions=1)
        assert done
        listed = {v.id: v.pinned for v in item.all()}
        assert listed.get(old.id) is True


class TestCreateRace:
    def test_a_create_racing_another_create_of_the_id_purges_no_live_history(
        self, config: Any
    ) -> None:
        """Issue 4: another process creates the id and versions it while
        this create runs; its history survives."""
        actor_id = "race" + uuid.uuid4().hex[:16]
        real = VersionStore.purge
        other: list[Actor] = []
        started: list[bool] = []

        def raced(self: VersionStore, **kwargs: Any) -> int:
            if self.actor_id == actor_id and not started:
                started.append(True)
                if Actor(actor_id=actor_id, config=config).id is None:
                    winner = Actor(config=config)
                    assert winner.create(
                        url="https://test.example.com/",
                        creator=uuid_email(),
                        passphrase="pw",
                        actor_id=actor_id,
                    )
                    VersionStore(actor_id, config).property("p").take("live")
                    other.append(winner)
            return real(self, **kwargs)

        with patch.object(VersionStore, "purge", raced):
            mine = Actor(config=config)
            created = mine.create(
                url="https://test.example.com/",
                creator=uuid_email(),
                passphrase="pw",
                actor_id=actor_id,
            )
        try:
            if other:
                assert not created
                assert [
                    v.content for v in VersionStore(actor_id, config).property("p")
                ] == ["live"]
            else:
                assert created
        finally:
            VersionStore(actor_id, config).purge()
            Actor(actor_id=actor_id, config=config).delete()


class TestRenameRaces:
    def test_a_take_on_the_target_before_the_record_refuses_the_rename(
        self, config: Any, actor: Any
    ) -> None:
        """Issue 5"""
        _store(config, actor).list_element("old").take("a")
        cls = type(get_property(config))
        real = cls.set_if_value_equals
        intruded: list[bool] = []

        def take_first(self: Any, *a: Any, **k: Any) -> Any:
            if k.get("name") == "vn/l/old" and not intruded:
                intruded.append(True)
                _store(config, actor).list_element("new").take("intruder")
            return real(self, *a, **k)

        with patch.object(cls, "set_if_value_equals", take_first):
            with pytest.raises(VersionKeyExists):
                _store(config, actor).list_element("old").rename("new")
        assert [v.content for v in _store(config, actor).list_element("old")] == ["a"]
        assert [v.content for v in _store(config, actor).list_element("new")] == [
            "intruder"
        ]
        assert _store(config, actor).list_element("old").take("b")  # no record left

    def test_remove_all_of_a_key_being_renamed_is_refused(
        self, config: Any, actor: Any
    ) -> None:
        """Issue 6"""
        old = _store(config, actor).list_element("old")
        old.take(1)
        with (
            property_fault(config, "set", lambda *a, **k: True),
            pytest.raises(DbError),
        ):
            old.rename("new")
        with pytest.raises(VersionRenamePending):
            _store(config, actor).list_element("old").remove_all()
        assert _store(config, actor).list_element("old").rename("new") == 1


class TestSmallerFindings:
    def test_a_conditional_write_of_an_object_caches_the_stored_string(
        self, config: Any, actor: Any
    ) -> None:
        """Issue 9: the guide's loop after a conditional write of an object."""
        props = ActorInterface(actor).properties
        props.set_if_absent("p", {"a": 1})
        read = props["p"]
        assert read == '{"a": 1}'
        assert props.replace_if_equal("p", read, {"a": 2}) is True
        assert props.replace_if_equal("p", props["p"], {"a": 3}) is True

    def test_underscore_names_and_method_names_stay_consistent(
        self, config: Any, actor: Any
    ) -> None:
        """Issue 10"""
        core = ActorInterface(actor).properties.core_store
        core["_x"] = "a"
        assert core["_x"] == "a"
        assert core.replace_if_equal("_x", "a", "b") is True
        assert core["_x"] == "b"
        core["replace_if_equal"] = "shadow"
        assert core["replace_if_equal"] == "shadow"
        core["set_if_absent"]  # a read caches nothing over the method
        assert core.set_if_absent("fresh", "v") is True
        assert not hasattr(type(core), "check_conditional_write")

    def test_an_unparseable_head_is_removed_by_id(
        self, config: Any, actor: Any
    ) -> None:
        """Issue 12"""
        item = _store(config, actor).property("p")
        info = item.take("v")
        get_property(config).set(
            actor_id=aid(actor) + "$ver", name=f"v/p/p/h/{info.id}", value="{broken"
        )
        item.remove(info.id)
        assert not (
            get_property(config).get_range(
                actor_id=aid(actor) + "$ver", lower="v/", upper="v0", keys_only=True
            )
            or {}
        )


class TestDuringARename:
    """Verification 2026-12-01 (second run), Issues A to C."""

    def _pending(self, config: Any, actor: Any) -> Any:
        old = _store(config, actor).list_element("old")
        info = old.take(1)
        with (
            property_fault(config, "set", lambda *a, **k: True),
            pytest.raises(DbError),
        ):
            old.rename("new")
        return info

    def test_pin_unpin_and_remove_under_a_pending_rename_are_refused(
        self, config: Any, actor: Any
    ) -> None:
        """Issue B"""
        info = self._pending(config, actor)
        el = _store(config, actor).list_element("old")
        for call in (el.pin, el.unpin, el.remove):
            with pytest.raises(VersionRenamePending):
                call(info.id)
        assert _store(config, actor).list_element("old").rename("new") == 1
        assert [v.id for v in _store(config, actor).list_element("new").all()] == [
            info.id
        ]

    def test_a_limited_listing_matches_the_unlimited_one(
        self, config: Any, actor: Any
    ) -> None:
        """Bounded read plan, AC-37: during a pending rename."""
        self._pending(config, actor)
        for key in ("old", "new"):
            el = _store(config, actor).list_element(key)
            assert [v.id for v in el.all(limit=1)] == [v.id for v in el.all()][:1]

    def test_a_withdrawal_that_loses_a_compare_tries_again(
        self, config: Any, actor: Any
    ) -> None:
        """Issue A: a take on the old key moves its marker while the rename
        withdraws its record; the record still goes."""
        old = _store(config, actor).list_element("old")
        old.take("a")
        cls = type(get_property(config))
        real = cls.set_if_value_equals
        calls: list[str] = []

        def racing(self: Any, *a: Any, **k: Any) -> Any:
            name = str(k.get("name"))
            if name == "vn/l/old":
                calls.append(name)
                if len(calls) == 1:
                    _store(config, actor).list_element("new").take("intruder")
                if len(calls) == 2:
                    # The withdrawal's first compare loses to another write.
                    raw = get_property(config).get(
                        actor_id=aid(actor) + "$ver", name=name
                    )
                    assert raw is not None
                    get_property(config).set(
                        actor_id=aid(actor) + "$ver", name=name, value=raw + " "
                    )
            return real(self, *a, **k)

        with patch.object(cls, "set_if_value_equals", racing):
            with pytest.raises(VersionKeyExists):
                old.rename("new")
        assert _store(config, actor).list_element("old").take("b")

    def test_a_repeated_rename_after_a_sweep_fault_finishes(
        self, config: Any, actor: Any
    ) -> None:
        """Issue C: the first rename copied everything and faulted while
        removing the old key's rows; the repeat finishes without waiting."""
        old = _store(config, actor).list_element("old")
        ids = {old.take(BIG).id, old.take("small").id}
        cls = type(get_property(config))
        real = cls.batch_delete

        def half(self: Any, *a: Any, **k: Any) -> Any:
            names = list(k.get("names") or [])
            if any(n.startswith("v/l/old/") for n in names):
                real(self, actor_id=k.get("actor_id"), names=names[:1])
                raise DbError("interrupted (simulated)")
            return real(self, *a, **k)

        with patch.object(cls, "batch_delete", half), pytest.raises(DbError):
            old.rename("new")
        assert _store(config, actor).list_element("old").rename("new") >= 0
        new = _store(config, actor).list_element("new")
        assert {v.id for v in new.all()} == ids
        assert sorted(str(v.content)[:5] for v in new) == sorted([BIG[:5], "small"])
        assert _store(config, actor).list_element("old").all() == []


class TestStoreEdges:
    def test_deleting_a_property_named_like_a_store_slot_keeps_the_store(
        self, config: Any, actor: Any
    ) -> None:
        """Issue D"""
        core = ActorInterface(actor).properties.core_store
        core["_config"] = None
        core["ok"] = "v"
        assert core["ok"] == "v"

    def test_names_on_the_metaclass_are_cached(self) -> None:
        """Issue H"""
        from actingweb.property import PropertyStore as CoreStore

        assert CoreStore._cacheable("mro")
        assert not CoreStore._cacheable("replace_if_equal")

    def test_a_head_create_whose_answer_was_lost_is_not_taken_twice(
        self, config: Any, actor: Any
    ) -> None:
        """Issue G: the head was created, the answer lost, the SDK's retry
        answered False; the take reports that version, and only it."""
        item = _store(config, actor).property("p")
        cls = type(get_property(config))
        real = cls.create_if_not_exists

        def lost_answer(self: Any, *a: Any, **k: Any) -> Any:
            out = real(self, *a, **k)
            if "/h/" in str(k.get("name")):
                return False
            return out

        with patch.object(cls, "create_if_not_exists", lost_answer):
            info = item.take("once")
        assert [v.id for v in item.all()] == [info.id]
