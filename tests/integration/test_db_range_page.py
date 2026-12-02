"""The paged range reads ``get_range_page`` / ``get_attr_range_page``
(thoughts/plans/2026-12-02-bounded-list-read.md, Phase 1; AC-6, AC-7,
AC-27, AC-28): ordered, limited, resumable from an exclusive start, bounded
in what they scan, on the run's real backend (``DATABASE_BACKEND``).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from actingweb.db import get_attribute, get_property
from actingweb.interface.app import ActingWebApp

pytestmark = pytest.mark.xdist_group(name="range_page")

BACKEND = os.environ.get("DATABASE_BACKEND", "dynamodb")
ROWS = 5000
LOWER = "list:r-#"
UPPER = "list:r-$"
B = "pages"


def _name(i: int) -> str:
    return f"{LOWER}{i:06d}"


@pytest.fixture(scope="module")
def aw_app(docker_services, setup_database, worker_info) -> ActingWebApp:  # noqa: ARG001
    if BACKEND == "postgresql":
        os.environ["PG_DB_PREFIX"] = worker_info["db_prefix"]
        os.environ["PG_DB_SCHEMA"] = "public"
    return ActingWebApp(
        aw_type="urn:actingweb:test:range_page",
        database=BACKEND,
        fqdn="test.example.com",
        proto="http://",
    ).with_unique_creator(False)


@pytest.fixture(scope="module")
def prop_db(aw_app: ActingWebApp) -> Any:
    return get_property(aw_app.get_config())


@pytest.fixture(scope="module")
def attr_db(aw_app: ActingWebApp) -> Any:
    return get_attribute(aw_app.get_config())


@pytest.fixture(scope="module")
def seeded(prop_db: Any) -> Iterator[str]:
    """One actor with ``ROWS`` list rows, a scalar row below and one above
    the range."""
    actor = f"rp-{uuid.uuid4().hex}"
    rows = {_name(i): f"v{i}" for i in range(ROWS)}
    rows["list:r-meta"] = "m"  # sorts above UPPER: outside the range
    rows["aaa"] = "below"
    _bulk_put(actor, rows)
    try:
        yield actor
    finally:
        prop_db.batch_delete(actor_id=actor, names=list(rows))


def _bulk_put(actor: str, rows: dict[str, str]) -> None:
    if BACKEND == "dynamodb":
        from actingweb.db.dynamodb.property import Property

        with Property.batch_write() as batch:
            for name, value in rows.items():
                batch.save(Property(id=actor, name=name, value=value))
        return
    from actingweb.db.postgresql.connection import get_connection

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO properties (id, name, value) VALUES (%s, %s, %s)",
                [(actor, n, v) for n, v in rows.items()],
            )
        conn.commit()


def _names(page: Any) -> list[str]:
    rows, _continuation = page
    return [n for n, _v in rows]


def test_page_is_ordered_limited_and_resumes(prop_db: Any, seeded: str) -> None:
    first = prop_db.get_range_page(seeded, LOWER, UPPER, limit=20)
    assert _names(first) == [_name(i) for i in range(20)]
    assert first[0][0][1] == "v0"
    assert first[1] is None
    nxt = prop_db.get_range_page(
        seeded, LOWER, UPPER, limit=20, exclusive_start=_name(19)
    )
    assert _names(nxt) == [_name(i) for i in range(20, 40)]
    back = prop_db.get_range_page(seeded, LOWER, UPPER, limit=3, reverse=True)
    assert _names(back) == [_name(ROWS - 1), _name(ROWS - 2), _name(ROWS - 3)]
    older = prop_db.get_range_page(
        seeded, LOWER, UPPER, limit=3, reverse=True, exclusive_start=_name(10)
    )
    assert _names(older) == [_name(9), _name(8), _name(7)]
    # A start that is no row (removed meanwhile) still pages from its place.
    gap = prop_db.get_range_page(
        seeded, LOWER, UPPER, limit=2, exclusive_start=_name(10) + "x"
    )
    assert _names(gap) == [_name(11), _name(12)]
    assert _names(prop_db.get_range_page(seeded, UPPER, LOWER, limit=5)) == []
    assert _names(prop_db.get_range_page(seeded, LOWER, UPPER, limit=0)) == []
    assert (
        _names(
            prop_db.get_range_page(seeded, LOWER, UPPER, limit=5, exclusive_start="zzz")
        )
        == []
    )
    tail = prop_db.get_range_page(
        seeded, LOWER, UPPER, limit=50, exclusive_start=_name(ROWS - 3)
    )
    assert _names(tail) == [_name(ROWS - 2), _name(ROWS - 1)]


def test_a_page_larger_than_one_response(prop_db: Any) -> None:
    """Rows of about 4 KB: 400 of them exceed DynamoDB's 1 MB per Query."""
    actor = f"rp-big-{uuid.uuid4().hex}"
    rows = {_name(i): "x" * 4000 for i in range(400)}
    _bulk_put(actor, rows)
    try:
        page = prop_db.get_range_page(actor, LOWER, UPPER, limit=400, reverse=True)
        assert _names(page) == [_name(i) for i in reversed(range(400))]
    finally:
        prop_db.batch_delete(actor_id=actor, names=list(rows))


@pytest.mark.skipif(BACKEND != "dynamodb", reason="DynamoDB read units")
def test_scanned_rows_are_bounded_on_dynamodb(
    prop_db: Any, seeded: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests._read_counters import count_dynamodb_operations

    counts = count_dynamodb_operations(monkeypatch)
    prop_db.get_range_page(seeded, LOWER, UPPER, limit=20, reverse=True)
    assert counts["Query"] >= 1
    assert 1 <= counts.scanned <= 20
    counts.clear()
    counts.scanned = 0
    prop_db.get_range_page(
        seeded, LOWER, UPPER, limit=20, reverse=True, exclusive_start=_name(2500)
    )
    assert 1 <= counts.scanned <= 21


def _attr_put(attr_db: Any, actor: str, bucket: str, names: list[str]) -> None:
    for n in names:
        attr_db.put_attr(actor, bucket, n, {"n": n})


def test_attr_page_reads_its_bucket(attr_db: Any) -> None:
    actor = f"rpa-{uuid.uuid4().hex}"
    names = [_name(i) for i in range(30)]
    _attr_put(attr_db, actor, B, names)
    _attr_put(attr_db, actor, B + "x", [_name(5)])
    try:
        rows, cont = attr_db.get_attr_range_page(actor, B, LOWER, UPPER, limit=10)
        assert [n for n, _ in rows] == names[:10]
        assert rows[0][1] == {"n": names[0]}
        assert cont is None
        rows, _ = attr_db.get_attr_range_page(
            actor, B, LOWER, UPPER, limit=4, reverse=True, exclusive_start=names[20]
        )
        assert [n for n, _ in rows] == [names[19], names[18], names[17], names[16]]
    finally:
        attr_db.delete_attrs(actor, B, names)
        attr_db.delete_attrs(actor, B + "x", [_name(5)])


def test_attr_page_of_non_list_names(attr_db: Any) -> None:
    """A page whose bounds are not list rows reads them too (PostgreSQL
    runs the statement without the list-row predicate)."""
    actor = f"rpn-{uuid.uuid4().hex}"
    names = [f"plain{i}" for i in range(4)]
    _attr_put(attr_db, actor, B, names)
    try:
        rows, cont = attr_db.get_attr_range_page(actor, B, "plain", "plain~", limit=3)
        assert [n for n, _ in rows] == names[:3] and cont is None
    finally:
        attr_db.delete_attrs(actor, B, names)


@pytest.mark.skipif(BACKEND != "dynamodb", reason="DynamoDB composite keys")
def test_rows_of_another_bucket_never_fill_or_appear(attr_db: Any) -> None:
    """AC-27: bucket ``a`` with row ``b:list:…`` and bucket ``a:b`` with row
    ``list:…`` share a composite key prefix on DynamoDB."""
    actor = f"rpc-{uuid.uuid4().hex}"
    own = [_name(i) for i in range(100, 103)]
    _attr_put(attr_db, actor, "a:b", own)
    foreign = ["b:" + _name(i) for i in range(5)]
    _attr_put(attr_db, actor, "a", foreign)
    try:
        rows, cont = attr_db.get_attr_range_page(actor, "a:b", LOWER, UPPER, limit=3)
        assert [n for n, _ in rows] == own
        assert cont is None
        rows, _ = attr_db.get_attr_range_page(
            actor, "a", "b:" + LOWER, "b:" + UPPER, limit=10
        )
        assert [n for n, _ in rows] == foreign
    finally:
        attr_db.delete_attrs(actor, "a:b", own)
        attr_db.delete_attrs(actor, "a", foreign)


@pytest.mark.skipif(BACKEND != "dynamodb", reason="DynamoDB composite keys")
def test_a_colliding_bucket_run_returns_a_continuation(attr_db: Any) -> None:
    """AC-28: past the scan cap (10 x limit) the read stops with what it
    has and the last name it scanned."""
    actor = f"rpk-{uuid.uuid4().hex}"
    foreign = ["b:" + _name(i) for i in range(40)]  # bucket "a", key "a:b:list…"
    _attr_put(attr_db, actor, "a", foreign)
    _attr_put(attr_db, actor, "a:b", [_name(999)])
    try:
        rows, cont = attr_db.get_attr_range_page(actor, "a:b", LOWER, UPPER, limit=2)
        assert rows == []
        assert cont == _name(19)
        rows, cont = attr_db.get_attr_range_page(
            actor, "a:b", LOWER, UPPER, limit=2, exclusive_start=cont
        )
        assert rows == []
        assert cont == _name(39)
        rows, cont = attr_db.get_attr_range_page(
            actor, "a:b", LOWER, UPPER, limit=2, exclusive_start=cont
        )
        assert [n for n, _ in rows] == [_name(999)]
        assert cont is None
    finally:
        attr_db.delete_attrs(actor, "a", foreign)
        attr_db.delete_attrs(actor, "a:b", [_name(999)])


@pytest.mark.skipif(BACKEND != "postgresql", reason="PostgreSQL plans")
@pytest.mark.parametrize("which", ["property", "attribute"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("started", [False, True])
def test_the_page_plans_are_bounded_index_scans_on_postgresql(
    seeded: str, which: str, reverse: bool, started: bool
) -> None:
    """AC-6: the statements the backends run, prepared under a generic plan
    on a table of many small actors and one long list, scan the byte-order
    index with a Limit and no Sort."""
    from actingweb.db.postgresql import attribute as pg_attr
    from actingweb.db.postgresql import property as pg_prop
    from actingweb.db.postgresql.connection import get_connection

    if which == "property":
        sql = pg_prop.RANGE_PAGE_SQL[(reverse, started)]
        params = [f"'{seeded}'", f"'{LOWER}'", f"'{UPPER}'"]
        index = "ix_properties_name_c"
    else:
        sql = pg_attr.RANGE_PAGE_SQL[(reverse, started)]
        params = ["'x'", "'b'", f"'{LOWER}'", f"'{UPPER}'"]
        index = "ix_attributes_list_rows"
    if started:
        params.append(f"'{_name(100)}'")
    params.append("20")
    numbered = sql
    count = 0
    while "%s" in numbered:
        count += 1
        numbered = numbered.replace("%s", f"${count}", 1)
    filler = [(f"small{i}", f"name{j}", "x") for i in range(200) for j in range(20)]
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO properties (id, name, value) VALUES (%s, %s, %s) "
                "ON CONFLICT DO NOTHING",
                filler,
            )
            cur.executemany(
                "INSERT INTO attributes (id, bucket_name, bucket, name, data) "
                "VALUES (%s, %s || ':' || %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                [("x", "b", _name(i), "b", _name(i), '"v"') for i in range(ROWS)]
                + [
                    (f"small{i}", "b", f"name{j}", "b", f"name{j}", '"v"')
                    for i in range(200)
                    for j in range(5)
                ],
            )
            cur.execute("ANALYZE properties")
            cur.execute("ANALYZE attributes")
            cur.execute("SET plan_cache_mode = force_generic_plan")
            cur.execute(f"PREPARE q AS {numbered}")
            cur.execute(f"EXPLAIN EXECUTE q ({', '.join(params)})")
            plan = "\n".join(r[0] for r in cur.fetchall())
            cur.execute("DEALLOCATE q")
        conn.rollback()
    assert index in plan, plan
    assert "Limit" in plan, plan
    assert "Sort" not in plan, plan
