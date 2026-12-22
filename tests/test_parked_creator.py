"""The parked creator (4.2): its form, the park, and what refuses it.

thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, Phase 2:
AC-42, AC-78, AC-83, AC-96.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

from actingweb.actor import Actor
from actingweb.db import get_actor
from actingweb.db.creator_rules import is_parked, is_refused_from_callers, parked_value
from actingweb.interface.actor_interface import ActorInterface
from tests._deletion_helpers import UNIQUE, Env, env_for

pytestmark = pytest.mark.integration


@pytest.fixture(**UNIQUE)
def env(request: pytest.FixtureRequest) -> Iterator[Env]:
    yield from env_for(request)


FORM = re.compile(r"^#closed-[0-9a-f]{32}$")


class TestForm:
    def test_a_parked_value_has_the_form(self) -> None:
        assert FORM.match(parked_value())

    def test_two_values_differ(self) -> None:
        assert parked_value() != parked_value()

    @pytest.mark.parametrize(
        "value",
        [
            None,
            42,
            b"#closed-" + b"0" * 32,
            "#closed-" + "0" * 31,
            "#closed-" + "0" * 33,
            "#closed-" + "A" * 32,
            "x#closed-" + "0" * 32,
            "#closed-" + "0" * 32 + "#dup-abcd1234",
            "a@example.com#dup-abcd1234",
            "trustee",
        ],
    )
    def test_is_parked_matches_the_whole_value_only(self, value: Any) -> None:
        assert not is_parked(value)

    def test_is_parked_matches_the_form(self) -> None:
        assert is_parked("#closed-" + "0123456789abcdef" * 2)

    def test_the_factory_and_the_trustee_route_refuse_it(self) -> None:
        assert is_refused_from_callers(parked_value())


class TestPark:
    def test_two_parks_give_different_values_without_email_or_id(
        self, env: Env
    ) -> None:
        """AC-42"""
        email = "Park.Me@example.com"
        values = []
        for _ in range(2):
            actor = env.actor(creator=f"{len(values)}-{email}")
            actor._park_creator()
            assert actor.creator and FORM.match(actor.creator)
            assert "@" not in actor.creator
            assert (actor.id or "") not in actor.creator
            assert "park.me" not in actor.creator.lower()
            values.append(actor.creator)
        assert values[0] != values[1]

    def test_closed_after_the_park_without_a_read(self, env: Env) -> None:
        """AC-78"""
        actor = env.actor()
        assert not actor.closed
        assert not ActorInterface(actor).closed
        actor._park_creator()
        loaded = Actor(actor.id, config=env.config)  # closed: internal
        handle_cls = type(get_actor(env.config))
        with patch.object(handle_cls, "get", side_effect=AssertionError("a read")):
            assert actor.closed
            assert ActorInterface(actor).closed
            assert loaded.closed
        row = get_actor(env.config).get(actor_id=actor.id) or {}
        assert row["creator"] == actor.creator

    def test_the_old_passphrase_no_longer_matches(self, env: Env) -> None:
        """AC-83"""
        actor = env.actor(passphrase="the-old-passphrase-0123")
        actor._park_creator()
        row = get_actor(env.config).get(actor_id=actor.id) or {}
        assert row["passphrase"] != "the-old-passphrase-0123"
        assert actor.passphrase == row["passphrase"]

    def test_the_parked_object_writes_and_wipes(self, env: Env) -> None:
        """The handle follows the stored row after the park (a passphrase
        write and the wipe on the same object)."""
        actor = env.actor()
        actor_id = actor.id
        actor._park_creator()
        assert actor.modify(passphrase="a-new-one-0123456789")
        assert actor.delete()
        assert get_actor(env.config).get(actor_id=actor_id) is None

    def test_the_old_address_is_free(self, env: Env) -> None:
        email = f"free-{id(env)}@example.com"
        old = env.actor(creator=email)
        old._park_creator()
        fresh = env.actor(creator=email)
        assert fresh.id != old.id

    @pytest.mark.parametrize("creator", ["creator", "trustee"])
    def test_an_exempt_creator_is_parked(self, env: Env, creator: str) -> None:
        """AC-64"""
        actor = env.actor(creator=creator)
        actor._park_creator()
        assert actor.closed

    def test_a_repeat_park_of_a_parked_row_changes_nothing(self, env: Env) -> None:
        actor = env.actor()
        actor._park_creator()
        first = actor.creator
        actor._park_creator()
        assert actor.creator == first


class TestChangeRefused:
    def test_modify_creator_refuses(self, env: Env) -> None:
        """AC-96"""
        actor = env.actor()
        actor._park_creator()
        parked = actor.creator
        assert not actor.modify(creator="someone@example.com")
        assert not ActorInterface(actor).modify_creator("someone@example.com")
        assert not actor.modify_creator_unvouched("someone@example.com")
        assert (get_actor(env.config).get(actor_id=actor.id) or {})["creator"] == parked


class TestCreateWithDelete:
    def test_create_with_delete_leaves_a_closed_account_to_its_finish(
        self, env: Env
    ) -> None:
        """AC-116: the creators record still names a closed account (its
        release faulted in the park); ``create(delete=True)`` for the address
        does not wipe the closed account outside its finish."""
        from actingweb.db.exceptions import DbError
        from tests._adoption_helpers import uuid_email

        email = uuid_email()
        closed = env.actor(creator=email)
        with (
            patch.object(
                Actor, "_release_creator_record", side_effect=DbError("release")
            ),
            pytest.raises(DbError),
        ):
            Actor(closed.id, config=env.config)._park_creator()  # closed: internal
        assert is_parked(
            (get_actor(env.config).get(actor_id=closed.id) or {})["creator"]
        )
        fresh = Actor(config=env.config)
        assert fresh.create(
            url="https://test.example.com/",
            creator=email,
            passphrase="pw-0123456789",
            delete=True,
        )
        assert fresh.id
        env.actors.append(fresh.id)
        assert fresh.id != closed.id
        assert get_actor(env.config).get(actor_id=closed.id) is not None
