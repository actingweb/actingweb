"""A closed account refuses every credential (4.2), on real rows.

thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, Phase 2:
AC-44, AC-62, AC-63, AC-77, AC-94, AC-95, AC-105. Each credential
authenticates before the park and is refused after it.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import secrets
from collections.abc import Iterator
from typing import Any
from unittest.mock import Mock, patch

import pytest

from actingweb.actor import Actor
from actingweb.auth import Auth, check_and_verify_auth, check_and_verify_auth_async
from actingweb.db.creator_rules import dup_value
from actingweb.oauth_session import get_oauth2_session_manager
from tests._adoption_helpers import uuid_email
from tests._deletion_helpers import UNIQUE, Env, env_for, make_env

pytestmark = pytest.mark.integration


@pytest.fixture(**UNIQUE)
def env(request: pytest.FixtureRequest) -> Iterator[Env]:
    yield from env_for(request)


def _req(authorization: str | None) -> Any:
    appreq = Mock()
    appreq.request.headers = (
        {"Authorization": authorization} if authorization is not None else {}
    )
    return appreq


def _basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def _authenticated(env: Env, actor_id: str, authorization: str | None) -> Auth:
    auth = Auth(actor_id, auth_type="basic", config=env.config)
    auth.check_authentication(_req(authorization), "/")
    return auth


def _ok(auth: Auth) -> bool:
    return bool(auth.acl["authenticated"]) and auth.response["code"] == 200


def _spa_token(env: Env, actor: Actor) -> str:
    token = secrets.token_hex(16)
    get_oauth2_session_manager(env.config).store_access_token(
        token, actor.id or "", actor.creator or ""
    )
    return token


class TestBasic:
    def test_basic_is_refused_with_either_username(self, env: Env) -> None:
        """AC-44"""
        email = uuid_email()
        actor = env.actor(creator=email, passphrase="the-passphrase-0123")
        actor_id = actor.id or ""
        assert _ok(_authenticated(env, actor_id, _basic(email, "the-passphrase-0123")))
        actor._park_creator()
        for user, password in (
            (email, "the-passphrase-0123"),
            (actor.creator or "", actor.passphrase or ""),
        ):
            auth = _authenticated(env, actor_id, _basic(user, password))
            assert not _ok(auth)
            assert auth.response["code"] == 403
            assert auth.actor is not None  # refused, not "not found"

    def test_refused_with_the_setting_off(self) -> None:
        """AC-77"""
        off = make_env(True, deferred=False)
        actor = off.actor(passphrase="the-passphrase-0123")
        try:
            actor._park_creator()
            auth = _authenticated(
                off, actor.id or "", _basic(actor.creator or "", actor.passphrase or "")
            )
            assert not _ok(auth) and auth.response["code"] == 403
        finally:
            actor.delete()

    def test_a_dup_creator_is_not_refused(self, env: Env) -> None:
        """AC-63"""
        actor = env.actor(passphrase="the-passphrase-0123")
        plain = copy.copy(env.config)
        plain.unique_creator = False
        dup = dup_value(actor.creator or "", actor.id or "")
        renamed = Actor(actor.id, config=plain)  # closed: internal
        assert renamed.modify(creator=dup)
        auth = _authenticated(env, actor.id or "", _basic(dup, "the-passphrase-0123"))
        assert _ok(auth)

    def test_no_request_credential_on_a_closed_account_is_403(self, env: Env) -> None:
        actor = env.actor()
        actor._park_creator()
        auth = _authenticated(env, actor.id or "", None)
        assert auth.response["code"] == 403
        assert not _ok(auth)


class TestBearer:
    def test_the_trustee_bearer_is_refused(self, env: Env) -> None:
        """AC-62 (a pin as well: the rename alone stops the trustee check)."""
        passphrase = secrets.token_urlsafe(24)
        actor = env.actor(creator="trustee", passphrase=passphrase)
        assert actor.store is not None
        actor.store.trustee_root = "https://trustee.example.com/"
        bearer = f"Bearer {passphrase}"
        assert _ok(_authenticated(env, actor.id or "", bearer))
        actor._park_creator()
        assert not _ok(_authenticated(env, actor.id or "", bearer))
        assert not _ok(
            _authenticated(env, actor.id or "", f"Bearer {actor.passphrase}")
        )

    def test_a_provider_token_and_an_spa_token_are_refused_not_404(
        self, env: Env
    ) -> None:
        """AC-94: the SPA token is still in the store (no sweep ran)."""
        email = uuid_email()
        actor = env.actor(creator=email)
        actor_id = actor.id or ""
        spa = _spa_token(env, actor)
        assert _ok(_authenticated(env, actor_id, f"Bearer {spa}"))
        provider = Mock()
        provider.is_enabled.return_value = True
        provider.validate_token_and_get_user_info.return_value = {"email": email}
        provider.get_email_from_user_info.return_value = email
        provider_token = "ya29." + "x" * 120
        with patch(
            "actingweb.oauth2.create_oauth2_authenticator", return_value=provider
        ):
            assert _ok(_authenticated(env, actor_id, f"Bearer {provider_token}"))
            actor._park_creator()
            for token in (spa, provider_token):
                result = check_and_verify_auth(
                    _req(f"Bearer {token}"), actor_id, config=env.config
                )
                assert not result["authenticated"]
                assert result["response"]["code"] != 404
                assert result["response"]["code"] in (401, 403)

    def test_the_async_check_refuses_an_spa_token(self, env: Env) -> None:
        actor = env.actor()
        spa = _spa_token(env, actor)
        actor._park_creator()
        result = asyncio.run(
            check_and_verify_auth_async(
                _req(f"Bearer {spa}"), actor.id or "", config=env.config
            )
        )
        assert not result["authenticated"]
        assert result["response"]["code"] in (401, 403)

    def test_an_spa_token_with_no_actor_loaded_is_refused(self, env: Env) -> None:
        """The reload in the SPA check (no actor id in the path)."""
        actor = env.actor()
        spa = _spa_token(env, actor)
        actor._park_creator()
        auth = Auth(None, auth_type="basic", config=env.config)
        assert not auth._check_spa_token(spa)
        assert not auth.acl["authenticated"]


class TestAuthorisation:
    def test_check_authorisation_is_false(self, env: Env) -> None:
        actor = env.actor()
        auth = Auth(actor.id, auth_type="basic", config=env.config)
        auth.acl["authenticated"] = True
        auth.acl["relationship"] = "creator"
        assert auth.check_authorisation(path="properties", method="GET")
        actor._park_creator()
        auth = Auth(actor.id, auth_type="basic", config=env.config)
        auth.acl["authenticated"] = True
        auth.acl["relationship"] = "creator"
        assert not auth.check_authorisation(path="properties", method="GET")


def test_no_answer_names_a_creator(env: Env) -> None:
    """AC-105: no refusal's text or header carries the email or the parked
    value."""
    email = uuid_email()
    actor = env.actor(creator=email, passphrase="the-passphrase-0123")
    spa = _spa_token(env, actor)
    actor._park_creator()
    parked = actor.creator or ""
    for authorization in (
        None,
        _basic(email, "the-passphrase-0123"),
        _basic(parked, actor.passphrase or ""),
        f"Bearer {spa}",
    ):
        result = check_and_verify_auth(_req(authorization), actor.id, config=env.config)
        answer = repr(result["response"])
        assert email not in answer and parked not in answer


def test_a_consent_for_a_parked_account_is_denied(env: Env) -> None:
    """AC-95: no code and no trust are written."""
    from actingweb import session_generation
    from actingweb.oauth2_server.oauth2_server import ActingWebOAuth2Server

    actor = env.actor()
    actor._park_creator()
    server = ActingWebOAuth2Server(env.config)
    record = {
        "client_id": "mcp_client_closed",
        "redirect_uri": "https://client.example.com/cb",
        "original_state": "st",
        "actor_id": actor.id,
        "trust_type": "mcp_client",
        "session_generation": "g1",
        "email": "",
        "code_challenge": "c",
        "code_challenge_method": "S256",
    }
    with (
        patch.object(
            server.token_manager, "consume_pending_authorization", return_value=record
        ),
        patch.object(
            server.client_registry,
            "validate_client",
            return_value={session_generation.STAMP_FIELD: "g1"},
        ),
        patch.object(server, "_decided_type", return_value="mcp_client"),
        patch(
            "actingweb.oauth2.create_oauth2_trust_relationship", return_value=True
        ) as trust,
        patch.object(server.token_manager, "create_authorization_code") as code,
    ):
        answer = server.handle_confirmation("tok", True)
        direct = server.complete_client_authorization(
            actor, "mcp_client_closed", "https://client.example.com/cb"
        )
    assert "error=access_denied" in str(answer.get("url"))
    assert trust.call_count == 0 and code.call_count == 0
    assert "code=" not in str(direct.get("url", ""))


class TestSignInAfterBegin:
    """AC-34, AC-35: with a real begin, not only the park."""

    @staticmethod
    def _begun(env: Env, email: str, passphrase: str = "the-passphrase-0123") -> str:
        from actingweb.deletion_finish import begin

        actor = env.actor(creator=email, passphrase=passphrase)
        begin(actor, config=env.config, hooks=env.hooks)
        return actor.id or ""

    def test_a_password_sign_in_does_not_reach_it(self, env: Env) -> None:
        """AC-34"""
        email = uuid_email()
        actor_id = self._begun(env, email)
        auth = _authenticated(env, actor_id, _basic(email, "the-passphrase-0123"))
        assert not _ok(auth) and auth.response["code"] == 403
        assert not Actor(config=env.config).get_from_creator(email)

    def test_an_email_code_does_not_reach_it(self, env: Env) -> None:
        """AC-35: a code sent before the begin signs nothing in after it,
        and the address offers no code for the old account."""
        import json

        from actingweb import email_sign_in
        from actingweb.aw_web_request import AWWebObj
        from actingweb.deletion_finish import begin
        from actingweb.handlers.oauth_email import OAuth2EmailHandler

        sent: list[dict[str, Any]] = []
        env.hooks.register_lifecycle_hook(
            email_sign_in.HOOK, lambda actor, **kw: sent.append(kw)
        )

        def handler(body: dict[str, Any] | None = None) -> tuple[Any, AWWebObj]:
            webobj = AWWebObj(
                url="https://test.example.com/oauth/email",
                params={},
                body=json.dumps(body or {}),
                headers={"Accept": "application/json"},
                cookies={},
            )
            return OAuth2EmailHandler(webobj, env.config, hooks=env.hooks), webobj

        email = uuid_email()
        actor = env.actor(creator=email)
        offer = handler()[0]._offer_sign_in_code(actor, actor.creator)
        assert offer is not None and sent
        begin(actor, config=env.config, hooks=env.hooks)
        h, webobj = handler(
            {"code_challenge": offer["code_challenge"], "code": sent[0]["code"]}
        )
        result = h.post()
        assert webobj.response.status_code == 401
        assert not (isinstance(result, dict) and result.get("access_token"))
        assert not Actor(config=env.config).get_from_creator(email)
