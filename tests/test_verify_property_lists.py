"""``actingweb-verify-property-lists`` and data a later library version
stored: newer-format items are reported on a line of their own and never
repaired (AC-27), and side-partition rows named for a list with no meta row
are reported and kept (AC-45)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from actingweb.maintenance import verify_property_lists as script
from actingweb.property_list import ListProperty
from actingweb.property_list_span import AUX_SUFFIX
from tests.test_property_list_integrity import FakePropertyDb, _FakePropertyList

ACTOR = "actor-verify-newer"
AUX = ACTOR + AUX_SUFFIX


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> dict[Any, Any]:
    fake: dict[Any, Any] = {}
    monkeypatch.setattr(
        "actingweb.property_list.get_property", lambda config: FakePropertyDb(fake)
    )
    monkeypatch.setattr(
        "actingweb.property.get_property_list",
        lambda config: _FakePropertyList(fake),
        raising=False,
    )
    return fake


def _newer_head(store: dict[Any, Any]) -> None:
    lst = ListProperty(actor_id=ACTOR, name="notes", config=object())
    for item in ("a", "b"):
        lst.append(item)
    name = sorted(n for (a, n) in store if a == ACTOR and "-#" in n)[0]
    store[(ACTOR, name)] = json.dumps({"__aw_env": 1, "need": ["future"], "v": "later"})


def test_sweep_and_repair_keep_the_head_and_every_side_row(
    store: dict[Any, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    _newer_head(store)
    store[(AUX, "list:notes-$future-0001")] = "later-version-row"
    before = dict(store)
    newer: list[str] = []
    checked, unhealthy, errored = script.sweep_actor(
        ACTOR,
        object(),
        True,
        script.RateLimiter(0),
        sweep_spans=True,
        newer=newer,
    )
    assert (checked, unhealthy, errored) == (1, 0, 0)
    assert newer == [f"actor={ACTOR} list=notes"]
    assert "NEWER FORMAT" in capsys.readouterr().out
    assert dict(store) == before


def test_side_rows_of_a_list_without_meta_are_reported_not_removed(
    store: dict[Any, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    ListProperty(actor_id=ACTOR, name="kept", config=object()).append("a")
    store[(AUX, "list:gone-$future-0001")] = "later-version-row"
    store[(AUX, "list:gone-$span-0000000000000-0000000000000000-p0000")] = "x"
    before = dict(store)
    script.sweep_actor(ACTOR, object(), False, script.RateLimiter(0), spans=True)
    out = capsys.readouterr().out
    assert "list=gone: 2 side-partition row(s)" in out
    assert "list=kept" not in out
    assert dict(store) == before


def _config(max_bytes: int) -> Any:
    from actingweb.config import Config

    return Config(
        database="dynamodb",
        list_item_span_threshold=2_000,
        list_item_max_bytes=max_bytes,
    )


def _over_the_commands_ceiling(store: dict[Any, Any]) -> ListProperty:
    """A spanned item stored under a raised ceiling (20,000 bytes), larger
    than the 5,000-byte ceiling the command's own configuration has."""
    lst = ListProperty(actor_id=ACTOR, name="big", config=_config(20_000))
    lst.append({"body": "x" * 10_000})
    return lst


def test_an_item_over_the_commands_ceiling_is_verified(
    store: dict[Any, Any],
) -> None:
    """A pin (4.0.0, list-hooks plan, AC-30): the ceiling is checked on new
    writes only, so verifying with a lower one reports the list healthy."""
    _over_the_commands_ceiling(store)
    checked, unhealthy, errored = script.sweep_actor(
        ACTOR, _config(5_000), False, script.RateLimiter(0), spans=True
    )
    assert (checked, unhealthy, errored) == (1, 0, 0)


def test_an_item_over_the_commands_ceiling_survives_repair(
    store: dict[Any, Any],
) -> None:
    lst = _over_the_commands_ceiling(store)
    script.sweep_actor(
        ACTOR, _config(5_000), True, script.RateLimiter(0), sweep_spans=True
    )
    assert lst.to_list() == [{"body": "x" * 10_000}]


def _declared(max_bytes: int = 20_000) -> Any:
    from actingweb.config import Config

    return Config(
        database="dynamodb",
        list_item_span_threshold=2_000,
        list_item_max_bytes=max_bytes,
        list_head_fields={"property_lists": {"big": ["id"]}},
    )


def test_repair_keeps_head_fields_without_a_declaration(
    store: dict[Any, Any],
) -> None:
    """List-hooks plan, Phase 3 (AC-20): ``--repair`` compacts a list in a
    process with no declaration; the moved head keeps its fields."""
    lst = ListProperty(actor_id=ACTOR, name="big", config=_declared())
    lst.append({"id": "d1", "body": "x" * 10_000})
    ((old_name, head),) = [
        (n, v) for (a, n), v in store.items() if a == ACTOR and "-#" in n
    ]
    # A rank in the rebalance warning zone, so --repair compacts the list.
    del store[(ACTOR, old_name)]
    store[(ACTOR, "list:big-#a0" + "V" * 140)] = head
    old_gen = json.loads(head)["span"]["gen"]
    _, _, errored = script.sweep_actor(
        ACTOR, _config(20_000), True, script.RateLimiter(0)
    )
    assert errored == 0
    ((handle, _),) = ListProperty(
        actor_id=ACTOR, name="big", config=_declared()
    ).items_with_handles(resolve=False)
    new_head = json.loads(handle.raw_value)
    assert new_head["span"]["gen"] != old_gen
    assert handle.head_fields == {"id": "d1"}
    assert lst.to_list() == [{"id": "d1", "body": "x" * 10_000}]


def test_head_field_counts_are_reported(
    store: dict[Any, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """List-hooks plan, Phase 3 (AC-48)."""
    ListProperty(actor_id=ACTOR, name="big", config=_config(20_000)).append(
        {"id": "old", "body": "x" * 10_000}
    )
    lst = ListProperty(actor_id=ACTOR, name="big", config=_declared())
    lst.append({"id": "new", "body": "y" * 10_000})
    lst.append("small")
    report = lst.verify()
    assert report["spanned_items"] == 2
    assert report["spanned_items_with_head"] == 1
    assert report["spanned_items_without_head"] == 1
    import logging

    with caplog.at_level(logging.INFO):
        script.sweep_actor(ACTOR, _declared(), False, script.RateLimiter(0))
    text = caplog.text
    assert "spanned_items_with_head=1" in text
    assert "spanned_items_without_head=1" in text
    assert '"new"' not in text and "'new'" not in text  # never a head's content
