"""The stored format of version history, pinned as literal rows (AC-88;
PLS-D12: a plan that changes a stored shape adds its literal and keeps
these).

The literals are the rows 4.1.0 writes. A take with a fixed clock and id
writes them byte for byte, and each parses with every field it carries.
Runs on the backend ``DATABASE_BACKEND`` selects.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

import pytest

from actingweb.db import get_property
from actingweb.versions import (
    encode_head,
    encode_marker,
    parse_head,
    parse_marker,
)
from tests._adoption_helpers import aid
from tests._versions_helpers import new_actor, versions_config

pytestmark = pytest.mark.integration

VID = "1796083200000-00000000000000aa"
TS = datetime(2026, 12, 1, tzinfo=UTC)
TS_MS = 1796083200000

MARKER = (
    '{"item":["note"],"newest":{"id":"1796083200000-00000000000000aa",'
    '"ts":1796083200000,"meta":{"by":"import"}}}'
)
HEAD_INLINE = (
    '{"v":1,"item":["note"],"ts":1796083200000,"meta":{"by":"import"},'
    '"pos":null,"list":null,"bytes":16,'
    '"sha256":"af967276e47b73a1f25f36eaf8cbaf73312d310d3e595313ef7461aa15ee0ac8",'
    '"digest":"09ad9fd2fb648cb2f62141215828ea00a62c299db05d20aa9ade2f527a301cc6",'
    '"pin":true,"content":{"b":"é","a":1}}'
)
HEAD_PARTS = (
    '{"v":1,"item":["big"],"ts":1796083200000,"meta":null,"pos":null,'
    '"list":null,"bytes":5002,'
    '"sha256":"f6aded27d6860380436f8521caa75568b9504f97b8927dceb41de307362e8cd7",'
    '"digest":"f6aded27d6860380436f8521caa75568b9504f97b8927dceb41de307362e8cd7",'
    '"pin":false,"parts":1}'
)
BODY_0 = '"' + "x" * 5000 + '"'


@pytest.fixture
def config() -> Any:
    return versions_config()


@pytest.fixture
def actor(config: Any) -> Iterator[Any]:
    actor = new_actor(config)
    yield actor
    actor.delete()


def _rows(config: Any, actor: Any) -> dict[str, str]:
    return dict(
        get_property(config).get_range(
            actor_id=aid(actor) + "$ver", lower="v", upper="w"
        )
        or {}
    )


def test_a_marker_parses_as_written() -> None:
    marker = parse_marker(MARKER)
    assert marker.item == ["note"]
    assert marker.newest == {"id": VID, "ts": TS_MS, "meta": {"by": "import"}}
    assert marker.renaming_to is None
    assert encode_marker(marker) == MARKER


def test_a_head_with_inline_content_parses_as_written() -> None:
    head = parse_head(HEAD_INLINE)
    assert head.item == ["note"]
    assert head.ts == TS_MS
    assert head.meta == {"by": "import"}
    assert head.pos is None and head.list is None
    assert head.bytes == 16
    assert head.sha256.startswith("af9672") and head.digest.startswith("09ad9f")
    assert head.pin is True
    assert head.has_content and head.content == {"b": "é", "a": 1}
    assert list(head.content) == ["b", "a"]  # stored in the order passed
    assert encode_head(head) == HEAD_INLINE


def test_a_head_with_parts_and_its_bodies_read_back(config: Any, actor: Any) -> None:
    head = parse_head(HEAD_PARTS)
    assert head.parts == 1 and not head.has_content and head.bytes == 5002
    assert encode_head(head) == HEAD_PARTS
    # Planted as literals, read through the public call.
    db = get_property(config)
    partition = aid(actor) + "$ver"
    db.set(actor_id=partition, name="vn/p/big", value=MARKER.replace("note", "big"))
    db.set(actor_id=partition, name=f"v/p/big/h/{VID}", value=HEAD_PARTS)
    db.set(actor_id=partition, name=f"v/p/big/c/{VID}/0000", value=BODY_0)
    version = actor_versions(actor).property("big").get(VID)
    assert version.content == "x" * 5000
    assert version.bytes == 5002 and version.pinned is False
    assert version.timestamp == TS


def actor_versions(actor: Any) -> Any:
    from actingweb.interface.actor_interface import ActorInterface

    return ActorInterface(actor).versions


def test_a_take_writes_the_pinned_rows(config: Any, actor: Any) -> None:
    versions = actor_versions(actor)
    with patch("actingweb.versions.new_gen", return_value=VID):
        versions.property("note").take(
            {"b": "é", "a": 1}, metadata={"by": "import"}, timestamp=TS, pinned=True
        )
        versions.property("big").take("x" * 5000, timestamp=TS)
    rows = _rows(config, actor)
    assert rows == {
        "vn/p/note": MARKER,
        f"v/p/note/h/{VID}": HEAD_INLINE,
        "vn/p/big": MARKER.replace("note", "big").replace(
            ',"meta":{"by":"import"}}}', ',"meta":null}}'
        ),
        f"v/p/big/h/{VID}": HEAD_PARTS,
        f"v/p/big/c/{VID}/0000": BODY_0,
    }


MARKER_RENAMING = (
    '{"item":["mem-1"],"newest":{"id":"1796083200000-00000000000000aa",'
    '"ts":1796083200000,"meta":null},"renaming_to":"mem-9"}'
)
HEAD_ELEMENT = (
    '{"v":1,"item":["mem-1"],"ts":1796083200000,"meta":null,"pos":3,'
    '"list":"memories","bytes":7,'
    '"sha256":"015abd7f5cc57a2dd94b7590f04ad8084273905ee33ec5cebeae62276a97f862",'
    '"digest":"015abd7f5cc57a2dd94b7590f04ad8084273905ee33ec5cebeae62276a97f862",'
    '"pin":false,"content":{"a":1}}'
)


def test_a_marker_with_a_pending_rename_parses_as_written() -> None:
    """AC-88 (Phase 2)"""
    marker = parse_marker(MARKER_RENAMING)
    assert marker.item == ["mem-1"] and marker.renaming_to == "mem-9"
    assert marker.newest == {"id": VID, "ts": TS_MS, "meta": None}
    assert encode_marker(marker) == MARKER_RENAMING


def test_an_element_take_writes_the_pinned_rows(config: Any, actor: Any) -> None:
    """AC-88 (Phase 2): an element head carries position and list name."""
    versions = actor_versions(actor)
    with patch("actingweb.versions.new_gen", return_value=VID):
        versions.list_element("mem-1").take(
            {"a": 1}, position=3, list_name="memories", timestamp=TS
        )
    rows = _rows(config, actor)
    assert rows[f"v/l/mem-1/h/{VID}"] == HEAD_ELEMENT
    assert parse_head(HEAD_ELEMENT).pos == 3


# --- The floor row (4.2; thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md)

FLOOR_NAME = "v/f/floor"
FLOOR = '{"floor":"1796083200000-00000000000000aa"}'


def test_the_floor_row_literal(config: Any, actor: Any) -> None:
    """VHS-13: a mint writes the floor row byte for byte, and nothing else
    of the 4.1 rows changes."""
    versions = actor_versions(actor)
    with patch("actingweb.versions.new_gen", return_value=VID):
        versions.property("note").take(
            {"b": "é", "a": 1}, metadata={"by": "import"}, timestamp=TS, pinned=True
        )
    assert versions.property("note").mint_cutoff() == VID
    rows = _rows(config, actor)
    assert rows == {
        "vn/p/note": MARKER,
        f"v/p/note/h/{VID}": HEAD_INLINE,
        FLOOR_NAME: FLOOR,
    }


def test_the_floor_name_is_inside_the_range_a_whole_actor_purge_deletes(
    config: Any, actor: Any
) -> None:
    """A checked fact the floor's name builds on: 4.1's whole-actor purge
    reads ``v/``..``v0`` and deletes every name in it, also when the floor
    is the only row (so a 4.1 wipe leaves none)."""
    from actingweb.versions import VersionStore

    db = get_property(config)
    partition = aid(actor) + "$ver"
    db.set(actor_id=partition, name=FLOOR_NAME, value=FLOOR)
    VersionStore(aid(actor), config).purge()
    assert _rows(config, actor) == {}
    db.set(actor_id=partition, name=FLOOR_NAME, value=FLOOR)
    actor_versions(actor).property("p").take("v")
    VersionStore(aid(actor), config).purge()
    assert _rows(config, actor) == {}


def test_the_floor_name_is_returned_by_no_item_read(config: Any, actor: Any) -> None:
    """A checked fact the floor's name builds on: no item listing, item
    removal or bucket purge reads or removes ``v/f/floor``."""
    from actingweb.versions import VersionStore

    db = get_property(config)
    partition = aid(actor) + "$ver"
    db.set(actor_id=partition, name=FLOOR_NAME, value=FLOOR)
    versions = actor_versions(actor)
    versions.property("p").take("v")
    versions.attribute("notes", "a").take("v")
    versions.list_element("k").take("v")
    versions.attribute_list_element("notes", "k").take("v")
    assert [i.name for i in versions.properties()] == ["p"]
    assert [i.name for i in versions.list_elements()] == ["k"]
    assert versions.buckets() == ["notes"]
    assert len(versions.property("p").all()) == 1
    versions.property("p").remove_all()
    versions.list_element("k").remove_all()
    VersionStore(aid(actor), config).purge_bucket("notes")
    VersionStore(aid(actor), config).purge_buckets()
    assert db.get(actor_id=partition, name=FLOOR_NAME) == FLOOR
    VersionStore(aid(actor), config).purge()
