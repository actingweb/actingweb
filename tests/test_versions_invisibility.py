"""Versions are invisible to everything but ``actor.versions``
(thoughts/plans/2026-11-26-version-history-and-restore.md: AC-10, AC-12 to
AC-16, AC-43).

Runs on the backend ``DATABASE_BACKEND`` selects. Call counts are
DynamoDB's; the partition test runs on both.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from actingweb.attribute import Attributes, Buckets
from actingweb.db import get_property
from actingweb.interface.actor_interface import ActorInterface
from actingweb.interface.authenticated_views import AuthContext
from actingweb.interface.hooks import HookRegistry
from actingweb.property import Properties
from actingweb.versions import VersionStore
from tests._adoption_helpers import aid
from tests._read_counters import count_dynamodb_operations
from tests._versions_helpers import (
    BACKEND,
    diff_blobs,
    new_actor,
    record_partitions,
    subscribe,
    versions_config,
)

pytestmark = pytest.mark.integration
# A name only this module's tests write, distinct per run and per test
# module import: the counts it reads are global to the store.
INDEXED = f"vtestidx{__import__('uuid').uuid4().hex[:12]}"


@pytest.fixture
def config() -> Any:
    config = versions_config()
    config.indexed_properties = [*config.indexed_properties, INDEXED, INDEXED + "c"]
    return config


@pytest.fixture
def actor(config: Any) -> Iterator[Any]:
    actor = new_actor(config)
    yield actor
    VersionStore(aid(actor), config).purge()
    actor.delete()


def _v(actor: Any) -> Any:
    return ActorInterface(actor).versions


def test_listings_never_show_versions(config: Any, actor: Any) -> None:
    """AC-10 (control: ``all()`` shows them)."""
    iface = ActorInterface(actor)
    iface.properties["p"] = "v"
    Attributes(actor_id=aid(actor), bucket="b", config=config).set_attr("a", "x")
    iface.property_lists.items.append("i")
    _v(actor).property("p").take()
    _v(actor).property("ghost").take("only here")
    _v(actor).attribute("b", "a").take()
    _v(actor).attribute("b", "ghost").take("only here")
    assert iface.properties.to_dict() == {"p": "v"}
    assert set(iface.properties) == {"p"}
    assert Properties(actor_id=aid(actor), config=config).fetch() == {"p": "v"}
    assert set(
        Attributes(actor_id=aid(actor), bucket="b", config=config).get_bucket() or {}
    ) == {"a"}
    buckets = Buckets(actor_id=aid(actor), config=config).fetch()
    assert isinstance(buckets, dict) and set(buckets) == {"_internal", "b"}
    assert iface.property_lists.list_all() == ["items"]
    assert len(_v(actor).property("ghost").all()) == 1  # control


def test_the_authenticated_views_expose_no_version_call(actor: Any) -> None:
    """AC-12"""
    iface = ActorInterface(actor)
    for context in (AuthContext(peer_id="peer1"), AuthContext(client_id="mcp1")):
        view = iface.as_peer("peer1") if context.peer_id else iface.as_client("mcp1")
        assert not hasattr(type(view), "versions")
        with pytest.raises(AttributeError):
            getattr(view, "versions")  # noqa: B009
        with pytest.raises(AttributeError):
            getattr(view.properties, "versions")  # noqa: B009
    assert iface.versions is not None  # control: the owner's interface has it


def test_no_diff_carries_a_version(config: Any, actor: Any) -> None:
    """AC-13 (real subscription; control: a write registers one)."""
    subscribe(config, actor)
    ActorInterface(actor).properties["p"] = "v"
    assert len(diff_blobs(config, actor)) == 1
    item = _v(actor).property("p")
    info = item.take()
    item.take("x" * 6000, pinned=True)
    item.pin(info.id)
    item.remove(info.id)
    item.remove_all()
    _v(actor).purge()
    assert len(diff_blobs(config, actor)) == 1


def test_reverse_lookup_never_finds_a_versioned_value(config: Any, actor: Any) -> None:
    """AC-14 (control: a plain write is found)."""
    import uuid

    value = f"only-in-a-version-{uuid.uuid4().hex}"
    _v(actor).property(INDEXED).take(value)
    db = get_property(config)
    assert db.get_actor_id_from_property(name=INDEXED, value=value) is None
    ActorInterface(actor).properties[INDEXED] = value
    assert get_property(config).get_actor_id_from_property(
        name=INDEXED, value=value
    ) == aid(actor)
    del ActorInterface(actor).properties[INDEXED]
    assert (
        get_property(config).get_actor_id_from_property(name=INDEXED, value=value)
        is None
    )
    assert len(_v(actor).property(INDEXED).all()) == 1


def test_backfill_and_report_ignore_version_rows(config: Any, actor: Any) -> None:
    """AC-14: the backfill and its report select rows by name; no version
    row carries an indexed name (control: a plain write is counted)."""
    from actingweb.maintenance.property_lookup import count_rows

    name = INDEXED + "c"  # this test's own name: no other test writes it
    before = count_rows(BACKEND, [name])[name].properties
    _v(actor).property(name).take("versioned")
    _v(actor).property(name).take("x" * 6000)
    assert count_rows(BACKEND, [name])[name].properties == before
    ActorInterface(actor).properties[name] = "plain"
    assert count_rows(BACKEND, [name])[name].properties == before + 1
    rows = get_property(config).get_range(
        actor_id=aid(actor) + "$ver", lower="!", upper="\U0010ffff", keys_only=True
    )
    assert rows and name not in rows


def test_version_calls_fire_no_hook_and_no_diff(config: Any, actor: Any) -> None:
    """AC-15 (control: a write fires both)."""
    hooks = HookRegistry()
    ops: list[str] = []
    hooks.register_property_hook("*", lambda _a, op, v, _p: ops.append(op) or v)
    actor.config._hooks = hooks
    subscribe(config, actor)
    ActorInterface(actor).properties["p"] = "v"
    assert ops == ["put"] and len(diff_blobs(config, actor)) == 1
    v = _v(actor)
    info = v.property("p").take()
    v.property("p").all()
    v.property("p").get(-1)
    list(v.property("p"))
    v.properties()
    v.property("p").pin(info.id)
    v.property("p").unpin(info.id)
    v.property("p").remove(info.id)
    v.property("p").take()
    v.property("p").remove_all()
    v.purge()
    assert ops == ["put"] and len(diff_blobs(config, actor)) == 1


def _reads(actor: Any, config: Any) -> None:
    from actingweb.actor import Actor

    iface = ActorInterface(Actor(actor_id=aid(actor), config=config))
    assert iface.properties["p"] == "v"
    iface.properties.to_dict()
    Properties(actor_id=aid(actor), config=config).fetch()
    Attributes(actor_id=aid(actor), bucket="b", config=config).get_bucket()
    Buckets(actor_id=aid(actor), config=config).fetch()


def test_reads_cost_the_same_with_a_thousand_versions(
    config: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-16 (DynamoDB counts)"""
    if BACKEND != "dynamodb":
        pytest.skip("DynamoDB call counts")
    plain, versioned = new_actor(config), new_actor(config)
    try:
        for a in (plain, versioned):
            ActorInterface(a).properties["p"] = "v"
            Attributes(actor_id=aid(a), bucket="b", config=config).set_attr("a", "x")
        item = _v(versioned).property("p")
        for i in range(1000):
            item.take(i + 1)
        counts = count_dynamodb_operations(monkeypatch)
        _reads(plain, config)
        without = dict(counts)
        counts.clear()
        _reads(versioned, config)
        assert dict(counts) == without
        assert sum(without.values()) > 0
    finally:
        for a in (plain, versioned):
            VersionStore(aid(a), config).purge()
            a.delete()


def test_current_value_reads_never_name_the_version_partition(
    config: Any, actor: Any
) -> None:
    """AC-16 (both backends)"""
    ActorInterface(actor).properties["p"] = "v"
    Attributes(actor_id=aid(actor), bucket="b", config=config).set_attr("a", "x")
    _v(actor).property("p").take()
    with record_partitions(config) as seen:
        _reads(actor, config)
    assert seen and not [p for p in seen if p.endswith("$ver")]
    with record_partitions(config) as seen:
        _v(actor).property("p").all()
    assert [p for p in seen if p.endswith("$ver")]  # control


def test_ordinary_writes_create_no_version(config: Any, actor: Any) -> None:
    """AC-43 (control: a take creates one)."""
    iface = ActorInterface(actor)
    iface.properties["p"] = "v1"
    iface.properties["p"] = "v2"
    assert iface.properties.replace_if_equal("p", "v2", "v3")
    del iface.properties["p"]
    attrs = Attributes(actor_id=aid(actor), bucket="b", config=config)
    attrs.set_attr("a", "x")
    attrs.delete_attr("a")
    iface.property_lists.items.append("i")
    iface.property_lists.items.delete()
    assert _v(actor).properties() == [] and _v(actor).buckets() == []
    _v(actor).property("p").take("now")
    assert [i.name for i in _v(actor).properties()] == ["p"]
