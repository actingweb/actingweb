"""The PostgreSQL index version history reads through (AC-66): start-up
refuses a store without it, or with it INVALID, only with versioning on;
``actingweb-check-ready --versioning`` reports it; every read shape of the
version store uses it.

PostgreSQL only. The tests drop and rebuild the index, so they run on a
schema of their own (``isolated_store``), in the ``unique_creator`` xdist
group: the swap is process-wide.
"""

from __future__ import annotations

import argparse
import contextlib
import os
from collections.abc import Iterator
from typing import Any

import pytest

from actingweb.interface.app import ActingWebApp, StoreNotReady, VersioningStoreNotReady
from actingweb.versions import VersioningNotReady

pytestmark = [
    pytest.mark.xdist_group(name="unique_creator"),
    pytest.mark.skipif(
        os.environ.get("DATABASE_BACKEND", "dynamodb") != "postgresql",
        reason="a PostgreSQL index",
    ),
]

INDEX = "ix_properties_name_c"
REVISION = "b8c9d0e1f2a3"
BELOW = "a7b8c9d0e1f2"


@pytest.fixture(scope="module", autouse=True)
def isolated(docker_services, setup_database, worker_info) -> Iterator[None]:  # noqa: ARG001
    """A schema of its own, built to head."""
    from tests.integration._isolated_store import isolated_store

    with isolated_store(
        "postgresql", worker_info["db_prefix"], revision="head", tag="vix_"
    ):
        yield


def _alembic(command: str, revision: str) -> int:
    import subprocess

    from tests.integration._isolated_store import MIGRATIONS_DIR

    return subprocess.run(
        ["poetry", "run", "alembic", command, revision],
        cwd=MIGRATIONS_DIR,
        env=dict(os.environ),
        check=False,
        capture_output=True,
        text=True,
    ).returncode


def _index_state() -> bool | None:
    rows = _sql(
        "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE c.relname = %s AND n.nspname = current_schema()",
        (INDEX,),
    )
    return rows[0][0] if rows else None


def test_up_down_and_up_again() -> None:
    from actingweb.db.postgresql.connection import close_pool

    assert _index_state() is True
    assert _alembic("downgrade", BELOW) == 0
    close_pool()
    assert _index_state() is None
    assert _alembic("upgrade", REVISION) == 0
    close_pool()
    assert _index_state() is True


DEFINITION = 'ON properties (id, name COLLATE "C")'


def _sql(
    statement: str, params: tuple[Any, ...] = (), *, autocommit: bool = False
) -> list[Any]:
    from actingweb.db.postgresql.connection import get_connection

    with get_connection() as conn:
        if autocommit:
            conn.commit()
            conn.autocommit = True
        try:
            with conn.cursor() as cur:
                cur.execute(statement, params)  # type: ignore[arg-type]
                rows = cur.fetchall() if cur.description else []
            if not autocommit:
                conn.commit()
        finally:
            if autocommit:
                conn.autocommit = False
    return rows


@contextlib.contextmanager
def _without_index() -> Iterator[None]:
    _sql(f"DROP INDEX IF EXISTS {INDEX}")
    try:
        yield
    finally:
        _sql(f"DROP INDEX IF EXISTS {INDEX}")
        _sql(f"CREATE INDEX {INDEX} {DEFINITION}")


def _app(*, versioning: bool) -> ActingWebApp:
    app = ActingWebApp(
        aw_type="urn:actingweb:test:versions", database="postgresql", fqdn="t.example"
    )
    if versioning:
        app.with_versioning()
    return app


def test_start_is_refused_without_the_index() -> None:
    with _without_index():
        with pytest.raises(VersioningStoreNotReady) as exc:
            _app(versioning=True)._check_versioning_ready()
    assert isinstance(exc.value, VersioningNotReady)
    assert isinstance(exc.value, StoreNotReady)
    assert "alembic upgrade head" in str(exc.value)
    assert INDEX in str(exc.value)
    _app(versioning=True)._check_versioning_ready()  # control: with it


def test_an_invalid_index_is_refused() -> None:
    with _without_index():
        # A concurrent build that fails part-way leaves an INVALID index.
        with contextlib.suppress(Exception):
            _sql(
                f"CREATE UNIQUE INDEX CONCURRENTLY {INDEX} ON properties ((1))",
                autocommit=True,
            )
        assert _index_state() is False
        with pytest.raises(VersioningStoreNotReady) as exc:
            _app(versioning=True)._check_versioning_ready()
    assert "INVALID" in str(exc.value)


def test_start_without_versioning_ignores_the_index() -> None:
    with _without_index():
        _app(versioning=False)._check_versioning_ready()


def _check_ready_output(capsys: pytest.CaptureFixture[str], *, versioning: bool) -> str:
    from actingweb.maintenance import check_ready

    args = argparse.Namespace(
        properties="",
        no_unique_creator=True,
        email_as_creator=False,
        versioning=versioning,
    )
    capsys.readouterr()
    check_ready.run(args)
    return capsys.readouterr().out


def test_check_ready_reports_the_index_gate(capsys: pytest.CaptureFixture[str]) -> None:
    assert "version history: ready" in _check_ready_output(capsys, versioning=True)
    assert (
        "version history"
        not in _check_ready_output(capsys, versioning=False).split("Gates:")[1]
    )
    with _without_index():
        out = _check_ready_output(capsys, versioning=True)
    assert "version history: REFUSED" in out
    assert "alembic upgrade head" in out


_QUERIES = {
    "item range": "SELECT name FROM properties WHERE id = $1 "
    'AND name COLLATE "C" >= $2 AND name COLLATE "C" <= $3',
    "marker range": "SELECT name, value FROM properties WHERE id = $1 "
    'AND name COLLATE "C" >= $2 AND name COLLATE "C" <= $3',
    "newest id": "SELECT name FROM properties WHERE id = $1 "
    'AND name COLLATE "C" >= $2 AND name COLLATE "C" <= $3 '
    'ORDER BY name COLLATE "C" DESC LIMIT 1',
    "prefix": "SELECT name, value FROM properties WHERE id = $1 "
    'AND name COLLATE "C" >= $2 AND name COLLATE "C" <= $3',
}
_PARAMS = {
    "item range": "('pgidx$ver', 'v/p/a/h/', 'v/p/a/h0')",
    "marker range": "('pgidx$ver', 'vn/p/', 'vn/p0')",
    "newest id": "('pgidx$ver', 'v/p/a/h/', 'v/p/a/h0')",
    "prefix": "('pgidx$ver', 'vn/p/no', 'vn/p/np')",
}


@pytest.fixture
def populated() -> Iterator[None]:
    rows = [("pgidx$ver", f"v/p/a/h/{i:013d}-{i:016x}", "{}") for i in range(2000)]
    rows += [(f"other{i}", f"name{j}", "x") for i in range(40) for j in range(50)]
    from actingweb.db.postgresql.connection import get_connection

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO properties (id, name, value) VALUES (%s, %s, %s) "
                "ON CONFLICT DO NOTHING",
                rows,
            )
            cur.execute("ANALYZE properties")
        conn.commit()
    try:
        yield
    finally:
        _sql(
            "DELETE FROM properties WHERE id = 'pgidx$ver' OR starts_with(id, 'other')"
        )


@pytest.mark.parametrize("query", sorted(_QUERIES))
def test_each_version_read_shape_uses_the_index(populated: None, query: str) -> None:
    from actingweb.db.postgresql.connection import get_connection

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET plan_cache_mode = force_generic_plan")
            cur.execute(f"PREPARE q AS {_QUERIES[query]}")
            cur.execute(f"EXPLAIN EXECUTE q {_PARAMS[query]}")
            plan = "\n".join(r[0] for r in cur.fetchall())
            cur.execute("DEALLOCATE q")
        conn.rollback()
    assert INDEX in plan, plan
