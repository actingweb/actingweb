"""A new account takes the reverse-lookup row from a closed owner (4.2).

thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, Phase 2:
AC-39, AC-79. A parked account holds no lookup row: a new account's write
of the same indexed value takes the row, the old account's wipe leaves it,
and a backfill between begin and finish neither moves it back nor reports
a collision. Each test uses its own indexed name, so the backfill's verdict
is about these rows only.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest

from actingweb.actor import Actor
from actingweb.maintenance import property_lookup as command
from tests._deletion_helpers import BACKEND, UNIQUE, Env, env_for

pytestmark = pytest.mark.integration


@pytest.fixture(**UNIQUE)
def env(request: pytest.FixtureRequest) -> Iterator[Env]:
    yield from env_for(request)


def _scene(env: Env) -> tuple[str, str, Actor, Actor]:
    """An old account holding ``value`` in an indexed name, parked, and a
    new account that writes the same value."""
    name = f"mail{uuid.uuid4().hex[:12]}"
    env.config.indexed_properties = [name]
    value = f"{uuid.uuid4().hex}@example.test"
    old = env.actor()
    assert old.property is not None
    old.property[name] = value
    old._park_creator()
    new = env.actor()
    assert new.property is not None
    new.property[name] = value
    return name, value, old, new


def _found(env: Env, name: str, value: str) -> str | None:
    found = Actor(config=env.config)
    found.get_from_property(name=name, value=value)
    return found.id


def test_the_new_account_is_found_by_its_email(env: Env) -> None:
    """AC-39"""
    name, value, _old, new = _scene(env)
    assert _found(env, name, value) == new.id


def test_the_wipe_keeps_the_new_owners_row(env: Env) -> None:
    """AC-79: the old account's properties are wiped at finish."""
    name, value, old, new = _scene(env)
    old.delete()
    assert _found(env, name, value) == new.id


def test_a_backfill_between_begin_and_finish_leaves_the_row(env: Env) -> None:
    name, value, old, new = _scene(env)
    if BACKEND == "postgresql":
        stats = command.backfill_postgresql([name], apply=True)
    else:
        stats = command.backfill_dynamodb([name], apply=True, rps=0, segments=1)
    assert stats.faults == 0
    assert stats.collisions == {}
    assert stats.completed_names([name]) == [name]
    assert _found(env, name, value) == new.id
    assert old.id
