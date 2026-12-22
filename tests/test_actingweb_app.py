"""Tests for ActingWebApp class."""

import os
from unittest.mock import patch

import pytest

from actingweb.interface.app import ActingWebApp


class TestActingWebAppInit:
    """Test ActingWebApp initialization."""

    def test_init_minimal(self):
        """Test ActingWebApp initialization with minimal parameters."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:app")

        assert app.aw_type == "urn:actingweb:test:app"
        # Database defaults to "dynamodb" unless DATABASE_BACKEND env var is set
        expected_db = os.getenv("DATABASE_BACKEND", "dynamodb")
        assert app.database == expected_db
        assert app.proto == "https://"

    def test_init_with_all_params(self):
        """Test ActingWebApp initialization with all parameters."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(
                aw_type="urn:actingweb:test:full",
                database="dynamodb",
                fqdn="test.example.com",
                proto="http://",
            )

        assert app.aw_type == "urn:actingweb:test:full"
        assert app.database == "dynamodb"
        assert app.fqdn == "test.example.com"
        assert app.proto == "http://"

    def test_default_values(self):
        """Test ActingWebApp has correct default values."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:defaults")

        assert app._enable_ui is False
        assert app._enable_devtest is False
        assert app._enable_bot is False
        assert app._www_auth == "basic"
        assert app._unique_creator is True
        assert app._force_email_prop_as_creator is False
        assert app._enable_mcp is True


class TestOAuthConfiguration:
    """Test OAuth configuration."""

    def test_with_oauth_sets_config(self):
        """Test with_oauth sets OAuth configuration."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(
                aw_type="urn:actingweb:test:oauth", fqdn="test.example.com"
            )

            app.with_oauth(
                client_id="test_client_id",
                client_secret="test_client_secret",
                scope="openid email profile",
                auth_uri="https://auth.example.com/authorize",
                token_uri="https://auth.example.com/token",
            )

        # Backward-compat call (no provider) stores under "" key
        assert "" in app._oauth_configs
        cfg = app._oauth_configs[""]
        assert cfg["client_id"] == "test_client_id"
        assert cfg["client_secret"] == "test_client_secret"
        assert cfg["scope"] == "openid email profile"
        assert cfg["auth_uri"] == "https://auth.example.com/authorize"

    def test_with_oauth_sets_www_auth(self):
        """Test with_oauth sets www_auth to oauth."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:oauth")
            app.with_oauth(client_id="test", client_secret="secret")

        assert app._www_auth == "oauth"

    def test_with_oauth_returns_self(self):
        """Test with_oauth returns self for chaining."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:oauth")
            result = app.with_oauth(client_id="test", client_secret="secret")

        assert result is app


class TestAppleSignIn:
    """Test with_apple_sign_in() builder."""

    @staticmethod
    def _ec_pem() -> str:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        key = ec.generate_private_key(ec.SECP256R1())
        return key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode("utf-8")

    def _app(self) -> ActingWebApp:
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            return ActingWebApp(
                aw_type="urn:actingweb:test:apple", fqdn="test.example.com"
            )

    def test_registers_apple_provider(self) -> None:
        app = self._app()
        app.with_apple_sign_in(
            client_id="com.example.web",
            audiences=["com.example.web", "com.example.app"],
            team_id="TEAM123456",
            key_id="KEY1234567",
            private_key_pem=self._ec_pem(),
        )
        assert "apple" in app._oauth_configs
        cfg = app._oauth_configs["apple"]
        assert cfg["client_id"] == "com.example.web"
        assert cfg["apple_team_id"] == "TEAM123456"
        assert cfg["apple_key_id"] == "KEY1234567"
        assert cfg["audiences"] == ["com.example.web", "com.example.app"]
        assert "PRIVATE KEY" in cfg["apple_private_key_pem"]
        assert cfg["redirect_uri"].endswith("/oauth/callback/apple")

    def test_registers_mobile_variant(self) -> None:
        app = self._app()
        app.with_apple_sign_in(
            client_id="com.example.web",
            audiences=["com.example.web"],
            team_id="TEAM123456",
            key_id="KEY1234567",
            private_key_pem=self._ec_pem(),
            mobile_redirect_uri="io.example.app://callback",
        )
        assert "apple-mobile" in app._oauth_configs
        # Apple's redirect_uri stays HTTPS (authorize + token exchange); the
        # custom scheme is stored as the deep-link for the final app handoff.
        assert app._oauth_configs["apple-mobile"]["redirect_uri"].endswith(
            "/oauth/callback/apple"
        )
        assert (
            app._oauth_configs["apple-mobile"]["apple_mobile_deep_link"]
            == "io.example.app://callback"
        )

    def test_sets_www_auth(self) -> None:
        app = self._app()
        app.with_apple_sign_in(
            client_id="com.example.web",
            audiences=["com.example.web"],
            team_id="TEAM123456",
            key_id="KEY1234567",
            private_key_pem=self._ec_pem(),
        )
        assert app._www_auth == "oauth"

    def test_missing_client_id_raises(self) -> None:
        app = self._app()
        try:
            app.with_apple_sign_in(
                client_id="",
                audiences=["x"],
                team_id="T",
                key_id="K",
                private_key_pem=self._ec_pem(),
            )
            raise AssertionError("expected ValueError")
        except ValueError as e:
            assert "client_id" in str(e)

    def test_missing_team_id_raises(self) -> None:
        app = self._app()
        try:
            app.with_apple_sign_in(
                client_id="c",
                audiences=["x"],
                team_id="",
                key_id="K",
                private_key_pem=self._ec_pem(),
            )
            raise AssertionError("expected ValueError")
        except ValueError as e:
            assert "team_id" in str(e)

    def test_empty_audiences_raises(self) -> None:
        app = self._app()
        try:
            app.with_apple_sign_in(
                client_id="c",
                audiences=[],
                team_id="T",
                key_id="K",
                private_key_pem=self._ec_pem(),
            )
            raise AssertionError("expected ValueError")
        except ValueError as e:
            assert "audiences" in str(e)

    def test_invalid_key_raises_with_reason(self) -> None:
        app = self._app()
        try:
            app.with_apple_sign_in(
                client_id="c",
                audiences=["x"],
                team_id="T",
                key_id="K",
                private_key_pem="-----BEGIN PRIVATE KEY-----\nnope\n-----END PRIVATE KEY-----",
            )
            raise AssertionError("expected ValueError")
        except ValueError as e:
            assert "valid PEM" in str(e)

    def test_missing_key_file_raises_with_path(self) -> None:
        app = self._app()
        try:
            app.with_apple_sign_in(
                client_id="c",
                audiences=["x"],
                team_id="T",
                key_id="K",
                private_key_path="/no/such/AuthKey.p8",
            )
            raise AssertionError("expected ValueError")
        except ValueError as e:
            assert "/no/such/AuthKey.p8" in str(e)


class TestGoogleNative:
    """Test with_google_native() builder."""

    def _app(self) -> ActingWebApp:
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            return ActingWebApp(
                aw_type="urn:actingweb:test:gnative", fqdn="test.example.com"
            )

    def test_registers_provider_with_explicit_audiences(self) -> None:
        app = self._app()
        app.with_google_native(
            client_id="web.apps.googleusercontent.com",
            audiences=[
                "web.apps.googleusercontent.com",
                "ios.apps.googleusercontent.com",
            ],
        )
        assert "google-native" in app._oauth_configs
        cfg = app._oauth_configs["google-native"]
        assert "web.apps.googleusercontent.com" in cfg["audiences"]
        assert "ios.apps.googleusercontent.com" in cfg["audiences"]

    def test_audiences_derived_from_client_ids(self) -> None:
        app = self._app()
        app.with_google_native(
            client_id="primary",
            web_client_id="web",
            ios_client_id="ios",
            android_client_id="android",
            android_server_client_id="android-server",
        )
        auds = app._oauth_configs["google-native"]["audiences"]
        assert set(auds) == {"primary", "web", "ios", "android", "android-server"}

    def test_no_duplicate_audiences(self) -> None:
        app = self._app()
        app.with_google_native(client_id="same", web_client_id="same")
        assert app._oauth_configs["google-native"]["audiences"] == ["same"]

    def test_missing_client_id_raises(self) -> None:
        app = self._app()
        try:
            app.with_google_native(client_id="")
            raise AssertionError("expected ValueError")
        except ValueError as e:
            assert "client_id" in str(e)

    def test_sets_www_auth(self) -> None:
        app = self._app()
        app.with_google_native(client_id="primary")
        assert app._www_auth == "oauth"


class TestGithub:
    """Test with_github() builder."""

    def _app(self) -> ActingWebApp:
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            return ActingWebApp(
                aw_type="urn:actingweb:test:github", fqdn="test.example.com"
            )

    def test_registers_github_web_provider(self) -> None:
        app = self._app()
        app.with_github("gh-id", "gh-secret")
        assert "github" in app._oauth_configs
        cfg = app._oauth_configs["github"]
        assert cfg["client_id"] == "gh-id"
        assert cfg["client_secret"] == "gh-secret"
        assert cfg["auth_uri"] == "https://github.com/login/oauth/authorize"
        assert cfg["redirect_uri"].endswith("/oauth/callback")
        # No mobile variant unless requested.
        assert "github-mobile" not in app._oauth_configs

    def test_mobile_variant_uses_https_callback_and_deep_link(self) -> None:
        app = self._app()
        app.with_github(
            "gh-id", "gh-secret", mobile_redirect_uri="io.example.app://callback"
        )
        assert "github-mobile" in app._oauth_configs
        mobile = app._oauth_configs["github-mobile"]
        # The OAuth redirect stays HTTPS (the ticket flow); the custom scheme is
        # only the final deep link.
        assert mobile["redirect_uri"].endswith("/oauth/callback")
        assert mobile["redirect_uri"].startswith("https://")
        assert mobile["mobile_deep_link"] == "io.example.app://callback"

    def test_missing_credentials_raise(self) -> None:
        app = self._app()
        try:
            app.with_github("", "secret")
            raise AssertionError("expected ValueError")
        except ValueError as e:
            assert "client_id" in str(e)
        try:
            app.with_github("id", "")
            raise AssertionError("expected ValueError")
        except ValueError as e:
            assert "client_secret" in str(e)

    def test_sets_www_auth(self) -> None:
        app = self._app()
        app.with_github("gh-id", "gh-secret")
        assert app._www_auth == "oauth"


class TestFeatureToggles:
    """Test feature enable/disable."""

    def test_with_web_ui_enable(self):
        """Test with_web_ui enables web UI."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:ui")
            app.with_web_ui(enable=True)

        assert app._enable_ui is True

    def test_with_web_ui_disable(self):
        """Test with_web_ui disables web UI."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:ui")
            app.with_web_ui(enable=True)
            app.with_web_ui(enable=False)

        assert app._enable_ui is False

    def test_with_devtest_enable(self):
        """Test with_devtest enables devtest endpoints."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:devtest")
            app.with_devtest(enable=True)

        assert app._enable_devtest is True

    def test_with_devtest_disable(self):
        """Test with_devtest disables devtest endpoints."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:devtest")
            app.with_devtest(enable=True)
            app.with_devtest(enable=False)

        assert app._enable_devtest is False

    def test_with_mcp_enable(self):
        """Test with_mcp enables MCP."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:mcp")
            app.with_mcp(enable=True)

        assert app._enable_mcp is True


class TestSpaRedirectOrigins:
    """Test with_spa_redirect_origins() builder."""

    def test_returns_self_and_stores_origins(self):
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:spa")
            result = app.with_spa_redirect_origins(
                "https://app.example.com", "https://admin.example.com"
            )

        assert result is app
        assert app._spa_redirect_origins == [
            "https://app.example.com",
            "https://admin.example.com",
        ]

    def test_default_is_empty(self):
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:spa")
            config = app.get_config()

        assert config.spa_redirect_origins == []

    def test_propagates_to_config_on_construction(self):
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:spa")
            app.with_spa_redirect_origins("https://app.example.com")
            config = app.get_config()

        assert config.spa_redirect_origins == ["https://app.example.com"]

    def test_propagates_to_existing_config(self):
        """Calling the builder after get_config() updates the live Config."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:spa")
            config = app.get_config()
            app.with_spa_redirect_origins("https://app.example.com")

        assert config.spa_redirect_origins == ["https://app.example.com"]

    def test_empty_call_clears_origins(self):
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:spa")
            app.with_spa_redirect_origins("https://app.example.com")
            app.with_spa_redirect_origins()
            config = app.get_config()

        assert config.spa_redirect_origins == []

    def test_schemeless_origin_warns(self, caplog):
        import logging

        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:spa")
            with caplog.at_level(logging.WARNING):
                app.with_spa_redirect_origins("app.example.com")

        # Still stored verbatim (no mutation), but a warning was emitted.
        assert app._spa_redirect_origins == ["app.example.com"]
        assert any("without a scheme" in r.message for r in caplog.records)

    def test_scheme_origin_does_not_warn(self, caplog):
        import logging

        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:spa")
            with caplog.at_level(logging.WARNING):
                app.with_spa_redirect_origins("https://app.example.com")

        assert not any("without a scheme" in r.message for r in caplog.records)


class TestSpaCorsOrigins:
    """Test with_spa_cors_origins() builder."""

    def test_returns_self_and_stores_origins(self):
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:cors")
            result = app.with_spa_cors_origins(
                "https://app.example.com", "https://staging.example.com"
            )

        assert result is app
        assert app._spa_cors_origins == [
            "https://app.example.com",
            "https://staging.example.com",
        ]

    def test_default_is_allow_all(self):
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:cors")
            config = app.get_config()

        assert config.spa_cors_origins == ["*"]

    def test_propagates_to_config_on_construction(self):
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:cors")
            app.with_spa_cors_origins("https://app.example.com")
            config = app.get_config()

        assert config.spa_cors_origins == ["https://app.example.com"]

    def test_propagates_to_existing_config(self):
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:cors")
            config = app.get_config()
            app.with_spa_cors_origins("https://app.example.com")

        assert config.spa_cors_origins == ["https://app.example.com"]

    def test_empty_call_resets_to_allow_all(self):
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:cors")
            app.with_spa_cors_origins("https://app.example.com")
            app.with_spa_cors_origins()
            config = app.get_config()

        assert config.spa_cors_origins == ["*"]

    def test_with_mcp_disable(self):
        """Test with_mcp disables MCP."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:mcp")
            app.with_mcp(enable=False)

        assert app._enable_mcp is False

    def test_with_mcp_default_instructions_is_none(self):
        """with_mcp without instructions leaves _mcp_instructions as None."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:mcp")
            app.with_mcp(enable=True, server_name="emm")

        assert app._mcp_instructions is None

    def test_with_mcp_stores_instructions(self):
        """with_mcp(instructions=...) stores the string on the app builder."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:mcp")
            app.with_mcp(
                enable=True, server_name="emm", instructions="Call how_to_use()"
            )

        assert app._mcp_instructions == "Call how_to_use()"

    def test_a_second_with_mcp_keeps_earlier_options(self):
        """AC-51: a later with_mcp() changes only the options it names."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:mcp")
            app.with_mcp(
                server_name="emm",
                instructions="Call how_to_use()",
                require_auth_for_initialize=True,
                require_pkce=False,
            )
            app.with_mcp()
            config = app.get_config()

        assert config.mcp is True
        assert config.mcp_server_name == "emm"
        assert config.mcp_instructions == "Call how_to_use()"
        assert config.mcp_require_auth_for_initialize is True
        assert config.mcp_require_pkce is False

    def test_mcp_option_defaults(self):
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            config = ActingWebApp(aw_type="urn:actingweb:test:mcp").get_config()

        assert config.mcp_require_auth_for_initialize is False
        assert config.mcp_require_pkce is True

    def test_with_unique_creator(self):
        """Test with_unique_creator enables unique creator constraint."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:unique")
            app.with_unique_creator(enable=True)

        assert app._unique_creator is True

    def test_with_deferred_deletion(self):
        """4.2: off by default; reaches the config built before and after."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:deferred")
        assert app.get_config().deferred_deletion is False
        app.with_deferred_deletion()
        assert app.get_config().deferred_deletion is True
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            fresh = ActingWebApp(aw_type="urn:actingweb:test:deferred2")
        fresh.with_deferred_deletion()
        assert fresh.get_config().deferred_deletion is True
        fresh.with_deferred_deletion(False)
        assert fresh.get_config().deferred_deletion is False

    def test_with_email_as_creator(self):
        """Test with_email_as_creator enables email as creator."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:email")
            app.with_email_as_creator(enable=True)

        assert app._force_email_prop_as_creator is True


class TestBotConfiguration:
    """Test bot configuration."""

    def test_with_bot_sets_config(self):
        """Test with_bot sets bot configuration."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:bot")
            app.with_bot(
                token="bot_token_123",
                email="bot@example.com",
                secret="bot_secret",
                admin_room="admin_room_id",
            )

        assert app._enable_bot is True
        assert app._bot_config is not None
        assert app._bot_config["token"] == "bot_token_123"
        assert app._bot_config["email"] == "bot@example.com"
        assert app._bot_config["secret"] == "bot_secret"
        assert app._bot_config["admin_room"] == "admin_room_id"

    def test_with_bot_from_env(self):
        """Test with_bot uses environment variables as fallback."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            with patch.dict(
                os.environ,
                {
                    "APP_BOT_TOKEN": "env_token",
                    "APP_BOT_EMAIL": "env@example.com",
                },
            ):
                app = ActingWebApp(aw_type="urn:actingweb:test:bot")
                app.with_bot()

        assert app._bot_config is not None
        assert app._bot_config["token"] == "env_token"
        assert app._bot_config["email"] == "env@example.com"


class TestActorTypes:
    """Test actor type management."""

    def test_add_actor_type(self):
        """Test add_actor_type adds an actor type."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:actors")
            app.add_actor_type(
                name="friend",
                factory="https://friend.example.com/",
                relationship="friend",
            )

        assert "friend" in app._actors_config
        assert app._actors_config["friend"]["factory"] == "https://friend.example.com/"

    def test_add_multiple_actor_types(self):
        """Test adding multiple actor types."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:actors")
            app.add_actor_type(
                name="friend",
                factory="https://friend.example.com/",
                relationship="friend",
            )
            app.add_actor_type(
                name="colleague",
                factory="https://colleague.example.com/",
                relationship="colleague",
            )

        assert len(app._actors_config) == 2
        assert "friend" in app._actors_config
        assert "colleague" in app._actors_config


class TestHookDecorators:
    """Test hook registration decorators."""

    def test_property_hook_decorator(self):
        """Test property_hook decorator registers hooks."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:hooks")

            @app.property_hook("notes")
            def handle_notes(
                actor,
                name,
                data,  # noqa: ARG001  # pylint: disable=unused-argument
            ):
                return {"status": "ok"}

            _ = handle_notes  # Suppress unused variable warning

        # Property hooks are stored in _property_hooks dict
        assert "notes" in app.hooks._property_hooks

    def test_callback_hook_decorator(self):
        """Test callback_hook decorator registers hooks."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:hooks")

            @app.callback_hook("ping")
            def handle_ping(
                actor,
                name,
                data,  # noqa: ARG001  # pylint: disable=unused-argument
            ):
                return {"status": "pong"}

            _ = handle_ping  # Suppress unused variable warning

        # Callback hooks are stored in _callback_hooks dict
        assert "ping" in app.hooks._callback_hooks

    def test_lifecycle_hook_decorator(self):
        """Test lifecycle_hook decorator registers hooks."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:hooks")

            @app.lifecycle_hook("actor_created")
            def handle_actor_created(
                actor,  # noqa: ARG001  # pylint: disable=unused-argument
            ):
                pass

            _ = handle_actor_created  # Suppress unused variable warning

        # Lifecycle hooks are stored in _lifecycle_hooks dict
        assert "actor_created" in app.hooks._lifecycle_hooks

    def test_method_hook_decorator(self):
        """Test method_hook decorator registers hooks."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:hooks")

            @app.method_hook("custom_method")
            def handle_custom_method(
                actor,
                name,
                data,  # noqa: ARG001  # pylint: disable=unused-argument
            ):
                return {"result": "done"}

            _ = handle_custom_method  # Suppress unused variable warning

        # Method hooks are stored in _method_hooks dict
        assert "custom_method" in app.hooks._method_hooks

    def test_action_hook_decorator(self):
        """Test action_hook decorator registers hooks."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:hooks")

            @app.action_hook("search")
            def handle_search(
                actor,
                name,
                data,  # noqa: ARG001  # pylint: disable=unused-argument
            ):
                return []

            _ = handle_search  # Suppress unused variable warning

        # Action hooks are stored in _action_hooks dict
        assert "search" in app.hooks._action_hooks


class TestGetConfig:
    """Test config retrieval."""

    def test_get_config_creates_config(self):
        """Test get_config creates Config instance."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:config")
            config = app.get_config()

        assert config is not None
        assert config.aw_type == "urn:actingweb:test:config"

    def test_get_config_returns_same_instance(self):
        """Test get_config returns same Config instance on repeated calls."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:config")
            config1 = app.get_config()
            config2 = app.get_config()

        assert config1 is config2


class TestListItemLimits:
    """with_list_item_limits(): backend defaults, explicit None, the pair
    rule against the effective other value, and builder precedence."""

    def _app(self, database: str) -> ActingWebApp:
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            return ActingWebApp(aw_type="urn:actingweb:test:limits", database=database)

    def test_omitted_arguments_keep_backend_defaults(self):
        dynamo = self._app("dynamodb").with_list_item_limits()
        assert dynamo.get_config().list_item_span_threshold == 390_000
        assert dynamo.get_config().list_item_max_bytes == 2 * 2**20
        pg = self._app("postgresql").with_list_item_limits()
        assert pg.get_config().list_item_span_threshold is None
        assert pg.get_config().list_item_max_bytes is None

    def test_one_argument_keeps_the_other_default(self):
        app = self._app("dynamodb").with_list_item_limits(max_bytes=8 * 2**20)
        assert app.get_config().list_item_span_threshold == 390_000
        assert app.get_config().list_item_max_bytes == 8 * 2**20

    def test_explicit_none_turns_a_limit_off(self):
        app = self._app("dynamodb").with_list_item_limits(
            span_threshold=None, max_bytes=None
        )
        assert app.get_config().list_item_span_threshold is None
        assert app.get_config().list_item_max_bytes is None

    def test_postgresql_parity_values(self):
        app = self._app("postgresql").with_list_item_limits(
            span_threshold=390_000, max_bytes=4 * 2**20
        )
        assert app.get_config().list_item_span_threshold == 390_000
        assert app.get_config().list_item_max_bytes == 4 * 2**20

    def test_validated_against_the_effective_other_value(self):
        app = self._app("dynamodb")
        with pytest.raises(ValueError, match="at least"):
            app.with_list_item_limits(max_bytes=100_000)
        # Nothing was stored by the refused call.
        assert app.get_config().list_item_max_bytes == 2 * 2**20
        # Lowering both together is fine.
        app.with_list_item_limits(span_threshold=50_000, max_bytes=100_000)
        assert app.get_config().list_item_max_bytes == 100_000

    @pytest.mark.parametrize(
        "kwargs",
        [{"span_threshold": 0}, {"span_threshold": 390_001}, {"max_bytes": -1}],
    )
    def test_out_of_range_refused(self, kwargs):
        with pytest.raises(ValueError):
            self._app("dynamodb").with_list_item_limits(**kwargs)

    def test_config_value_survives_until_the_builder_is_called(self):
        app = self._app("dynamodb")
        app.get_config().list_item_max_bytes = 1_000_000
        app.with_web_ui(enable=True)
        assert app.get_config().list_item_max_bytes == 1_000_000
        app.with_list_item_limits(max_bytes=2_000_000)
        app.with_web_ui(enable=False)
        assert app.get_config().list_item_max_bytes == 2_000_000


class TestFluentChaining:
    """Test fluent API chaining."""

    def test_method_chaining(self):
        """Test methods can be chained together."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = (
                ActingWebApp(aw_type="urn:actingweb:test:chain")
                .with_web_ui(enable=True)
                .with_devtest(enable=True)
                .with_unique_creator(enable=True)
                .with_email_as_creator(enable=True)
                .with_mcp(enable=True)
            )

        assert app._enable_ui is True
        assert app._enable_devtest is True
        assert app._unique_creator is True
        assert app._force_email_prop_as_creator is True
        assert app._enable_mcp is True


class TestServiceRegistry:
    """Test service registry."""

    def test_get_service_registry(self):
        """Test _get_service_registry returns ServiceRegistry."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:services")
            registry = app._get_service_registry()

        assert registry is not None

    def test_add_service(self):
        """Test add_service adds a service configuration."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:services")
            result = app.add_service(
                name="custom_service",
                client_id="service_client_id",
                client_secret="service_secret",
                scopes=["read", "write"],
                auth_uri="https://auth.custom.com/authorize",
                token_uri="https://auth.custom.com/token",
            )

        # add_service returns self for chaining
        assert result is app


class TestHookRegistry:
    """Test hook registry integration."""

    def test_hooks_attribute_exists(self):
        """Test ActingWebApp has hooks attribute."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:hooks")

        assert hasattr(app, "hooks")
        assert app.hooks is not None

    def test_hooks_is_hook_registry(self):
        """Test hooks is a HookRegistry instance."""
        from actingweb.interface.hooks import HookRegistry

        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(aw_type="urn:actingweb:test:hooks")

        assert isinstance(app.hooks, HookRegistry)


class TestMultiProviderOAuth:
    """Test multi-provider OAuth configuration."""

    def test_with_oauth_two_providers_accumulates(self):
        """Test with_oauth() called twice with different providers accumulates both."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(
                aw_type="urn:actingweb:test:multi", fqdn="test.example.com"
            )
            app.with_oauth(
                provider="google",
                client_id="google_id",
                client_secret="google_secret",
                scope="openid email profile",
            )
            app.with_oauth(
                provider="github",
                client_id="github_id",
                client_secret="github_secret",
                scope="user:email",
            )

        assert "google" in app._oauth_configs
        assert "github" in app._oauth_configs
        assert app._oauth_configs["google"]["client_id"] == "google_id"
        assert app._oauth_configs["github"]["client_id"] == "github_id"

    def test_with_oauth_no_provider_backward_compat(self):
        """Test with_oauth() without provider param maintains backward compat."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(
                aw_type="urn:actingweb:test:compat", fqdn="test.example.com"
            )
            app.with_oauth(
                client_id="my_id",
                client_secret="my_secret",
            )

        # Stored under empty-string key
        assert "" in app._oauth_configs
        assert app._oauth_configs[""]["client_id"] == "my_id"

    def test_config_oauth_backward_compat_points_to_first_provider(self):
        """Test config.oauth backward compat points to first named provider."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(
                aw_type="urn:actingweb:test:compat", fqdn="test.example.com"
            )
            app.with_oauth(
                provider="google",
                client_id="google_id",
                client_secret="google_secret",
            )
            app.with_oauth(
                provider="github",
                client_id="github_id",
                client_secret="github_secret",
            )
            config = app.get_config()

        # config.oauth should point to the first named provider (google)
        assert config.oauth["client_id"] == "google_id"
        assert config.oauth2_provider == "google"

    def test_config_oauth_providers_populated(self):
        """Test config.oauth_providers is populated with both providers."""
        with patch.object(ActingWebApp, "_initialize_permission_system"):
            app = ActingWebApp(
                aw_type="urn:actingweb:test:providers", fqdn="test.example.com"
            )
            app.with_oauth(
                provider="google",
                client_id="g_id",
                client_secret="g_secret",
            )
            app.with_oauth(
                provider="github",
                client_id="gh_id",
                client_secret="gh_secret",
            )
            config = app.get_config()

        assert "google" in config.oauth_providers
        assert "github" in config.oauth_providers
        assert config.oauth_providers["google"]["client_id"] == "g_id"
        assert config.oauth_providers["github"]["client_id"] == "gh_id"

    def test_factory_uses_google_credentials_from_oauth_providers(self):
        """Test create_oauth2_authenticator('google') uses per-provider credentials."""
        from actingweb.config import Config
        from actingweb.oauth2 import create_oauth2_authenticator

        config = Config(
            fqdn="test.example.com",
            database="dynamodb",
        )
        config.oauth_providers = {
            "google": {
                "client_id": "google_cid",
                "client_secret": "google_csec",
            },
            "github": {
                "client_id": "github_cid",
                "client_secret": "github_csec",
            },
        }
        config.oauth2_provider = "google"

        auth = create_oauth2_authenticator(config, "google")
        assert auth.provider.client_id == "google_cid"
        assert auth.provider.client_secret == "google_csec"
        assert auth.provider.name == "google"

    def test_factory_uses_github_credentials_from_oauth_providers(self):
        """Test create_oauth2_authenticator('github') uses per-provider credentials."""
        from actingweb.config import Config
        from actingweb.oauth2 import create_oauth2_authenticator

        config = Config(
            fqdn="test.example.com",
            database="dynamodb",
        )
        config.oauth_providers = {
            "google": {
                "client_id": "google_cid",
                "client_secret": "google_csec",
            },
            "github": {
                "client_id": "github_cid",
                "client_secret": "github_csec",
            },
        }
        config.oauth2_provider = "google"

        auth = create_oauth2_authenticator(config, "github")
        assert auth.provider.client_id == "github_cid"
        assert auth.provider.client_secret == "github_csec"
        assert auth.provider.name == "github"

    def test_provider_class_with_explicit_provider_config(self):
        """Test provider classes constructed with explicit provider_config."""
        from actingweb.config import Config
        from actingweb.oauth2 import GitHubOAuth2Provider, GoogleOAuth2Provider

        config = Config(fqdn="test.example.com", database="dynamodb")

        explicit = {"client_id": "explicit_id", "client_secret": "explicit_sec"}
        google = GoogleOAuth2Provider(config, provider_config=explicit)
        assert google.client_id == "explicit_id"
        assert google.client_secret == "explicit_sec"

        github = GitHubOAuth2Provider(config, provider_config=explicit)
        assert github.client_id == "explicit_id"
        assert github.client_secret == "explicit_sec"


class TestGitHubEmailVerification:
    """Test GitHub email verification security in _get_github_primary_email()."""

    def _make_authenticator(self):
        """Create a GitHub OAuth2Authenticator for testing."""
        from actingweb.config import Config
        from actingweb.oauth2 import create_github_authenticator

        config = Config(fqdn="test.example.com", database="dynamodb")
        config.oauth = {"client_id": "test_id", "client_secret": "test_secret"}
        config.oauth2_provider = "github"
        return create_github_authenticator(config)

    def test_primary_verified_email_returned(self):
        """Test primary+verified email is returned (normal case)."""
        auth = self._make_authenticator()
        mock_response = patch(
            "requests.get",
            return_value=type(
                "Response",
                (),
                {
                    "status_code": 200,
                    "json": lambda self: [
                        {
                            "email": "user@example.com",
                            "primary": True,
                            "verified": True,
                        },
                        {
                            "email": "alt@example.com",
                            "primary": False,
                            "verified": True,
                        },
                    ],
                },
            )(),
        )
        with mock_response:
            result = auth._get_github_primary_email("fake_token")
        assert result == "user@example.com"

    def test_unverified_primary_email_skipped(self):
        """Test primary but unverified email is skipped — falls back to first verified."""
        auth = self._make_authenticator()
        mock_response = patch(
            "requests.get",
            return_value=type(
                "Response",
                (),
                {
                    "status_code": 200,
                    "json": lambda self: [
                        {
                            "email": "attacker@evil.com",
                            "primary": True,
                            "verified": False,
                        },
                        {
                            "email": "real@example.com",
                            "primary": False,
                            "verified": True,
                        },
                    ],
                },
            )(),
        )
        with mock_response:
            result = auth._get_github_primary_email("fake_token")
        assert result == "real@example.com"

    def test_no_verified_emails_returns_none(self):
        """Test all unverified emails returns None."""
        auth = self._make_authenticator()
        mock_response = patch(
            "requests.get",
            return_value=type(
                "Response",
                (),
                {
                    "status_code": 200,
                    "json": lambda self: [
                        {
                            "email": "a@example.com",
                            "primary": True,
                            "verified": False,
                        },
                        {
                            "email": "b@example.com",
                            "primary": False,
                            "verified": False,
                        },
                    ],
                },
            )(),
        )
        with mock_response:
            result = auth._get_github_primary_email("fake_token")
        assert result is None

    def test_no_primary_but_verified_email_returned(self):
        """Test no primary email but verified non-primary is returned."""
        auth = self._make_authenticator()
        mock_response = patch(
            "requests.get",
            return_value=type(
                "Response",
                (),
                {
                    "status_code": 200,
                    "json": lambda self: [
                        {
                            "email": "noprimary@example.com",
                            "primary": False,
                            "verified": True,
                        },
                        {
                            "email": "other@example.com",
                            "primary": False,
                            "verified": False,
                        },
                    ],
                },
            )(),
        )
        with mock_response:
            result = auth._get_github_primary_email("fake_token")
        assert result == "noprimary@example.com"


class TestWithVersioning:
    """``with_versioning()`` (4.1): off unless called."""

    def _app(self) -> ActingWebApp:
        return ActingWebApp(aw_type="urn:actingweb:test:versioning")

    def test_off_by_default(self) -> None:
        assert self._app().get_config().versioning is None

    def test_on_with_defaults(self) -> None:
        app = self._app()
        assert app.with_versioning() is app
        settings = app.get_config().versioning
        assert settings is not None
        assert settings.max_versions is None
        assert settings.max_bytes == 2 * 1024 * 1024

    def test_limits_are_stored(self) -> None:
        settings = (
            self._app()
            .with_versioning(max_versions=7, max_bytes=1000)
            .get_config()
            .versioning
        )
        assert settings is not None
        assert (settings.max_versions, settings.max_bytes) == (7, 1000)

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"max_versions": 0},
            {"max_versions": -1},
            {"max_versions": True},
            {"max_versions": 1.5},
            {"max_bytes": 0},
            {"max_bytes": False},
        ],
    )
    def test_bad_limits_are_refused(self, kwargs: dict[str, object]) -> None:
        app = self._app()
        with pytest.raises(ValueError):
            app.with_versioning(**kwargs)  # type: ignore[arg-type]
        assert app.get_config().versioning is None
