"""Conditional property writes (4.1): ``replace_if_equal``, ``set_if_absent``
and ``delete_if_equal`` on ``actor.properties`` and on the core store
(thoughts/plans/2026-11-26-version-history-and-restore.md, AC-77 to AC-81,
AC-87).

The whole file runs with versioning not configured (AC-87), on the backend
``DATABASE_BACKEND`` selects.
"""

from __future__ import annotations

from typing import Any

import pytest

from actingweb.db import get_property
from actingweb.db.exceptions import DbError, DbErrorAfterWrite
from actingweb.interface.actor_interface import ActorInterface
from actingweb.interface.hooks import HookRegistry
from actingweb.list_core import ListNameTakenError
from actingweb.property import PropertyStore as CoreStore
from tests._adoption_helpers import aid
from tests._versions_helpers import (
    diff_blobs,
    new_actor,
    property_fault,
    stored,
    subscribe,
    versions_config,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def config() -> Any:
    return versions_config(versioning=False)


@pytest.fixture
def actor(config: Any) -> Any:
    actor = new_actor(config)
    yield actor
    actor.delete()


def _props(actor: Any) -> Any:
    return ActorInterface(actor).properties


def _other_store(config: Any, actor: Any) -> CoreStore:
    """A second store object: another request, another host."""
    return CoreStore(actor_id=aid(actor), config=config)


class TestReplaceIfEqual:
    def test_replace_if_equal_writes_only_over_the_expected_value(
        self, config: Any, actor: Any
    ) -> None:
        """AC-77"""
        props = _props(actor)
        props["note"] = "one"
        seen = props["note"]
        # A second writer lands between the read and the write.
        _other_store(config, actor)["note"] = "two"
        assert props.replace_if_equal("note", seen, "three") is False
        assert stored(config, aid(actor), "note") == "two"
        assert props.replace_if_equal("note", "two", "three") is True
        assert stored(config, aid(actor), "note") == "three"
        # Control: the plain write overwrites whatever is there.
        _other_store(config, actor)["note"] = "four"
        props["note"] = "five"
        assert stored(config, aid(actor), "note") == "five"

    def test_replace_if_equal_of_a_missing_property_is_false(
        self, config: Any, actor: Any
    ) -> None:
        props = _props(actor)
        assert props.replace_if_equal("absent", "x", "y") is False
        assert stored(config, aid(actor), "absent") is None


class TestSetIfAbsent:
    def test_set_if_absent_writes_only_a_missing_property(
        self, config: Any, actor: Any
    ) -> None:
        """AC-78"""
        props = _props(actor)
        assert props.set_if_absent("fresh", "a") is True
        assert stored(config, aid(actor), "fresh") == "a"
        assert props.set_if_absent("fresh", "b") is False
        assert stored(config, aid(actor), "fresh") == "a"

    def test_two_set_if_absent_calls_have_one_winner(
        self, config: Any, actor: Any
    ) -> None:
        """AC-78"""
        first = _other_store(config, actor).set_if_absent("race", "x")
        second = _other_store(config, actor).set_if_absent("race", "y")
        assert [first, second].count(True) == 1
        assert stored(config, aid(actor), "race") == "x"


class TestDeleteIfEqual:
    def test_delete_if_equal_deletes_only_the_expected_value(
        self, config: Any, actor: Any
    ) -> None:
        """AC-79"""
        props = _props(actor)
        props["gone"] = "v1"
        _other_store(config, actor)["gone"] = "v2"
        assert props.delete_if_equal("gone", "v1") is False
        assert stored(config, aid(actor), "gone") == "v2"
        assert props.delete_if_equal("gone", "v2") is True
        assert stored(config, aid(actor), "gone") is None

    def test_delete_if_equal_runs_no_hook(self, actor: Any) -> None:
        calls: list[str] = []
        hooks = HookRegistry()
        hooks.register_property_hook(
            "*", lambda _a, op, value, _p: calls.append(op) or value
        )
        actor.config._hooks = hooks
        props = _props(actor)
        props["h"] = "x"
        calls.clear()
        assert props.delete_if_equal("h", "x") is True
        assert calls == []


class TestDiffsAndHooks:
    def test_a_winning_conditional_write_registers_the_plain_writes_diff(
        self, config: Any, actor: Any
    ) -> None:
        """AC-80"""
        subscribe(config, actor)
        props = _props(actor)
        props["d"] = {"k": 1}  # the plain write's diff, for comparison
        assert props.replace_if_equal("d", '{"k": 1}', {"k": 2}) is True
        assert props.set_if_absent("e", ["x"]) is True
        assert props.delete_if_equal("e", '["x"]') is True
        blobs = diff_blobs(config, actor)
        # Each diff is the one a plain write of that value registers: the
        # first is the plain write itself.
        assert [blob for _sub, blob in blobs] == [
            {"d": {"k": 1}},
            {"d": {"k": 2}},
            {"e": ["x"]},
            {"e": ""},
        ]

    def test_the_put_hooks_value_is_what_is_stored(self, actor: Any) -> None:
        """AC-80"""
        hooks = HookRegistry()
        hooks.register_property_hook(
            "*",
            lambda _a, op, value, _p: (
                value.upper() if op == "put" and isinstance(value, str) else value
            ),
        )
        actor.config._hooks = hooks
        props = _props(actor)
        assert props.set_if_absent("u", "abc") is True
        assert stored(actor.config, aid(actor), "u") == "ABC"
        assert props.replace_if_equal("u", "ABC", "def") is True
        assert stored(actor.config, aid(actor), "u") == "DEF"

    def test_a_losing_conditional_write_registers_no_diff(
        self, config: Any, actor: Any
    ) -> None:
        """AC-80"""
        subscribe(config, actor)
        props = _props(actor)
        props["l"] = "a"
        before = diff_blobs(config, actor)
        assert props.replace_if_equal("l", "zzz", "b") is False
        assert props.set_if_absent("l", "b") is False
        assert props.delete_if_equal("l", "zzz") is False
        assert diff_blobs(config, actor) == before
        assert len(before) == 1  # control: the plain write registered one

    def test_a_diff_fault_after_a_winning_write_is_db_error_after_write(
        self, config: Any, actor: Any
    ) -> None:
        props = _props(actor)
        props["f"] = "a"
        real = type(actor).register_diffs

        def down(*_a: Any, **_k: Any) -> Any:
            raise DbError("diff registration (simulated)")

        type(actor).register_diffs = down  # type: ignore[method-assign]
        try:
            with pytest.raises(DbErrorAfterWrite):
                props.replace_if_equal("f", "a", "b")
        finally:
            type(actor).register_diffs = real  # type: ignore[method-assign]
        assert stored(config, aid(actor), "f") == "b"


class TestRefusals:
    def test_conditional_writes_refuse_indexed_list_and_control_names(
        self, config: Any, actor: Any
    ) -> None:
        """AC-81"""
        props = _props(actor)
        for name in ("email", "list:things", "bad\x07name"):
            with pytest.raises(ValueError):
                props.replace_if_equal(name, "x", "y")
            with pytest.raises(ValueError):
                props.set_if_absent(name, "y")
            with pytest.raises(ValueError):
                props.delete_if_equal(name, "x")
            if not name.startswith("list:"):
                assert stored(config, aid(actor), name) is None

    def test_a_value_that_deletes_and_a_non_string_expected_are_refused(
        self, config: Any, actor: Any
    ) -> None:
        """AC-81"""
        props = _props(actor)
        props["v"] = "a"
        for value in (None, ""):
            with pytest.raises(ValueError):
                props.replace_if_equal("v", "a", value)
            with pytest.raises(ValueError):
                props.set_if_absent("w", value)
        for expected in (None, 1, {"a": 1}, b"a"):
            with pytest.raises(ValueError):
                props.replace_if_equal("v", expected, "b")  # type: ignore[arg-type]
            with pytest.raises(ValueError):
                props.delete_if_equal("v", expected)  # type: ignore[arg-type]
        assert stored(config, aid(actor), "v") == "a"
        assert stored(config, aid(actor), "w") is None

    def test_set_if_absent_on_a_list_name_raises_list_name_taken(
        self, config: Any, actor: Any
    ) -> None:
        """AC-81"""
        ActorInterface(actor).property_lists.taken.append("x")
        with pytest.raises(ListNameTakenError):
            _props(actor).set_if_absent("taken", "y")
        assert stored(config, aid(actor), "taken") is None


class TestStore:
    def test_conditional_writes_work_without_versioning(self, config: Any) -> None:
        """AC-87: the fixture's config has no versioning; every test here
        ran with it off."""
        assert config.versioning is None

    def test_a_conditional_write_stores_the_bytes_a_plain_write_stores(
        self, config: Any, actor: Any
    ) -> None:
        props = _props(actor)
        for i, value in enumerate(
            ["plain", {"o": [1, "é"]}, "lone \ud800 x", 0, False]
        ):
            props[f"plain{i}"] = value
            assert props.set_if_absent(f"cond{i}", value) is True
            assert stored(config, aid(actor), f"cond{i}") == stored(
                config, aid(actor), f"plain{i}"
            )

    def test_a_losing_write_drops_the_cached_value(
        self, config: Any, actor: Any
    ) -> None:
        mine = _other_store(config, actor)
        mine["c"] = "a"
        assert mine["c"] == "a"
        _other_store(config, actor)["c"] = "b"
        assert mine["c"] == "a"  # cached
        assert mine.replace_if_equal("c", "a", "z") is False
        assert mine["c"] == "b"  # read again from the store

    def test_a_fault_raises_db_error_and_writes_nothing(
        self, config: Any, actor: Any
    ) -> None:
        props = _props(actor)
        props["x"] = "a"
        with property_fault(config, "set_if_value_equals"), pytest.raises(DbError):
            props.replace_if_equal("x", "a", "b")
        with property_fault(config, "create_if_not_exists"), pytest.raises(DbError):
            props.set_if_absent("y", "b")
        with property_fault(config, "delete_if_value_equals"), pytest.raises(DbError):
            props.delete_if_equal("x", "a")
        assert stored(config, aid(actor), "x") == "a"
        assert stored(config, aid(actor), "y") is None

    def test_item_access_still_reads_a_property_named_like_a_method(
        self, config: Any, actor: Any
    ) -> None:
        props = _props(actor)
        props["replace_if_equal"] = "stored"
        assert props["replace_if_equal"] == "stored"
        assert callable(props.replace_if_equal)
        assert (
            get_property(config).get(actor_id=aid(actor), name="replace_if_equal")
            == "stored"
        )
