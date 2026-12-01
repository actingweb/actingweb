"""Redirect URIs at registration and at validation
(thoughts/plans/2026-11-30-span-format-cross-version-guarantee.md, Part B:
AC-12, AC-13).

A stored list matches by membership; a stored string (registered before
4.0.0 checked the type) by equality, unless it carries a user name or
password; anything else matches nothing, and nothing is raised.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest

from actingweb.constants import OAUTH2_SYSTEM_ACTOR
from actingweb.oauth2_server.client_registry import MCPClientRegistry
from tests.mcp_oauth_server_helpers import make_handler, make_server, no_actor_store
from tests.mcp_token_double import make_config

OWNER = "actor-owner"
CLIENT = "mcp_" + "0" * 32


@pytest.fixture
def registry() -> Iterator[MCPClientRegistry]:
    config, _store = make_config()
    with (
        mock.patch(
            "actingweb.oauth2_server.system_actor.ensure_oauth2_system_actor",
            return_value=OAUTH2_SYSTEM_ACTOR,
        ),
        mock.patch("actingweb.mcp.invalidation.evict_caches_for_actor"),
        mock.patch(
            "actingweb.permission_integration.default_client_trust_type",
            return_value="mcp_client",
        ),
    ):
        yield MCPClientRegistry(config)


def _seed(registry: MCPClientRegistry, redirect_uris: Any) -> None:
    """A client row as an earlier release stored it: registration now
    refuses these values, so the row is written directly."""
    registry._store_client(  # pyright: ignore[reportPrivateUsage]
        OWNER,
        CLIENT,
        {"client_id": CLIENT, "client_name": "Old", "redirect_uris": redirect_uris},
    )
    registry._update_global_index(CLIENT, OWNER)  # pyright: ignore[reportPrivateUsage]


def test_a_stored_string_matches_by_equality_only(registry: MCPClientRegistry) -> None:
    _seed(registry, "https://a.example/cb")
    assert registry.validate_redirect_uri(CLIENT, "https://a.example/cb") is True
    for other in (
        "https://a.example",
        "/cb",
        "a.example/cb",
        "",
        "https://a.example/cbx",
    ):
        assert registry.validate_redirect_uri(CLIENT, other) is False, other


def test_a_stored_string_with_userinfo_matches_nothing(
    registry: MCPClientRegistry,
) -> None:
    _seed(registry, "https://a.example@b.example/cb")
    assert (
        registry.validate_redirect_uri(CLIENT, "https://a.example@b.example/cb")
        is False
    )


@pytest.mark.parametrize(
    "stored",
    [{"https://a.example/cb": 1}, None, 7],
    ids=["dict", "null", "number"],
)
def test_a_stored_non_list_matches_nothing(
    registry: MCPClientRegistry, stored: Any
) -> None:
    _seed(registry, stored)
    assert registry.validate_redirect_uri(CLIENT, "https://a.example/cb") is False


URIS = ["https://a.example/cb", "http://localhost:3000/callback"]


@pytest.mark.parametrize("shape", [list, tuple], ids=["list", "tuple"])
def test_a_list_registers_and_validates_as_before(
    registry: MCPClientRegistry, shape: Any
) -> None:
    """``create_client`` (the SDK path) with a list or a tuple."""
    from actingweb.interface.oauth_client_manager import OAuth2ClientManager

    manager = OAuth2ClientManager(OWNER, registry.config)
    manager._registry = registry  # pyright: ignore[reportPrivateUsage]
    with no_actor_store():
        client = manager.create_client("App", redirect_uris=shape(URIS))
    assert client["redirect_uris"] == URIS
    for uri in URIS:
        assert registry.validate_redirect_uri(client["client_id"], uri) is True
    assert registry.validate_redirect_uri(client["client_id"], URIS[0] + "x") is False


def test_a_list_registers_over_http_as_before(registry: MCPClientRegistry) -> None:
    server = make_server(registry.config)
    server.client_registry = registry
    handler = make_handler(
        server, body={"client_name": "App", "redirect_uris": URIS}, json_body=True
    )
    with no_actor_store():
        out = handler._handle_client_registration()  # pyright: ignore[reportPrivateUsage]
    assert handler.response.status_code == 201
    assert out["redirect_uris"] == URIS
    assert registry.validate_redirect_uri(out["client_id"], URIS[1]) is True


@pytest.mark.parametrize("body", [{}, {"redirect_uris": None}], ids=["absent", "null"])
def test_absent_and_null_register_as_the_empty_list(
    registry: MCPClientRegistry, body: dict[str, Any]
) -> None:
    with no_actor_store():
        client = registry.register_client(OWNER, {"client_name": "App", **body})
    assert client["redirect_uris"] == []
    assert registry.validate_redirect_uri(client["client_id"], "https://a/cb") is False


@pytest.mark.parametrize(
    "unsafe",
    [
        "https://a.example@evil.test/cb",
        "https:\\\\a.example@evil.test/cb",
        "http:/a.example@evil.test/cb",
        "https:///a.example@evil.test/cb",
        "///a.example@evil.test/cb",
        "https://cl\u0430ude.example/cb",
    ],
    ids=[
        "userinfo",
        "backslashes",
        "one-slash",
        "three-slashes",
        "no-scheme",
        "homograph",
    ],
)
@pytest.mark.parametrize("as_string", [False, True], ids=["list", "string"])
def test_a_stored_unsafe_uri_matches_nothing(
    registry: MCPClientRegistry, unsafe: str, as_string: bool
) -> None:
    """AC-40 (iteration 1): a URI registration now refuses, stored by an
    earlier release in a list or as a string, authorises nothing; the safe
    entries beside it still do."""
    _seed(registry, unsafe if as_string else ["https://a.example/cb", unsafe])
    assert registry.validate_redirect_uri(CLIENT, unsafe) is False
    if not as_string:
        assert registry.validate_redirect_uri(CLIENT, "https://a.example/cb") is True


def test_a_stored_fragment_still_matches_exactly(
    registry: MCPClientRegistry,
) -> None:
    """Iteration 2's decision: registration refuses a fragment, but a URI an
    earlier release stored with one still matches exactly. A fragment does
    not change where the code goes, so the row keeps working; another
    fragment or none does not match."""
    _seed(registry, ["https://a.example/cb#x"])
    assert registry.validate_redirect_uri(CLIENT, "https://a.example/cb#x") is True
    assert registry.validate_redirect_uri(CLIENT, "https://a.example/cb") is False
    assert registry.validate_redirect_uri(CLIENT, "https://a.example/cb#y") is False


@pytest.mark.parametrize("value", [None, 7, ["https://a.example/cb"]])
def test_a_non_string_redirect_uri_is_not_valid(
    registry: MCPClientRegistry, value: Any
) -> None:
    """Iteration 11: a caller's non-string answers False, as before the
    shape rule, and raises nothing."""
    _seed(registry, ["https://a.example/cb"])
    assert registry.validate_redirect_uri(CLIENT, value) is False


def test_a_stored_uri_refused_at_validation_is_logged(
    registry: MCPClientRegistry, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-43 (iteration 12): a WARNING names the client and the fixed
    reason, never the URI; a URI that is merely not registered logs
    nothing above DEBUG."""
    import logging

    unsafe = "https://a.example@evil.test/cb"
    _seed(registry, ["https://a.example/cb", unsafe])
    with caplog.at_level(logging.DEBUG, logger="actingweb"):
        assert registry.validate_redirect_uri(CLIENT, "https://b.example/cb") is False
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert registry.validate_redirect_uri(CLIENT, unsafe) is False
    (line,) = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert line.levelno == logging.WARNING
    assert CLIENT in line.getMessage()
    assert "user name or password" in line.getMessage()
    assert "evil.test" not in line.getMessage()
