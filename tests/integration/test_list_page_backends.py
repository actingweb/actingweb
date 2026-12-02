"""``page()`` on the run's real backend (``DATABASE_BACKEND``)
(thoughts/plans/2026-12-02-bounded-list-read.md, Phase 2; AC-6, AC-7,
AC-27).
"""

from __future__ import annotations

import os
import uuid
from typing import Any

import pytest

from actingweb.attribute_list import ListAttribute
from actingweb.db import get_attribute
from actingweb.interface.app import ActingWebApp
from actingweb.property_list import ListProperty
from tests._read_counters import count_dynamodb_operations

pytestmark = pytest.mark.xdist_group(name="list_page")

BACKEND = os.environ.get("DATABASE_BACKEND", "dynamodb")


@pytest.fixture(scope="module")
def config(docker_services, setup_database, worker_info) -> Any:  # noqa: ARG001
    if BACKEND == "postgresql":
        os.environ["PG_DB_PREFIX"] = worker_info["db_prefix"]
        os.environ["PG_DB_SCHEMA"] = "public"
    return (
        ActingWebApp(
            aw_type="urn:actingweb:test:list_page",
            database=BACKEND,
            fqdn="test.example.com",
            proto="http://",
        )
        .with_unique_creator(False)
        .get_config()
    )


def _ids(page: Any) -> list[int]:
    return [item["i"] for item in page.items]


@pytest.fixture
def actor() -> str:
    return f"lp-{uuid.uuid4().hex}"


@pytest.mark.skipif(BACKEND != "dynamodb", reason="DynamoDB scanned rows")
def test_a_page_of_a_long_list_scans_n_plus_two_rows(
    config: Any, actor: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-6: the rows a page scans do not grow with the list."""
    lst = ListProperty(actor, "long", config)
    lst.extend([{"i": i} for i in range(300)])
    try:
        older = ListProperty(actor, "long", config).page(5).older
        middle = ListProperty(actor, "long", config).page(150).older
        kwargs: dict[str, Any]
        for kwargs in ({}, {"before": older}, {"after": middle}):
            counts = count_dynamodb_operations(monkeypatch)
            page = ListProperty(actor, "long", config).page(5, **kwargs)
            assert len(page.items) == 5
            assert counts.scanned <= 7, (kwargs, counts.scanned)
    finally:
        lst.delete()


@pytest.mark.parametrize("kind", ["property", "attribute"])
def test_newest_before_after_on_both_backends(
    config: Any, actor: str, kind: str
) -> None:
    """AC-1, AC-3, AC-5, AC-7: the same pages on the real backend."""

    def make() -> Any:
        if kind == "property":
            return ListProperty(actor, "notes", config)
        return ListAttribute(actor, "pages", "notes", config)

    make().extend([{"i": i} for i in range(12)])
    try:
        newest = make().page(4)
        assert _ids(newest) == [8, 9, 10, 11] and newest.has_older is True
        older = make().page(4, before=newest.older)
        assert _ids(older) == [4, 5, 6, 7]
        assert _ids(make().page(10, before=older.older)) == [0, 1, 2, 3]
        make().extend([{"i": 12}, {"i": 13}])
        newer = make().page(10, after=newest.newer)
        assert _ids(newer) == [12, 13] and newer.has_newer is False
    finally:
        make().delete()


@pytest.mark.skipif(BACKEND != "dynamodb", reason="DynamoDB composite keys")
def test_an_attribute_page_skips_a_colliding_bucket(config: Any, actor: str) -> None:
    """AC-27: bucket ``a`` holds rows named ``b:list:notes-#…``, which share
    bucket ``a:b``'s composite key prefix; they never appear in its page,
    and a run of them longer than one scan cap does not truncate it."""
    lst = ListAttribute(actor, "a:b", "notes", config)
    lst.extend([{"i": i} for i in range(3)])
    db = get_attribute(config)
    ranks = [h.rank for h, _ in lst.items_with_handles()]
    foreign = [f"b:list:notes-#{ranks[0]}{i:03d}" for i in range(40)]
    for name in foreign:
        db.put_attr(actor, "a", name, '"intruder"')
    try:
        page = ListAttribute(actor, "a:b", "notes", config).page(2)
        assert _ids(page) == [1, 2] and not page.truncated
        older = ListAttribute(actor, "a:b", "notes", config).page(5, before=page.older)
        assert _ids(older) == [0] and older.has_older is False
        newer = ListAttribute(actor, "a:b", "notes", config).page(5, after=older.older)
        assert _ids(newer) == [1, 2]
    finally:
        db.delete_attrs(actor, "a", foreign)
        lst.delete()
