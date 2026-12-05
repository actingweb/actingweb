"""Version history is off unless configured, and turning it on or off
changes nothing an application did not ask for
(thoughts/plans/2026-11-26-version-history-and-restore.md: AC-1 to AC-3,
AC-44, AC-51).

Runs on the backend ``DATABASE_BACKEND`` selects.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import patch

import pytest

from actingweb.attribute import Attributes
from actingweb.db import get_property
from actingweb.interface.actor_interface import ActorInterface
from actingweb.interface.app import ActingWebApp
from actingweb.versions import VersioningNotConfigured, VersionStore
from tests._adoption_helpers import aid
from tests._read_counters import backend_of
from tests._versions_helpers import BACKEND, new_actor, versions_config

pytestmark = pytest.mark.integration


@pytest.fixture
def off() -> Any:
    return versions_config(versioning=False)


@pytest.fixture
def actor(off: Any) -> Iterator[Any]:
    actor = new_actor(off)
    yield actor
    VersionStore(aid(actor), off).purge()
    actor.delete()


def _ver_rows(config: Any, actor_id: str) -> dict[str, str]:
    return dict(
        get_property(config).get_range(
            actor_id=actor_id + "$ver", lower="!", upper="\U0010ffff"
        )
        or {}
    )


def test_the_suite_runs_on_the_configured_backend() -> None:
    """AC-44: every file here builds its config with ``versions_config``."""
    assert backend_of(versions_config()) == BACKEND


def test_the_index_gate_runs_with_versioning_off() -> None:
    """The index is required on every PostgreSQL deployment (bounded read
    plan, AC-20): the probe is asked with versioning off and on, and never
    on DynamoDB."""
    calls: list[str] = []

    def probe() -> list[str]:
        calls.append("probe")
        return []

    app = ActingWebApp(
        aw_type="urn:actingweb:test:versions",
        database=BACKEND,
        fqdn="test.example.com",
    )
    # The gate reads only on PostgreSQL; the probe is patched, so the run's
    # own backend serves either way.
    with patch("actingweb.db.postgresql.property.name_index_problems", probe):
        app.get_config().database = "dynamodb"
        app._check_property_store_ready()
        assert calls == []
        app.get_config().database = "postgresql"
        app._property_store_checked = False
        app._check_property_store_ready()
        assert calls == ["probe"]
        app.with_versioning()
        app._property_store_checked = False
        app._check_property_store_ready()
        assert calls == ["probe", "probe"]


def test_max_bytes_over_what_the_body_rows_hold_is_refused() -> None:
    """AC-99"""
    from actingweb.config import VERSION_MAX_BYTES_CEILING
    from actingweb.property_list_span import MAX_PARTS
    from actingweb.versions import BODY_PART_BYTES

    ceiling = BODY_PART_BYTES * MAX_PARTS
    assert ceiling == VERSION_MAX_BYTES_CEILING
    config = versions_config(versioning=False)
    config.configure_versioning(max_bytes=ceiling)
    with pytest.raises(ValueError, match="max_bytes"):
        config.configure_versioning(max_bytes=ceiling + 1)
    with pytest.raises(ValueError, match="max_bytes"):
        ActingWebApp(
            aw_type="urn:actingweb:test:versions", database=BACKEND, fqdn="t.example"
        ).with_versioning(max_bytes=ceiling + 1)


def test_no_version_partition_row_without_versioning(off: Any, actor: Any) -> None:
    """AC-2 (control: a row exists once on)."""
    iface = ActorInterface(actor)
    iface.properties["p"] = "x"
    iface.properties["p"] = "y"
    del iface.properties["p"]
    attrs = Attributes(actor_id=aid(actor), bucket="b", config=off)
    attrs.set_attr("a", {"d": 1})
    attrs.delete_attr("a")
    iface.property_lists.items.append("i")
    iface.property_lists.items.delete()
    assert _ver_rows(off, aid(actor)) == {}
    on = versions_config()
    VersionStore(aid(actor), on).property("p").take("v")
    assert _ver_rows(off, aid(actor)) != {}


def _calls(store: VersionStore) -> dict[str, Callable[[], Any]]:
    """Every version call, extended per phase."""
    prop = store.property("p")
    attr = store.attribute("b", "a")
    return {
        "take": lambda: prop.take("x"),
        "take current": lambda: prop.take(),
        "all": prop.all,
        "get": lambda: prop.get(-1),
        "iter": lambda: list(prop),
        "remove": lambda: prop.remove("1796083200000-0000000000000001"),
        "remove_all": prop.remove_all,
        "pin": lambda: prop.pin("1796083200000-0000000000000001"),
        "unpin": lambda: prop.unpin("1796083200000-0000000000000001"),
        "delete_with_versions": prop.delete_with_versions,
        "attribute take": lambda: attr.take("x"),
        "properties": store.properties,
        "attributes": lambda: store.attributes("b"),
        "buckets": store.buckets,
        # Phase 2: list elements.
        "element take": lambda: store.list_element("k").take("x"),
        "element all": lambda: store.list_element("k").all(),
        "element rename": lambda: store.list_element("k").rename("k2"),
        "attribute element take": lambda: store.attribute_list_element("b", "k").take(
            "x"
        ),
        "list_elements": store.list_elements,
        "attribute_list_elements": lambda: store.attribute_list_elements("b"),
        "remove_list_elements": lambda: store.remove_list_elements("k"),
        "remove_attribute_list_elements": lambda: store.remove_attribute_list_elements(
            "b", "k"
        ),
    }


def test_every_version_call_is_refused_when_off(off: Any, actor: Any) -> None:
    """AC-3"""
    ActorInterface(actor).properties["p"] = "x"
    store = ActorInterface(actor).versions
    for name, call in _calls(store).items():
        with pytest.raises(VersioningNotConfigured):
            call()
        assert _ver_rows(off, aid(actor)) == {}, name
    # delete_with_versions was refused before it deleted anything.
    assert ActorInterface(actor).properties["p"] == "x"


def test_off_then_on_again_shows_the_earlier_versions(actor: Any) -> None:
    """AC-51"""
    on = versions_config()
    info = VersionStore(aid(actor), on).property("p").take("kept")
    off_store = VersionStore(aid(actor), versions_config(versioning=False))
    with pytest.raises(VersioningNotConfigured):
        off_store.property("p").all()
    again = VersionStore(aid(actor), versions_config())
    assert [v.id for v in again.property("p").all()] == [info.id]
    assert again.property("p").get(info.id).content == "kept"


def test_turning_versioning_on_writes_no_store_layout_marker() -> None:
    from actingweb.maintenance.check_ready import _layout_marker

    before = _layout_marker(versions_config())
    app = ActingWebApp(
        aw_type="urn:actingweb:test:versions",
        database=BACKEND,
        fqdn="test.example.com",
    ).with_versioning(max_versions=5)
    app._check_property_store_ready = lambda: None  # type: ignore[method-assign]
    config = app.get_config()
    actor = new_actor(config)
    try:
        ActorInterface(actor).versions.property("p").take("x")
    finally:
        VersionStore(aid(actor), config).purge()
        actor.delete()
    assert _layout_marker(versions_config()) == before


def test_properties_table_empty_ignores_version_rows(actor: Any) -> None:
    """The store test the first start applies: a store whose only actor
    rows are versions reads as empty for the reverse lookup. Checked on
    the shared store through the statement it runs."""
    from actingweb.maintenance import property_lookup

    on = versions_config()
    VersionStore(aid(actor), on).property("p").take("x")
    if BACKEND == "postgresql":
        from actingweb.db.postgresql.connection import get_connection

        ActorInterface(actor).properties["own"] = "row"

        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM properties WHERE id = %s AND NOT starts_with(id, %s) "
                "AND right(id, 4) <> %s",
                (aid(actor) + "$ver", "_actingweb_", property_lookup.VER_SUFFIX),
            )
            assert cur.fetchone() is None
            cur.execute(
                "SELECT 1 FROM properties WHERE id = %s AND NOT starts_with(id, %s) "
                "AND right(id, 4) <> %s",
                (aid(actor), "_actingweb_", property_lookup.VER_SUFFIX),
            )
            assert cur.fetchone() is not None  # control: an actor's own row
        return
    from actingweb.db.dynamodb.property import Property

    seen: list[str] = []

    class OnlyThisActor:
        @staticmethod
        def scan(**_k: Any) -> list[Any]:
            rows = list(Property.query(aid(actor) + "$ver"))
            seen.extend(str(r.id) for r in rows)
            return rows

    with patch("actingweb.db.dynamodb.property.Property", OnlyThisActor):
        assert property_lookup.properties_table_empty("dynamodb") is True
    assert seen  # control: the scan saw version rows

    class WithOwnRow:
        @staticmethod
        def scan(**_k: Any) -> list[Any]:
            return list(Property.query(aid(actor) + "$ver")) + list(
                Property.query(aid(actor))
            )

    ActorInterface(actor).properties["own"] = "row"
    with patch("actingweb.db.dynamodb.property.Property", WithOwnRow):
        assert property_lookup.properties_table_empty("dynamodb") is False
