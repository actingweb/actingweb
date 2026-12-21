import binascii
import importlib
import logging
import os
import re
import uuid
from typing import TYPE_CHECKING, Any, Optional

from .constants import REFRESH_TOKEN_GRACE_DEFAULT
from .migration_guide import guide_section
from .property_list_span import (
    HeadFieldDeclarations,
    coerce_head_field_declarations,
    default_limits,
    validate_limit_pair,
    validate_max_bytes,
    validate_span_threshold,
)
from .single_use import validate_refresh_token_grace

if TYPE_CHECKING:
    from types import ModuleType

    from actingweb.interface.hooks import HookRegistry
    from actingweb.subscription_config import SubscriptionProcessingConfig


_HOST_SETTING_FORBIDDEN_RE = re.compile(r'["\\\s\x00-\x1f\x7f-\x9f]')


def _validated_host_setting(name: str, value: Any, env_var: str) -> str:
    """Strip ``value`` and reject what cannot appear inside a URL or header.

    Surrounding whitespace is stripped rather than rejected so a trailing
    newline in a ``.env`` file keeps the app booting. A double quote, a
    backslash, interior whitespace or a control character is refused --
    each would break the quoted ``resource_metadata`` in the MCP challenge
    or the URLs built from it. ``/`` (a base path) and ``:`` (``host:port``)
    are accepted. A scheme prefix on ``fqdn`` is not detected here; it
    produces the doubled scheme it always has.
    """
    text = str(value if value is not None else "").strip()
    m = _HOST_SETTING_FORBIDDEN_RE.search(text)
    if m is not None:
        raise ValueError(
            f"Config {name}={text!r} contains the disallowed character "
            f"{m.group(0)!r} (quote, backslash, whitespace or control "
            f"character). Check {env_var} or the {name}= argument; the "
            f"accepted form is host[:port][/base] with no scheme."
        )
    return text


LEGACY_LOOKUP_REMOVED = (
    "{what}: the legacy property-index reverse lookup was removed in 4.0; "
    "reverse lookup always uses the lookup table. Remove the setting, run "
    "'actingweb-property-lookup backfill --apply' if the lookup table was "
    "never populated, and see " + guide_section("One reverse-lookup mechanism") + "."
)


FANOUT_REMOVED = (
    "{what}: FanOutManager and its settings (max_payload_for_high_granularity, "
    "circuit_breaker_threshold, circuit_breaker_cooldown) were removed in "
    "4.0; they were never on the publish path. Callbacks are sent by the "
    "library's sender, bounded by max_concurrent_callbacks. Remove the "
    "setting or import, and see " + guide_section("Callback delivery") + "."
)


CALLBACK_OAUTH_REMOVED = (
    "actingweb.handlers.callback_oauth: CallbackOauthHandler was removed in "
    "4.0; neither integration routed it. The OAuth2 callback is served at "
    "/oauth/callback by integrate_flask and integrate_fastapi: remove the "
    "import, and see " + guide_section("Removed: CallbackOauthHandler") + "."
)


def _handle_removed_lookup_switch(what: str, enabled: bool) -> None:
    """Refuse the removed legacy-lookup switch; warn on its redundant form.

    Turning the legacy mode on or off is gone, so a deployment that pinned it
    to ``False`` must not silently run on the lookup table without its
    backfill: it fails at configure time with the migration pointer. A
    ``True`` value is what 3.13-era docs told operators to set; it is ignored
    with a ``DeprecationWarning``.
    """
    if not enabled:
        raise RuntimeError(LEGACY_LOOKUP_REMOVED.format(what=what))
    import warnings

    warnings.warn(
        f"{what} is ignored: the lookup table is the only reverse-lookup "
        "mechanism since 4.0. Remove the setting.",
        DeprecationWarning,
        stacklevel=3,
    )


VERSION_MAX_BYTES_DEFAULT = 2 * 1024 * 1024
#: The largest ``max_bytes``: 9,999 body rows of 350,000 bytes
#: (``property_list_span.MAX_PARTS`` x ``versions.BODY_PART_BYTES``).
VERSION_MAX_BYTES_CEILING = 9_999 * 350_000


class VersioningSettings:
    """What ``ActingWebApp.with_versioning()`` configured (4.1)."""

    __slots__ = ("max_versions", "max_bytes")

    def __init__(self, max_versions: int | None, max_bytes: int) -> None:
        self.max_versions = max_versions
        self.max_bytes = max_bytes

    def __repr__(self) -> str:
        return (
            f"VersioningSettings(max_versions={self.max_versions!r}, "
            f"max_bytes={self.max_bytes!r})"
        )


def _check_positive_int(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{what} must be an int of at least 1, got {value!r}")
    return value


class Config:
    # Optional hook registry, set by ActingWebApp.get_config()
    _hooks: Optional["HookRegistry"]
    # Optional subscription processing config, set by ActingWebApp.get_config()
    _subscription_config: Optional["SubscriptionProcessingConfig"]

    # Database backend modules (dynamically loaded)
    # These are typed as ModuleType to enable IDE autocomplete while
    # allowing dynamic loading of different backends (dynamodb, postgresql, etc.)
    DbActor: "ModuleType"
    DbProperty: "ModuleType"
    DbAttribute: "ModuleType"
    DbTrust: "ModuleType"
    DbPeerTrustee: "ModuleType"
    DbSubscription: "ModuleType"
    DbSubscriptionDiff: "ModuleType"
    DbSubscriptionSuspension: "ModuleType"

    @property
    def open_factory(self) -> bool:
        """Whether the actor factory (``POST /``) accepts requests.

        An assigned value (``with_open_factory()``, ``Config(open_factory=)``
        or an assignment) wins. Unset, the factory is closed when a sign-in
        provider is configured (4.0): an unauthenticated factory is the only
        way to create an actor for an address nobody has proven, and with a
        provider the sign-in creates actors. Resolved when read, so a
        provider builder called after the Config was built still closes it.
        """
        if self._open_factory_setting is not None:
            return self._open_factory_setting
        return not self.provider_configured

    @open_factory.setter
    def open_factory(self, value: bool) -> None:
        self._open_factory_setting = bool(value)

    @property
    def open_factory_is_default(self) -> bool:
        """True when nobody set ``open_factory``: the value is the default."""
        return self._open_factory_setting is None

    def configure_versioning(
        self,
        *,
        max_versions: int | None = None,
        max_bytes: int = VERSION_MAX_BYTES_DEFAULT,
    ) -> None:
        """Turn version history on (4.1); see ``ActingWebApp.with_versioning``.

        Raises:
            ValueError: ``max_versions`` is not ``None`` or an int of at
                least 1; ``max_bytes`` is not an int from 1 to
                ``VERSION_MAX_BYTES_CEILING`` (about 3.5 GB).
        """
        if max_versions is not None:
            _check_positive_int(max_versions, "max_versions")
        _check_positive_int(max_bytes, "max_bytes")
        if max_bytes > VERSION_MAX_BYTES_CEILING:
            raise ValueError(
                f"max_bytes must be at most {VERSION_MAX_BYTES_CEILING} (the "
                f"body rows one version can have), got {max_bytes!r}"
            )
        self.versioning = VersioningSettings(max_versions, max_bytes)

    def __init__(self, **kwargs: Any) -> None:
        #########
        # Basic settings for this app
        #########
        # Hook registry (set by ActingWebApp.get_config(), None by default)
        self._hooks = None
        # Subscription processing config (set by ActingWebApp.get_config(), None by default)
        self._subscription_config = None
        # Values that can be changed as part of instantiating config
        # The host and domain, i.e. FQDN, of the URL
        self.fqdn = "demo.actingweb.io"
        self.proto = "https://"  # http or https
        self.env = ""
        # Read database backend from environment variable if set, otherwise default to dynamodb
        self.database = os.getenv("DATABASE_BACKEND", "dynamodb")
        # Turn on the /www path
        self.ui = True
        # Enable /devtest path for test purposes, MUST be False in production
        self.devtest = True
        # Will enforce unique creator field across all actors
        self.unique_creator = True
        # An HTTP DELETE /<id> begins a deferred deletion instead of wiping
        # (4.2, with_deferred_deletion()): the account closes and its
        # address is freed at once; the application finishes it.
        self.deferred_deletion = False
        # Whether the actor factory (``POST /``) accepts requests: see the
        # ``open_factory`` property. None = not set; the factory is then
        # closed when a sign-in provider was configured (4.0).
        self._open_factory_setting: bool | None = None
        # Set by ActingWebApp when any provider builder was called
        # (with_oauth, with_github, with_apple_sign_in, with_google_native),
        # whatever the credential values.
        self.provider_configured = False
        # Use "email" internal value to set creator value (after creation and property set)
        self.force_email_prop_as_creator = True
        # basic or oauth: basic for creator + bearer tokens
        self.www_auth = "basic"
        self.logLevel = logging.DEBUG
        # Change to WARN for production, DEBUG for debugging, and INFO for normal testing
        #########
        # Property lookup configuration (backward compatible defaults)
        #########
        self.indexed_properties: list[str] = ["oauthId", "email", "externalUserId"]
        # Version history (4.1): off unless configure_versioning() is called
        # (ActingWebApp.with_versioning()).
        self.versioning: VersioningSettings | None = None
        # Reverse lookup always goes through the lookup table (since 4.0 the
        # legacy GSI and the use_lookup_table switch are gone; see the
        # migration guide, "One reverse-lookup mechanism").
        #########
        # Peer profile caching configuration
        #########
        # When set (not None), enables automatic caching of peer profile attributes
        # Default attributes when enabled: ["displayname", "email", "description"]
        self.peer_profile_attributes: list[str] | None = None  # None = disabled
        #########
        # Peer capabilities caching configuration
        #########
        # When True, enables automatic caching of peer methods/actions
        # Fetches from GET /methods and GET /actions endpoints
        self.peer_capabilities_caching: bool = False
        # Maximum age in seconds before cached capabilities are considered stale
        # and refetched. Capabilities (methods/actions) rarely change, so the
        # default of 1 hour is conservative. Set to 0 to always refetch.
        self.peer_capabilities_max_age_seconds: int = 3600
        #########
        # Peer permissions caching configuration
        #########
        # When True, enables automatic caching of peer permissions
        # Stores what permissions PEERS have granted US access to
        # Fetches from GET /permissions/{actor_id} endpoint
        self.peer_permissions_caching: bool = False
        # When True, automatically delete cached peer data when permissions are revoked
        # Only applies when peer_permissions_caching is enabled
        self.auto_delete_on_revocation: bool = False
        # When True, automatically notify peers when their permissions change
        # Sends a callback to /callbacks/permissions/{actor_id} on the peer,
        # whether or not peer_permissions_caching is on (that setting is about
        # what this actor caches of peers' grants, not what it sends)
        self.notify_peer_on_change: bool = True
        #########
        # Configurable ActingWeb settings for this app
        #########
        # The app type this actor implements
        self.aw_type = "urn:actingweb:actingweb.org:demo"
        # A human-readable description for this specific actor
        self.desc = "Demo actor: "
        # URL to a RAML/Swagger etc definition if available
        self.specification = ""
        # A version number for this app
        self.version = "1.0"
        # Where can more info be found
        self.info = "http://actingweb.org/"
        #########
        # Subscription callback settings
        #########
        # Force synchronous subscription callbacks (recommended for Lambda/serverless)
        # When True, callbacks use blocking HTTP requests instead of async fire-and-forget
        # This ensures callbacks complete before the Lambda function freezes
        self.sync_subscription_callbacks = False
        #########
        # Refresh-token rotation
        #########
        # Seconds after a refresh token is consumed during which presenting it
        # again rotates again in the same chain instead of reading as theft.
        # Read by both the SPA and the MCP refresh ladders. Set it with
        # ActingWebApp.with_refresh_token_grace() (0 to 60). A property: every
        # write, including the kwargs below, is validated.
        self.refresh_token_grace_period = REFRESH_TOKEN_GRACE_DEFAULT
        #########
        # Property-list item size limits
        #########
        # Defaults depend on the backend: one with a row cap (DynamoDB) spans
        # an item over 390,000 encoded bytes across several rows and refuses
        # one over 2 MiB; one without (PostgreSQL) never spans and sets no
        # ceiling. The backend is the one the kwargs below select, so the
        # defaults are resolved against it before the kwargs loop can
        # override either value. Set them with
        # ActingWebApp.with_list_item_limits(). Properties: every write is
        # validated.
        backend = kwargs.get("database", self.database)
        backend_property = importlib.import_module(
            "actingweb.db." + backend + ".property"
        )
        span_default, max_default = default_limits(
            getattr(
                getattr(backend_property, "DbProperty", None), "MAX_ROW_BYTES", None
            )
        )
        self.list_item_span_threshold = span_default
        self.list_item_max_bytes = max_default
        # Head fields of spanned list items, per list (none by default). Set
        # them with ActingWebApp.with_list_head_fields(); the property
        # validates every write.
        self.list_head_fields = None
        #########
        # Trust settings for this app
        #########
        # Default relationship if not specified
        self.default_relationship = "associate"
        self.auto_accept_default_relationship = False  # True if auto-approval
        #########
        # Known and trusted ActingWeb actors
        #########
        self.actors = {
            "<SHORTTYPE>": {
                "type": "urn:<ACTINGWEB_TYPE>",
                "factory": "<ROOT_URI>",
                "relationship": "friend",  # associate, friend, partner, admin
            },
        }
        #########
        # OAuth settings for this app, fill in if OAuth is used
        #########
        self.oauth = {
            # An empty client_id turns off oauth capabilities
            "client_id": "",
            "client_secret": "",
            "redirect_uri": "",  # derived after the kwargs below, from proto/fqdn
            "scope": "",
            "auth_uri": "",
            "token_uri": "",
            "response_type": "code",
            "grant_type": "authorization_code",
            "refresh_type": "refresh_token",
        }
        # OAuth2 provider name (google, github, or custom provider name)
        # This becomes the "default" provider name when oauth_providers is populated.
        self.oauth2_provider = "google"
        # Multi-provider OAuth configuration: dict of provider_name -> config dict
        # When populated, self.oauth points to the first provider's config for backward compat.
        self.oauth_providers: dict[str, dict[str, str]] = {}
        # Additional origins (scheme://host[:port]) the SPA post-auth browser
        # redirect (``redirect_uri`` passed to /oauth/spa/authorize) is allowed to
        # target, beyond the backend's own FQDN and configured OAuth redirect URIs.
        # Set this only for split-domain deployments where the SPA is served from a
        # different origin than the ActingWeb backend. Used to prevent open-redirect
        # / session-token leakage via attacker-supplied redirect targets.
        self.spa_redirect_origins: list[str] = []
        # Allowed CORS origins for the SPA OAuth endpoints
        # (Access-Control-Allow-Origin). Default ["*"] echoes the request origin
        # (allow all); set specific origins to restrict cross-origin access in
        # production. An empty list is treated as ["*"] by the handler.
        self.spa_cors_origins: list[str] = ["*"]
        self.bot = {
            "token": "",
            "email": "",
        }
        # List of paths and their access levels
        # Matching is done top to bottom stopping at first match (role, path)
        # If no match is found on path with the correct role, access is rejected
        # <type> and <id> are used as templates for trust types and ids
        self.access = [
            # (role, path, method, access), e.g. ('friend', '/properties', '', 'a')
            # Roles: creator, trustee, associate, friend, partner, admin, any (i.e. authenticated),
            #        owner (i.e. trust peer owning the entity)
            #        + any other new role for this app
            # Methods: GET, POST, PUT, DELETE
            # Access: a (allow) or r (reject)
            # Allow GET to anybody without auth
            ("", "meta", "GET", "a"),
            # Allow any method to anybody without auth
            ("", "oauth", "", "a"),
            # Allow owners on subscriptions
            ("owner", "callbacks/subscriptions", "POST", "a"),
            # Any authenticated caller on callbacks; the two peer branches
            # (callbacks/subscriptions/<peer>/..., callbacks/permissions/<peer>)
            # also require the caller to be the peer they name
            # (handlers/callbacks.py)
            ("any", "callbacks", "", "a"),
            # Allow only creator access to /www
            ("creator", "www", "", "a"),
            # Allow creator access to /properties
            ("creator", "properties", "", "a"),
            # Allow GET only to associate
            ("associate", "properties", "GET", "a"),
            # Allow friend/partner/admin all
            ("friend", "properties", "", "a"),
            ("partner", "properties", "", "a"),
            ("admin", "properties", "", "a"),
            ("creator", "resources", "", "a"),
            # Allow friend/partner/admin all
            ("friend", "resources", "", "a"),
            ("partner", "resources", "", "a"),
            ("admin", "resources", "", "a"),
            # Allow creator access to /methods (RPC-style functions)
            ("creator", "methods", "", "a"),
            ("friend", "methods", "", "a"),
            ("partner", "methods", "", "a"),
            ("admin", "methods", "", "a"),
            # Allow creator access to /actions (state-modifying operations)
            ("creator", "actions", "", "a"),
            ("friend", "actions", "", "a"),
            ("partner", "actions", "", "a"),
            ("admin", "actions", "", "a"),
            # A peer of any relationship type queries the permissions granted
            # to it (owner); the creator and an admin peer query any peer's
            ("owner", "permissions/<id>", "GET", "a"),
            ("creator", "permissions", "GET", "a"),
            ("admin", "permissions/<id>", "GET", "a"),
            # Allow service management for actor owners and administrators
            ("creator", "services", "", "a"),
            ("trustee", "services", "", "a"),
            ("admin", "services", "", "a"),
            # Allow unauthenticated POST
            ("", "trust/<type>", "POST", "a"),
            # Allow trust peer full access
            ("owner", "trust/<type>/<id>", "", "a"),
            # Allow access to all to
            ("creator", "trust", "", "a"),
            # creator/trustee/admin
            ("trustee", "trust", "", "a"),
            ("admin", "trust", "", "a"),
            # A peer reads, clears and ends its own subscription (owner: the
            # caller is the peer the path names). Creating one is its
            # relationship's rows' (4.0: this row never admitted creation).
            # Listing its own (GET subscriptions/<id>), as before 4.0.
            ("owner", "subscriptions/<id>", "GET", "a"),
            ("owner", "subscriptions/<id>/<subid>", "GET,PUT,DELETE", "a"),
            # Owner can create subscriptions
            ("friend", "subscriptions/<id>", "", "a"),
            # Creator can do everything
            ("creator", "subscriptions", "", "a"),
            # Trustee can do everything
            ("trustee", "subscriptions", "", "a"),
            # Root access for actor
            ("creator", "/", "", "a"),
            ("trustee", "/", "", "a"),
            ("admin", "/", "", "a"),
        ]
        # Pick up the config variables
        for k, v in kwargs.items():
            if k == "use_lookup_table":
                _handle_removed_lookup_switch(f"Config(use_lookup_table={v!r})", v)
                continue
            self.__setattr__(k, v)
        # The pair rule is checked once, after every kwarg landed, so the two
        # limits can be given in either order.
        validate_limit_pair(self.list_item_span_threshold, self.list_item_max_bytes)

        # fqdn/proto are spliced into every URL the app emits and into the
        # WWW-Authenticate challenge, so they are checked here -- after the
        # caller's values have landed, before root/auth_realm are derived.
        self.fqdn = _validated_host_setting("fqdn", self.fqdn, "APP_HOST_FQDN")
        self.proto = _validated_host_setting("proto", self.proto, "APP_HOST_PROTOCOL")
        # The OAuth redirect URI follows the host the caller gave, not the
        # default one the dict was built with; a caller's own value wins.
        if not self.oauth.get("redirect_uri"):
            self.oauth["redirect_uri"] = self.proto + self.fqdn + "/oauth/callback"

        # Environment variable overrides for property lookup configuration
        if os.getenv("INDEXED_PROPERTIES"):
            env_props = os.getenv("INDEXED_PROPERTIES", "").split(",")
            self.indexed_properties = [p.strip() for p in env_props if p.strip()]

        env_switch = os.getenv("USE_PROPERTY_LOOKUP_TABLE")
        if env_switch:
            _handle_removed_lookup_switch(
                f"USE_PROPERTY_LOOKUP_TABLE={env_switch}",
                env_switch.strip().lower() in ("1", "true", "yes", "on"),
            )

        if self.database == "dynamodb":
            self.env = "aws"
        if str(self.logLevel) == "DEBUG":
            self.logLevel = logging.DEBUG
        elif str(self.logLevel) == "WARN":
            self.logLevel = logging.WARN
        elif str(self.logLevel) == "INFO":
            self.logLevel = logging.INFO
        else:
            self.logLevel = logging.DEBUG
        if "myself" not in self.actors:
            # Add myself as a known type
            self.actors["myself"] = {
                "type": self.aw_type,
                "factory": self.proto + self.fqdn + "/",
                "relationship": "friend",  # associate, friend, partner, admin
            }
        # Dynamically load all the database modules
        self.DbActor = importlib.import_module(
            "actingweb.db." + self.database + ".actor"
        )
        self.DbPeerTrustee = importlib.import_module(
            "actingweb.db." + self.database + ".peertrustee"
        )
        self.DbProperty = importlib.import_module(
            "actingweb.db." + self.database + ".property"
        )
        self.DbAttribute = importlib.import_module(
            "actingweb.db." + self.database + ".attribute"
        )
        self.DbSubscription = importlib.import_module(
            "actingweb.db." + self.database + ".subscription"
        )
        self.DbSubscriptionDiff = importlib.import_module(
            "actingweb.db." + self.database + ".subscription_diff"
        )
        self.DbTrust = importlib.import_module(
            "actingweb.db." + self.database + ".trust"
        )
        self.DbSubscriptionSuspension = importlib.import_module(
            "actingweb.db." + self.database + ".subscription_suspension"
        )
        self.module: dict[str, Any] = {}
        self.module["deferred"] = None
        #########
        # ActingWeb settings for this app
        #########
        # This app follows the actingweb specification specified
        # The specification version this library conforms to (4.0: it
        # announced 1.0).
        self.aw_version = "1.5"

        self.mcp: bool = kwargs.get("mcp", False)
        self.mcp_server_name = kwargs.get("mcp_server_name", "actingweb")
        self.mcp_instructions: str | None = kwargs.get("mcp_instructions", None)
        # serverInfo.version in the MCP handshake; None: the library's (4.0).
        self.mcp_server_version: str | None = kwargs.get("mcp_server_version", None)
        # An unauthenticated MCP initialize answers 401 (with_mcp option).
        self.mcp_require_auth_for_initialize: bool = bool(
            kwargs.get("mcp_require_auth_for_initialize", False)
        )
        # PKCE from every client of the built-in authorisation server; False
        # restores the 4.0.0rc1 rule (public clients at authorise only).
        self.mcp_require_pkce: bool = bool(kwargs.get("mcp_require_pkce", True))

        # These are the supported formats
        self.aw_formats = "json"
        #########
        # Only touch the below if you know what you are doing
        #########
        logging.basicConfig(level=self.logLevel)
        # Configure ActingWeb logging hierarchy
        from .logging_config import configure_actingweb_logging

        configure_actingweb_logging(level=self.logLevel)
        # root URI used to identity actor externally
        self.root = self.proto + self.fqdn + "/"
        # Authentication realm used in Basic auth
        self.auth_realm = self.fqdn

    def actor_path(self, actor_id: str, suffix: str = "") -> str:
        """``/<base>/<actor_id><suffix>``: an actor's path on this server,
        with the deployment's base path (the path part of ``root``, empty
        unless ``fqdn`` carries one), for redirects and links."""
        from urllib.parse import urlsplit

        base = urlsplit(getattr(self, "root", "") or "").path.rstrip("/")
        return f"{base}/{actor_id}{suffix}"

    @property
    def refresh_token_grace_period(self) -> int:
        """Seconds after a refresh token is consumed during which presenting
        it again rotates again instead of counting as theft (both refresh
        grants). Set it with ``ActingWebApp.with_refresh_token_grace()``."""
        return self._refresh_token_grace_period

    @refresh_token_grace_period.setter
    def refresh_token_grace_period(self, value: int) -> None:
        # Every write is checked, like the builder's, so a bad value fails
        # where it is set rather than on the request that reads it.
        self._refresh_token_grace_period = validate_refresh_token_grace(value)

    @property
    def list_item_span_threshold(self) -> int | None:
        """Encoded size, in bytes, above which a v2 property-list item is
        stored across several rows (``None``: never span). Defaults to
        390,000 on a backend with a row cap and ``None`` on one without.
        Set it with ``ActingWebApp.with_list_item_limits()``."""
        return self._list_item_span_threshold

    @list_item_span_threshold.setter
    def list_item_span_threshold(self, value: int | None) -> None:
        self._list_item_span_threshold = validate_span_threshold(value)

    @property
    def list_item_max_bytes(self) -> int | None:
        """The largest encoded property-list item, in bytes, the library
        stores (``None``: no ceiling). A **storage** bound, checked before
        any write; the request-size limit at the deployment's edge is the
        ingress guard. Defaults to 2 MiB on a backend with a row cap and
        ``None`` on one without."""
        return self._list_item_max_bytes

    @list_item_max_bytes.setter
    def list_item_max_bytes(self, value: int | None) -> None:
        self._list_item_max_bytes = validate_max_bytes(value)

    @property
    def list_head_fields(self) -> HeadFieldDeclarations | None:
        """The declared head fields of spanned list items (``None``: no
        list declares any). Set it with
        ``ActingWebApp.with_list_head_fields()``; a ``Config(...)`` keyword
        or an assignment takes the same keywords as a mapping
        (``{"property_lists": ..., "attribute_lists": ..., "max_bytes":
        ...}``) or a ``HeadFieldDeclarations``."""
        return self._list_head_fields

    @list_head_fields.setter
    def list_head_fields(self, value: Any) -> None:
        self._list_head_fields = coerce_head_field_declarations(value)

    def _check_trust_permissions_available(self) -> bool:
        """Check if trust permission management system is available."""
        try:
            # Try to import the trust permissions modules
            from . import (  # noqa: F401  # pyright: ignore[reportUnusedImport]
                permission_evaluator,  # pyright: ignore[reportUnusedImport]
                trust_permissions,  # pyright: ignore[reportUnusedImport]
                trust_type_registry,  # pyright: ignore[reportUnusedImport]
            )

            # If all imports succeed, the system is available
            return True
        except ImportError:
            # If imports fail, the system is not available
            return False

    @staticmethod
    def new_uuid(seed: str) -> str:
        return uuid.uuid5(uuid.NAMESPACE_URL, str(seed)).hex

    @staticmethod
    def new_token(length: int = 40) -> str:
        tok = binascii.hexlify(os.urandom(int(length // 2)))
        return tok.decode("utf-8")

    def _supported_options(self) -> list[str]:
        """The option tags this configuration advertises, sorted.

        Computed from the configuration on every call, so a feature switched
        on or off after construction (``with_mcp()``, ``with_web_ui()``,
        ``with_oauth()``) cannot leave a stale tag. A tag is advertised only
        when the path or behaviour it names exists: ``www`` needs the web UI,
        ``oauth`` needs a configured provider, and ``sessions``,
        ``onewaytrust``, ``callbackcompression``, ``proxy``,
        ``subscriptionbatch`` and the subscription health tags are never
        advertised (no route or no support; ``subscriptionbatch`` was
        advertised until 4.0 and is defined nowhere).
        """
        options = [
            "callbacks",
            "trust",
            "subscriptions",
            "subscriptionresync",  # resync callbacks (ActingWeb v1.4)
            "actions",
            "resources",
            "methods",
            "nestedproperties",
            "listproperties",
        ]
        if self.ui:
            options.append("www")
        if self.oauth_providers or self.oauth.get("client_id"):
            options.append("oauth")
        if self._check_trust_permissions_available():
            options.append("trustpermissions")
        if getattr(self, "mcp", False):
            options.append("mcp")
        # Both endpoints are always served (4.0; they were advertised only
        # with peer permission caching): permissioncallback receives
        # permission change notifications at /callbacks/permissions/{peer_id},
        # permissionquery answers GET /{actor_id}/permissions/{peer_id}.
        options.append("permissioncallback")
        options.append("permissionquery")
        return sorted(options)

    @property
    def aw_supported(self) -> str:
        """The comma-separated option tags served at ``/meta/actingweb/supported``
        (read-only; see :meth:`_supported_options`)."""
        return ",".join(self._supported_options())

    def update_supported_options(self) -> None:
        """No-op since 4.0: ``aw_supported`` is computed from the
        configuration on every read. Kept for callers of the old method."""
