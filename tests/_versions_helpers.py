"""Shared helpers for the version-history tests
(thoughts/plans/2026-11-26-version-history-and-restore.md).

Every helper follows ``DATABASE_BACKEND`` (the Full tier runs both).
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import patch

from actingweb.config import Config
from actingweb.db import get_property
from actingweb.subscription import Subscription
from tests._adoption_helpers import aid, create_core_actor, make_config, uuid_email

BACKEND = os.environ.get("DATABASE_BACKEND", "dynamodb")


def versions_config(
    *,
    hooks: Any = None,
    versioning: bool = True,
    max_versions: int | None = None,
    max_bytes: int | None = None,
) -> Config:
    """A config on the run's backend, with versioning on unless asked off."""
    config = make_config(hooks, database=BACKEND)
    if versioning:
        kwargs: dict[str, Any] = {"max_versions": max_versions}
        if max_bytes is not None:
            kwargs["max_bytes"] = max_bytes
        config.configure_versioning(**kwargs)
    return config


def new_actor(config: Config) -> Any:
    """A real core actor on the configured backend."""
    return create_core_actor(config, uuid_email())


def subscribe(config: Any, actor: Any, *, peer: str = "p0", sub: str = "s0") -> None:
    """A real subscription to the actor's properties, without callbacks."""
    from actingweb.db import get_subscription

    assert get_subscription(config).create(
        actor_id=aid(actor),
        peerid=peer,
        subid=sub,
        target="properties",
        callback=False,
    )


def diff_blobs(
    config: Any, actor: Any, *, peer: str = "p0", sub: str = "s0"
) -> list[Any]:
    """The decoded diff blobs the subscription holds, oldest first."""
    diffs = Subscription(
        actor_id=aid(actor), peerid=peer, subid=sub, callback=False, config=config
    ).get_diffs()
    ordered = sorted(diffs or [], key=lambda d: d["sequence"])
    return [(d.get("subtarget"), json.loads(d["diff"])) for d in ordered]


def stored(config: Any, actor_id: str, name: str) -> str | None:
    """The raw stored string of a property row, read from the backend."""
    return get_property(config).get(actor_id=actor_id, name=name)


@contextlib.contextmanager
def slow_clock(minutes: float) -> Iterator[None]:
    """Takes inside the block mint ids from a clock ``minutes`` behind.

    ``new_gen`` is a module global of ``actingweb.versions``, so it is
    patched for the block (every store), not for one store: wrap one take."""
    import secrets
    import time

    def behind() -> str:
        return f"{int((time.time() - minutes * 60) * 1000):013d}-{secrets.token_hex(8)}"

    with patch("actingweb.versions.new_gen", behind):
        yield


@contextlib.contextmanager
def property_fault(
    config: Any, method: str, matches: Callable[..., bool] | None = None
) -> Iterator[list[int]]:
    """Fault the backend ``DbProperty.<method>`` for the calls ``matches``
    accepts (all when None): it raises ``DbError`` instead of reaching the
    store. Yields a one-item list counting the faults raised."""
    from actingweb.db.exceptions import DbError

    cls = type(get_property(config))
    real = getattr(cls, method)
    hits = [0]

    def faulty(self: Any, *a: Any, **k: Any) -> Any:
        if matches is None or matches(*a, **k):
            hits[0] += 1
            raise DbError(f"property {method} (simulated)", k.get("actor_id"))
        return real(self, *a, **k)

    with patch.object(cls, method, faulty):
        yield hits


@contextlib.contextmanager
def record_partitions(config: Any) -> Iterator[list[str]]:
    """Record the partition (``actor_id``) every read or write names, on the
    property, property-list, attribute and bucket-list backends."""
    import inspect

    from actingweb.db import (
        get_attribute,
        get_attribute_bucket_list,
        get_property_list,
    )

    seen: list[str] = []
    classes = {
        type(get_property(config)),
        type(get_property_list(config)),
        type(get_attribute(config)),
        type(get_attribute_bucket_list(config)),
    }
    with contextlib.ExitStack() as stack:
        for cls in classes:
            for name, member in list(vars(cls).items()):
                if name.startswith("_"):
                    continue
                static = isinstance(inspect.getattr_static(cls, name), staticmethod)
                func = member.__func__ if static else member
                if not callable(func):
                    continue

                def make(func: Any = func, static: bool = static) -> Any:
                    # ``params`` includes ``self`` for a method, so an index
                    # into it is an index into the call's positional args.
                    params = list(inspect.signature(func).parameters)

                    def recording(*a: Any, **k: Any) -> Any:
                        actor_id = k.get("actor_id")
                        if actor_id is None and "actor_id" in params:
                            index = params.index("actor_id")
                            if index < len(a):
                                actor_id = a[index]
                        if actor_id is None and not static and a:
                            actor_id = getattr(a[0], "actor_id", None)
                        if isinstance(actor_id, str):
                            seen.append(actor_id)
                        return func(*a, **k)

                    return staticmethod(recording) if static else recording

                stack.enter_context(patch.object(cls, name, make()))
        yield seen
