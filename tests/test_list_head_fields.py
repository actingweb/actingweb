"""Declared head fields of a spanned list item, on the dict-backed fake
(thoughts/plans/2026-11-29-large-list-items-unhooked-routes-and-bodyless-reads.md,
Phase 3).

Every test runs for a property list and an attribute list (the
``list_class`` parity fixture). A low span threshold (2,000 bytes; ceiling
20,000) makes every item here span; ``RecordingDb`` records every read, so
"no body row is read" is asserted on the call list.
"""

import json
import logging
from collections.abc import Callable, Sequence
from typing import Any

import pytest

from actingweb import UNRESOLVED
from actingweb.config import Config
from actingweb.property_list import ListItemHandle, ListItemSpanError, ListProperty
from actingweb.property_list_span import encoded_size, parse
from tests._attribute_parity import (
    PARITY_BUCKET,
    list_class,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from tests.test_property_list_spans import (
    ACTOR,
    AUX,
    RecordingDb,
    actor_rows,
    aux_reads,
    aux_rows,
    heads,
)

NAME = "docs"
FIELDS = ["id", "title", "folder"]


def _config(
    fields: Sequence[str] | None = FIELDS,
    *,
    max_bytes: int = 1024,
    threshold: int = 2_000,
) -> Config:
    declared: Any = None
    if fields is not None:
        declared = {
            "property_lists": {NAME: list(fields)},
            "attribute_lists": {(PARITY_BUCKET, NAME): list(fields)},
            "max_bytes": max_bytes,
        }
    return Config(
        database="dynamodb",
        list_item_span_threshold=threshold,
        list_item_max_bytes=20_000,
        list_head_fields=declared,
    )


@pytest.fixture
def store() -> dict[Any, Any]:
    return {}


@pytest.fixture
def calls() -> list[tuple[Any, ...]]:
    return []


@pytest.fixture(autouse=True)
def _fake(
    monkeypatch: pytest.MonkeyPatch,
    store: dict[Any, Any],
    calls: list[tuple[Any, ...]],
) -> None:
    monkeypatch.setattr(
        "actingweb.property_list.get_property",
        lambda config: RecordingDb(store, calls),
    )


def _lst(config: Config) -> ListProperty:
    return ListProperty(ACTOR, NAME, config)


def doc(tag: str = "d1", size: int = 5_000, **fields: Any) -> dict[str, Any]:
    item: dict[str, Any] = {"id": tag, "title": f"Title {tag}"}
    item.update(fields)
    item["body"] = "x" * size
    return item


def _spanned(lst: ListProperty) -> list[tuple[ListItemHandle, Any]]:
    return [(h, i) for h, i in lst.items_with_handles(resolve=False) if h.spanned]


def _only_handle(config: Config) -> ListItemHandle:
    spanned = _spanned(_lst(config))
    assert len(spanned) == 1
    return spanned[0][0]


def _gen(store: dict[Any, Any]) -> str:
    """The body generation of the one spanned item."""
    spans = [env.span for env in map(parse, heads(store).values()) if env and env.span]
    assert len(spans) == 1
    return spans[0].gen


# --- AC-17: every write path -------------------------------------------------


def _w_append(lst: ListProperty) -> None:
    lst.append(doc())


def _w_append_indexed(lst: ListProperty) -> None:
    lst.append_indexed(doc())


def _w_append_once(lst: ListProperty) -> None:
    lst.append_once(doc(), key="k1")


def _w_extend(lst: ListProperty) -> None:
    lst.extend(["small", doc()])


def _w_insert(lst: ListProperty) -> None:
    lst.append("small")
    lst.insert(0, doc())


def _w_set(lst: ListProperty) -> None:
    lst.append("small")
    lst[0] = doc()


def _w_update_by_handle(lst: ListProperty) -> None:
    lst.append("small")
    handle, _ = lst.items_with_handles()[0]
    assert lst.update_by_handle(handle, doc())


def _w_update_where(lst: ListProperty) -> None:
    lst.append({"id": "d1"})
    assert lst.update_where("id", "d1", doc()) == [{"id": "d1"}]


WRITE_PATHS: dict[str, Callable[[ListProperty], None]] = {
    "append": _w_append,
    "append_indexed": _w_append_indexed,
    "append_once": _w_append_once,
    "extend": _w_extend,
    "insert": _w_insert,
    "set": _w_set,
    "update_by_handle": _w_update_by_handle,
    "update_where": _w_update_where,
}


@pytest.mark.parametrize("path", list(WRITE_PATHS))
def test_each_write_path_stores_the_declared_fields(
    path: str, calls: list[tuple[Any, ...]]
) -> None:
    config = _config()
    WRITE_PATHS[path](_lst(config))
    calls.clear()
    spanned = _spanned(_lst(config))
    assert len(spanned) == 1
    handle, slot = spanned[0]
    assert slot is UNRESOLVED
    # "folder" is declared but the item has none: absent, not unknown.
    assert handle.head_fields == {"id": "d1", "title": "Title d1"}
    assert handle.head_fields_cut == frozenset()
    assert aux_reads(calls) == []


def test_head_fields_are_read_only_and_not_part_of_equality() -> None:
    config = _config()
    _lst(config).append(doc())
    handle = _only_handle(config)
    assert handle.head_fields is not None
    with pytest.raises(TypeError):
        handle.head_fields["id"] = "other"  # type: ignore[index]
    plain = ListItemHandle(
        rank=handle.rank,
        raw_value=handle.raw_value,
        spanned=True,
        bytes=handle.bytes,
        key_hash=handle.key_hash,
    )
    assert plain == handle
    assert hash(plain) == hash(handle)
    assert "Title" not in repr(handle)


# --- AC-18: no declaration --------------------------------------------------


def test_no_declaration_stores_the_rc4_head(
    store: dict[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pin (green before the change): with no declaration for the list
    the head row is byte for byte the one 4.0.0rc4 writes."""
    gen = "1795966804451-bc7a59188366e0af"
    monkeypatch.setattr("actingweb.list_core.new_gen", lambda: gen)
    other_list_declared = Config(
        database="dynamodb",
        list_item_span_threshold=2_000,
        list_item_max_bytes=20_000,
        list_head_fields={"property_lists": {"other": ["id"]}},
    )
    item = {"id": "d1", "body": "b" * 5000}
    _lst(other_list_declared).append(item)
    (raw,) = heads(store).values()
    assert raw == (
        '{"__aw_env": 1, "span": {"gen": "' + gen + '", "parts": 3, '
        '"bytes": 5024, "sha256": '
        '"6fc95dc90f46c4b6f9dad040e0de1c1f7ef977a55e409a9b0213c0bdf1e1f537"}}'
    )
    assert _only_handle(other_list_declared).head_fields is None


def test_a_declared_list_stores_the_rc5_head(
    store: dict[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pin (span-format plan, AC-25): a declared list stores the head row
    byte for byte as 4.0.0rc5 does for the same item and generation (the
    literal is captured from the tag; see
    ``tests/test_property_list_span_codec.py``)."""
    from tests.test_property_list_span_codec import (
        _RC5_GEN,  # pyright: ignore[reportPrivateUsage]
        _RC5_HEAD,  # pyright: ignore[reportPrivateUsage]
        _RC5_ITEM,  # pyright: ignore[reportPrivateUsage]
        _RC5_NAMES,  # pyright: ignore[reportPrivateUsage]
    )

    monkeypatch.setattr("actingweb.list_core.new_gen", lambda: _RC5_GEN)
    _lst(_config(_RC5_NAMES, max_bytes=256)).append(dict(_RC5_ITEM))
    (raw,) = heads(store).values()
    assert raw == _RC5_HEAD


# --- AC-19: the value changes -----------------------------------------------


def test_an_update_replaces_the_fields() -> None:
    config = _config()
    lst = _lst(config)
    lst.append(doc(folder="inbox"))
    handle = _only_handle(config)
    assert handle.head_fields == {"id": "d1", "title": "Title d1", "folder": "inbox"}
    assert lst.update_by_handle(handle, doc("d2"))
    assert _only_handle(config).head_fields == {"id": "d2", "title": "Title d2"}


def test_shrink_then_grow_rebuilds_the_fields() -> None:
    config = _config()
    lst = _lst(config)
    lst.append(doc(folder="inbox"))
    lst[0] = {"id": "small"}
    handle, slot = lst.items_with_handles(resolve=False)[0]
    assert slot == {"id": "small"}
    assert handle.head_fields is None
    lst[0] = doc("d3", title="New")
    assert _only_handle(config).head_fields == {"id": "d3", "title": "New"}


# --- AC-20: compaction ------------------------------------------------------


def test_a_moved_head_keeps_its_fields(store: dict[Any, Any]) -> None:
    config = _config()
    lst = _lst(config)
    lst.append("small")
    lst.insert(0, doc(folder="inbox"))  # a rank below a0: compact() moves it
    before = _gen(store)
    # The compaction runs in a process with no declaration for the list.
    _lst(_config(None)).compact()
    assert _gen(store) != before
    handle = _only_handle(config)
    assert handle.head_fields == {"id": "d1", "title": "Title d1", "folder": "inbox"}
    assert _lst(config).to_list()[0] == doc(folder="inbox")


# --- AC-21: over the bound ---------------------------------------------------


def test_fields_over_the_bound_are_cut_in_declaration_order(
    caplog: pytest.LogCaptureFixture,
) -> None:
    config = _config(["id", "preview", "title", "folder"], max_bytes=120)
    lst = _lst(config)
    with caplog.at_level(logging.WARNING, logger="actingweb"):
        lst.append(doc(preview="p" * 200))
    handle = _only_handle(config)
    # "preview" would pass the bound; "title" after it still fits.
    assert handle.head_fields == {"id": "d1", "title": "Title d1"}
    assert handle.head_fields_cut == frozenset({"preview"})
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    text = warnings[0].getMessage()
    assert NAME in text and "preview" in text and "120" in text
    assert "p" * 50 not in text  # the WARNING never carries a value


def test_a_head_never_exceeds_the_span_threshold(store: dict[Any, Any]) -> None:
    config = _config(["id", "summary", "title"], max_bytes=4096, threshold=2_000)
    lst = _lst(config)
    lst.append(doc(summary="s" * 1_900))
    (raw,) = heads(store).values()
    assert encoded_size(raw) <= 2_000
    handle = _only_handle(config)
    assert handle.head_fields == {"id": "d1", "title": "Title d1"}
    assert handle.head_fields_cut == frozenset({"summary"})


# --- AC-52: UTF-8 ------------------------------------------------------------


def test_non_ascii_fields_count_utf8_bytes(store: dict[Any, Any]) -> None:
    """The bound counts UTF-8 bytes and the head row holds the text
    unescaped, on this fake (as on both property backends and the
    PostgreSQL attribute backend). The DynamoDB attribute backend re-escapes
    a row's data on store: there only the measurement holds, see
    ``tests/test_attribute_list_head_fields.py``."""
    title = "Привет" * 34  # 204 characters, 408 UTF-8 bytes, 1,224 escaped
    config = _config(["id", "title"], max_bytes=1024)
    _lst(config).append(doc(title=title))
    handle = _only_handle(config)
    assert handle.head_fields == {"id": "d1", "title": title}
    assert handle.head_fields_cut == frozenset()
    (raw,) = heads(store).values()
    assert title in raw  # stored unescaped


def test_the_bound_is_bytes_not_characters(store: dict[Any, Any]) -> None:
    """Verification (AC-52 coverage): 540 characters fit a 1,024 bound,
    1,080 UTF-8 bytes do not, so the field is cut only when bytes count."""
    title = "Привет" * 90
    config = _config(["id", "title"], max_bytes=1024)
    _lst(config).append(doc(title=title))
    handle = _only_handle(config)
    assert handle.head_fields_cut == frozenset({"title"})
    assert handle.head_fields == {"id": "d1"}


# --- AC-22: items that get no head ------------------------------------------


class _NotJson:
    def __repr__(self) -> str:
        return "<not json>"


@pytest.mark.parametrize(
    "item",
    [
        pytest.param(["a list", "x" * 5_000], id="non-dict"),
        pytest.param(
            {"id": "d1", "title": "T", "odd": _NotJson(), "body": "x" * 5_000},
            id="fallback-string",
        ),
        pytest.param(
            {"id": {"nested": 1}, "title": "T", "body": "x" * 5_000},
            id="non-scalar-field",
        ),
        pytest.param(
            {"id": "d1", "title": "lone \ud800 surrogate", "body": "x" * 5_000},
            id="lone-surrogate-field",
        ),
        pytest.param({"id": "d1", "title": "T"}, id="unspanned"),
    ],
)
def test_items_that_get_no_head(item: Any) -> None:
    config = _config()
    lst = _lst(config)
    lst.append(item)
    ((handle, slot),) = lst.items_with_handles(resolve=False)
    assert handle.head_fields is None
    assert handle.head_fields_cut == frozenset()
    if not handle.spanned:
        assert slot == item


# --- AC-24: a changed declaration ----------------------------------------------


def test_a_head_missing_a_declared_field_reads_as_none() -> None:
    _lst(_config(["id", "title"])).append(doc())
    assert _only_handle(_config(["id", "title", "author"])).head_fields is None


def test_an_absent_field_is_absent_not_unknown() -> None:
    _lst(_config(["id", "folder"])).append(doc())
    handle = _only_handle(_config(["id", "folder"]))
    assert handle.head_fields == {"id": "d1"}
    assert handle.head_fields is not None and "folder" not in handle.head_fields


def test_a_cut_field_counts_as_covered() -> None:
    _lst(_config(["id", "preview"], max_bytes=60)).append(doc(preview="p" * 200))
    handle = _only_handle(_config(["id", "preview"]))
    assert handle.head_fields == {"id": "d1"}
    assert handle.head_fields_cut == frozenset({"preview"})


def test_a_narrowed_declaration_filters() -> None:
    _lst(_config(["id", "title"])).append(doc())
    assert _only_handle(_config(["id"])).head_fields == {"id": "d1"}


def test_a_reader_without_a_declaration_gets_all_stored_fields() -> None:
    _lst(_config(["id", "title"])).append(doc())
    assert _only_handle(_config(None)).head_fields == {
        "id": "d1",
        "title": "Title d1",
    }


# --- AC-26: the rows form ---------------------------------------------------


def test_rows_read_matches_the_range_read(
    store: dict[Any, Any], calls: list[tuple[Any, ...]]
) -> None:
    config = _config()
    lst = _lst(config)
    lst.extend(["small", doc("d1"), doc("d2", folder="x")])
    ranged = _lst(config).items_with_handles(resolve=False)
    dump = actor_rows(store)
    calls.clear()
    from_rows = _lst(config).items_with_handles_from_rows(dump, resolve=False)
    assert calls == []  # no read at all
    assert [h for h, _ in from_rows] == [h for h, _ in ranged]
    assert [i for _, i in from_rows] == [i for _, i in ranged]
    assert [h.head_fields for h, _ in from_rows] == [h.head_fields for h, _ in ranged]
    assert from_rows[2][0].head_fields == {
        "id": "d2",
        "title": "Title d2",
        "folder": "x",
    }
    resolved = _lst(config).items_with_handles_from_rows(dump)
    assert [i for _, i in resolved] == ["small", doc("d1"), doc("d2", folder="x")]


def test_a_stale_rows_handle_fails_its_write_cleanly(store: dict[Any, Any]) -> None:
    config = _config()
    lst = _lst(config)
    lst.append(doc("d1"))
    dump = actor_rows(store)
    (stale, _), *_ = _lst(config).items_with_handles_from_rows(dump, resolve=False)
    current, _ = lst.items_with_handles(resolve=False)[0]
    assert lst.update_by_handle(current, doc("d2"))
    bodies = aux_rows(store)
    assert _lst(config).update_by_handle(stale, doc("d3")) is False
    assert aux_rows(store) == bodies  # no body row left by the lost write
    assert _lst(config).to_list() == [doc("d2")]


# --- AC-44: a process without the declaration ---------------------------------


def test_an_update_without_a_declaration_drops_the_fields(
    store: dict[Any, Any],
) -> None:
    _lst(_config()).append(doc())
    undeclared = _lst(_config(None))
    handle = _spanned(undeclared)[0][0]
    assert undeclared.update_by_handle(handle, doc("d2"))
    (raw,) = heads(store).values()
    assert "head" not in json.loads(raw)["span"]
    assert _only_handle(_config()).head_fields is None


# --- AC-46: fields do not prove the body ---------------------------------------


def test_fields_do_not_prove_the_body(store: dict[Any, Any]) -> None:
    config = _config()
    lst = _lst(config)
    lst.append(doc())
    for name in list(aux_rows(store)):
        del store[(AUX, name)]
    handle = _only_handle(config)
    assert handle.head_fields == {"id": "d1", "title": "Title d1"}
    with pytest.raises(ListItemSpanError):
        lst.item_at(handle)


# --- AC-47: refresh ---------------------------------------------------------


def test_refresh_writes_the_head_only(store: dict[Any, Any]) -> None:
    _lst(_config(None)).append(doc(folder="inbox"))
    bodies = aux_rows(store)
    gen = _gen(store)
    config = _config()
    lst = _lst(config)
    handle = _only_handle(config)
    assert handle.head_fields is None
    assert lst.refresh_head_fields(handle) is True
    assert aux_rows(store) == bodies
    assert _gen(store) == gen
    assert _only_handle(config).head_fields == {
        "id": "d1",
        "title": "Title d1",
        "folder": "inbox",
    }
    assert lst.to_list() == [doc(folder="inbox")]


def test_refresh_under_a_concurrent_change(store: dict[Any, Any]) -> None:
    _lst(_config(None)).append(doc())
    config = _config()
    stale = _only_handle(config)
    other = _lst(_config(None))
    assert other.update_by_handle(_spanned(other)[0][0], doc("d2"))
    after = dict(store)
    assert _lst(config).refresh_head_fields(stale) is False
    assert dict(store) == after
    assert _lst(config).to_list() == [doc("d2")]


# --- AC-49: lifecycle --------------------------------------------------------


def test_clear_delete_and_actor_deletion_leave_no_row(store: dict[Any, Any]) -> None:
    config = _config()
    lst = _lst(config)
    lst.extend([doc("d1"), doc("d2")])
    lst.clear()
    assert heads(store) == {}
    assert aux_rows(store) == {}
    lst.extend([doc("d1"), doc("d2")])
    lst.delete()
    assert {n for (a, n) in store if a in (ACTOR, AUX)} == set()


@pytest.mark.property_only("the property v1 format")
def test_the_rows_read_of_a_v1_list_names_the_migration(store: dict[Any, Any]) -> None:
    v1 = ListProperty(ACTOR, NAME, _config())
    store[(ACTOR, f"list:{NAME}-meta")] = json.dumps({"length": 1, "format": 1})
    store[(ACTOR, f"list:{NAME}-0")] = json.dumps("a")
    with pytest.raises(ValueError, match="migrate_to_v2"):
        v1.items_with_handles_from_rows(actor_rows(store))


# --- Review follow-ups ---------------------------------------------------------


def test_a_handle_with_head_fields_copies_pickles_and_asdicts() -> None:
    import copy
    import dataclasses
    import pickle

    config = _config()
    _lst(config).append(doc())
    handle = _only_handle(config)
    assert handle.head_fields is not None
    for twin in (
        copy.copy(handle),
        copy.deepcopy(handle),
        pickle.loads(pickle.dumps(handle)),
    ):
        assert twin == handle
        assert twin.head_fields == handle.head_fields
        with pytest.raises(TypeError):
            twin.head_fields["id"] = "x"  # type: ignore[index]
    as_dict = dataclasses.asdict(handle)
    assert as_dict["head_fields"] == {"id": "d1", "title": "Title d1"}
    assert isinstance(handle.head_fields, dict)
    for mutate in (
        lambda m: m.update(a=1),
        lambda m: m.pop("id"),
        lambda m: m.popitem(),
        lambda m: m.clear(),
        lambda m: m.setdefault("z", 1),
        lambda m: m.__delitem__("id"),
        lambda m: m.__ior__({"z": 1}),
    ):
        with pytest.raises(TypeError):
            mutate(handle.head_fields)


def test_non_string_keys_follow_the_stored_json() -> None:
    """The body is ``json.dumps(item)``: key ``1`` is stored as ``"1"`` and
    ``None`` as ``"null"``, so those declared fields are present, not
    absent."""
    config = _config(["id", "1", "null"])
    _lst(config).append({"id": "d1", 1: "one", None: "nil", "body": "x" * 5_000})
    assert _only_handle(config).head_fields == {"id": "d1", "1": "one", "null": "nil"}


def test_a_head_that_cannot_fit_is_warned_about(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A span threshold that leaves no room for the head's own bookkeeping:
    the item is stored with no head, and one WARNING says so."""
    config = _config(["id", "title"], threshold=200)
    with caplog.at_level(logging.WARNING, logger="actingweb"):
        _lst(config).append(doc())
    assert _only_handle(config).head_fields is None
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    text = warnings[0].getMessage()
    assert "no head" in text and NAME in text and "id, title" in text
    assert "kept" not in text


def test_refresh_reports_a_change_even_when_the_head_is_current(
    store: dict[Any, Any],
) -> None:
    """``True`` means the row holds the head now: when there is nothing to
    write, the row is read back, so a head deleted since the read (its
    bodies left behind) answers ``False``."""
    config = _config()
    _lst(config).append(doc())
    handle = _only_handle(config)
    assert _lst(config).refresh_head_fields(handle) is True  # already current
    for name in list(heads(store)):
        del store[(ACTOR, name)]
    assert _lst(config).refresh_head_fields(handle) is False
