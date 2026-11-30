"""Head fields of attribute lists (list-hooks plan, Phase 3, AC-27): the
attribute declaration, a subscription replica (the receiver's declaration)
and a list converted from the old attribute layout, on the in-memory
attribute backend."""

from typing import Any
from unittest.mock import MagicMock

from actingweb import UNRESOLVED
from actingweb.attribute_list import AttributeListStorage, ListAttribute
from actingweb.remote_storage import RemotePeerStore
from tests.mcp_token_double import make_config
from tests.test_attribute_list import _plant_old

ACTOR = "a" * 32
PEER = "b" * 32
BUCKET = "remote:" + PEER


def _declared(config: Any, attribute_lists: dict[tuple[str, str], list[str]]) -> Any:
    config.list_item_span_threshold = 400
    config.list_head_fields = {"attribute_lists": attribute_lists}
    return config


def _doc(tag: str) -> dict[str, Any]:
    return {"id": tag, "title": f"Title {tag}", "body": "x" * 1_000}


def test_attribute_declaration_precedence() -> None:
    config, _ = make_config()
    _declared(
        config,
        {
            ("remote:*", "docs"): ["id"],
            ("remote:*", "*"): ["title"],
            (BUCKET, "do*"): ["id", "title"],
        },
    )
    assert AttributeListStorage(ACTOR, BUCKET, config).head_field_names("docs") == (
        "id",
        "title",
    )
    assert AttributeListStorage(ACTOR, BUCKET, config).head_field_names("notes") is None
    other = "remote:" + "c" * 32
    assert AttributeListStorage(ACTOR, other, config).head_field_names("docs") == (
        "id",
    )
    assert AttributeListStorage(ACTOR, other, config).head_field_names("x") == (
        "title",
    )
    assert AttributeListStorage(ACTOR, "local", config).head_field_names("docs") is None


def test_an_attribute_list_stores_and_reads_its_fields() -> None:
    config, _ = make_config()
    _declared(config, {("local", "docs"): ["id", "title"]})
    lst = ListAttribute(ACTOR, "local", "docs", config)
    lst.append(_doc("d1"))
    ((handle, slot),) = lst.items_with_handles(resolve=False)
    assert slot is UNRESOLVED
    assert handle.head_fields == {"id": "d1", "title": "Title d1"}
    assert lst.update_by_handle(handle, _doc("d2"))
    ((handle, _),) = lst.items_with_handles(resolve=False)
    assert handle.head_fields == {"id": "d2", "title": "Title d2"}


def test_a_replica_writes_heads_by_the_receivers_declaration() -> None:
    actor = MagicMock()
    actor.id = ACTOR
    actor.config, _ = make_config()
    _declared(actor.config, {("remote:*", "docs"): ["id"]})
    remote = RemotePeerStore(actor, PEER)
    remote.set_list("docs", [])
    result = remote.apply_callback_data(
        {"docs": {"list": "docs", "operation": "append", "item": _doc("d1")}}
    )
    assert "error" not in result["docs"], result
    lst = remote._get_list_store().get("docs")  # noqa: SLF001
    ((handle, slot),) = lst.items_with_handles(resolve=False)
    assert slot is UNRESOLVED
    # The publisher declared nothing; the receiver's declaration decides.
    assert handle.head_fields == {"id": "d1"}


def test_old_layout_conversion_writes_heads() -> None:
    config, store = make_config()
    _plant_old(store, "docs", [_doc("d1"), "small"])
    _declared(config, {("remote:*", "docs"): ["id", "title"]})
    lst = ListAttribute(ACTOR, BUCKET, "docs", config)
    assert lst.convert() is True
    assert lst.to_list() == [_doc("d1"), "small"]
    pairs = ListAttribute(ACTOR, BUCKET, "docs", config).items_with_handles(
        resolve=False
    )
    assert pairs[0][1] is UNRESOLVED
    assert pairs[0][0].head_fields == {"id": "d1", "title": "Title d1"}
    assert pairs[1] == (pairs[1][0], "small")
    assert pairs[1][0].head_fields is None


def test_a_non_ascii_head_on_an_attribute_list() -> None:
    """AC-52 for attribute lists: the bound counts UTF-8 bytes here too, and
    the in-memory backend keeps the head row's text as written. Limit: the
    DynamoDB attribute backend stores a row's data through ``JSONAttribute``,
    which re-encodes it with ASCII escapes, so there the stored row is
    escaped (up to six bytes per character); the span threshold of an
    attribute list already leaves room for that growth. The PostgreSQL
    attribute backend and property lists store the text unescaped."""
    config, store = make_config()
    _declared(config, {("local", "docs"): ["id", "title"]})
    config.list_item_span_threshold = 2_000  # room for a 408-byte field
    title = "Привет" * 34  # 408 UTF-8 bytes; 1,224 if it were escaped
    lst = ListAttribute(ACTOR, "local", "docs", config)
    lst.append({"id": "d1", "title": title, "body": "x" * 5_000})
    ((handle, _),) = lst.items_with_handles(resolve=False)
    assert handle.head_fields == {"id": "d1", "title": title}
    assert handle.head_fields_cut == frozenset()
    rows = store.rows[f"{ACTOR}:local"]
    (head_row,) = [r["data"] for n, r in rows.items() if "-#" in n]
    assert title in head_row
