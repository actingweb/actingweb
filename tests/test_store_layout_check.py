"""``check_ready()``'s store-layout check (4.0.0, list-hooks plan, AC-51):
a store a later release has re-laid (its operator step recorded a layout
above this release's) refuses start-up; no marker, or this release's
layout, starts; a marker that cannot be read fails closed."""

from __future__ import annotations

from typing import Any
from unittest import mock

import pytest

from actingweb.constants import (
    READINESS_BUCKET,
    READINESS_STORE,
    STORE_LAYOUT,
    STORE_LAYOUT_MARKER,
)
from actingweb.db.exceptions import DbError
from actingweb.interface import StoreLayoutNewer, StoreNotReady
from actingweb.interface.app import ActingWebApp


def _app(monkeypatch: pytest.MonkeyPatch, answer: Any) -> tuple[ActingWebApp, Any]:
    """An app whose other checks pass and whose marker read answers
    ``answer`` (a row, None, or an exception to raise)."""
    app = ActingWebApp(aw_type="urn:actingweb:test:layout", fqdn="test.example.com")
    monkeypatch.setattr(app, "_prewarm_dynamodb_tables", lambda: None)
    for name in (
        "_check_property_lookup_ready",
        "_check_unique_creator_ready",
        "_check_attribute_schema_ready",
        "_check_email_as_creator_ready",
    ):
        monkeypatch.setattr(app, name, lambda: None)
    monkeypatch.setattr("actingweb.interface.app.time.sleep", lambda s: None)
    store = mock.Mock()
    if isinstance(answer, BaseException):
        store.get_attr_strict.side_effect = answer
    else:
        store.get_attr_strict.return_value = answer
    monkeypatch.setattr("actingweb.db.get_attribute", lambda config: store)
    return app, store


def test_the_marker_bucket_cannot_be_re_keyed() -> None:
    """A later attribute re-key escapes ``:`` and ``%`` in a bucket name; the
    marker's bucket holds neither, so its key never moves."""
    assert ":" not in READINESS_BUCKET and "%" not in READINESS_BUCKET
    assert ":" not in READINESS_STORE and "%" not in READINESS_STORE
    assert STORE_LAYOUT == 1


@pytest.mark.parametrize(
    "data,named",
    [
        ({"layout": 2, "by": "4.3.0", "why": "attribute keys re-keyed"}, "4.3.0"),
        ({"layout": 7}, "a later release"),
        ({"version": "x"}, "no layout number"),
        ({"layout": "2"}, "no layout number"),
    ],
)
def test_a_newer_layout_refuses_start(
    monkeypatch: pytest.MonkeyPatch, data: dict[str, Any], named: str
) -> None:
    app, store = _app(monkeypatch, {"data": data})
    with pytest.raises(StoreLayoutNewer, match=named) as e:
        app.check_ready()
    assert e.value.unavailable is False
    store.get_attr_strict.assert_called_with(
        READINESS_STORE, READINESS_BUCKET, STORE_LAYOUT_MARKER
    )
    if "why" in data:
        assert data["why"] in str(e.value)


@pytest.mark.parametrize("answer", [None, {"data": {"layout": 1, "by": "4.0.0"}}])
def test_no_marker_or_current_layout_starts(
    monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    app, store = _app(monkeypatch, answer)
    app.check_ready()
    assert store.get_attr_strict.call_count == 1
    app.check_ready()
    assert store.get_attr_strict.call_count == 1  # read once per process


def test_an_unreadable_marker_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    app, store = _app(monkeypatch, DbError("throttled"))
    with pytest.raises(StoreLayoutNewer, match="could not be read") as e:
        app.check_ready()
    assert isinstance(e.value, StoreNotReady)
    assert e.value.unavailable is True
    assert store.get_attr_strict.call_count == 3  # retried, as the other checks


def test_a_refused_layout_runs_no_other_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review finding: the layout is checked first and alone, so a re-laid
    store that looks empty is not marked or enabled in the old layout
    before the refusal."""
    app, _ = _app(monkeypatch, {"data": {"layout": 2, "by": "4.3.0"}})
    ran: list[str] = []
    for name in (
        "_check_property_lookup_ready",
        "_check_unique_creator_ready",
        "_check_attribute_schema_ready",
        "_check_email_as_creator_ready",
    ):
        monkeypatch.setattr(app, name, lambda name=name: ran.append(name))
    with pytest.raises(StoreLayoutNewer):
        app.check_ready()
    assert ran == []


@pytest.mark.parametrize("row", [{"data": None}, {"data": "2"}, {"data": [2]}])
def test_the_command_and_the_start_agree_on_an_unreadable_marker(
    monkeypatch: pytest.MonkeyPatch, row: Any
) -> None:
    """Review finding: a row that is present but holds no layout number
    refuses at start-up and in ``actingweb-check-ready`` alike."""
    from actingweb.maintenance.check_ready import layout_refusal

    assert layout_refusal(row) is not None
    app, _ = _app(monkeypatch, row)
    with pytest.raises(StoreLayoutNewer):
        app.check_ready()
