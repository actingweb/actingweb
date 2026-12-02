"""AC-11: ``actingweb-check-ready``: each start-up gate reported as ready,
ready at first start (an empty store), or refused with its fix line, from
the configuration the command assumed; writes nothing and creates no table;
exit 0, 1 (a gate refuses) or 2 (the store could not be read).

The gates' probes are patched where the command calls them.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest import mock

import pytest

from actingweb.db.exceptions import DbError
from actingweb.maintenance import check_ready as command

P = "actingweb.maintenance.check_ready"


@pytest.fixture(autouse=True)
def _dynamodb(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_BACKEND", "dynamodb")
    monkeypatch.setenv("AWS_DB_PREFIX", "checkready")
    monkeypatch.delenv("INDEXED_PROPERTIES", raising=False)


@contextmanager
def _gates(
    *,
    lookup: Any = (),
    unique: Any = None,
    actors: Any = False,
    schema: Any = (),
    email: Any = None,
    synced: bool = True,
    properties_empty: Any = None,
    layout: Any = None,
    properties_schema: Any = (),
) -> Iterator[dict[str, mock.MagicMock]]:
    """Patch the six probes; a ``BaseException`` value is raised."""

    def answer(value: Any) -> mock.MagicMock:
        if isinstance(value, BaseException):
            return mock.MagicMock(side_effect=value)
        return mock.MagicMock(return_value=value)

    mocks = {
        "_lookup_attention": answer(
            list(lookup) if isinstance(lookup, tuple | list) else lookup
        ),
        "_uniqueness_missing": answer(unique),
        "_store_empty": answer(
            actors if isinstance(actors, BaseException) else not actors
        ),
        "_properties_empty": answer(
            (not actors) if properties_empty is None else properties_empty
        ),
        "_schema_problems": answer(
            list(schema) if isinstance(schema, tuple | list) else schema
        ),
        "_email_marker": answer(
            email if email is not None or not synced else {"state": "synced"}
        ),
        "_layout_marker": answer(layout),
        "_property_schema_problems": answer(
            list(properties_schema)
            if isinstance(properties_schema, tuple | list)
            else properties_schema
        ),
    }
    with mock.patch.multiple(P, create=True, **mocks):
        yield mocks


def test_each_gate_is_reported_with_its_fix(capsys: pytest.CaptureFixture[str]) -> None:
    with _gates(
        lookup=["email"],
        unique="the DynamoDB table x_creators is not backfilled",
        actors=True,
    ):
        status = command.main(["--properties", "email"])
    out = capsys.readouterr().out
    assert status == 1
    assert "reverse lookup: REFUSED" in out
    assert "actingweb-property-lookup backfill --apply --properties email" in out
    assert "creator uniqueness: REFUSED" in out
    assert "actingweb-unique-creators report" in out
    assert "attribute lists: ready" in out


MISSING_INDEX = (
    "the index ix_properties_name_c is missing: run 'alembic upgrade head'; if "
    "revision b8c9d0e1f2a3 is already applied, run 'CREATE INDEX CONCURRENTLY "
    'ix_properties_name_c ON properties (id, name COLLATE "C")\''
)


def test_the_properties_gate(capsys: pytest.CaptureFixture[str]) -> None:
    """AC-20/AC-29 of the bounded read plan: the index gate is reported
    with --versioning on or off, and refuses naming the upgrade."""
    with _gates():
        assert command.main([]) == 0
    assert "properties: ready" in capsys.readouterr().out
    with _gates(properties_schema=[MISSING_INDEX]):
        assert command.main([]) == 1
    out = capsys.readouterr().out
    assert "properties: REFUSED" in out
    assert "alembic upgrade head" in out
    with _gates(properties_schema=[MISSING_INDEX]):
        assert command.main(["--versioning"]) == 1
    assert "properties: REFUSED" in capsys.readouterr().out


def test_assumed_configuration_is_printed(capsys: pytest.CaptureFixture[str]) -> None:
    with _gates():
        assert command.main(["--properties", "a,b", "--no-unique-creator"]) == 0
    out = capsys.readouterr().out
    assert "indexed properties: a, b (from --properties)" in out
    assert "creator uniqueness: off (--no-unique-creator)" in out
    assert "email as creator: off" in out


def test_email_gate_needs_its_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with _gates(synced=False, actors=True) as patched:
        assert command.main(["--properties", "", "--no-unique-creator"]) == 0
        patched["_email_marker"].assert_not_called()
        status = command.main(
            ["--properties", "", "--no-unique-creator", "--email-as-creator"]
        )
    out = capsys.readouterr().out
    assert status == 1
    assert "email as creator: REFUSED" in out
    assert "creator-to-email" in out


def test_an_empty_store_is_ready_at_first_start(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with _gates(
        lookup=["email"],
        unique="the DynamoDB table x_creators does not exist",
        actors=False,
        synced=False,
    ):
        status = command.main(["--properties", "email", "--email-as-creator"])
    out = capsys.readouterr().out
    assert status == 0
    assert "reverse lookup: ready at first start" in out
    assert "creator uniqueness: ready at first start" in out
    assert "email as creator: ready at first start" in out


def test_the_default_prefix_is_not_ready_at_first_start(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AWS_DB_PREFIX", raising=False)
    with _gates(unique="the DynamoDB table x_creators does not exist", actors=False):
        assert command.main(["--properties", ""]) == 1
    assert "AWS_DB_PREFIX" in capsys.readouterr().out


def test_it_writes_nothing_and_creates_no_table() -> None:
    """No write path of either backend is reached, and no table is made."""
    with (
        _gates(unique="missing", actors=False),
        mock.patch("pynamodb.models.Model.create_table") as create_table,
        mock.patch("pynamodb.models.Model.save") as save,
        mock.patch("actingweb.db.dynamodb._ensure.ensure_table") as ensure,
        mock.patch("actingweb.interface.app.ActingWebApp.check_ready") as check_ready,
    ):
        command.main(["--properties", "email", "--email-as-creator"])
    create_table.assert_not_called()
    save.assert_not_called()
    ensure.assert_not_called()
    check_ready.assert_not_called()


def test_a_store_fault_is_exit_2(capsys: pytest.CaptureFixture[str]) -> None:
    with _gates(unique=DbError("throttled")):
        assert command.main(["--properties", ""]) == 2
    assert "could not be read" in capsys.readouterr().out


def test_a_missing_lookup_table_is_not_a_fault() -> None:
    """A fresh store has no lookup table: no name is marked yet."""
    from actingweb.db.exceptions import DbError

    with mock.patch(
        "actingweb.maintenance.property_lookup.read_readiness",
        side_effect=DbError("lookup table missing: x_property_lookup_v2"),
    ):
        assert command._lookup_attention("dynamodb", ["email"]) == ["email"]  # pyright: ignore[reportPrivateUsage]


def _denied() -> DbError:
    from botocore.exceptions import ClientError

    error = DbError("actor scan")
    error.__cause__ = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": "no Scan"}}, "Scan"
    )
    return error


def test_a_denied_permission_is_not_an_empty_store() -> None:
    """Iteration 5 (verification issue 4): only a missing table reads as
    empty; a denied permission is unreadable (exit 2), never green."""
    from actingweb.config import Config

    config = Config(database="dynamodb")
    with mock.patch(
        "actingweb.maintenance.unique_creators.no_actors", side_effect=_denied()
    ):
        with pytest.raises(DbError):
            command._store_empty(config)  # pyright: ignore[reportPrivateUsage]
    with mock.patch(
        "actingweb.db.dynamodb.attribute.DbAttribute.get_attr_strict",
        side_effect=_denied(),
    ):
        with pytest.raises(DbError):
            command._email_marker(config)  # pyright: ignore[reportPrivateUsage]
    with mock.patch(
        "actingweb.maintenance.property_lookup.read_readiness",
        side_effect=_denied(),
    ):
        with pytest.raises(DbError):
            command._lookup_attention("dynamodb", ["email"])  # pyright: ignore[reportPrivateUsage]


def test_the_lookup_gate_follows_the_properties_table(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Iteration 6 (verification issue 5): the start marks names itself when
    the properties table holds no actor's row, whatever the actor count."""
    with _gates(lookup=["email"], actors=True, properties_empty=True):
        assert command.main(["--properties", "email"]) == 0
    assert "reverse lookup: ready at first start" in capsys.readouterr().out
    with _gates(lookup=["email"], actors=False, properties_empty=False):
        assert command.main(["--properties", "email"]) == 1
    assert "reverse lookup: REFUSED" in capsys.readouterr().out


@pytest.mark.parametrize(
    "layout,state,code",
    [
        (None, "ready", 0),
        ({"data": {"layout": 1}}, "ready", 0),
        ({"data": {"layout": 2, "by": "4.3.0"}}, "REFUSED", 1),
        ({"data": {"layout": "x"}}, "REFUSED", 1),
        (DbError("throttled"), "could not be read", 2),
    ],
)
def test_the_store_layout_gate(
    capsys: pytest.CaptureFixture[str], layout: Any, state: str, code: int
) -> None:
    """4.0.0 (list-hooks plan, AC-51): the gate reports what the start-up
    check will say about a store a later release has re-laid."""
    with _gates(layout=layout):
        assert command.main([]) == code
    out = capsys.readouterr().out
    line = next(ln for ln in out.splitlines() if "store layout:" in ln)
    assert state in line
    if isinstance(layout, dict) and layout["data"].get("by"):
        assert "4.3.0" in line


def test_the_store_layout_gate_is_reported_first(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with _gates(layout={"data": {"layout": 2}}):
        command.main([])
    out = capsys.readouterr().out
    gates = [ln.strip() for ln in out.split("Gates:", 1)[1].splitlines() if ": " in ln]
    names = [
        g.split(":")[0]
        for g in gates
        if g.split(":")[0]
        in (
            "store layout",
            "reverse lookup",
            "creator uniqueness",
            "attribute lists",
            "email as creator",
        )
    ]
    assert names[0] == "store layout"
