"""Shared helpers for the deferred-deletion tests
(thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, Phase 2).

``env`` is a real store on the run's backend (``DATABASE_BACKEND``; the Full
tier runs both), parametrized on ``unique_creator``. Hooks are a real
``HookRegistry``; ``Env.calls`` records the lifecycle events they saw.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest

from actingweb.actor import Actor
from actingweb.config import Config
from actingweb.interface.hooks import HookRegistry
from tests._adoption_helpers import uuid_email

BACKEND = os.environ.get("DATABASE_BACKEND", "dynamodb")


@dataclass
class Env:
    config: Config
    hooks: HookRegistry
    calls: list[tuple[str, Any]] = field(default_factory=list)
    actors: list[str] = field(default_factory=list)

    def record(self, event: str) -> None:
        """Register a hook for ``event`` that records its calls."""

        def hook(actor: Any = None, **kwargs: Any) -> None:
            self.calls.append(
                (event, kwargs.get("actor_id") or getattr(actor, "id", None))
            )

        self.hooks.register_lifecycle_hook(event, hook)

    def events(self, event: str) -> list[Any]:
        return [who for name, who in self.calls if name == event]

    def actor(
        self, creator: str | None = None, passphrase: str = "pw-0123456789"
    ) -> Actor:
        """A real actor, wiped when the test ends."""
        actor = Actor(config=self.config)
        assert actor.create(
            url="https://test.example.com/",
            creator=creator or uuid_email(),
            passphrase=passphrase,
            auth_method="oauth2",
        )
        assert actor.id
        self.actors.append(actor.id)
        return actor


def make_env(unique: bool, *, deferred: bool = True) -> Env:
    config = Config(
        fqdn="test.example.com",
        proto="https://",
        database=BACKEND,
        aw_type="urn:actingweb:test:deferred",
        devtest=True,
        unique_creator=unique,
    )
    config.deferred_deletion = deferred
    hooks = HookRegistry()
    config._hooks = hooks  # type: ignore[attr-defined]
    return Env(config=config, hooks=hooks)


UNIQUE = {"params": [False, True], "ids": ["unique-off", "unique-on"]}


def env_for(request: pytest.FixtureRequest) -> Iterator[Env]:
    """The body of each file's ``env`` fixture (``@pytest.fixture(**UNIQUE)``):
    an :class:`Env` with uniqueness on or off; its actors and markers are
    removed afterwards."""
    e = make_env(bool(request.param))
    yield e
    from actingweb import deletion

    for actor_id in e.actors:
        leftover = Actor(actor_id, config=e.config)  # closed: internal
        if leftover.id:
            leftover.delete()
        deletion.clear_actor_tombstone(actor_id, e.config)
