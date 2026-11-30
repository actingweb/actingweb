"""A peer that may read a list sees the owner's handles and head fields
(list-hooks plan, Phase 3, AC-28): the authenticated list view passes the
body-free reads through unchanged, and gates ``refresh_head_fields()`` as a
write."""

from typing import Any
from unittest.mock import Mock, patch

import pytest

from actingweb.config import Config
from actingweb.interface.authenticated_views import (
    AuthContext,
    AuthenticatedPropertyListStore,
    PermissionError,
)
from actingweb.interface.property_store import NotifyingListProperty
from actingweb.permission_evaluator import PermissionResult
from actingweb.property_list import ListProperty
from tests.test_authenticated_views import _list_store_evaluator
from tests.test_property_list_integrity import FakePropertyDb
from tests.test_property_list_spans import ACTOR, actor_rows

NAME = "docs"


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> dict[Any, Any]:
    rows: dict[Any, Any] = {}
    monkeypatch.setattr(
        "actingweb.property_list.get_property", lambda config: FakePropertyDb(rows)
    )
    return rows


def _config() -> Config:
    return Config(
        database="dynamodb",
        list_item_span_threshold=2_000,
        list_item_max_bytes=20_000,
        list_head_fields={"property_lists": {NAME: ["id", "title"]}},
    )


def _peer_view(config: Config) -> Any:
    owner = NotifyingListProperty(ListProperty(ACTOR, NAME, config), NAME)
    lists = Mock()
    lists.docs = owner
    auth_store = AuthenticatedPropertyListStore(
        lists, AuthContext(peer_id="peer123"), ACTOR, config
    )
    return auth_store.docs


def test_a_reading_peer_gets_the_owners_handles_and_fields(
    store: dict[Any, Any],
) -> None:
    config = _config()
    owner = ListProperty(ACTOR, NAME, config)
    owner.extend(["small", {"id": "d1", "title": "T", "body": "x" * 5_000}])
    owner_pairs = owner.items_with_handles(resolve=False)
    with patch(
        "actingweb.interface.authenticated_views.get_permission_evaluator"
    ) as get_evaluator:
        _list_store_evaluator(get_evaluator, {"read": PermissionResult.ALLOWED})
        view = _peer_view(config)
        peer_pairs = view.items_with_handles(resolve=False)
        rows_pairs = view.items_with_handles_from_rows(actor_rows(store), resolve=False)
        assert peer_pairs == owner_pairs
        assert rows_pairs == owner_pairs
        assert [h.head_fields for h, _ in peer_pairs] == [
            h.head_fields for h, _ in owner_pairs
        ]
        assert peer_pairs[1][0].head_fields == {"id": "d1", "title": "T"}
        # Refreshing a head is a write: a reading peer may not.
        with pytest.raises(PermissionError):
            view.refresh_head_fields(peer_pairs[1][0])
