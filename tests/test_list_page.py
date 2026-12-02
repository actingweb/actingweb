"""A bounded read of a v2 list: ``page(limit, before=, after=)``
(thoughts/plans/2026-12-02-bounded-list-read.md, Phase 2).

Every test runs on the property list and on the attribute list (the
``list_class`` fixture swaps ``ListProperty`` for the attribute-backed
class), both over the in-memory property fake.
"""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest

from actingweb.config import Config
from actingweb.db.exceptions import DbError
from actingweb.list_core import UNRESOLVED, ListMarkerError, ListPage
from actingweb.property_list import ListProperty
from tests._attribute_parity import (
    list_class,  # noqa: F401  # pyright: ignore[reportUnusedImport]
)
from tests.test_property_list_fault_reads import FaultingReadDb
from tests.test_property_list_integrity import _patch_get_property, _seed_list

ACTOR = "actorpage"
NAME = "notes"
BIG = "x" * 5_000


@pytest.fixture
def faults() -> set[str]:
    return set()


@pytest.fixture
def limits() -> list[int]:
    """The ``limit`` of every paged read the fake served."""
    return []


@pytest.fixture
def store(
    monkeypatch: pytest.MonkeyPatch, faults: set[str], limits: list[int]
) -> dict[Any, Any]:
    rows: dict[Any, Any] = {}

    def factory(config: Any) -> FaultingReadDb:
        db = FaultingReadDb(rows, faults)
        db.page_limits = limits  # type: ignore[attr-defined]
        return db

    _patch_get_property(monkeypatch, factory)
    return rows


@pytest.fixture
def config() -> Config:
    return Config(
        database="dynamodb", list_item_span_threshold=2_000, list_item_max_bytes=20_000
    )


def _list(config: Config, name: str = NAME, actor: str = ACTOR) -> ListProperty:
    return ListProperty(actor, name, config)


def _seeded(config: Config, n: int, name: str = NAME) -> ListProperty:
    lst = _list(config, name)
    lst.extend([{"i": i} for i in range(n)])
    return lst


def _ids(page: ListPage) -> list[int]:
    return [item["i"] for item in page.items]


# --- the three directions --------------------------------------------------


def test_newest_page_is_the_last_n_in_order(store: Any, config: Config) -> None:
    """AC-1"""
    _seeded(config, 10)
    page = _list(config).page(4)
    assert _ids(page) == [6, 7, 8, 9]
    assert [h.rank for h, _ in page.entries] == sorted(h.rank for h, _ in page.entries)
    assert _ids(_list(config).page(50)) == list(range(10))


def test_a_page_carries_older_and_newer_markers(store: Any, config: Config) -> None:
    """AC-2"""
    _seeded(config, 5)
    page = _list(config).page(2)
    assert isinstance(page.older, str) and page.older.startswith("m1.")
    assert isinstance(page.newer, str) and page.newer.startswith("m1.")
    empty = _list(config, "other").page(2)
    assert empty.older is None and isinstance(empty.newer, str)


def test_before_returns_the_preceding_items_without_overlap(
    store: Any, config: Config
) -> None:
    """AC-3"""
    _seeded(config, 10)
    first = _list(config).page(4)
    second = _list(config).page(4, before=first.older)
    third = _list(config).page(4, before=second.older)
    assert _ids(second) == [2, 3, 4, 5]
    assert _ids(third) == [0, 1]
    seen = _ids(third) + _ids(second) + _ids(first)
    assert seen == list(range(10))


def test_has_older_at_the_start_and_at_n_and_n_plus_one(
    store: Any, config: Config
) -> None:
    """AC-4"""
    _seeded(config, 4)
    assert _list(config).page(4).has_older is False
    assert _list(config).page(3).has_older is True
    _list(config).append({"i": 4})
    assert _list(config).page(5).has_older is False
    page = _list(config).page(2)
    assert _list(config).page(3, before=page.older).has_older is False
    assert _list(config).page(2, before=page.older).has_older is True


def test_has_newer_on_a_full_after_page(store: Any, config: Config) -> None:
    """AC-4"""
    _seeded(config, 6)
    start = _list(config).page(1, before=_list(config).page(5).older)
    assert _ids(start) == [0]
    nxt = _list(config).page(2, after=start.newer)
    assert _ids(nxt) == [1, 2] and nxt.has_newer is True
    rest = _list(config).page(3, after=nxt.newer)
    assert _ids(rest) == [3, 4, 5] and rest.has_newer is False


def test_uncomputed_flags_are_none(store: Any, config: Config) -> None:
    """AC-4"""
    _seeded(config, 3)
    newest = _list(config).page(2)
    assert newest.has_newer is None
    after = _list(config).page(2, after=newest.older)
    assert after.has_older is None


def test_after_returns_the_following_items_oldest_first(
    store: Any, config: Config
) -> None:
    """AC-5"""
    _seeded(config, 3)
    page = _list(config).page(3)
    _list(config).extend([{"i": 3}, {"i": 4}, {"i": 5}])
    assert _ids(_list(config).page(2, after=page.newer)) == [3, 4]


def test_after_returns_an_append_at_a_reissued_rank(store: Any, config: Config) -> None:
    """AC-5: the newest item deleted, a different one appended at the same
    rank; the newer page returns it."""
    _seeded(config, 3)
    page = _list(config).page(3)
    rank = page.entries[-1][0].rank
    del _list(config)[2]
    _list(config).append({"i": 99})
    assert _list(config).page(1).entries[0][0].rank == rank  # reissued
    assert _ids(_list(config).page(5, after=page.newer)) == [99]


def test_an_unchanged_marked_item_is_not_repeated(store: Any, config: Config) -> None:
    _seeded(config, 3)
    page = _list(config).page(3)
    later = _list(config).page(5, after=page.newer)
    assert later.items == [] and later.has_newer is False


# --- edges ---------------------------------------------------------------


def test_an_empty_or_missing_list_pages_empty_and_creates_nothing(
    store: dict[Any, Any], config: Config
) -> None:
    """AC-8"""
    page = _list(config, "missing").page(5)
    assert page.items == [] and page.has_older is False and page.older is None
    assert page.newer.startswith("m1.")
    assert store == {}
    assert _list(config, "missing").page(5, after=page.newer).items == []
    assert store == {}


def test_paging_from_a_deleted_marked_item(store: Any, config: Config) -> None:
    """AC-9"""
    _seeded(config, 8)
    page = _list(config).page(3)  # 5, 6, 7
    del _list(config)[5]
    assert _ids(_list(config).page(3, before=page.older)) == [2, 3, 4]
    middle = _list(config).page(1, before=_list(config).page(5).older)  # 1
    lst = _list(config)
    lst.remove({"i": 1})
    assert _ids(_list(config).page(2, after=middle.newer)) == [2, 3]


def test_a_marker_string_works_on_a_new_instance(store: Any, config: Config) -> None:
    """AC-10"""
    _seeded(config, 6)
    marker = str(_list(config).page(2).older)
    again = ListProperty(ACTOR, NAME, config).page(2, before=marker)
    assert _ids(again) == [2, 3]


def _decode(marker: str) -> dict[str, str]:
    body = marker[3:]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def _encode(fields: dict[str, Any]) -> str:
    raw = json.dumps(fields, separators=(",", ":"), sort_keys=True).encode()
    return "m1." + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def test_the_golden_marker(store: Any, config: Config) -> None:
    """AC-10: the wire form is fixed."""
    _seeded(config, 1)
    page = _list(config).page(1)
    fields = _decode(str(page.older))
    assert set(fields) == {"s", "r", "d"}
    assert fields["r"] == page.entries[0][0].rank
    assert len(fields["s"]) == 32 and len(fields["d"]) == 64
    assert _encode(fields) == page.older
    start = _decode(_list(config, "missing").page(1).newer)
    assert start["r"] == "" and start["d"] == ""


def test_a_marker_for_another_list_actor_or_bucket_is_refused(
    store: Any, config: Config, limits: list[int]
) -> None:
    """AC-11"""
    _seeded(config, 3)
    _seeded(config, 3, name="other")
    marker = _list(config, "other").page(1).older
    mine = _list(config).page(1).older
    limits.clear()
    with pytest.raises(ListMarkerError) as caught:
        _list(config).page(1, before=marker)
    assert caught.value.reason == "foreign"
    with pytest.raises(ListMarkerError):
        _list(config, actor="someoneelse").page(1, after=mine)
    assert limits == []


@pytest.mark.property_only("explicit classes")
def test_a_marker_for_the_other_list_kind_is_refused(
    store: Any, config: Config
) -> None:
    """AC-11: a property list's marker on an attribute list of the same
    name, and back."""
    from tests._attribute_parity import AttributeParityList

    ListProperty(ACTOR, NAME, config).extend([1, 2])
    AttributeParityList(ACTOR, NAME, config).extend([1, 2])
    prop = ListProperty(ACTOR, NAME, config).page(1).older
    attr = AttributeParityList(ACTOR, NAME, config).page(1).older
    with pytest.raises(ListMarkerError):
        AttributeParityList(ACTOR, NAME, config).page(1, before=prop)
    with pytest.raises(ListMarkerError):
        ListProperty(ACTOR, NAME, config).page(1, before=attr)


_MALFORMED: list[Any] = [
    "",
    "m1.",
    "m2." + "A" * 10,
    "m1.!!!",
    "m1." + "A" * 700,
    "m1." + base64.urlsafe_b64encode(b"[" * 300).decode(),
    "m1." + base64.urlsafe_b64encode(b"not json").decode(),
    _encode({"s": "0" * 32, "r": "a0"}),
    _encode({"s": "0" * 32, "r": "a0", "d": "", "x": ""}),
    _encode({"s": "0" * 32, "r": 5, "d": ""}),
    _encode({"s": "0" * 32, "r": "a-0", "d": "0" * 64}),
    _encode({"s": "0" * 32, "r": "a" * 200, "d": "0" * 64}),
    _encode({"s": "0" * 32, "r": "a0", "d": "nothex"}),
    _encode({"s": "0" * 32, "r": "", "d": "0" * 64}),
    "m1.éééé",
    "m1.AAAA*AAAA",
    5,
]


@pytest.mark.parametrize("marker", _MALFORMED)
def test_a_malformed_marker_is_refused_before_any_read(
    store: Any, config: Config, limits: list[int], marker: Any
) -> None:
    """AC-11"""
    _seeded(config, 3)
    limits.clear()
    with pytest.raises(ListMarkerError) as caught:
        _list(config).page(2, before=marker)
    assert caught.value.reason == "malformed"
    assert str(caught.value) == "marker is malformed"
    assert limits == []


def test_the_refusal_holds_no_marker_text(store: Any, config: Config) -> None:
    """AC-11"""
    _seeded(config, 2)
    _seeded(config, 2, name="other")
    marker = str(_list(config, "other").page(1).older)
    with pytest.raises(ListMarkerError) as caught:
        _list(config).page(1, before=marker)
    assert (
        str(caught.value)
        == "marker was issued for another list; read page(limit) again"
    )
    assert marker not in repr(caught.value)


def test_an_edited_rank_is_a_position(store: Any, config: Config) -> None:
    """AC-11: a rank edited within the same list pages from that position."""
    _seeded(config, 4)
    fields = _decode(str(_list(config).page(1).older))
    fields["r"] = "a0V"  # between ranks, still the list's scope
    page = _list(config).page(10, before=_encode(fields))
    assert all(h.rank < "a0V" for h, _ in page.entries)


def test_an_insert_into_a_read_range_is_not_returned(
    store: Any, config: Config
) -> None:
    """AC-12, both directions."""
    _seeded(config, 6)
    first = _list(config).page(2)  # 4, 5
    _list(config).insert(5, {"i": 45})  # between 4 and 5: already read
    older = _list(config).page(10, before=first.older)
    assert _ids(older) == [0, 1, 2, 3]
    start = _list(config).page(1, before=_list(config).page(6).older)  # 0
    forward = _list(config).page(2, after=start.newer)  # 1, 2
    assert _ids(forward) == [1, 2]
    _list(config).insert(2, {"i": 15})  # between 1 and 2: already read
    rest = _list(config).page(10, after=forward.newer)
    assert _ids(rest) == [3, 4, 45, 5]


def test_a_spanned_item_is_returned_whole(store: Any, config: Config) -> None:
    """AC-13"""
    lst = _list(config)
    lst.extend([{"i": 0}, {"i": 1, "body": BIG}])
    page = _list(config).page(2)
    assert page.items[1] == {"i": 1, "body": BIG}
    assert page.entries[1][0].spanned


def test_a_body_free_page_reads_no_body_row(
    store: Any, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-14"""
    _list(config).extend([{"i": 0}, {"i": 1, "body": BIG}])
    from actingweb import list_core

    def no_body(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a body row was read")

    monkeypatch.setattr(list_core.ListCore, "_read_span", no_body)
    page = _list(config).page(2, resolve=False)
    handle, slot = page.entries[1]
    assert slot is UNRESOLVED and handle.spanned and handle.bytes
    assert page.entries[0][1] == {"i": 0}


@pytest.mark.property_only("a v1 list is a property list's")
def test_a_v1_list_is_refused_naming_migrate(
    store: dict[Any, Any], config: Config
) -> None:
    """AC-15"""
    _seed_list(store, ACTOR, NAME, ["a", "b"])
    with pytest.raises(ValueError, match="migrate_to_v2"):
        _list(config).page(1)


def test_an_updated_marked_item_returns_on_after(store: Any, config: Config) -> None:
    """AC-18"""
    _seeded(config, 3)
    page = _list(config).page(3)
    _list(config)[2] = {"i": 2, "edited": True}
    again = _list(config).page(5, after=page.newer)
    assert again.items == [{"i": 2, "edited": True}]


def test_compact_between_pages_is_not_detected(store: Any, config: Config) -> None:
    """AC-19: a documented limit. The marker is accepted and pages by the
    old rank's position."""
    lst = _list(config)
    for i in range(30):
        lst.insert(0, {"i": 29 - i})  # front inserts grow the ranks
    before_ranks = [h.rank for h, _ in _list(config).items_with_handles()]
    page = _list(config).page(5)
    _list(config).compact()
    after_ranks = [h.rank for h, _ in _list(config).items_with_handles()]
    assert after_ranks != before_ranks  # precondition: ranks moved
    older = _list(config).page(5, before=page.older)  # no error
    assert isinstance(older, ListPage)


def test_an_identical_reappend_is_not_returned(store: Any, config: Config) -> None:
    """AC-23: a documented limit."""
    _seeded(config, 3)
    page = _list(config).page(3)
    del _list(config)[2]
    _list(config).append({"i": 2})
    assert _list(config).page(5, after=page.newer).items == []


def test_an_empty_after_page_keeps_the_position(store: Any, config: Config) -> None:
    """AC-24"""
    _seeded(config, 3)
    page = _list(config).page(3)
    empty = _list(config).page(5, after=page.newer)
    assert empty.items == [] and empty.newer == page.newer
    _list(config).append({"i": 3})
    assert _ids(_list(config).page(5, after=empty.newer)) == [3]


@pytest.mark.parametrize("limit", [0, 1001, True, 2.0, -1, None, "5"])
def test_limit_and_both_markers_are_refused(
    store: Any, config: Config, limits: list[int], limit: Any
) -> None:
    """AC-25"""
    _seeded(config, 3)
    limits.clear()
    with pytest.raises(ValueError):
        _list(config).page(limit)
    marker = _list(config).page(1).older
    limits.clear()
    with pytest.raises(ValueError):
        _list(config).page(1, before=marker, after=marker)
    assert limits == []


def test_a_page_raises_on_a_fault(store: Any, config: Config, faults: set[str]) -> None:
    """AC-26 (the range read)."""
    _seeded(config, 3)
    faults.add("get_range_page")
    with pytest.raises(DbError):
        _list(config).page(2)


def test_a_page_asks_for_at_most_n_plus_two_rows(
    store: Any, config: Config, limits: list[int]
) -> None:
    """AC-6, on the lists: one paged read, no full range read."""
    _seeded(config, 50)
    limits.clear()
    _list(config).page(5)
    assert sum(limits) <= 7 and len(limits) == 1
    marker = _list(config).page(5).older
    limits.clear()
    _list(config).page(5, after=marker)
    assert sum(limits) <= 7


# --- foreign rows and the edges of the rank range ---------------------------


@pytest.mark.property_only("a v1 sibling is a property list")
def test_a_run_of_foreign_rows_longer_than_the_page(
    store: dict[Any, Any], config: Config, limits: list[int]
) -> None:
    """A 50-item v1 list ``notes-#bar`` sits inside v2 ``notes``' range."""
    lst = _list(config)
    lst.extend([{"i": i} for i in range(6)])
    _seed_list(store, ACTOR, f"{NAME}-#bar", list(range(50)))
    limits.clear()
    newest = _list(config).page(5)
    assert _ids(newest) == [1, 2, 3, 4, 5] and not newest.truncated
    older = _list(config).page(5, before=newest.older)
    assert _ids(older) == [0]
    forward = _list(config).page(5, after=older.newer)
    assert _ids(forward) == [1, 2, 3, 4, 5]
    assert sum(limits) < 60


def test_ranks_at_the_range_edges(store: Any, config: Config) -> None:
    """Edited markers at the lowest and highest ranks page correctly."""
    _seeded(config, 3)
    fields = _decode(str(_list(config).page(1).older))
    fields["r"] = "0"  # below every rank
    low = _encode(fields)
    assert _list(config).page(5, before=low).items == []
    assert _ids(_list(config).page(5, after=low)) == [0, 1, 2]
    fields["r"] = "z" * 10  # above every rank
    high = _encode(fields)
    assert _ids(_list(config).page(5, before=high)) == [0, 1, 2]
    assert _list(config).page(5, after=high).items == []


@pytest.mark.property_only("rows planted in the property store")
def test_a_stray_row_without_a_dash_does_not_stall_a_page(
    store: dict[Any, Any], config: Config
) -> None:
    """Outside voice on Phase 2: a non-rank row with no '-' in the range is
    stepped past, not read again on every pass."""
    _seeded(config, 4)
    store[(ACTOR, f"list:{NAME}-#")] = "stray"
    store[(ACTOR, f"list:{NAME}-#a0!x")] = "stray"
    page = _list(config).page(10)
    assert _ids(page) == [0, 1, 2, 3] and not page.truncated
    start = _list(config).page(1, before=_list(config).page(3).older)
    assert _ids(_list(config).page(10, after=start.newer)) == [1, 2, 3]


def test_an_empty_page_of_deleted_spanned_items_keeps_its_markers(
    store: Any, config: Config
) -> None:
    """Outside voice on Phase 2: every chosen item deleted between head and
    body read leaves an empty page whose older marker still pages on."""
    from actingweb import list_core

    _list(config).extend([{"i": 0}, {"i": 1, "body": BIG}, {"i": 2, "body": BIG}])

    def gone(self: Any, *_a: Any, **_k: Any) -> Any:
        raise list_core._ItemGone("deleted meanwhile")  # pyright: ignore[reportPrivateUsage]

    from unittest.mock import patch

    with patch.object(list_core.ListCore, "_resolve", gone):
        page = _list(config).page(2)
    assert page.items == [] and page.has_older is True
    assert page.older is not None
    assert _ids(_list(config).page(5, before=page.older)) == [0]


@pytest.mark.property_only("a v1 sibling is a property list")
def test_a_capped_page_is_marked_truncated(
    store: dict[Any, Any], config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-28: the pass cap stops a page early and says so; a page read to
    its limit or to the list's end does not."""
    from actingweb import list_core

    _seeded(config, 6)
    assert _list(config).page(3).truncated is False  # to its limit
    assert _list(config).page(50).truncated is False  # to the end
    for base in ("b", "c", "d"):  # three v1 blocks above every rank
        _seed_list(store, ACTOR, f"{NAME}-#{base}", ["v1"])
    control = _list(config).page(3)  # the real cap passes the blocks
    assert control.truncated is False and len(control.items) == 3
    monkeypatch.setattr(list_core, "_PAGE_MAX_PASSES", 2)
    page = _list(config).page(3)
    assert page.truncated is True and page.items == []
