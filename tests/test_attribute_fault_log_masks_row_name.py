"""A fault's log line names an attribute row by at most its first eight
characters (thoughts/plans/2026-11-30-span-format-cross-version-guarantee.md,
Part B: AC-7, AC-8, AC-9, AC-26).

Every token and code the library names a row by is at least 32 random
characters, so a row name in a log line is a credential in a log line. The
faults are injected below each backend's own log line (DynamoDB's PynamoDB
model, PostgreSQL's ``get_connection``), with no server. The backends log at
different levels; the tests read the text.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, cast
from unittest.mock import patch

import pytest

from actingweb.db.exceptions import DbError

ACTOR = "actor-mask-1"
BUCKET = "oauth_tokens"
# 43 characters; the ninth onward occur nowhere else in any line.
NAME = "tok_ABCD" + "Zq7wXy9vUt3sRp1oNm5lKj2iHg8fEd4cBa6"
assert len(NAME) == 43
SECRET_PART = NAME[8:]


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records]


def _assert_masked(lines: list[str]) -> None:
    assert lines, "the fault logged nothing"
    for line in lines:
        assert SECRET_PART not in line, line
        assert NAME[:8] in line, line
        assert ACTOR in line, line
        assert BUCKET in line, line


def _down(*_a: Any, **_k: Any) -> Any:
    raise RuntimeError("ProvisionedThroughputExceededException (simulated)")


OPS: dict[str, Callable[[Any], Any]] = {
    "conditional_update": lambda db: db.conditional_update_attr(
        actor_id=ACTOR, bucket=BUCKET, name=NAME, old_data={"a": 1}, new_data={"a": 2}
    ),
    "conditional_delete": lambda db: db.delete_attr_conditional(
        actor_id=ACTOR, bucket=BUCKET, name=NAME
    ),
    "get_attr_not_strict": lambda db: db.get_attr(
        actor_id=ACTOR, bucket=BUCKET, name=NAME, strict=False
    ),
}


@pytest.mark.parametrize("op", list(OPS))
def test_dynamodb_lines_mask_the_name(
    op: str, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-7."""
    from actingweb.db.dynamodb import attribute as dynamo

    with (
        patch.object(dynamo.Attribute, "get", _down),
        caplog.at_level(logging.DEBUG, logger="actingweb"),
    ):
        OPS[op](dynamo.DbAttribute)
    _assert_masked(_lines(caplog))


@pytest.mark.parametrize("op", list(OPS))
def test_postgresql_lines_mask_the_name(
    op: str, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-8."""
    pytest.importorskip("psycopg", reason="PostgreSQL extra not installed")
    from actingweb.db.postgresql import attribute as pg

    def down(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("connection refused (simulated)")

    with (
        patch.object(pg, "get_connection", down),
        caplog.at_level(logging.DEBUG, logger="actingweb"),
    ):
        OPS[op](pg.DbAttribute)
    _assert_masked(_lines(caplog))


def test_the_wrapper_line_masks_the_name(caplog: pytest.LogCaptureFixture) -> None:
    """AC-8: the line an in-library read reaches, ``Attributes.get_attr``
    with ``strict=False`` over a backend that raised ``DbError``."""
    from actingweb.attribute import Attributes

    class Faulty:
        def get_attr(self, **_k: Any) -> Any:
            raise DbError("attribute get_attr")

    attrs = Attributes(actor_id=ACTOR, bucket=BUCKET)
    attrs.dbprop = cast(Any, Faulty())
    with caplog.at_level(logging.DEBUG, logger="actingweb"):
        assert attrs.get_attr(NAME, strict=False) is None
    _assert_masked(_lines(caplog))


def test_the_confirmed_write_line_masks_the_name(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC-8 (found by the verification read): ``set_confirmed``'s read-back
    fault line names the row."""
    from actingweb.attribute import InternalStore

    class Faulty:
        def set_attr(self, **_k: Any) -> bool:
            return True

        def get_attr_strict(self, **_k: Any) -> Any:
            raise DbError("attribute get_attr_strict")

    store = InternalStore(actor_id=ACTOR, bucket=BUCKET)
    db = store.__dict__["_db"]
    db.dbprop = cast(Any, Faulty())
    db._bucket_loaded = True  # pyright: ignore[reportPrivateUsage]
    store.__dict__["_loaded"] = True
    with caplog.at_level(logging.DEBUG, logger="actingweb"):
        assert store.set_confirmed(NAME, "v") is False
    lines = _lines(caplog)
    assert lines
    for line in lines:
        assert SECRET_PART not in line, line


@pytest.mark.parametrize(
    "name,shown",
    [
        pytest.param("", "***", id="empty"),
        pytest.param("a" * 8, "***", id="8"),
        pytest.param("a" * 23, "***", id="23"),
        pytest.param("abcdefgh" + "x" * 16, "abcdefgh...", id="24"),
        pytest.param(NAME, "tok_ABCD...", id="43"),
        pytest.param("someone.long.name@example-mail.com.test", "***", id="address"),
        pytest.param("x" * 30 + "@", "***", id="at-at-the-end"),
    ],
)
def test_mask_row_name_boundaries(name: str, shown: str) -> None:
    """AC-9."""
    from actingweb.db.utils import mask_row_name

    assert mask_row_name(name) == shown
    if shown == "***":
        assert all(part not in mask_row_name(name) for part in name.split("@") if part)


def test_single_use_mask_is_the_helper() -> None:
    """``single_use._mask`` keeps its name and follows the one rule."""
    from actingweb.single_use import _mask  # pyright: ignore[reportPrivateUsage]

    assert _mask("a" * 12) == "***"
    assert _mask(NAME) == "tok_ABCD..."


@pytest.mark.parametrize("fault", ["consume", "attempt_count"])
def test_a_sign_in_code_fault_does_not_log_the_challenge_id(
    fault: str, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-26: the ``DbError`` carries the masked challenge id, so the line
    the integrations log from its text does not carry the id."""
    from actingweb import email_sign_in
    from actingweb.db import get_attribute
    from tests._adoption_helpers import (
        aid,
        create_core_actor,
        make_config,
        uuid_email,
    )

    config = make_config()
    actor = create_core_actor(config, uuid_email(), auth_method="email_verified")
    challenge, code = email_sign_in.start_challenge(config, aid(actor), "a@x.com")
    method = (
        "delete_attr_conditional" if fault == "consume" else "conditional_update_attr"
    )
    with (
        patch.object(type(get_attribute(config)), method, return_value=False),
        caplog.at_level(logging.DEBUG, logger="actingweb"),
        pytest.raises(DbError) as raised,
    ):
        email_sign_in.redeem(config, challenge, code)
    assert challenge[8:] not in str(raised.value)
    # Iteration 5: the masked id is named as the challenge, not as an actor.
    assert f"challenge {challenge[:8]}..." in str(raised.value)
    assert "for actor" not in str(raised.value)
    for line in _lines(caplog):
        assert challenge[8:] not in line, line
