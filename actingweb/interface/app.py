"""
Main ActingWebApp class providing fluent API for application configuration.
"""

import os
import time
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from .. import __version__
from ..config import Config
from ..migration_guide import guide_section
from ..property_list_span import (
    HEAD_FIELDS_DEFAULT_BYTES,
    HeadFieldDeclarations,
    validate_limit_pair,
    validate_max_bytes,
    validate_span_threshold,
)
from ..single_use import validate_refresh_token_grace
from ..subscription_config import SubscriptionProcessingConfig
from .hooks import HookMetadata, HookRegistry

if TYPE_CHECKING:
    from ..deletion import DeletionRecord
    from .integrations.fastapi_integration import FastAPIIntegration
    from .integrations.flask_integration import FlaskIntegration


# "Not given" for builder arguments where None is a meaningful value.
_UNSET: Any = object()


class StoreNotReady(RuntimeError):
    """The database is not ready for this version of the library (see
    :meth:`ActingWebApp.check_ready`).

    The base of :class:`UniqueCreatorNotReady`,
    :class:`PropertyLookupNotReady`, :class:`AttributeSchemaNotReady`,
    :class:`PropertySchemaNotReady`, :class:`EmailAsCreatorNotReady` and
    :class:`StoreLayoutNewer`.
    ``check_ready()`` raises the specific subclass when one check refuses
    and a plain ``StoreNotReady`` listing every message when more do, so an
    operator fixes them in one deploy window; catch this class to handle
    any.

    ``unavailable`` is True when the store did not answer (a check faulted
    on every attempt), False when it answered "not ready" (a missing table
    or a denied permission included). A refusal for more than one reason is
    ``unavailable`` only if every reason is. It is not permission to serve:
    a function platform can retry the initialisation on it, an operator
    acts on the other.
    """

    def __init__(self, message: str = "", *, unavailable: bool = False) -> None:
        super().__init__(message)
        self.unavailable = unavailable


class UniqueCreatorNotReady(StoreNotReady):
    """``with_unique_creator()`` is on, but the database does not enforce it
    yet (see :meth:`ActingWebApp.check_ready`)."""


class PropertyLookupNotReady(StoreNotReady):
    """The reverse-lookup table is not ready for the configured indexed
    properties (see :meth:`ActingWebApp.check_ready`). The message names the
    ``actingweb-property-lookup`` command that makes it ready."""


class AttributeSchemaNotReady(StoreNotReady):
    """Attribute lists cannot work on this database (see
    :meth:`ActingWebApp.check_ready`): on PostgreSQL the revision that widens
    ``attributes.bucket_name`` and ``name`` and indexes list rows has not
    run, or its index is INVALID; on any backend, a custom attribute backend
    lacks one of the list primitives."""


class EmailAsCreatorNotReady(StoreNotReady):
    """``with_email_as_creator`` is on, but the actors that existed before
    4.0 have not been moved to their stored email
    (``actingweb-unique-creators creator-to-email``), or the actor backend
    lacks ``rename_creator`` (see :meth:`ActingWebApp.check_ready`)."""


class PropertySchemaNotReady(StoreNotReady):
    """The property store lacks what 4.1 reads through (see
    :meth:`ActingWebApp.check_ready`): a custom property backend has no
    ``get_range_page`` (any database), or on PostgreSQL the byte-order name
    index ``ix_properties_name_c`` is missing, INVALID (a build that failed
    or is still running) or defined otherwise. Raised with versioning on or
    off."""


class StoreLayoutNewer(StoreNotReady):
    """A later release has re-laid the store (its operator step recorded a
    store layout above this release's), so this release would misread it
    (see :meth:`ActingWebApp.check_ready`). The message names the release
    that set the layout and why. Run that release, or a later one; this
    one cannot serve the store. Also raised, with ``unavailable``, when the
    marker could not be read."""


#: Start-up checks: attempts per check, and the back-off budget (seconds)
#: shared by every check of one ``check_ready()``.
_STARTUP_ATTEMPTS = 3
_STARTUP_BACKOFF = (0.5, 1.5)
_STARTUP_SLEEP_BUDGET = 2.0

_ANSWERED_DYNAMODB_CODES = frozenset(
    {
        "ResourceNotFoundException",
        "AccessDeniedException",
        "UnrecognizedClientException",
    }
)
_ANSWERED_PG_CLASSES = frozenset(
    {"UndefinedTable", "UndefinedColumn", "InsufficientPrivilege", "InvalidSchemaName"}
)


def _store_answered(exc: BaseException) -> bool:
    """Whether a probe's exception is the store's answer (a missing table,
    a denied permission), not a fault to retry."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(seen) < 8:
        seen.add(id(current))
        code = getattr(current, "cause_response_code", None)
        response = getattr(current, "response", None)
        if code is None and isinstance(response, dict):
            code = (response.get("Error") or {}).get("Code")
        if code in _ANSWERED_DYNAMODB_CODES or type(current).__name__ in (
            "TableDoesNotExist",
        ):
            return True
        if any(
            k.__name__ in _ANSWERED_PG_CLASSES and k.__module__.startswith("psycopg")
            for k in type(current).__mro__
        ):
            return True
        current = current.__cause__ or current.__context__
    return False


class ActingWebApp:
    """
    Main application class for ActingWeb with fluent configuration API.

    Example usage:

    .. code-block:: python

        app = (
            ActingWebApp(
                aw_type="urn:actingweb:example.com:myapp",
                database="dynamodb",
                fqdn="myapp.example.com",
            )
            .with_oauth(client_id="...", client_secret="...")
            .with_web_ui()
            .with_devtest()
        )

        @app.lifecycle_hook("actor_created")
        def handle_actor_created(actor: 'ActorInterface') -> None:
            # Custom logic after actor creation
            pass
    """

    def __init__(
        self,
        aw_type: str,
        database: str | None = None,
        fqdn: str = "",
        proto: str = "https://",
    ):
        self.aw_type = aw_type
        # Allow DATABASE_BACKEND environment variable to override default
        self.database = database or os.getenv("DATABASE_BACKEND", "dynamodb")
        # Stripped here so the value the app holds is the value Config
        # accepts (Config validates the rest at construction).
        self.fqdn = (fqdn or os.getenv("APP_HOST_FQDN", "localhost")).strip()
        self.proto = (proto or os.getenv("APP_HOST_PROTOCOL", "https://")).strip()

        # Configuration options
        # Multi-provider OAuth: dict of provider_name -> config dict
        # Empty string key "" is used for backward-compat single-provider calls
        self._oauth_configs: dict[str, dict[str, Any]] = {}
        self._actors_config: dict[str, dict[str, Any]] = {}
        self._enable_ui = False
        self._enable_devtest = False
        self._app_version: str | None = None
        self._enable_bot = False
        self._bot_config: dict[str, Any] | None = None
        self._www_auth = "basic"
        self._unique_creator = True
        self._deferred_deletion = False
        self._force_email_prop_as_creator = False
        self._enable_mcp = True  # MCP enabled by default
        self._mcp_server_name = "actingweb"
        self._mcp_server_version: str | None = None
        self._mcp_instructions: str | None = None
        self._mcp_require_auth_for_initialize = False
        self._mcp_require_pkce = True
        self._sync_subscription_callbacks = False  # Async by default
        # None means "not set via the builder": Config's default, or a value
        # assigned on the Config, stays authoritative.
        self._refresh_token_grace_period: int | None = None
        # None = the builder was never asked: a value assigned on the Config
        # survives. After with_open_factory() the builder's value wins.
        self._open_factory: bool | None = None
        # Any provider builder was called: the factory is closed by default.
        self._provider_builder_called = False
        # _UNSET = with_list_item_limits() was not given that argument: the
        # backend default, or a value assigned on the Config, stays
        # authoritative. None is a real value (spanning off / no ceiling).
        self._list_item_span_threshold: Any = _UNSET
        self._list_item_max_bytes: Any = _UNSET
        self._thread_pool_workers = (
            10  # Default thread pool size for FastAPI integration
        )

        # Property lookup configuration. None means "not set via the builder":
        # Config's own default and the INDEXED_PROPERTIES env override stay
        # authoritative. An explicit with_indexed_properties() call takes
        # precedence over both (builder > env > default).
        self._indexed_properties: list[str] | None = None

        # Peer profile caching configuration
        # None = disabled, list of attributes = enabled
        self._peer_profile_attributes: list[str] | None = None

        # Peer capabilities (methods/actions) caching configuration
        self._peer_capabilities_caching: bool = False

        # Peer permissions caching configuration
        self._peer_permissions_caching: bool = False

        # Additional allowed SPA redirect origins (split-domain deployments)
        self._spa_redirect_origins: list[str] = []

        # Allowed CORS origins for the SPA OAuth endpoints (default: allow all)
        self._spa_cors_origins: list[str] = ["*"]

        # Hook registry
        self.hooks = HookRegistry()

        # Subscription processing configuration
        self._subscription_config = SubscriptionProcessingConfig()
        # Outbound delivery settings set by with_callback_delivery() (or
        # with_subscription_processing()), kept apart so either order works.
        self._delivery_settings: dict[str, Any] = {}
        self._subscription_data_hooks: dict[str, list[Callable[..., Any]]] = {}

        # Service registry for third-party OAuth2 services
        self._service_registry: Any | None = None  # Lazy initialized

        # Internal config object (lazy initialized)
        self._config: Config | None = None
        # Automatically initialize permission system for better performance
        self._initialize_permission_system()

    def _attach_service_registry_to_config(self) -> None:
        """Ensure the Config instance exposes the shared service registry."""
        if self._config is None:
            return

        # Always set attribute so downstream code can rely on it existing
        self._config.service_registry = self._service_registry  # type: ignore[attr-defined]

    def _warn_lambda_async_callbacks(self) -> None:
        """Warn if running in Lambda environment without sync callbacks enabled."""
        import logging

        logger = logging.getLogger(__name__)

        # Detect Lambda environment through AWS environment variables
        # AWS_LAMBDA_FUNCTION_NAME is set in all Lambda functions
        # AWS_EXECUTION_ENV contains runtime info (e.g., "AWS_Lambda_python3.11")
        is_lambda = bool(
            os.environ.get("AWS_LAMBDA_FUNCTION_NAME")
            or os.environ.get("AWS_EXECUTION_ENV", "").startswith("AWS_Lambda_")
        )

        if is_lambda and not self._sync_subscription_callbacks:
            logger.warning(
                "Running in AWS Lambda with async subscription callbacks enabled. "
                "Fire-and-forget callbacks may be lost when Lambda function freezes. "
                "Consider enabling sync callbacks with .with_sync_callbacks() "
                "to ensure callback delivery before function freeze. "
                "See: https://docs.actingweb.org/guides/lambda-deployment.html"
            )

    def _apply_runtime_changes_to_config(self) -> None:
        """Propagate builder changes to an existing Config instance.

        This keeps configuration consistent even if get_config() was called
        early (e.g., during startup warmups) before builder methods like
        with_oauth() were invoked.
        """
        if self._config is None:
            return
        # Core toggles
        self._config.version = self._app_version or __version__
        self._config.ui = self._enable_ui
        self._config.devtest = self._enable_devtest
        self._config.www_auth = self._www_auth
        self._config.unique_creator = self._unique_creator
        self._config.deferred_deletion = self._deferred_deletion
        self._config.force_email_prop_as_creator = self._force_email_prop_as_creator
        # MCP configuration. Must be re-applied here because __init__ builds the
        # Config eagerly (via _initialize_permission_system) before with_mcp()
        # runs; without this, with_mcp(enable=..., server_name=..., instructions=)
        # would be silently ignored on the cached config.
        self._config.mcp = self._enable_mcp
        self._config.mcp_server_name = self._mcp_server_name
        self._config.mcp_instructions = self._mcp_instructions
        self._config.mcp_server_version = self._mcp_server_version
        self._config.mcp_require_auth_for_initialize = (
            self._mcp_require_auth_for_initialize
        )
        self._config.mcp_require_pkce = self._mcp_require_pkce
        # OAuth configuration — multi-provider support
        if self._oauth_configs:
            # Build named providers (skip the empty-string default key)
            named: dict[str, dict[str, Any]] = {
                k: dict(v) for k, v in self._oauth_configs.items() if k
            }
            if named:
                self._config.oauth_providers = named
                # Backward compat: oauth points to the first named provider
                first_name = next(iter(named))
                self._config.oauth = dict(named[first_name])
                self._config.oauth2_provider = first_name
            else:
                # Single unnamed provider (backward compat path)
                default_cfg = self._oauth_configs.get("")
                if default_cfg is not None:
                    self._config.oauth = dict(default_cfg)
        # Actor types and bot config
        if self._actors_config:
            self._config.actors = dict(self._actors_config)
        if self._enable_bot:
            self._config.bot = dict(self._bot_config or {})
        # Property lookup configuration. Only stamp values the builder was
        # explicitly given; None must leave Config's default and the
        # INDEXED_PROPERTIES env override intact.
        # (An unconditional hasattr() guard here used to clobber the env vars
        # on every with_*() call.)
        if self._indexed_properties is not None:
            self._config.indexed_properties = self._indexed_properties
        # Subscription callback mode
        if hasattr(self, "_sync_subscription_callbacks"):
            self._config.sync_subscription_callbacks = self._sync_subscription_callbacks
            # Warn if running in Lambda without sync callbacks enabled
            self._warn_lambda_async_callbacks()
        # Refresh-token grace period (both refresh ladders). Only a value the
        # builder was given: without a builder call, a value assigned on the
        # Config survives; after one, the builder's value wins.
        if self._refresh_token_grace_period is not None:
            self._config.refresh_token_grace_period = self._refresh_token_grace_period
        self._config.provider_configured = self._provider_builder_called
        if self._open_factory is not None:
            self._config.open_factory = self._open_factory
        self._apply_list_item_limits()
        # Peer profile caching configuration
        if hasattr(self, "_peer_profile_attributes"):
            self._config.peer_profile_attributes = self._peer_profile_attributes
        # Peer capabilities (methods/actions) caching configuration
        if hasattr(self, "_peer_capabilities_caching"):
            self._config.peer_capabilities_caching = self._peer_capabilities_caching
        if hasattr(self, "_peer_capabilities_max_age_seconds"):
            self._config.peer_capabilities_max_age_seconds = (
                self._peer_capabilities_max_age_seconds
            )
        # Peer permissions caching configuration
        if hasattr(self, "_peer_permissions_caching"):
            self._config.peer_permissions_caching = self._peer_permissions_caching
        # Auto-delete on revocation configuration
        if hasattr(self, "_auto_delete_on_revocation"):
            self._config.auto_delete_on_revocation = self._auto_delete_on_revocation
        # Notify peer on change configuration
        if hasattr(self, "_notify_peer_on_change"):
            self._config.notify_peer_on_change = self._notify_peer_on_change
        # Additional allowed SPA redirect origins
        if hasattr(self, "_spa_redirect_origins"):
            self._config.spa_redirect_origins = list(self._spa_redirect_origins)
        # Allowed CORS origins for the SPA OAuth endpoints
        if hasattr(self, "_spa_cors_origins"):
            self._config.spa_cors_origins = list(self._spa_cors_origins)
        # Keep service registry reference in sync
        self._attach_service_registry_to_config()

    def with_oauth(
        self,
        client_id: str,
        client_secret: str,
        scope: str = "",
        auth_uri: str = "",
        token_uri: str = "",
        provider: str = "",
        **kwargs: Any,
    ) -> "ActingWebApp":
        """Configure OAuth authentication.

        Can be called multiple times with different ``provider`` values to
        configure multiple OAuth providers simultaneously.

        .. note::

            When calling ``with_oauth()`` multiple times for different
            providers, **every** call must include an explicit ``provider``
            name.  Mixing a nameless call (legacy single-provider API) with
            named calls will silently drop the nameless provider from the
            multi-provider configuration.

        Args:
            client_id: OAuth client ID
            client_secret: OAuth client secret
            scope: OAuth scope string
            auth_uri: Authorization endpoint URL
            token_uri: Token exchange endpoint URL
            provider: Provider name (e.g. ``"google"``, ``"github"``).
                When empty, stores as the single default provider for
                backward compatibility.
            **kwargs: Additional OAuth config values
        """
        oauth_cfg: dict[str, Any] = {
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": f"{self.proto}{self.fqdn}/oauth/callback",
            "scope": scope,
            "auth_uri": auth_uri or "https://api.actingweb.net/v1/authorize",
            "token_uri": token_uri or "https://api.actingweb.net/v1/access_token",
            "response_type": "code",
            "grant_type": "authorization_code",
            "refresh_type": "refresh_token",
            **kwargs,
        }
        # Store under the provider key (empty string for backward-compat default)
        self._oauth_configs[provider] = oauth_cfg
        self._www_auth = "oauth"
        self._provider_builder_called = True
        # Ensure existing config (if already created) is updated
        self._apply_runtime_changes_to_config()
        return self

    def with_web_ui(self, enable: bool = True) -> "ActingWebApp":
        """Enable or disable the web UI."""
        self._enable_ui = enable
        self._apply_runtime_changes_to_config()
        return self

    def with_app_version(self, version: str) -> "ActingWebApp":
        """Set the application's version, served at ``/meta/version`` and in
        the ``/meta`` object (4.0).

        The specification defines ``/meta/version`` as the version of the
        application, not of the library serving it. Unset, it is the
        ActingWeb library's version, as before; an application should set
        its own (any non-empty string, for example ``"2.3.1"``).
        """
        if not isinstance(version, str) or not version.strip():
            raise ValueError("with_app_version() needs a non-empty version string")
        self._app_version = version
        self._apply_runtime_changes_to_config()
        return self

    def with_devtest(self, enable: bool = True) -> "ActingWebApp":
        """Enable or disable development/testing endpoints."""
        self._enable_devtest = enable
        self._apply_runtime_changes_to_config()
        return self

    def with_open_factory(self, enable: bool = True) -> "ActingWebApp":
        """Open or close the actor factory (``POST /``).

        The factory creates an actor for any address from unauthenticated
        input. Closed, the request answers 403 and sign-in through a provider
        is the only way to get an actor; the default ``GET /`` page keeps its
        email form when a provider is configured (a form ``POST /`` is then a
        sign-in redirect) and offers none otherwise.

        Default (4.0): closed when a sign-in provider builder was called
        (``with_oauth``, ``with_github``, ``with_apple_sign_in``,
        ``with_google_native``, whatever its credentials), open otherwise.
        ``with_open_factory(True)`` opens it with a provider, for an
        application whose peers create trustees through it or whose users
        create actors with the form; a basic-auth deployment needs no call.
        """
        self._open_factory = enable
        self._apply_runtime_changes_to_config()
        return self

    @staticmethod
    def _warn_on_schemeless_origins(origins: tuple[str, ...], builder: str) -> None:
        """Warn about origins missing a scheme.

        SPA origins are matched by scheme+host; an entry without a scheme (e.g.
        ``"app.example.com"`` instead of ``"https://app.example.com"``) is
        silently ignored by the allowlist / never matches the request Origin. Warn
        so the misconfiguration is visible instead of a silent no-op.
        """
        bad = [o for o in origins if o and o != "*" and "://" not in o]
        if bad:
            import logging

            logging.getLogger(__name__).warning(
                "%s(): ignoring origin(s) without a scheme %s — "
                "use a full origin like 'https://app.example.com'",
                builder,
                bad,
            )

    def with_spa_redirect_origins(self, *origins: str) -> "ActingWebApp":
        """Allow additional SPA redirect origins (split-domain deployments).

        The ``redirect_uri`` passed to ``POST /oauth/spa/authorize`` is validated
        against an allowlist — the backend's own FQDN plus the origins of
        configured OAuth redirect URIs / Apple mobile deep links. An off-origin
        ``redirect_uri`` is rejected with ``400`` (closing an open-redirect /
        one-time-session-id leak). Use this when your SPA is served from a
        different origin than the backend FQDN so its authorize requests are
        accepted.

        Origins must be scheme + host (+ optional port), e.g.
        ``https://app.example.com``. Same-origin SPAs need no configuration.

        Args:
            *origins: One or more allowed SPA origins. Calling with no arguments
                clears any previously configured origins.

        Returns:
            Self for method chaining

        Example::

            app = (
                ActingWebApp(...)
                .with_spa_redirect_origins("https://app.example.com")
            )
        """
        self._warn_on_schemeless_origins(origins, "with_spa_redirect_origins")
        self._spa_redirect_origins = list(origins)
        self._apply_runtime_changes_to_config()
        return self

    def with_spa_cors_origins(self, *origins: str) -> "ActingWebApp":
        """Restrict the CORS origins allowed on the SPA OAuth endpoints.

        Controls ``Access-Control-Allow-Origin`` for the ``/oauth/spa/*``
        endpoints. The default is ``"*"`` (echo the request origin — allow all),
        which is convenient for development but should be tightened in production
        to the specific origins that serve your SPA. Calling with no arguments
        resets to allow-all.

        Origins are scheme + host (+ optional port), e.g.
        ``https://app.example.com``.

        Args:
            *origins: One or more allowed CORS origins. No arguments restores the
                allow-all (``"*"``) default.

        Returns:
            Self for method chaining

        Example::

            app = (
                ActingWebApp(...)
                .with_spa_cors_origins(
                    "https://app.example.com",
                    "https://staging.app.example.com",
                )
            )
        """
        self._warn_on_schemeless_origins(origins, "with_spa_cors_origins")
        self._spa_cors_origins = list(origins) if origins else ["*"]
        self._apply_runtime_changes_to_config()
        return self

    def with_indexed_properties(
        self, properties: list[str] | None = None
    ) -> "ActingWebApp":
        """Configure which properties support reverse lookups via lookup table.

        Properties specified here will have their values indexed in a separate
        lookup table, enabling reverse lookups (value -> actor_id) without the
        2048-byte size limit imposed by DynamoDB Global Secondary Indexes.

        Args:
            properties: List of property names to index. Default is
                ["oauthId", "email", "externalUserId"]. Set to empty list []
                to disable all reverse lookups.

        Returns:
            Self for method chaining

        Example::

            app = (
                ActingWebApp(...)
                .with_indexed_properties(["oauthId", "email", "customUserId"])
            )

        Note:
            Only properties listed here can be used with Actor.get_from_property().
            Changes require application restart to take effect.
            An explicit call to this method takes precedence over the
            INDEXED_PROPERTIES environment variable; if this method is never
            called, the env variable (when set) overrides the library default.
        """
        if properties is not None:
            self._indexed_properties = properties
        self._apply_runtime_changes_to_config()
        return self

    def with_legacy_property_index(self, enable: bool = False) -> "ActingWebApp":
        """Removed in 4.0; always raises ``RuntimeError``.

        The legacy GSI/index reverse lookup is gone and the lookup table is
        the only mechanism, so there is nothing to switch. The method stays
        as a tombstone so a leftover call fails at configure time with the
        migration pointer instead of with an ``AttributeError`` deep in
        startup. It is removed at the next major release.

        Raises:
            RuntimeError: always; the message names the migration guide and
                ``actingweb-property-lookup``.
        """
        from actingweb.config import LEGACY_LOOKUP_REMOVED

        raise RuntimeError(
            LEGACY_LOOKUP_REMOVED.format(what=f"with_legacy_property_index({enable!r})")
        )

    def with_dynamodb(self, auto_create_tables: bool = True) -> "ActingWebApp":
        """Configure DynamoDB backend options.

        Args:
            auto_create_tables: When True (default), tables are created
                automatically on first access — convenient for development.
                Set False for production deployments that manage tables via
                infrastructure-as-code; the runtime IAM role can then drop
                the ``dynamodb:CreateTable`` and ``dynamodb:DescribeTable``
                permissions.

        Returns:
            Self for method chaining

        Note:
            An explicit call takes precedence over the
            ``AWS_DB_AUTO_CREATE_TABLES`` environment variable. Call it
            before integrating with the web framework — the setting only
            affects tables not yet accessed. Has no effect on the
            PostgreSQL backend (tables there are managed by Alembic).
        """
        from ..db.dynamodb._ensure import set_auto_create

        set_auto_create(auto_create_tables)
        return self

    def with_bot(
        self, token: str = "", email: str = "", secret: str = "", admin_room: str = ""
    ) -> "ActingWebApp":
        """Configure bot integration."""
        self._enable_bot = True
        self._bot_config = {
            "token": token or os.getenv("APP_BOT_TOKEN", ""),
            "email": email or os.getenv("APP_BOT_EMAIL", ""),
            "secret": secret or os.getenv("APP_BOT_SECRET", ""),
            "admin_room": admin_room or os.getenv("APP_BOT_ADMIN_ROOM", ""),
        }
        self._apply_runtime_changes_to_config()
        return self

    def with_unique_creator(self, enable: bool = True) -> "ActingWebApp":
        """Set creator uniqueness, which is **on by default** since 4.0.

        With it on the database holds one actor per creator and
        :meth:`check_ready` refuses to start until the database enforces
        it. A store with no actors enables it itself at the first start (on
        DynamoDB only with ``AWS_DB_PREFIX`` set explicitly; on PostgreSQL
        with a role that may create an index); one that already holds
        actors needs ``actingweb-unique-creators report``,
        ``resolve --apply`` and ``enable --apply`` first. Pass
        ``with_unique_creator(False)`` to opt out and keep the older,
        duplicate-tolerant behaviour.
        """
        self._unique_creator = enable
        self._apply_runtime_changes_to_config()
        return self

    def with_deferred_deletion(self, enable: bool = True) -> "ActingWebApp":
        """Split an account's deletion into a quick begin and a later
        finish (4.2; off by default).

        With it on, HTTP ``DELETE /<id>`` and :meth:`begin_deletion` ask the
        ``actor_delete_requested`` hooks, mark the deletion, run
        ``actor_deleted``, close the account (its creator is renamed to a
        reserved value, its passphrase rotated and its email released, so
        the same address can sign up again at once), revoke its tokens and
        run ``actor_deletion_begun``. Nothing is wiped: the application's
        worker calls :meth:`finish_deletion`, started from the
        ``actor_deletion_begun`` hook. A closed account refuses every caller
        on every 4.2 process, whether the setting is on there or not.

        **Deploying it.** A 4.1 process ignores a deferred deletion and
        wipes it when it meets one (a repeated ``DELETE``, a sign-in, the
        operator command). The safe sequence is two deploys: 4.2 everywhere
        with the setting off, then the setting on. Turning it on in the
        same deploy that brings 4.2 accepts that, while 4.1 processes
        remain, such a process can wipe a waiting deletion without the
        application's ``before_wipe``. Nothing stored enforces either.
        """
        self._deferred_deletion = enable
        self._apply_runtime_changes_to_config()
        return self

    def begin_deletion(self, actor_id: str) -> "DeletionRecord":
        """Begin the deferred deletion of ``actor_id`` (4.2); the record as
        it is afterwards.

        On an account with no deletion in flight it begins one: the
        ``actor_delete_requested`` hooks are asked first and can refuse.
        On a marked account it completes the begin (no hook that can refuse
        is asked); on a complete begin or a gone row it changes nothing. A
        step after the marker that faults is logged and the record then
        reads as not complete: call it again, or let the finish complete it.

        Raises:
            DeferredDeletionNotConfigured: the setting is off; nothing changed.
            DeletionRefused: an ``actor_delete_requested`` hook refused.
            DeletionInProgress: another begin or finish holds the claim.
            DbError: a strict read or the marker's first write faulted.
        """
        from ..actor import Actor
        from ..db.exceptions import DeferredDeletionNotConfigured
        from ..deletion import read_record
        from ..deletion_finish import begin

        config = self.get_config()
        if not config.deferred_deletion:
            raise DeferredDeletionNotConfigured()
        actor = Actor(actor_id, config=config)  # closed: internal
        if actor.id:
            begin(actor, config=config, hooks=self.hooks)
        return read_record(actor_id, config)

    def finish_deletion(
        self,
        actor_id: str,
        *,
        progress: Callable[[], None] | None = None,
        before_wipe: Callable[[str], None] | None = None,
    ) -> "DeletionRecord":
        """Finish the deletion of ``actor_id`` (4.2); the record (``GONE``).

        Completes what begin left (never a hook of begin's), revokes the
        tokens once more, calls ``before_wipe(actor_id)`` under the claim,
        wipes the account with its row last, records the finish and runs
        ``actor_deleted_complete``. Works with the setting off, on a
        deletion that is not deferred, with the row already gone and on a
        closed account whose marker is gone. A finished deletion is left as
        it is.

        ``progress`` is called during the wipe, at most once a second: on
        DynamoDB inside the paced deletes and between attribute rows, on
        PostgreSQL between the wipe's steps. Use it to renew the worker's
        own claim; raise from it to stop. What ``progress`` or
        ``before_wipe`` raises stops the finish before or during the wipe
        and reaches the caller as raised; a later call continues.

        Unlike ``actingweb.deletion_finish.finish_deletion(actor, ...)`` (the
        one-call finisher HTTP ``DELETE`` uses without the setting, which
        never wipes a deferred deletion), this works by id and requires a
        deletion to have begun.

        Raises:
            DeletionNotBegun: the account is live and not being deleted.
            DeletionInProgress: another finisher holds the claim
                (``retry_after``).
            DbError: a fault, also when the backend did not confirm the row
                removal; call it again.
        """
        from ..deletion import read_record
        from ..deletion_finish import finish_by_id

        config = self.get_config()
        finish_by_id(
            actor_id,
            config=config,
            hooks=self.hooks,
            progress=progress,
            before_wipe=before_wipe,
        )
        return read_record(actor_id, config)

    def complete_stalled_deletions(self, *, min_age_seconds: float = 300) -> list[str]:
        """Complete the deferred begins that stopped after their marker
        (4.2); the account ids whose begin is complete afterwards.

        A begin whose ``actor_deletion_begun`` hook raised, or whose park or
        token sweep faulted, has closed the account (``DELETE`` answered
        204, a repeat is refused) but may never have started the worker.
        This finds each such deletion that began at least
        ``min_age_seconds`` ago and holds no claim, and begins it again:
        the steps left run and ``actor_deletion_begun`` runs once more, so
        the worker is started. No ``actor_delete_requested`` hook is asked.
        Run it on a schedule (every few minutes is enough). It lists the
        deletion markers in one read and reads the account of each stalled
        begin.

        Raises:
            DeferredDeletionNotConfigured: the setting is off; nothing changed.
            DbError: the markers could not be listed.
        """
        from ..db.exceptions import DeferredDeletionNotConfigured
        from ..deletion_finish import complete_stalled_begins

        config = self.get_config()
        if not config.deferred_deletion:
            raise DeferredDeletionNotConfigured()
        return complete_stalled_begins(
            config, self.hooks, min_age_seconds=min_age_seconds
        )

    def get_deletion_record(self, actor_id: str) -> "DeletionRecord":
        """Where the deletion of ``actor_id`` stands (4.2): live, pending, in
        progress, gone or unknown, decided by the account row first. For
        in-process use; never serve it to a caller not authenticated for
        the account."""
        from ..deletion import read_record

        return read_record(actor_id, self.get_config())

    def with_email_as_creator(self, enable: bool = True) -> "ActingWebApp":
        """Force email property as creator."""
        self._force_email_prop_as_creator = enable
        self._apply_runtime_changes_to_config()
        return self

    def with_mcp(
        self,
        enable: bool = True,
        server_name: str = _UNSET,
        instructions: str | None = _UNSET,
        *,
        require_auth_for_initialize: bool = _UNSET,
        require_pkce: bool = _UNSET,
        server_version: str = _UNSET,
    ) -> "ActingWebApp":
        """Enable or disable MCP (Model Context Protocol) functionality.

        A later call changes only the options it names: ``with_mcp()``
        again keeps the server name, instructions and the two security
        options an earlier call set.

        Args:
            enable: If True, enable MCP support.
            server_name: Name announced in the MCP initialise handshake
                and reported by ``GET /mcp`` and ``GET /mcp/info``.
                Some clients use this as the default tool prefix
                (``emm:search`` vs ``actingweb:search``). Defaults to
                ``"actingweb"``. The first ``with_mcp()`` call sets the
                process-wide singleton name; subsequent re-configuration
                does not rename existing per-actor servers.
            instructions: Optional server-level orientation string
                surfaced on the MCP ``InitializeResult.instructions``
                field per protocol. Clients display it to the LLM on
                initial connection. Use it to point new LLMs at an
                entry-point tool (e.g. ``how_to_use()``). Like
                ``server_name``, the first call wins for the singleton.
            require_auth_for_initialize: If True, an unauthenticated
                ``initialize`` answers 401 with the ``WWW-Authenticate``
                challenge (503 when the token store is down), so a client
                starts its OAuth flow at the handshake. Default False: the
                handshake is answered and the first authenticated method
                is challenged.
            require_pkce: Default True: the built-in authorisation server
                requires a PKCE ``code_challenge`` from every client, at
                authorise, at the callback and at the token exchange (MCP's
                authorisation rules, OAuth 2.1). False restores the 4.0.0rc1
                behaviour exactly: only a public client is refused at
                authorise without a challenge, and a code without one is
                accepted at callback and exchange. An application whose
                clients have not been checked upgrades with False and
                enforces in a later change.
            server_version: The version announced as ``serverInfo.version``
                in the MCP initialise handshake (4.0): any non-empty string,
                for example ``"2.3.1"``. Unset, it is the ActingWeb
                library's version; ``with_app_version()`` does not change
                it. ``initialize`` is answered without authentication by
                default (``require_auth_for_initialize``), so the value is
                public.
        """
        if server_version is not _UNSET and (
            not isinstance(server_version, str) or not server_version.strip()
        ):
            raise ValueError(
                "with_mcp(server_version=...) needs a non-empty version string"
            )
        self._enable_mcp = enable
        if server_name is not _UNSET:
            self._mcp_server_name = server_name
        if instructions is not _UNSET:
            self._mcp_instructions = instructions
        if require_auth_for_initialize is not _UNSET:
            self._mcp_require_auth_for_initialize = bool(require_auth_for_initialize)
        if require_pkce is not _UNSET:
            self._mcp_require_pkce = bool(require_pkce)
        if server_version is not _UNSET:
            self._mcp_server_version = server_version
        # Config.aw_supported is computed on every read, so the ``mcp`` tag
        # follows the flag as soon as it is applied to the config.
        self._apply_runtime_changes_to_config()
        return self

    def with_sync_callbacks(self, enable: bool = True) -> "ActingWebApp":
        """Enable synchronous subscription callbacks.

        When enabled, subscription callbacks use blocking HTTP requests instead of
        async fire-and-forget. This ensures callbacks complete before the request
        handler returns, which is important for Lambda/serverless where async tasks
        may be lost when the function freezes after returning a response.

        Callbacks are async (fire-and-forget) unless this method is called: the
        underlying setting defaults to False, so calling this method at all is
        what opts in.

        Args:
            enable: If True, use synchronous callbacks. Default is True, so
                calling ``with_sync_callbacks()`` with no arguments enables it.

        Returns:
            Self for method chaining.
        """
        self._sync_subscription_callbacks = enable
        self._apply_runtime_changes_to_config()
        return self

    def _apply_list_item_limits(self) -> None:
        """Stamp the list-item limits the builder was given onto the Config.
        Only given values: an omitted argument leaves the backend default,
        or a value assigned on the Config, in place."""
        if self._config is None:
            return
        if self._list_item_span_threshold is not _UNSET:
            self._config.list_item_span_threshold = self._list_item_span_threshold
        if self._list_item_max_bytes is not _UNSET:
            self._config.list_item_max_bytes = self._list_item_max_bytes
        # with_list_head_fields(): stamped the same way (unset leaves a value
        # assigned on the Config in place).
        head_fields = getattr(self, "_list_head_fields", _UNSET)
        if head_fields is not _UNSET:
            self._config.list_head_fields = head_fields

    def with_list_head_fields(
        self,
        *,
        property_lists: Mapping[str, Sequence[str]] | None = None,
        attribute_lists: Mapping[tuple[str, str], Sequence[str]] | None = None,
        max_bytes: int = HEAD_FIELDS_DEFAULT_BYTES,
    ) -> "ActingWebApp":
        """Declare fields of a spanned list item that a body-free read
        returns from its head row (``ListItemHandle.head_fields``).

        A key of ``property_lists`` is a list name, or a prefix ending in
        ``*``; an exact name wins, then the longest prefix. A key of
        ``attribute_lists`` is ``(bucket pattern, name pattern)``: the
        bucket decides first (exact, then longest prefix), then the name.
        A value names the item's top-level keys, in the order they are
        kept when the head would pass ``max_bytes``. Each value must be a
        JSON scalar (string, number, boolean or null) for the item to get a
        head. Head fields are hints: they are not covered by the body's
        digest and never prove the body exists.

        Every process that writes the lists carries the same declaration: a
        write rebuilds the head from the writer's own declaration (none
        means no head fields). A second call replaces the first.

        Args:
            property_lists: ``{list pattern: [field, ...]}``.
            attribute_lists: ``{(bucket pattern, name pattern): [field, ...]}``.
            max_bytes: The bound on one item's whole head object, as UTF-8
                bytes, from 1 to 4,096 (default 1,024). A head never grows
                its row past the list's span threshold either.

        Returns:
            Self for method chaining.

        Raises:
            ValueError: A pattern has ``*`` anywhere but at its end; the
                fields are a bare string, empty, more than 32, repeated,
                empty names, names over 64 characters or ``gen``; or
                ``max_bytes`` is out of range. The message names the
                pattern.
        """
        self._list_head_fields: Any = HeadFieldDeclarations.compile(
            property_lists=property_lists,
            attribute_lists=attribute_lists,
            max_bytes=max_bytes,
        )
        self._apply_list_item_limits()
        return self

    def with_versioning(
        self,
        *,
        max_versions: int | None = None,
        max_bytes: int = 2 * 1024 * 1024,
    ) -> "ActingWebApp":
        """Turn version history on (4.1): ``actor.versions`` keeps explicit
        snapshots of properties, attributes and list elements, taken by the
        application. Nothing is versioned automatically, and nothing is
        stored until a take.

        On PostgreSQL it reads through the index of revision
        ``b8c9d0e1f2a3``, which ``check_ready()`` requires of every 4.1
        deployment, with versioning on or off. Turn it on only when
        every process of the deployment runs 4.1: a 4.0.x process leaves
        versions behind when it deletes an actor.

        Args:
            max_versions: The versions a take keeps per item, pinned
                versions aside: a take that finds the item at or over the
                limit trims it to N (a trim that fails is logged and the
                next take trims), and takes that overlap below the limit
                can leave more until the next take. ``None`` (the default)
                keeps every version.
                A take can pass its own.
            max_bytes: The largest version content, as JSON text in bytes
                (at most 3,499,650,000: 9,999 body rows of 350,000 bytes).

        Returns:
            Self for method chaining.

        Raises:
            ValueError: ``max_versions`` below 1, or ``max_bytes`` below 1
                or over its ceiling.
        """
        self.get_config().configure_versioning(
            max_versions=max_versions, max_bytes=max_bytes
        )
        return self

    def with_throttle_pacing(self, *, budget_seconds: float = 20.0) -> "ActingWebApp":
        """Set how long a paced DynamoDB write may stand still (4.1).

        On DynamoDB a bulk delete of property rows, and a single write to
        an actor's version partition or list side partition, is sent again
        while the table throttles it. It raises ``DbError`` when its pauses
        add up to ``budget_seconds`` with nothing getting through (a bulk
        delete counts from the last row that did; the SDK's own retries
        come on top). The default suits a request behind a gateway; a
        worker with no time limit can afford more.

        Args:
            budget_seconds: The budget, 20 by default. ``0`` turns the
                waiting off: such a write is tried as in 4.0 and a
                throttle the SDK gives up on raises ``DbError``.

        Returns:
            Self for method chaining.

        Raises:
            ValueError: ``budget_seconds`` is not a finite number of at
                least 0.

        Note:
            The setting is for the process, not for this application
            object, and takes effect at once. It has no effect on the
            PostgreSQL backend. There is no environment variable.
        """
        from .. import pacing

        pacing.set_throttle_budget(budget_seconds)
        return self

    def with_list_item_limits(
        self,
        *,
        span_threshold: int | None = _UNSET,
        max_bytes: int | None = _UNSET,
    ) -> "ActingWebApp":
        """Set the property-list item size limits.

        ``span_threshold`` is the encoded size, in bytes, above which a v2
        list item is stored across several rows; ``max_bytes`` is the
        largest encoded item the library stores at all. An item over
        ``max_bytes`` raises ``ListItemTooLargeError`` before anything is
        written, and the REST handlers answer 413.

        An omitted argument keeps the backend default: on DynamoDB (a 400 KB
        row cap) 390,000 bytes and 2 MiB; on PostgreSQL (no row cap) no
        spanning and no ceiling. An explicit ``None`` turns spanning off or
        removes the ceiling. A deployment that develops on PostgreSQL and
        runs DynamoDB in production sets both, so the two behave alike.

        ``max_bytes`` is a **storage** bound. The request-size limit at the
        deployment's edge (Flask ``MAX_CONTENT_LENGTH``, an ASGI body-limit
        middleware, a reverse proxy's or gateway's body-size setting) is the
        ingress guard; size it consistently with ``max_bytes`` plus JSON
        overhead.

        Args:
            span_threshold: ``None``, or an integer from 1 to 390,000.
            max_bytes: ``None``, or a positive integer at least
                ``span_threshold`` when both are set.

        Returns:
            Self for method chaining.

        Raises:
            ValueError: A value is out of range, or ``max_bytes`` would be
                below the effective span threshold.
        """
        config = self.get_config()
        span = (
            validate_span_threshold(span_threshold)
            if span_threshold is not _UNSET
            else config.list_item_span_threshold
        )
        ceiling = (
            validate_max_bytes(max_bytes)
            if max_bytes is not _UNSET
            else config.list_item_max_bytes
        )
        validate_limit_pair(span, ceiling)
        if span_threshold is not _UNSET:
            self._list_item_span_threshold = span_threshold
        if max_bytes is not _UNSET:
            self._list_item_max_bytes = max_bytes
        self._apply_runtime_changes_to_config()
        return self

    def with_refresh_token_grace(self, seconds: int) -> "ActingWebApp":
        """Set the refresh-token grace period, in seconds.

        Refresh tokens are single-use. A consumed refresh token presented
        again within the grace period rotates again in the same chain (a
        concurrent request, or a client that lost the previous response);
        presented later, it is treated as theft and its chain is revoked.
        The setting applies to both the SPA (``/oauth/spa/token``) and the
        MCP (``/oauth/token``) refresh grants.

        The default is 60 seconds, which is also the ceiling. A lower value
        only narrows the grace: inside it, whoever presents a consumed
        token gets a new branch of the chain, which reuse detection flags
        only if that branch later replays one of its own consumed tokens,
        so a shorter grace honours a copied token for less time.

        ``0`` means no grace: every reuse of a consumed token inside the
        two-day reuse window is answered as theft and its chain revoked (a
        reuse after that, or after the token's own expiry, is answered as
        expired). That includes two tabs or windows refreshing the same
        token at once, and a client retrying a refresh that consumed its
        token but failed to store the new one (a 503); both are signed out. When two requests present the
        same token at once, the one that consumed it may keep the tokens it
        is issued: they survive if they are created after the other request
        revoked the chain, and are revoked with it if created before. So
        ``0`` stops a later replay, not reliably a simultaneous one.

        Args:
            seconds: Grace period in seconds, from 0 to 60.

        Returns:
            Self for method chaining.

        Raises:
            ValueError: If ``seconds`` is not an integer from 0 to 60 (a
                ``bool`` is refused).
        """
        self._refresh_token_grace_period = validate_refresh_token_grace(seconds)
        self._apply_runtime_changes_to_config()
        return self

    def with_thread_pool_workers(self, workers: int) -> "ActingWebApp":
        """Configure thread pool size for FastAPI integration.

        The thread pool is used to execute synchronous ActingWeb handlers
        (database operations, HTTP requests) without blocking the async event loop.

        Tuning guidelines:
        - Default: 10 workers (suitable for most applications)
        - Low traffic: 5 workers (reduces memory overhead)
        - High traffic: 20-50 workers (handles more concurrent requests)
        - Lambda: 5-10 workers (limited by function concurrency)
        - Container: Scale based on CPU cores (e.g., 2-5 per core)

        Memory overhead: ~8MB per worker thread on average.

        Args:
            workers: Number of thread pool workers. Must be between 1 and 100.

        Returns:
            Self for method chaining.

        Raises:
            ValueError: If workers is outside the valid range [1, 100].

        Example:
            >>> app = ActingWebApp(...).with_thread_pool_workers(20)
        """
        if not 1 <= workers <= 100:
            raise ValueError(
                f"Thread pool workers must be between 1 and 100, got {workers}"
            )
        self._thread_pool_workers = workers
        return self

    def with_peer_profile(
        self,
        attributes: list[str] | None = None,
    ) -> "ActingWebApp":
        """Enable peer profile caching for trust relationships.

        When enabled, peer profile attributes are automatically fetched and cached
        when trust relationships are established. Profiles are refreshed during
        sync_peer() operations.

        Args:
            attributes: List of property names to cache from peer actors.
                Default: ["displayname", "email", "description"]
                Pass empty list to explicitly disable caching.

        Returns:
            Self for method chaining.

        Example::

            app = (
                ActingWebApp(...)
                .with_peer_profile(attributes=["displayname", "email", "avatar_url"])
            )

            # Access via TrustManager
            profile = actor.trust.get_peer_profile(peer_id)
            if profile:
                print(f"Connected with {profile.displayname}")
        """
        # Set default attributes if None provided
        if attributes is None:
            self._peer_profile_attributes = ["displayname", "email", "description"]
        else:
            self._peer_profile_attributes = attributes

        self._apply_runtime_changes_to_config()

        # Profile cleanup is now handled automatically in core delete_reciprocal_trust()
        # No hook registration needed

        return self

    def with_peer_capabilities(
        self,
        enable: bool = True,
        max_age_seconds: int = 3600,
    ) -> "ActingWebApp":
        """Enable peer capabilities (methods/actions) caching for trust relationships.

        When enabled, peer methods and actions are automatically fetched and cached
        when trust relationships are established. Capabilities are refreshed during
        sync_peer() operations only if the cache is stale (older than max_age_seconds).

        Args:
            enable: Whether to enable capabilities caching. Default True.
            max_age_seconds: Maximum age in seconds before cached capabilities are
                considered stale and refetched. Default 3600 (1 hour). Capabilities
                (methods/actions) rarely change, so 1 hour is conservative. Set to 0
                to always refetch.

        Returns:
            Self for method chaining.

        Example::

            app = (
                ActingWebApp(...)
                .with_peer_capabilities(enable=True, max_age_seconds=7200)
            )

            # Access via TrustManager
            capabilities = actor.trust.get_peer_capabilities(peer_id)
            if capabilities:
                for method in capabilities.methods:
                    print(f"Method: {method.name} - {method.description}")
        """
        self._peer_capabilities_caching = enable
        self._peer_capabilities_max_age_seconds = max_age_seconds
        self._apply_runtime_changes_to_config()

        # Capabilities cleanup is now handled automatically in core delete_reciprocal_trust()
        # No hook registration needed

        return self

    def with_peer_permissions(
        self,
        enable: bool = True,
        auto_delete_on_revocation: bool = False,
        notify_peer_on_change: bool = True,
    ) -> "ActingWebApp":
        """Enable peer permissions caching for trust relationships.

        When enabled, peer permissions are automatically fetched and cached
        when trust relationships are established. Permissions are refreshed during
        sync_peer() operations.

        This caches what permissions the REMOTE peer has granted US access to.
        It is distinct from TrustPermissions which stores what WE grant to peers.

        Permission callbacks from peers are automatically processed and stored
        when this is enabled.

        Args:
            enable: Whether to enable permissions caching. Default True.
            auto_delete_on_revocation: When True, automatically delete cached
                peer data from RemotePeerStore when the peer revokes property
                access. This ensures that when a peer revokes access to certain
                data (e.g., memory_* properties), the locally cached copies are
                deleted. Default False.
            notify_peer_on_change: When True (default), automatically notify
                peers when their permissions change. This sends a callback to
                the peer's /callbacks/permissions/{actor_id} endpoint. The
                notification is fire-and-forget (failures logged but don't
                block the store operation).

        Returns:
            Self for method chaining.

        Example::

            app = (
                ActingWebApp(...)
                .with_peer_permissions(
                    enable=True,
                    auto_delete_on_revocation=True,  # Delete cached data on revocation
                    notify_peer_on_change=True       # Auto-notify peers (default)
                )
            )

            # Access cached permissions via PeerPermissionStore
            from actingweb.peer_permissions import get_peer_permission_store
            store = get_peer_permission_store(actor.config)
            permissions = store.get_permissions(actor.id, peer_id)
            if permissions:
                if permissions.has_property_access("memory_travel", "read"):
                    print("Peer granted us access to memory_travel")
        """
        self._peer_permissions_caching = enable
        self._auto_delete_on_revocation = auto_delete_on_revocation
        self._notify_peer_on_change = notify_peer_on_change
        self._apply_runtime_changes_to_config()

        # Permissions cleanup is now handled automatically in core delete_reciprocal_trust()
        # No hook registration needed

        return self

    def add_service(
        self,
        name: str,
        client_id: str,
        client_secret: str,
        scopes: list,
        auth_uri: str,
        token_uri: str,
        userinfo_uri: str = "",
        revocation_uri: str = "",
        base_api_url: str = "",
        **extra_params,
    ) -> "ActingWebApp":
        """Add a custom third-party OAuth2 service configuration."""
        self._get_service_registry().register_service_from_dict(
            name,
            {
                "client_id": client_id,
                "client_secret": client_secret,
                "scopes": scopes,
                "auth_uri": auth_uri,
                "token_uri": token_uri,
                "userinfo_uri": userinfo_uri,
                "revocation_uri": revocation_uri,
                "base_api_url": base_api_url,
                "extra_params": extra_params,
            },
        )
        return self

    def add_dropbox(self, client_id: str, client_secret: str) -> "ActingWebApp":
        """Add Dropbox service using pre-configured template."""
        self._get_service_registry().register_dropbox(client_id, client_secret)
        return self

    def add_gmail(
        self, client_id: str, client_secret: str, readonly: bool = True
    ) -> "ActingWebApp":
        """Add Gmail service using pre-configured template."""
        self._get_service_registry().register_gmail(client_id, client_secret, readonly)
        return self

    def add_github(self, client_id: str, client_secret: str) -> "ActingWebApp":
        """Add GitHub service using pre-configured template."""
        self._get_service_registry().register_github(client_id, client_secret)
        return self

    def add_box(self, client_id: str, client_secret: str) -> "ActingWebApp":
        """Add Box service using pre-configured template."""
        self._get_service_registry().register_box(client_id, client_secret)
        return self

    def with_apple_sign_in(
        self,
        client_id: str,
        *,
        audiences: list[str],
        team_id: str,
        key_id: str,
        private_key_path: str | None = None,
        private_key_pem: str | None = None,
        scope: str = "openid name email",
        web_redirect_uri: str = "",
        mobile_redirect_uri: str = "",
    ) -> "ActingWebApp":
        """Configure Sign in with Apple as an OAuth login provider.

        Apple differs from Google/GitHub: the ``client_secret`` is a freshly
        signed ES256 JWT (Team ID + Key ID + ``.p8``), there is no userinfo
        endpoint (identity comes from the ``id_token``), and the callback is a
        ``POST`` (``response_mode=form_post``).

        Args:
            client_id: The Apple Services ID (web/Android) used as ``client_id``.
            audiences: Acceptable ``aud`` values for id_token validation —
                typically the Services ID plus the iOS Bundle ID. Must be
                non-empty.
            team_id: Apple Developer Team ID (the JWT ``iss``).
            key_id: Key ID of the Sign in with Apple ``.p8`` key.
            private_key_path: Path to the ``.p8`` file. Takes precedence over
                ``private_key_pem`` and over the ``APPLE_PRIVATE_KEY_PATH`` env
                var.
            private_key_pem: PEM string of the ``.p8`` key (falls back to the
                ``APPLE_PRIVATE_KEY_PEM`` env var).
            scope: OAuth scope. Defaults to ``"openid name email"``.
            web_redirect_uri: Override for the web/SPA Apple ``redirect_uri``
                (must be HTTPS; defaults to ``/oauth/callback/apple``).
            mobile_redirect_uri: If set, also registers an ``apple-mobile``
                provider whose deep-link redirect the Capacitor app intercepts.

        Raises:
            ValueError: If required fields are missing or the ``.p8`` key cannot
                be loaded/parsed (validated eagerly here, not at first request).
        """
        from ..oauth2_apple import load_private_key_pem

        if not client_id:
            raise ValueError("with_apple_sign_in: client_id (Services ID) is required")
        if not team_id:
            raise ValueError("with_apple_sign_in: team_id is required")
        if not key_id:
            raise ValueError("with_apple_sign_in: key_id is required")
        if not audiences:
            raise ValueError(
                "with_apple_sign_in: audiences must be a non-empty list "
                "(e.g. [services_id, bundle_id])"
            )

        # Resolve and validate the .p8 key eagerly.
        resolve_cfg: dict[str, Any] = {}
        if private_key_path:
            resolve_cfg["apple_private_key_path"] = private_key_path
        if private_key_pem:
            resolve_cfg["apple_private_key_pem"] = private_key_pem
        pem = load_private_key_pem(resolve_cfg)

        def _apple_cfg(redirect_uri: str, deep_link: str = "") -> dict[str, Any]:
            cfg: dict[str, Any] = {
                "client_id": client_id,
                "client_secret": "",
                "scope": scope,
                "redirect_uri": redirect_uri,
                "apple_team_id": team_id,
                "apple_key_id": key_id,
                "apple_private_key_pem": pem,
                "audiences": list(audiences),
            }
            if deep_link:
                cfg["apple_mobile_deep_link"] = deep_link
            return cfg

        web_redirect = (
            web_redirect_uri or f"{self.proto}{self.fqdn}/oauth/callback/apple"
        )
        self._oauth_configs["apple"] = _apple_cfg(web_redirect)

        if mobile_redirect_uri:
            # Apple requires an HTTPS redirect_uri for both authorize and the
            # token exchange, so apple-mobile also points Apple at the HTTPS
            # callback. The custom-scheme `mobile_redirect_uri` is only the final
            # deep link the Capacitor app intercepts (carrying an opaque ticket,
            # never an ActingWeb token).
            self._oauth_configs["apple-mobile"] = _apple_cfg(
                web_redirect, deep_link=mobile_redirect_uri
            )

        self._www_auth = "oauth"
        self._provider_builder_called = True
        self._apply_runtime_changes_to_config()
        return self

    def with_google_native(
        self,
        client_id: str,
        *,
        audiences: list[str] | None = None,
        web_client_id: str | None = None,
        ios_client_id: str | None = None,
        android_client_id: str | None = None,
        android_server_client_id: str | None = None,
        client_secret: str = "",
        scope: str = "openid profile email",
        redirect_uri: str = "",
    ) -> "ActingWebApp":
        """Configure Google native sign-in via the JWT-bearer grant.

        Native iOS/Android Google sign-in yields an ``id_token`` the app submits
        to ``POST /oauth/spa/token`` with the ``jwt-bearer`` grant. The library
        validates it against Google's JWKS, accepting any of the configured
        audiences (the per-platform client IDs).

        Args:
            client_id: Primary client ID (also added to ``audiences``).
            audiences: Explicit acceptable ``aud`` values. If omitted, built from
                ``client_id`` plus the four ``*_client_id`` kwargs.
            web_client_id / ios_client_id / android_client_id /
                android_server_client_id: Optional per-platform client IDs folded
                into ``audiences``.
            client_secret: Optional; only needed if this provider also performs a
                code exchange (not required for the pure JWT-bearer path).
            scope: OAuth scope.
            redirect_uri: Optional redirect override.

        Raises:
            ValueError: If no audiences can be derived.
        """
        if not client_id:
            raise ValueError("with_google_native: client_id is required")

        derived = list(audiences) if audiences else []
        for cid in (
            client_id,
            web_client_id,
            ios_client_id,
            android_client_id,
            android_server_client_id,
        ):
            if cid and cid not in derived:
                derived.append(cid)

        if not derived:
            raise ValueError(
                "with_google_native: at least one audience / client ID is required"
            )

        self._oauth_configs["google-native"] = {
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": scope,
            "redirect_uri": redirect_uri,
            "audiences": derived,
        }
        self._www_auth = "oauth"
        self._provider_builder_called = True
        self._apply_runtime_changes_to_config()
        return self

    def with_github(
        self,
        client_id: str,
        client_secret: str,
        *,
        scope: str = "read:user user:email",
        redirect_uri: str = "",
        mobile_redirect_uri: str = "",
    ) -> "ActingWebApp":
        """Configure GitHub sign-in, with optional native-mobile support.

        Ergonomic equivalent of ``with_oauth(provider="github", ...)`` that fills
        in GitHub's authorization/token endpoints. When ``mobile_redirect_uri`` is
        set it also registers a ``github-mobile`` provider whose OAuth
        ``redirect_uri`` stays on the HTTPS ``/oauth/callback`` so the
        authorization code is exchanged **server-side** and the Capacitor app only
        ever receives an opaque single-use ticket on ``mobile_redirect_uri`` (the
        ``mobile_ticket`` grant). The code therefore never rides a hijackable
        custom-scheme redirect.

        GitHub issues no OIDC ``id_token``; identity comes from the ``/user`` API
        after the code exchange, so GitHub mobile uses this ticket flow rather
        than the JWT-bearer grant used by Apple/Google native.

        Args:
            client_id: GitHub OAuth app client ID.
            client_secret: GitHub OAuth app client secret.
            scope: OAuth scope. Defaults to ``"read:user user:email"``.
            redirect_uri: Override for the web ``redirect_uri`` (defaults to
                ``/oauth/callback``).
            mobile_redirect_uri: Custom-scheme deep link the Capacitor app
                intercepts; when set, registers the ``github-mobile`` provider.
        """
        if not client_id:
            raise ValueError("with_github: client_id is required")
        if not client_secret:
            raise ValueError("with_github: client_secret is required")

        web_redirect = redirect_uri or f"{self.proto}{self.fqdn}/oauth/callback"

        def _github_cfg(deep_link: str = "") -> dict[str, Any]:
            cfg: dict[str, Any] = {
                "client_id": client_id,
                "client_secret": client_secret,
                "scope": scope,
                "auth_uri": "https://github.com/login/oauth/authorize",
                "token_uri": "https://github.com/login/oauth/access_token",
                "redirect_uri": web_redirect,
                "response_type": "code",
                "grant_type": "authorization_code",
            }
            if deep_link:
                cfg["mobile_deep_link"] = deep_link
            return cfg

        self._oauth_configs["github"] = _github_cfg()

        if mobile_redirect_uri:
            # The OAuth redirect_uri stays HTTPS (the ticket flow); the
            # custom-scheme deep link only carries the opaque ticket.
            self._oauth_configs["github-mobile"] = _github_cfg(
                deep_link=mobile_redirect_uri
            )

        self._www_auth = "oauth"
        self._provider_builder_called = True
        self._apply_runtime_changes_to_config()
        return self

    def _get_service_registry(self):
        """Get or create the service registry."""
        if self._service_registry is None:
            from .services import ServiceRegistry

            self._service_registry = ServiceRegistry(self.get_config())
        # Ensure config exposes the registry even if it existed earlier
        self._attach_service_registry_to_config()
        return self._service_registry

    def get_service_registry(self):
        """Get the service registry for advanced configuration."""
        return self._get_service_registry()

    def add_actor_type(
        self, name: str, factory: str = "", relationship: str = "friend"
    ) -> "ActingWebApp":
        """Add an actor type configuration."""
        self._actors_config[name] = {
            "type": self.aw_type,
            "factory": factory or f"{self.proto}{self.fqdn}/",
            "relationship": relationship,
        }
        self._apply_runtime_changes_to_config()
        return self

    def property_hook(self, property_name: str = "*") -> Callable[..., Any]:
        """Decorator to register property hooks."""

        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            self.hooks.register_property_hook(property_name, func)
            return func

        return decorator

    def callback_hook(
        self, callback_name: str = "*", *, allow_anonymous: bool = False
    ) -> Callable[..., Any]:
        """Decorator to register actor-level callback hooks.

        ``allow_anonymous=True`` (4.0) also runs the hook for a ``POST`` to
        ``/<actor>/callbacks/<callback_name>`` without credentials, for a
        third party's webhook; the hook authenticates its caller itself from
        ``data["headers"]`` and ``data["raw_body"]`` (``data["anonymous"]``
        is True). Refused for ``"*"`` and the library's own callback names,
        when the decorator is applied. See the hooks reference.
        """

        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            self.hooks.register_callback_hook(
                callback_name, func, allow_anonymous=allow_anonymous
            )
            return func

        return decorator

    def app_callback_hook(self, callback_name: str) -> Callable[..., Any]:
        """Decorator to register application-level callback hooks (no actor context)."""

        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            self.hooks.register_app_callback_hook(callback_name, func)
            return func

        return decorator

    def subscription_hook(self, func: Callable[..., Any]) -> Callable[..., Any]:
        """Decorator to register subscription hooks."""
        self.hooks.register_subscription_hook(func)
        return func

    def lifecycle_hook(self, event: str) -> Callable[..., Any]:
        """Decorator to register lifecycle hooks."""

        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            self.hooks.register_lifecycle_hook(event, func)
            return func

        return decorator

    def method_hook(
        self,
        method_name: str = "*",
        description: str = "",
        input_schema: dict[str, Any] | None = None,
        output_schema: dict[str, Any] | None = None,
        annotations: dict[str, Any] | None = None,
    ) -> Callable[..., Any]:
        """Decorator to register method hooks with optional metadata.

        Args:
            method_name: Name of method to hook ("*" for all methods)
            description: Human-readable description of what the method does
            input_schema: JSON schema describing expected input parameters
            output_schema: JSON schema describing the expected return value.
                This describes the ActingWeb ``/actions`` / ``/methods``
                discovery surface only. It is NOT forwarded to MCP: a tool's
                ``outputSchema`` comes solely from
                ``@mcp_tool(output_schema=...)``. And neither one causes
                ``structuredContent`` to be emitted -- only a
                ``structuredContent`` key in the returned dict does that.
            annotations: Safety/behavior hints (e.g., readOnlyHint, idempotentHint)
        """

        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            # Store metadata on function
            metadata = HookMetadata(
                description=description,
                input_schema=input_schema,
                output_schema=output_schema,
                annotations=annotations,
            )
            setattr(func, "_hook_metadata", metadata)  # noqa: B010

            self.hooks.register_method_hook(method_name, func)
            return func

        return decorator

    def action_hook(
        self,
        action_name: str = "*",
        description: str = "",
        input_schema: dict[str, Any] | None = None,
        output_schema: dict[str, Any] | None = None,
        annotations: dict[str, Any] | None = None,
    ) -> Callable[..., Any]:
        """Decorator to register action hooks with optional metadata.

        Args:
            action_name: Name of action to hook ("*" for all actions)
            description: Human-readable description of what the action does
            input_schema: JSON schema describing expected input parameters
            output_schema: JSON schema describing the expected return value.
                This describes the ActingWeb ``/actions`` / ``/methods``
                discovery surface only. It is NOT forwarded to MCP: a tool's
                ``outputSchema`` comes solely from
                ``@mcp_tool(output_schema=...)``. And neither one causes
                ``structuredContent`` to be emitted -- only a
                ``structuredContent`` key in the returned dict does that.
            annotations: Safety/behavior hints (e.g., destructiveHint, readOnlyHint)
        """

        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            # Store metadata on function
            metadata = HookMetadata(
                description=description,
                input_schema=input_schema,
                output_schema=output_schema,
                annotations=annotations,
            )
            setattr(func, "_hook_metadata", metadata)  # noqa: B010

            self.hooks.register_action_hook(action_name, func)
            return func

        return decorator

    def with_subscription_processing(
        self,
        auto_sequence: bool = True,
        auto_storage: bool = True,
        auto_cleanup: bool = True,
        gap_timeout_seconds: float = 5.0,
        max_pending: int = 100,
        storage_prefix: str = "remote:",
        max_concurrent_callbacks: Any = _UNSET,
        callback_delivery_budget_seconds: Any = _UNSET,
        serialize_own_host_callbacks: Any = _UNSET,
        max_payload_for_high_granularity: Any = _UNSET,
        circuit_breaker_threshold: Any = _UNSET,
        circuit_breaker_cooldown: Any = _UNSET,
    ) -> "ActingWebApp":
        """Enable automatic subscription processing.

        When enabled, the library automatically handles:
        - Callback sequencing and deduplication
        - Gap detection and resync triggering
        - Data storage in RemotePeerStore (if auto_storage=True)
        - Cleanup when trust is deleted (if auto_cleanup=True)

        Args:
            auto_sequence: Enable CallbackProcessor for sequence handling
            auto_storage: Automatically store received data in RemotePeerStore
            auto_cleanup: Register hook to clean up when trust is deleted
            gap_timeout_seconds: Time before triggering resync on sequence gap
            max_pending: Maximum pending callbacks; a callback beyond it is refused with 400
            storage_prefix: Bucket prefix for RemotePeerStore
            max_concurrent_callbacks: Callbacks of one write sent at once to
                subscribers on other hosts (default 4, 4.0). A FastAPI
                deployment whose subscribers call it back through another
                origin sizes its handler pool for this; see the deployment
                guide.
            callback_delivery_budget_seconds: Total time one request may spend
                delivering its callbacks (off by default). Set it under a
                gateway's response limit; sends not started are skipped and
                sends in flight end with it, the diffs are stored either way.
            serialize_own_host_callbacks: Send subscribers on this host one at
                a time (default ``True``). Turn it off only where each request
                has its own function instance.
            max_payload_for_high_granularity: Removed in 4.0; passing it
                raises ``RuntimeError`` naming the migration guide.
            circuit_breaker_threshold: Removed in 4.0, as above.
            circuit_breaker_cooldown: Removed in 4.0, as above.

        Returns:
            Self for method chaining
        """
        from actingweb.config import FANOUT_REMOVED

        for name, value in (
            ("max_payload_for_high_granularity", max_payload_for_high_granularity),
            ("circuit_breaker_threshold", circuit_breaker_threshold),
            ("circuit_breaker_cooldown", circuit_breaker_cooldown),
        ):
            if value is not _UNSET:
                raise RuntimeError(
                    FANOUT_REMOVED.format(what=f"with_subscription_processing({name}=)")
                )
        self._subscription_config = SubscriptionProcessingConfig(
            enabled=True,
            auto_sequence=auto_sequence,
            auto_storage=auto_storage,
            auto_cleanup=auto_cleanup,
            gap_timeout_seconds=gap_timeout_seconds,
            max_pending=max_pending,
            storage_prefix=storage_prefix,
            subscription_data_hooks=self._subscription_data_hooks,
        )
        for name, value in (
            ("max_concurrent_callbacks", max_concurrent_callbacks),
            ("callback_delivery_budget_seconds", callback_delivery_budget_seconds),
            ("serialize_own_host_callbacks", serialize_own_host_callbacks),
        ):
            if value is not _UNSET:
                self._delivery_settings[name] = value
        for name, value in self._delivery_settings.items():
            setattr(self._subscription_config, name, value)

        # Cleanup is now handled automatically in core delete_reciprocal_trust()
        # No hook registration needed

        return self

    def with_callback_delivery(
        self,
        *,
        max_concurrent_callbacks: int | None = None,
        callback_delivery_budget_seconds: float | None = None,
        serialize_own_host_callbacks: bool | None = None,
    ) -> "ActingWebApp":
        """Set how this actor's outbound subscription callbacks are delivered
        (4.0), without turning on the processing of incoming callbacks that
        ``with_subscription_processing()`` turns on. An argument left as
        ``None`` keeps its value. See ``with_subscription_processing()`` for
        what each setting does, and the deployment guide for the shapes."""
        for name, value in (
            ("max_concurrent_callbacks", max_concurrent_callbacks),
            ("callback_delivery_budget_seconds", callback_delivery_budget_seconds),
            ("serialize_own_host_callbacks", serialize_own_host_callbacks),
        ):
            if value is not None:
                self._delivery_settings[name] = value
                setattr(self._subscription_config, name, value)
        if self._config is not None:
            self._config._subscription_config = self._subscription_config
        return self

    def subscription_data_hook(self, target: str = "*") -> Callable[..., Any]:
        """Decorator to register subscription data hooks.

        Use with .with_subscription_processing() for automatic handling.
        The handler receives already-sequenced, deduplicated data.

        Args:
            target: Target to hook (e.g., "properties", "*" for all)

        Example::

            @app.subscription_data_hook("properties")
            def on_property_change(
                actor: ActorInterface,
                peer_id: str,
                target: str,
                data: Any,  # an object; a subtarget's value as sent
                sequence: int,
                callback_type: str
            ) -> None:
                # Data is already sequenced and stored
                pass
        """

        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            if target not in self._subscription_data_hooks:
                self._subscription_data_hooks[target] = []
            self._subscription_data_hooks[target].append(func)
            return func

        return decorator

    def get_subscription_config(self) -> SubscriptionProcessingConfig:
        """Get the subscription processing configuration."""
        return self._subscription_config

    def _get_default_oauth_config(self) -> dict[str, Any]:
        """Return the OAuth config dict to pass as ``oauth=`` to Config.

        If named providers are configured, returns the first one.
        Otherwise returns the unnamed default (or empty dict).
        """
        named = {k: v for k, v in self._oauth_configs.items() if k}
        if named:
            return dict(next(iter(named.values())))
        default = self._oauth_configs.get("")
        return dict(default) if default else {}

    def get_config(self) -> Config:
        """Get the underlying ActingWeb Config object."""
        if self._config is None:
            # Add default actor type
            if "myself" not in self._actors_config:
                self.add_actor_type("myself")

            self._config = Config(
                database=self.database,
                fqdn=self.fqdn,
                proto=self.proto,
                aw_type=self.aw_type,
                desc=f"ActingWeb app: {self.aw_type}",
                version=self._app_version or __version__,
                devtest=self._enable_devtest,
                actors=self._actors_config,
                force_email_prop_as_creator=self._force_email_prop_as_creator,
                unique_creator=self._unique_creator,
                www_auth=self._www_auth,
                logLevel=os.getenv("LOG_LEVEL", "INFO"),
                ui=self._enable_ui,
                bot=self._bot_config or {},
                oauth=self._get_default_oauth_config(),
                mcp=self._enable_mcp,
                mcp_server_name=self._mcp_server_name,
                mcp_instructions=self._mcp_instructions,
                mcp_server_version=self._mcp_server_version,
                mcp_require_auth_for_initialize=self._mcp_require_auth_for_initialize,
                mcp_require_pkce=self._mcp_require_pkce,
                sync_subscription_callbacks=self._sync_subscription_callbacks,
                peer_profile_attributes=self._peer_profile_attributes,
                peer_capabilities_caching=self._peer_capabilities_caching,
                peer_permissions_caching=self._peer_permissions_caching,
            )
            # Property lookup settings are deliberately NOT passed as kwargs:
            # Config applies its INDEXED_PROPERTIES env override after
            # kwargs, so kwargs could never win. Stamping explicit builder
            # values here gives builder > env > default.
            if self._indexed_properties is not None:
                self._config.indexed_properties = self._indexed_properties
            self._config.deferred_deletion = self._deferred_deletion
            if self._refresh_token_grace_period is not None:
                self._config.refresh_token_grace_period = (
                    self._refresh_token_grace_period
                )
            self._config.provider_configured = self._provider_builder_called
            if self._open_factory is not None:
                self._config.open_factory = self._open_factory
            self._apply_list_item_limits()
            # Populate multi-provider OAuth config on initial creation
            named = {k: dict(v) for k, v in self._oauth_configs.items() if k}
            if named:
                self._config.oauth_providers = named
                self._config.oauth2_provider = next(iter(named))
            # Additional allowed SPA redirect origins (split-domain deployments)
            self._config.spa_redirect_origins = list(self._spa_redirect_origins)
            # Allowed CORS origins for the SPA OAuth endpoints
            self._config.spa_cors_origins = list(self._spa_cors_origins)
            self._attach_service_registry_to_config()
            # Attach hooks to config so OAuth2 and other modules can access them
            self._config._hooks = self.hooks
            # Attach subscription config so handlers can access it
            self._config._subscription_config = self._subscription_config
        else:
            # If config already exists, keep it in sync with latest builder settings
            self._apply_runtime_changes_to_config()
            # Ensure hooks are attached even if config was created early
            self._config._hooks = self.hooks
            # Ensure subscription config is attached even if config was created early
            self._config._subscription_config = self._subscription_config
        return self._config

    def is_mcp_enabled(self) -> bool:
        """Check if MCP functionality is enabled."""
        return self._enable_mcp

    def _prewarm_dynamodb_tables(self) -> None:
        """Ensure all DynamoDB tables exist before serving traffic.

        Runs the per-table existence checks concurrently at integration time
        so the first request per process does not pay a serial DescribeTable
        sweep (worst on serverless cold starts, which land during scale-up
        bursts). No-op for other backends or when auto-creation is disabled.
        Failures degrade to the lazy per-accessor path.
        """
        if self.database != "dynamodb":
            return
        import logging

        logger = logging.getLogger(__name__)
        try:
            from concurrent.futures import ThreadPoolExecutor

            from ..db.dynamodb._ensure import auto_create_enabled, ensure_table
            from ..db.verify_tables import required_models

            if not auto_create_enabled():
                return

            # Same list the operator-facing check uses
            # (python -m actingweb.db.verify_tables), so what we create and
            # what we tell operators to pre-create cannot drift apart.
            config = self.get_config()
            models = required_models(unique_creator=bool(config.unique_creator))

            with ThreadPoolExecutor(max_workers=len(models)) as pool:
                futures = {m: pool.submit(ensure_table, m) for m in models}
            for model, future in futures.items():
                exc = future.exception()
                if exc is not None:
                    logger.info(
                        "Table pre-warm failed for %s (will fall back to "
                        "lazy creation): %s",
                        model.Meta.table_name,
                        exc,
                    )
        except Exception as e:  # folds DbError: startup best-effort pre-warm, lazy per-accessor creation still runs
            logger.info(f"Table pre-warm skipped: {e}")

    def check_ready(self) -> None:
        """Refuse to start on a database that is not ready for this version.

        ``integrate_flask`` and ``integrate_fastapi`` call it; an application
        that uses neither calls it once before serving. It pre-warms the
        DynamoDB tables first, then runs these checks, each once per process:

        - **Reverse lookup.** Raises :class:`PropertyLookupNotReady` (naming
          ``actingweb-property-lookup``) when a configured indexed property
          has data but no backfill-complete marker, or when the lookup table
          cannot be read. An empty store marks itself ready. With
          ``with_indexed_properties([])`` nothing is read.
        - **Creator uniqueness.** With ``with_unique_creator()`` on (the
          default; ``with_unique_creator(False)`` opts out) raises :class:`UniqueCreatorNotReady` when the DynamoDB
          ``creators`` table or its backfill-complete item is missing, or the
          PostgreSQL index ``ux_actors_creator`` is missing or INVALID, and
          the store already holds actors. A store with no actors enables it
          here instead (DynamoDB only with ``AWS_DB_PREFIX`` set explicitly;
          PostgreSQL with a role that may create an index), and is refused
          naming ``actingweb-unique-creators enable --apply`` when it cannot.
          A fault while probing is refused the same way: starting unchecked
          could let every existing user's next sign-in create a second actor
          (DynamoDB). With the flag off it does nothing.
        - **Attribute lists.** Raises :class:`AttributeSchemaNotReady` when the
          attribute backend lacks one of the list primitives (a custom
          backend), and on PostgreSQL when ``attributes.bucket_name`` or
          ``name`` is not ``TEXT`` or the index ``ix_attributes_list_rows``
          is missing or INVALID: run ``alembic upgrade head`` (revision
          ``a7b8c9d0e1f2``). It applies to every deployment: replicas of
          peers' lists live in attribute lists.
        - **Creator follows the stored email.** Raises
          :class:`EmailAsCreatorNotReady` when the actor backend lacks
          ``rename_creator`` (a custom backend; flag on or off, since
          ``ActorInterface.modify_creator`` uses it), and with
          ``with_email_as_creator`` on when the store has actors but no
          marker that ``actingweb-unique-creators creator-to-email
          --apply`` completed (one point read; an empty store marks itself
          ready). With the flag off nothing is read.
        - **Properties table (4.1).** Raises :class:`PropertySchemaNotReady`
          when a custom property backend lacks ``get_range_page`` (any
          database), and on PostgreSQL when the byte-order name index
          ``ix_properties_name_c`` is missing, INVALID or defined otherwise:
          run ``alembic upgrade head`` (revision ``b8c9d0e1f2a3``). It
          applies to every PostgreSQL deployment, with versioning on or
          off. Nothing is read on DynamoDB.

        When more than one refuses, a single :class:`StoreNotReady` carries
        every message. Catch :class:`StoreNotReady` to handle any.
        """
        self._prewarm_dynamodb_tables()
        self._startup_sleep_left = _STARTUP_SLEEP_BUDGET
        self._startup_degraded = False
        # The store layout first, alone: on a store a later release has
        # re-laid, the checks below would read (and some write) data this
        # release misreads.
        self._check_store_layout_ready()
        self._warn_deferred_deletion_without_worker()
        refusals: list[StoreNotReady] = []
        for check in (
            self._check_property_store_ready,
            self._check_property_lookup_ready,
            self._check_unique_creator_ready,
            self._check_attribute_schema_ready,
            self._check_email_as_creator_ready,
        ):
            try:
                check()
            except StoreNotReady as e:
                refusals.append(e)
        if len(refusals) == 1:
            raise refusals[0]
        if refusals:
            raise StoreNotReady(
                "The database is not ready in more than one way:\n\n"
                + "\n\n".join(str(r) for r in refusals),
                unavailable=all(r.unavailable for r in refusals),
            ) from refusals[0]

    def _probe(self, read: Callable[[], Any]) -> Any:
        """Run a start-up probe: a fault is tried again (three attempts in
        all, back-off from one budget shared by the whole ``check_ready()``;
        once a check has ended unavailable, the others get one attempt). An
        answer of the store (a missing table, a denied permission) is not
        retried. Raises the last exception."""
        attempts = (
            1 if getattr(self, "_startup_degraded", False) else (_STARTUP_ATTEMPTS)
        )
        for attempt in range(attempts):
            try:
                return read()
            except Exception as e:  # folds DbError: retried, then re-raised
                if _store_answered(e):
                    raise
                left = getattr(self, "_startup_sleep_left", 0.0)
                if attempt == attempts - 1 or left <= 0:
                    self._startup_degraded = True
                    raise
                pause = min(_STARTUP_BACKOFF[min(attempt, 1)], left)
                self._startup_sleep_left = left - pause
                time.sleep(pause)
        raise AssertionError("unreachable")  # pragma: no cover

    def _check_property_lookup_ready(self) -> None:
        if getattr(self, "_property_lookup_checked", False):
            return
        config = self.get_config()
        names = list(dict.fromkeys(config.indexed_properties))
        if not names:
            self._property_lookup_checked = True
            return
        from ..maintenance.property_lookup import settle

        try:
            state = self._probe(lambda: settle(config))
        except Exception as e:  # folds DbError: fails closed, like absence
            cause = e.__cause__ or e
            raise PropertyLookupNotReady(
                "Reverse lookup could not be checked "
                f"({e}: {cause}). Fix the database connection or "
                "permissions, or (if this deployment never uses reverse "
                "lookup) call with_indexed_properties([]). The check reads "
                "the lookup table and its backfill markers; on PostgreSQL "
                "run 'alembic upgrade head' if the property_lookup_backfill "
                "table is missing.",
                unavailable=not _store_answered(e),
            ) from e
        if state.attention:
            dropped = [n for n in state.attention if n in state.marked]
            set_note = ""
            if dropped and state.recorded is not None:
                recorded = ", ".join(sorted(state.recorded)) or "(none)"
                set_note = (
                    f" {', '.join(dropped)} has a marker but is absent from "
                    f"the recorded indexed set ({recorded}): a process on "
                    "this store ran without it and may have written its "
                    "values unindexed. Every process sharing a "
                    "store must configure the same names; during a rollout "
                    "that adds a name, run the backfill for it again once the "
                    "old version is gone."
                )
            raise PropertyLookupNotReady(
                "Reverse lookup is not ready for the indexed properties "
                f"{', '.join(state.attention)}: the properties table holds data "
                "but no backfill-complete marker covers them (or a name was "
                "dropped from the indexed set and restored)."
                f"{set_note} Run "
                "'actingweb-property-lookup report', then "
                "'actingweb-property-lookup backfill --apply' "
                f"({guide_section('One reverse-lookup mechanism')}). "
                "The command reads INDEXED_PROPERTIES; if this application "
                "sets the names with with_indexed_properties(), pass the same "
                "names with --properties a,b. "
                "A deployment that never uses reverse lookup can call "
                "with_indexed_properties([]) instead."
            )
        self._property_lookup_checked = True

    def _warn_deferred_deletion_without_worker(self) -> None:
        """With deferred deletion on and no ``actor_deletion_begun`` hook,
        nothing starts a finish: one WARNING per process (4.2)."""
        if getattr(self, "_deferred_deletion_warned", False):
            return
        if not self._deferred_deletion:
            return
        self._deferred_deletion_warned = True
        if self.hooks.has_lifecycle_hooks("actor_deletion_begun"):
            return
        import logging

        logging.getLogger(__name__).warning(
            "with_deferred_deletion() is on but no actor_deletion_begun hook "
            "is registered: begun deletions wait until something calls "
            "finish_deletion() (actingweb-deletions report lists them as "
            "waiting)"
        )

    def _check_unique_creator_ready(self) -> None:
        if getattr(self, "_unique_creator_checked", False):
            return
        config = self.get_config()
        if not config.unique_creator:
            return
        from ..maintenance import unique_creators

        try:
            missing = self._probe(lambda: unique_creators.missing_enforcement(config))
        except Exception as e:  # folds DbError: fails closed, like absence
            # Starting unchecked is worse than not starting: on DynamoDB an
            # empty, auto-created creators table would make every existing
            # user's next sign-in create a second actor.
            raise UniqueCreatorNotReady(
                "Creator uniqueness is on (the default) but whether the "
                f"database enforces it could not be checked ({e}); fix the "
                "database connection or permissions and start again, or opt "
                "out with with_unique_creator(False).",
                unavailable=not _store_answered(e),
            ) from e
        if missing:
            try:
                empty = self._probe(
                    lambda: unique_creators.no_actors(config, strict=True)
                )
            except Exception as e:  # folds DbError: fails closed, like absence
                raise UniqueCreatorNotReady(
                    f"Creator uniqueness is on (the default) but {missing}, and "
                    f"whether the store holds actors could not be read ({e}). "
                    "Start again when the database answers, or run "
                    "'actingweb-unique-creators enable --apply'.",
                    unavailable=not _store_answered(e),
                ) from e
            if not empty:
                raise UniqueCreatorNotReady(
                    f"Creator uniqueness is on (the default) but {missing}. Run "
                    "'actingweb-unique-creators report', then 'resolve --apply' "
                    f"and 'enable --apply' ({guide_section('Creator uniqueness')}), "
                    "or opt out with with_unique_creator(False)."
                )
            self._enable_empty_store(config, missing)
        self._unique_creator_checked = True

    def _enable_empty_store(self, config: Any, missing: str) -> None:
        """A store with no user actors enables enforcement itself (4.0):
        nothing to resolve, so the start-enable-start sequence is not needed.
        On DynamoDB only with ``AWS_DB_PREFIX`` set explicitly (the default
        prefix with table auto-creation could start an empty store under the
        wrong name); on PostgreSQL by building the index, which needs DDL
        rights. Any failure refuses the start with the command to run."""
        from ..maintenance import unique_creators

        command = "'actingweb-unique-creators enable --apply'"
        if config.database != "postgresql" and not os.getenv("AWS_DB_PREFIX"):
            prefix = os.getenv("AWS_DB_PREFIX", "demo_actingweb") or "(empty)"
            raise UniqueCreatorNotReady(
                f"Creator uniqueness is on (the default) but {missing}. There "
                "are no actors yet, but AWS_DB_PREFIX is not set (the tables "
                f"resolve to the prefix {prefix!r}), so this start does not "
                "enable it on a store it may have named by mistake. Set "
                "AWS_DB_PREFIX explicitly (to the default too, if that is "
                "this deployment's prefix) and start again; the command "
                f"{command} needs it set as well. Or opt out with "
                f"with_unique_creator(False) ({guide_section('Creator uniqueness')})."
            )
        try:
            unique_creators.enable_empty_store(config)
            still = unique_creators.missing_enforcement(config)
        except Exception as e:  # folds DbError: refused with the command
            raise UniqueCreatorNotReady(
                f"Creator uniqueness is on (the default) but {missing}, and "
                f"enabling it on this empty store failed ({e}). Run {command} "
                "with the application's environment (on PostgreSQL a role "
                "that may create an index) and start again, or opt out with "
                f"with_unique_creator(False) ({guide_section('Creator uniqueness')}).",
                unavailable=not _store_answered(e)
                and not isinstance(e, unique_creators.EnableRefused),
            ) from e
        if still:
            raise UniqueCreatorNotReady(
                f"Creator uniqueness is on (the default) but {still} after "
                f"enabling it on an empty store. Run {command} and start again."
            )
        import logging

        logging.getLogger(__name__).warning(
            "Creator uniqueness enabled on an empty store at start-up: "
            + unique_creators.store_description(config)
            + ". If this is not the store you meant, stop and check the "
            "environment."
        )

    def _check_email_as_creator_ready(self) -> None:
        if getattr(self, "_email_as_creator_checked", False):
            return
        config = self.get_config()
        backend = getattr(getattr(config, "DbActor", None), "DbActor", None)
        if not callable(getattr(backend, "rename_creator", None)):
            raise EmailAsCreatorNotReady(
                "The actor backend lacks rename_creator, which every creator "
                "change of a vouched actor goes through since 4.0. Implement "
                f"it (DbActorProtocol, {guide_section('Custom database backends')})."
            )
        from ..maintenance import email_as_creator

        try:
            problem = self._probe(lambda: email_as_creator.settle(config))
        except Exception as e:  # folds DbError: fails closed, like absence
            raise EmailAsCreatorNotReady(
                "Whether the actors were moved to their stored email "
                f"(with_email_as_creator) could not be read: {type(e).__name__}. "
                "Re-run when the database answers.",
                unavailable=not _store_answered(e),
            ) from e
        if problem:
            raise EmailAsCreatorNotReady(problem)
        self._email_as_creator_checked = True

    def _check_store_layout_ready(self) -> None:
        """Refuse a store a later release has re-laid (4.0): one point read
        of the store-layout marker; absent, or at this release's layout,
        starts. A marker that cannot be read fails closed."""
        if getattr(self, "_store_layout_checked", False):
            return
        from ..constants import (
            READINESS_BUCKET,
            READINESS_STORE,
            STORE_LAYOUT_MARKER,
        )
        from ..db import get_attribute

        config = self.get_config()
        try:
            row = self._probe(
                lambda: get_attribute(config).get_attr_strict(
                    READINESS_STORE, READINESS_BUCKET, STORE_LAYOUT_MARKER
                )
            )
        except Exception as e:  # folds DbError: fails closed, like absence of an answer
            from ..maintenance.check_ready import _missing_table

            if _missing_table(e):
                # No attribute table yet: no release has re-laid this store.
                self._store_layout_checked = True
                return
            raise StoreLayoutNewer(
                "Whether a later release re-laid this store could not be "
                f"read: {type(e).__name__}. Re-run when the database answers.",
                unavailable=not _store_answered(e),
            ) from e
        from ..maintenance.check_ready import layout_refusal

        refusal = layout_refusal(row)
        if refusal is not None:
            raise StoreLayoutNewer(refusal)
        self._store_layout_checked = True

    def _check_property_store_ready(self) -> None:
        """The properties gate: a custom property backend has the 4.1 reads
        (any database); on PostgreSQL, the byte-order name index, whether
        versioning is on or off. Reads nothing on DynamoDB."""
        if getattr(self, "_property_store_checked", False):
            return
        config = self.get_config()
        from ..db.protocols import PROPERTY_LIST_PRIMITIVES

        backend = getattr(getattr(config, "DbProperty", None), "DbProperty", None)
        missing = [
            m
            for m in PROPERTY_LIST_PRIMITIVES
            if not callable(getattr(backend, m, None))
        ]
        if missing:  # an unresolvable backend lacks them all
            raise PropertySchemaNotReady(
                f"The property backend lacks {', '.join(missing)}, which list "
                "pages and version listings read through (4.1). Implement it "
                "(DbPropertyProtocol; "
                f"{guide_section('Custom database backends', release='4.1')})."
            )
        if getattr(config, "database", None) == "postgresql":
            from ..db.postgresql.property import (
                NAME_INDEX_REVISION,
                name_index_problems,
            )

            try:
                problems = self._probe(name_index_problems)
            except Exception as e:  # folds DbError: fails closed, like absence
                raise PropertySchemaNotReady(
                    "Whether the properties table is ready could not be checked "
                    f"({e}); fix the database connection or permissions and "
                    "start again.",
                    unavailable=not _store_answered(e),
                ) from e
            if problems:
                raise PropertySchemaNotReady(
                    f"The properties table is not ready: {'; '.join(problems)}. "
                    f"The index (revision {NAME_INDEX_REVISION}) must be built "
                    "to completion before starting 4.1; every PostgreSQL "
                    "deployment needs it, with versioning on or off "
                    f"({guide_section('Start here', release='4.1')})."
                )
        self._property_store_checked = True

    def _check_attribute_schema_ready(self) -> None:
        if getattr(self, "_attribute_schema_checked", False):
            return
        config = self.get_config()
        from ..db.protocols import ATTRIBUTE_LIST_PRIMITIVES

        backend = getattr(getattr(config, "DbAttribute", None), "DbAttribute", None)
        missing = [
            m
            for m in ATTRIBUTE_LIST_PRIMITIVES
            if not callable(getattr(backend, m, None))
        ]
        if missing:
            # A backend complete for 4.0 lacks only the 4.1 page read, which
            # the 4.1 guide describes; the others are in the 4.0 guide.
            release = "4.1" if missing == ["get_attr_range_page"] else "4.0"
            guide = guide_section("Custom database backends", release=release)
            raise AttributeSchemaNotReady(
                "The attribute backend lacks the list primitives "
                f"{', '.join(missing)}, which attribute lists (and every "
                "replica of a peer's list) are stored and read through. Implement them "
                f"(DbAttributeProtocol, {guide})."
            )
        if getattr(config, "database", None) == "postgresql":
            from ..db.postgresql.attribute import (
                LIST_ROWS_REVISION,
                attribute_schema_problems,
            )

            try:
                problems = self._probe(attribute_schema_problems)
            except Exception as e:  # folds DbError: fails closed, like absence
                raise AttributeSchemaNotReady(
                    "Whether the attributes table is ready for attribute lists "
                    f"could not be checked ({e}); fix the database connection "
                    "or permissions and start again.",
                    unavailable=not _store_answered(e),
                ) from e
            if problems:
                raise AttributeSchemaNotReady(
                    "The attributes table is not ready for attribute lists: "
                    f"{'; '.join(problems)}. Run 'alembic upgrade head' "
                    f"(revision {LIST_ROWS_REVISION}) before starting this "
                    "version; if it times out on its lock behind a long "
                    "transaction, run it again "
                    f"({guide_section('Attribute lists and list diffs')})."
                )
        self._attribute_schema_checked = True

    def _warn_closed_factory_default(self) -> None:
        """One start-up WARNING when the factory is closed by default."""
        import logging

        config = self.get_config()
        if config.open_factory_is_default and not config.open_factory:
            logging.getLogger(__name__).warning(
                "The actor factory (POST /) is closed: a sign-in provider is "
                "configured and with_open_factory() was not called (4.0 "
                "default). POST / answers 403 to an API client; the default GET / "
                "page's email form signs in through the provider. Call with_open_factory(True) if peers create trustees "
                "here or users create actors with the form."
            )

    def integrate_flask(self, flask_app: Any) -> "FlaskIntegration":
        """Integrate with Flask application."""
        try:
            from .integrations.flask_integration import FlaskIntegration
        except ImportError as e:
            raise ImportError(
                "Flask integration requires Flask to be installed. "
                "Install with: pip install 'actingweb[flask]'"
            ) from e
        self.check_ready()
        self._warn_closed_factory_default()
        integration = FlaskIntegration(self, flask_app)
        integration.setup_routes()
        return integration

    def integrate_fastapi(
        self, fastapi_app: Any, templates_dir: str | None = None, **options: Any
    ) -> "FastAPIIntegration":
        """
        Integrate ActingWeb with FastAPI application.

        Args:
            fastapi_app: The FastAPI application instance
            templates_dir: Directory containing Jinja2 templates (optional)
            **options: Additional configuration options

        Returns:
            FastAPIIntegration instance

        Raises:
            ImportError: If FastAPI is not installed
        """
        try:
            from .integrations.fastapi_integration import FastAPIIntegration
        except ImportError as e:
            raise ImportError(
                "FastAPI integration requires FastAPI to be installed. "
                "Install with: pip install 'actingweb[fastapi]'"
            ) from e

        self.check_ready()
        self._warn_closed_factory_default()
        integration = FastAPIIntegration(
            self,
            fastapi_app,
            templates_dir=templates_dir,
            thread_pool_workers=self._thread_pool_workers,
        )
        integration.setup_routes()
        return integration

    def run(self, host: str = "0.0.0.0", port: int = 5000, debug: bool = False) -> None:
        """Run as standalone application with Flask."""
        try:
            from flask import Flask
        except ImportError as e:
            raise ImportError(
                "Flask is required for standalone mode. "
                "Install with: pip install 'actingweb[flask]'"
            ) from e
        flask_app = Flask(__name__)
        self.integrate_flask(flask_app)
        flask_app.run(host=host, port=port, debug=debug)

    def _initialize_permission_system(self) -> None:
        """
        Automatically initialize the ActingWeb permission system.

        This method is called automatically when integrating with web frameworks
        to ensure optimal performance without requiring manual initialization.
        """
        try:
            from ..permission_initialization import initialize_permission_system

            initialize_permission_system(self.get_config())
        except Exception as e:  # folds DbError: startup init; the registry, store and evaluator build lazily on first use
            import logging

            logger = logging.getLogger(__name__)
            logger.info(f"Permission system initialization failed: {e}")
            logger.info(
                "System will fall back to basic functionality with lazy loading"
            )
            # Graceful fallback - don't raise exceptions that would break app startup
