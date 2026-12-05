"""List-element history by key
(thoughts/plans/2026-11-26-version-history-and-restore.md, Phase 2: AC-29,
AC-32, AC-39, AC-45, AC-55, AC-61, AC-63, AC-69, AC-70, AC-75, AC-82 to
AC-84, AC-89).

A list element's versions are filed under a key the application passes:
actor-wide for property lists, bucket-wide for attribute lists. The list
itself is never touched. Runs on the backend ``DATABASE_BACKEND`` selects.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

import pytest

from actingweb.attribute import Attributes, Buckets
from actingweb.db import get_property
from actingweb.db.exceptions import DbContention, DbError
from actingweb.interface.actor_interface import ActorInterface
from actingweb.versions import (
    NotVersionable,
    VersionKeyExists,
    VersionRenamePending,
    VersionStore,
    content_digest,
)
from tests._adoption_helpers import aid
from tests._versions_helpers import new_actor, property_fault, versions_config

pytestmark = pytest.mark.integration
BUCKET = "docs"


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


def _rows(config: Any, actor: Any) -> dict[str, str]:
    return dict(
        get_property(config).get_range(
            actor_id=aid(actor) + "$ver", lower="!", upper="\U0010ffff"
        )
        or {}
    )


class TestTake:
    def test_a_version_records_position_and_list_name(self, actor: Any) -> None:
        """AC-29"""
        el = _v(actor).list_element("mem-1")
        info = el.take({"id": 1, "text": "a"}, position=3, list_name="memories")
        assert (info.position, info.list_name) == (3, "memories")
        listed = el.all()[0]
        assert (listed.position, listed.list_name) == (3, "memories")
        assert el.get(info.id).content == {"id": 1, "text": "a"}

    def test_list_changes_do_not_touch_a_history(self, actor: Any) -> None:
        """AC-32"""
        lists = ActorInterface(actor).property_lists
        lists.memories.append({"id": 1})
        lists.memories.append({"id": 2})
        el = _v(actor).list_element("mem-1")
        el.take({"id": 1}, position=0, list_name="memories")
        before = el.all()
        lists.memories.insert(0, {"id": 0})
        lists.memories[1] = {"id": 1, "edited": True}
        del lists.memories[2]
        lists.memories.delete()
        _v(actor).list_element("mem-2").take({"id": 2})
        assert el.all() == before

    def test_two_elements_filed_under_one_key_share_a_history(self, actor: Any) -> None:
        a = _v(actor).list_element("shared").take("from list a", list_name="a")
        b = _v(actor).list_element("shared").take("from list b", list_name="b")
        assert [v.id for v in _v(actor).list_element("shared").all()] == [b.id, a.id]

    def test_property_and_attribute_element_keys_are_separate_scopes(
        self, actor: Any
    ) -> None:
        v = _v(actor)
        v.list_element("k").take("property list")
        v.attribute_list_element(BUCKET, "k").take("attribute list")
        v.attribute_list_element("other", "k").take("other bucket")
        assert [x.content for x in v.list_element("k")] == ["property list"]
        assert [x.content for x in v.attribute_list_element(BUCKET, "k")] == [
            "attribute list"
        ]
        assert [x.content for x in v.attribute_list_element("other", "k")] == [
            "other bucket"
        ]

    def test_an_element_take_can_carry_its_own_limit(self, actor: Any) -> None:
        """AC-75"""
        el = _v(actor).list_element("k")
        for i in range(4):
            el.take(i)
        el.take(4, max_versions=2)
        assert [x.content for x in el] == [4, 3]
        with pytest.raises(ValueError):
            el.take(5, max_versions=0)

    def test_an_element_version_reports_its_digest(self, actor: Any) -> None:
        """AC-82"""
        el = _v(actor).list_element("k")
        el.take({"b": 2, "a": 1})
        assert el.all()[0].digest == content_digest({"a": 1, "b": 2})

    def test_an_element_take_can_carry_its_timestamp(self, actor: Any) -> None:
        """AC-83"""
        el = _v(actor).list_element("k")
        el.take("now")
        then = datetime(2021, 3, 4, tzinfo=UTC)
        info = el.take("then", timestamp=then)
        assert info.timestamp == then and el.get(-1).id == info.id

    def test_a_pinned_element_version_survives_every_trim(self, actor: Any) -> None:
        """AC-84"""
        el = _v(actor).list_element("k")
        keep = el.take("keep", pinned=True)
        for i in range(3):
            el.take(i, max_versions=1)
        assert [x.content for x in el] == [2, "keep"]
        assert el.get(keep.id).pinned is True

    def test_element_content_can_be_any_json_value(self, actor: Any) -> None:
        el = _v(actor).list_element("k")
        for value in (None, 0, "", [], {}, False):
            info = el.take(value)
            assert el.get(info.id).content == value

    def test_element_calls_are_refused_for_replica_and_library_buckets(
        self, actor: Any
    ) -> None:
        for bucket in ("remote:peer", "_internal", "mcp_clients"):
            with pytest.raises(NotVersionable):
                _v(actor).attribute_list_element(bucket, "k")
            with pytest.raises(NotVersionable):
                _v(actor).attribute_list_elements(bucket)


class TestWriteBack:
    def test_a_version_written_back_equals_the_element(self, actor: Any) -> None:
        """AC-61"""
        lists = ActorInterface(actor).property_lists
        element = {"id": "m1", "text": "é" * 3000, "tags": ["x"]}
        lists.memories.append(element)
        info = (
            _v(actor).list_element("m1").take(element, position=0, list_name="memories")
        )
        lists.memories[0] = {"id": "m1", "text": "changed"}
        lists.memories[0] = _v(actor).list_element("m1").get(info.id).content
        assert lists.memories[0] == element

    def test_an_element_take_then_update_by_handle_loses_no_value(
        self, actor: Any
    ) -> None:
        """The guide's edit loop: take the value the handle read (resolved
        with ``item_at`` for a handle read without bodies), write by handle;
        a writer in between makes the write ``False`` and the version is
        removed by its id."""
        lst = ActorInterface(actor).property_lists.memories
        lst.append({"id": "m1", "v": 1})
        handle, _slot = lst.items_with_handles(resolve=False)[0]
        handle, value = lst.item_at(handle)
        info = _v(actor).list_element("m1").take(value)
        ActorInterface(actor).property_lists.memories[0] = {"id": "m1", "v": 2}
        assert lst.update_by_handle(handle, {"id": "m1", "v": 3}) is False
        _v(actor).list_element("m1").remove(info.id)
        assert ActorInterface(actor).property_lists.memories[0] == {"id": "m1", "v": 2}
        assert _v(actor).list_element("m1").all() == []


class TestListings:
    def test_keys_include_deleted_elements(self, actor: Any) -> None:
        """AC-45"""
        lists = ActorInterface(actor).property_lists
        lists.memories.append({"id": "a"})
        _v(actor).list_element("a").take({"id": "a"})
        _v(actor).list_element("b").take({"id": "b"})
        lists.memories.pop(0)
        assert [i.name for i in _v(actor).list_elements()] == ["a", "b"]

    def test_keys_by_prefix(self, actor: Any) -> None:
        """AC-69: a key long enough to be filed under its digest included."""
        v = _v(actor)
        long_key = "mem:" + "z" * 400
        for key in ("mem:1", "mem:2", long_key, "doc:1", "mem"):
            v.list_element(key).take(key)
        newest = v.list_element("mem:2").take("again", metadata={"n": 2})
        listed = v.list_elements(prefix="mem:")
        assert [i.name for i in listed] == ["mem:1", "mem:2", long_key]
        assert next(i for i in listed if i.name == "mem:2").newest.id == newest.id
        assert [i.name for i in v.list_elements(prefix="doc")] == ["doc:1"]
        v.attribute_list_element(BUCKET, "x1").take("x")
        assert [i.name for i in v.attribute_list_elements(BUCKET, "x")] == ["x1"]
        assert BUCKET in v.buckets()

    def test_list_delete_and_clear_keep_element_versions(
        self, config: Any, actor: Any
    ) -> None:
        """AC-55"""
        lists = ActorInterface(actor).property_lists
        lists.memories.append({"id": "a"})
        lists.notes.append({"id": "n"})
        _v(actor).list_element("a").take({"id": "a"}, list_name="memories")
        _v(actor).list_element("n").take({"id": "n"}, list_name="notes")
        lists.memories.delete()
        lists.notes.clear()
        attr_lists = ActorInterface(actor).attribute_lists(BUCKET)
        attr_lists.items.append({"id": "i"})
        _v(actor).attribute_list_element(BUCKET, "i").take({"id": "i"})
        attr_lists.items.delete()
        assert [i.name for i in _v(actor).list_elements()] == ["a", "n"]
        assert [i.name for i in _v(actor).attribute_list_elements(BUCKET)] == ["i"]

    def test_bucket_delete_removes_element_versions(
        self, config: Any, actor: Any
    ) -> None:
        """AC-39"""
        v = _v(actor)
        v.attribute_list_element(BUCKET, "i").take("x")
        v.attribute_list_element("other", "j").take("y")
        v.list_element("p").take("z")
        Attributes(actor_id=aid(actor), bucket=BUCKET, config=config).delete_bucket()
        assert v.attribute_list_elements(BUCKET) == []
        assert len(v.attribute_list_elements("other")) == 1
        Buckets(actor_id=aid(actor), config=config).delete()
        assert v.attribute_list_elements("other") == []
        assert [i.name for i in v.list_elements()] == ["p"]


class TestRemoveByPrefix:
    def test_remove_by_prefix_removes_only_matching_histories(self, actor: Any) -> None:
        """AC-70 (long keys included)"""
        v = _v(actor)
        long_key = "gone:" + "q" * 400
        for key in ("gone:1", "gone:2", long_key, "kept:1", "gone"):
            v.list_element(key).take(key)
            v.list_element(key).take(key + "!")
        assert v.remove_list_elements("gone:") == 6
        assert [i.name for i in v.list_elements()] == ["gone", "kept:1"]
        v.attribute_list_element(BUCKET, "gone:a").take("a")
        v.attribute_list_element(BUCKET, "kept:a").take("a")
        assert v.remove_attribute_list_elements(BUCKET, "gone:") == 1
        assert [i.name for i in v.attribute_list_elements(BUCKET)] == ["kept:a"]

    def test_an_empty_prefix_is_refused(self, actor: Any) -> None:
        """AC-70"""
        _v(actor).list_element("a").take("a")
        with pytest.raises(ValueError):
            _v(actor).remove_list_elements("")
        assert len(_v(actor).list_elements()) == 1


class TestRename:
    def test_rename_moves_a_history(self, config: Any, actor: Any) -> None:
        """AC-63"""
        old = _v(actor).list_element("old")
        ids = [old.take(i).id for i in range(3)]
        assert old.rename("new") == 3
        assert old.all() == []
        assert [x.id for x in _v(actor).list_element("new").all()] == ids[::-1]
        assert [i.name for i in _v(actor).list_elements()] == ["new"]
        assert not [n for n in _rows(config, actor) if "/l/old" in n]

    def test_rename_keeps_timestamp_digest_and_pin(self, actor: Any) -> None:
        old = _v(actor).list_element("old")
        then = datetime(2020, 1, 1, tzinfo=UTC)
        info = old.take({"a": 1}, timestamp=then, pinned=True, metadata={"m": 1})
        old.rename("new")
        moved = _v(actor).list_element("new").get(info.id)
        assert (moved.timestamp, moved.digest, moved.pinned, moved.metadata) == (
            info.timestamp,
            info.digest,
            True,
            {"m": 1},
        )

    def test_rename_of_a_large_history_keeps_every_body(self, actor: Any) -> None:
        old = _v(actor).list_element("old")
        big = "b" * 360_000 + "é" * 20_000
        info = old.take(big)
        old.rename("new")
        assert _v(actor).list_element("new").get(info.id).content == big

    def test_rename_onto_a_used_key_is_refused(self, actor: Any) -> None:
        """AC-63"""
        _v(actor).list_element("a").take("a")
        _v(actor).list_element("b").take("b")
        with pytest.raises(VersionKeyExists):
            _v(actor).list_element("a").rename("b")
        assert [x.content for x in _v(actor).list_element("a")] == ["a"]

    def test_a_rename_repeated_after_it_finished_returns_zero(self, actor: Any) -> None:
        """AC-98"""
        info = _v(actor).list_element("a").take("a")
        assert _v(actor).list_element("a").rename("b") == 1
        assert _v(actor).list_element("a").rename("b") == 0
        assert [x.id for x in _v(actor).list_element("b").all()] == [info.id]

    def test_a_key_without_versions_renamed_onto_a_used_key_returns_zero(
        self, config: Any, actor: Any
    ) -> None:
        """AC-98: nothing to move, with or without a marker left behind."""
        _v(actor).list_element("b").take("b")
        assert _v(actor).list_element("never").rename("b") == 0
        stale = _v(actor).list_element("stale")
        info = stale.take("s")
        with (
            property_fault(config, "set_if_value_equals"),
            property_fault(config, "delete_if_value_equals"),
        ):
            stale.remove(info.id)
        assert any("stale" in name for name in _rows(config, actor))
        assert stale.rename("b") == 0
        assert not any("stale" in name for name in _rows(config, actor))
        assert [x.content for x in _v(actor).list_element("b")] == ["b"]

    def test_rename_to_the_same_key_is_refused(self, actor: Any) -> None:
        _v(actor).list_element("a").take("a")
        with pytest.raises(ValueError):
            _v(actor).list_element("a").rename("a")

    def test_a_rename_fault_loses_nothing_and_a_repeat_finishes(
        self, config: Any, actor: Any
    ) -> None:
        """AC-63: every version is under at least one key at every step."""
        old = _v(actor).list_element("old")
        ids = {old.take(i).id for i in range(3)}
        for fault_on in ("set", "batch_delete"):
            with (
                property_fault(config, fault_on, lambda *a, **k: True),
                pytest.raises(DbError),
            ):
                _v(actor).list_element("old").rename("new")
            under_old = {x.id for x in _v(actor).list_element("old").all()}
            under_new = {x.id for x in _v(actor).list_element("new").all()}
            assert under_old | under_new == ids
        assert _v(actor).list_element("old").rename("new") == 3
        assert {x.id for x in _v(actor).list_element("new").all()} == ids
        assert _v(actor).list_element("old").all() == []

    def test_a_rename_that_died_while_removing_the_old_key_is_finished(
        self, config: Any, actor: Any
    ) -> None:
        old = _v(actor).list_element("old")
        ids = {old.take(i).id for i in range(2)}
        with (
            property_fault(
                config,
                "delete_if_value_equals",
                lambda *a, **k: str(k.get("name")) == "vn/l/old",
            ),
            pytest.raises(DbError),
        ):
            old.rename("new")  # every version copied and removed; the marker stays
        listed = {i.name: i.renaming_to for i in _v(actor).list_elements()}
        assert listed.get("old") == "new"
        assert _v(actor).list_element("old").rename("new") == 0
        assert {x.id for x in _v(actor).list_element("new").all()} == ids
        assert [i.name for i in _v(actor).list_elements()] == ["new"]

    def test_a_take_under_a_key_being_renamed_is_refused(
        self, config: Any, actor: Any
    ) -> None:
        old = _v(actor).list_element("old")
        old.take(1)
        with (
            property_fault(config, "set", lambda *a, **k: True),
            pytest.raises(DbError),
        ):
            old.rename("new")  # the record is written; the copy faults
        with pytest.raises(VersionRenamePending) as exc:
            _v(actor).list_element("old").take(2)
        assert exc.value.pending_key == "new"

    def test_a_pending_rename_is_listed_and_a_different_target_is_refused(
        self, config: Any, actor: Any
    ) -> None:
        old = _v(actor).list_element("old")
        old.take(1)
        with (
            property_fault(config, "set", lambda *a, **k: True),
            pytest.raises(DbError),
        ):
            old.rename("new")
        listed = {i.name: i.renaming_to for i in _v(actor).list_elements()}
        assert listed["old"] == "new"
        with pytest.raises(VersionRenamePending):
            _v(actor).list_element("old").rename("other")
        assert _v(actor).list_element("old").rename("new") == 1

    def test_a_take_that_slipped_past_the_record_is_carried_over_or_stays_listed(
        self, config: Any, actor: Any
    ) -> None:
        old = _v(actor).list_element("old")
        old.take(1)
        late: list[Any] = []
        real = type(old)._copy_to

        def take_during_copy(self: Any, *a: Any, **k: Any) -> Any:
            if not late:
                # A take that read the marker before the record: written
                # directly, as such a take would land.
                store = VersionStore(aid(actor), config)
                el = store.list_element("old")
                with patch.object(type(el), "_refuse_pending_rename", lambda *_: None):
                    late.append(el.take("late"))
            return real(self, *a, **k)

        with patch.object(type(old), "_copy_to", take_during_copy):
            moved = old.rename("new")
        assert moved == 2
        assert [x.content for x in _v(actor).list_element("new")] == ["late", 1]

    def test_concurrent_calls_of_one_rename_lose_nothing(
        self, config: Any, actor: Any
    ) -> None:
        old = _v(actor).list_element("old")
        ids = {old.take(i).id for i in range(3)}
        real = type(old)._copy_to
        nested: list[int] = []
        started: list[bool] = []

        def second_call_meanwhile(self: Any, *a: Any, **k: Any) -> Any:
            if not started:
                started.append(True)
                nested.append(
                    VersionStore(aid(actor), config).list_element("old").rename("new")
                )
            return real(self, *a, **k)

        with patch.object(type(old), "_copy_to", second_call_meanwhile):
            old.rename("new")
        assert nested == [3]
        assert {x.id for x in _v(actor).list_element("new").all()} == ids
        assert _v(actor).list_element("old").all() == []

    def test_a_rename_whose_record_keeps_losing_raises_contention_and_copies_nothing(
        self, config: Any, actor: Any
    ) -> None:
        """AC-89"""
        old = _v(actor).list_element("old")
        old.take(1)
        cls = type(get_property(config))
        with patch.object(cls, "set_if_value_equals", lambda *_a, **_k: False):
            with pytest.raises(DbContention):
                old.rename("new")
        assert _v(actor).list_element("new").all() == []
        assert len(old.all()) == 1
        assert old.take(2)  # no record was written: takes still work

    def test_the_digest_listing_matches_the_long_key(self, actor: Any) -> None:
        long_key = "k" * 300
        _v(actor).list_element(long_key).take("x")
        digest = "~" + hashlib.sha256(long_key.encode()).hexdigest()
        assert [i.name for i in _v(actor).list_elements()] == [long_key]
        assert _v(actor).list_element(digest).all() == []
