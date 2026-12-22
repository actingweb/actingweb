"""Constants and enums for the ActingWeb library."""

from enum import Enum


class AuthType(Enum):
    """Authentication types supported by ActingWeb."""

    BASIC = "basic"
    OAUTH = "oauth"
    NONE = "none"


class HttpMethod(Enum):
    """HTTP methods used in ActingWeb."""

    GET = "GET"
    POST = "POST"
    PUT = "PUT"
    DELETE = "DELETE"
    HEAD = "HEAD"
    PATCH = "PATCH"


class TrustRelationship(Enum):
    """Trust relationship types in ActingWeb."""

    CREATOR = "creator"
    FRIEND = "friend"
    ADMIN = "admin"
    TRUSTEE = "trustee"
    OWNER = "owner"


class SubscriptionGranularity(Enum):
    """Subscription granularity levels."""

    NONE = "none"
    LOW = "low"
    HIGH = "high"


class DatabaseType(Enum):
    """Database backend types."""

    DYNAMODB = "dynamodb"


class Environment(Enum):
    """Runtime environment types."""

    AWS = "aws"
    STANDALONE = "standalone"


# Response codes
class ResponseCode(Enum):
    """Common HTTP response codes used in ActingWeb."""

    OK = 200
    CREATED = 201
    ACCEPTED = 202
    NO_CONTENT = 204
    FOUND = 302
    BAD_REQUEST = 400
    UNAUTHORIZED = 401
    FORBIDDEN = 403
    NOT_FOUND = 404
    REQUEST_TIMEOUT = 408
    INTERNAL_SERVER_ERROR = 500


# Common string constants
DEFAULT_CREATOR = "creator"
DEFAULT_RELATIONSHIP = "friend"
TRUSTEE_CREATOR = "trustee"
AUTHORIZATION_HEADER = "Authorization"
CONTENT_TYPE_HEADER = "Content-Type"
LOCATION_HEADER = "Location"
JSON_CONTENT_TYPE = "application/json"
OAUTH_TOKEN_COOKIE = "oauth_token"

# Default values
DEFAULT_FETCH_DEADLINE = 20  # seconds
DEFAULT_COOKIE_MAX_AGE = 1209600  # 14 days
MINIMUM_TOKEN_ENTROPY = 80  # bits
DEFAULT_REFRESH_TOKEN_EXPIRY = 365 * 24 * 3600  # 1 year in seconds

# System Actor IDs for Global Data Storage
# ==========================================
# These actor IDs are used for storing global data in attribute buckets
# that need to be accessible across the entire ActingWeb system.

# Primary system actor for core ActingWeb functionality
ACTINGWEB_SYSTEM_ACTOR = "_actingweb_system"

# OAuth2/MCP system actor for authentication-related data
OAUTH2_SYSTEM_ACTOR = "_actingweb_oauth2"

# Deletion tombstone store. Deliberately NOT one of the system actors above:
# those exist as real actors, and deleting an actor wipes every attribute
# bucket it owns. A tombstone kept under an id that is never itself an actor
# cannot be destroyed by the deletion it describes.
DELETED_ACTORS_STORE = "_actingweb_deleted"

# Readiness markers the startup checks read (4.0), kept under an id that is
# never an actor for the same reason: no actor deletion can wipe them.
READINESS_STORE = "_actingweb_readiness"
READINESS_BUCKET = "_readiness"

# The store layout this release reads and writes (4.0: 1). A later release
# that re-lays stored rows (re-keyed attributes, a list format this release
# cannot read) records the layout it moved the store to in this marker, in
# its operator step and before its first new-layout write; this release
# then refuses to start on that store (``StoreLayoutNewer``). The marker's
# bucket holds no ``:`` or ``%``, so no attribute re-key can move it. 4.0
# never writes it. Value: ``{"layout": n, "by": "<release>", "why": "...",
# "at": "<iso time>"}``.
STORE_LAYOUT = 1
STORE_LAYOUT_MARKER = "store_layout"

# Standard Bucket Names for Global Data
# =====================================
# These bucket names are used consistently across the system
#
# IMPORTANT: All library-internal buckets use "_" prefix to avoid namespace
# collisions with user-defined buckets. Application code can create arbitrary
# buckets via Attributes(actor_id=..., bucket="mydata"). Without a reserved
# prefix, a user's bucket="peer_permissions" would collide with the library's.
#
# Convention:
#   - "_" prefix = library-internal, managed by ActingWeb
#   - No prefix = application/user data

# Trust and relationship management (library-internal)
TRUST_TYPES_BUCKET = "_trust_types"
TRUST_PERMISSIONS_BUCKET = "_trust_permissions"
PEER_PROFILES_BUCKET = "_peer_profiles"
PEER_CAPABILITIES_BUCKET = "_peer_capabilities"
PEER_PERMISSIONS_BUCKET = "_peer_permissions"  # Cached permissions from peers

# OAuth2 and authentication indexes (library-internal)
AUTH_CODE_INDEX_BUCKET = "_auth_code_index"
ACCESS_TOKEN_INDEX_BUCKET = "_access_token_index"
REFRESH_TOKEN_INDEX_BUCKET = "_refresh_token_index"
CLIENT_INDEX_BUCKET = "_client_index"
OAUTH_SESSION_BUCKET = (
    "_oauth_sessions"  # Temporary OAuth sessions for postponed actor creation
)

# id_token replay protection (native OIDC / JWT-bearer grant)
ID_TOKEN_REPLAY_BUCKET = "_id_token_replay"  # Seen id_token jti/sub+iat markers

# Server-side OAuth state nonce store (Apple form_post CSRF protection)
OAUTH_STATE_NONCE_BUCKET = "_oauth_state_nonces"  # nonce -> full state payload

# Mobile exchange-ticket store (deep-link delivery, no code/token in URL).
# Used by any native-mobile provider whose authorization response lands on the
# HTTPS callback and must be handed to the app indirectly: Apple-on-Android
# (form_post) and GitHub mobile (query callback) both redeem these tickets.
MOBILE_TICKET_BUCKET = "_apple_exchange_tickets"  # ticket -> IdP code + redirect_uri
# Backward-compatible alias (the bucket name is unchanged so in-flight tickets
# and existing imports keep working).
APPLE_TICKET_BUCKET = MOBILE_TICKET_BUCKET

# OAuth2 token storage (per-trust)
OAUTH_TOKENS_PREFIX = (
    "oauth_tokens:"  # Used with actor.store[OAUTH_TOKENS_PREFIX + peer_id]
)

# Establishment methods for trust relationships
ESTABLISHED_VIA_ACTINGWEB = "actingweb"  # Traditional ActingWeb protocol handshake
ESTABLISHED_VIA_OAUTH2_INTERACTIVE = (
    "oauth2_interactive"  # OAuth2 interactive user authentication flow
)
ESTABLISHED_VIA_OAUTH2_CLIENT = (
    "oauth2_client"  # OAuth2 client credentials flow (MCP clients)
)

# Email verification settings
EMAIL_VERIFICATION_TOKEN_LENGTH = 32  # Length of URL-safe verification tokens
EMAIL_VERIFICATION_TOKEN_EXPIRY = 86400  # 24 hours in seconds
EMAIL_VERIFY_TOKEN_INDEX_BUCKET = (
    "_email_verify_tokens"  # Reverse index: verification token → actor_id
)
# Normalised creator -> {actor_id, previous}: a replacement at adoption that
# has not yet announced actor_adopted (its successor's create may raise). The
# sign-in that creates the actor for that creator announces it. TTL seven days.
PENDING_ADOPTION_BUCKET = "_pending_adoptions"

# Actor deletion tombstones: actor_id -> {actor_id, deleted_at}. Lives under
# DELETED_ACTORS_STORE, not under the deleted actor itself.
DELETED_ACTORS_BUCKET = "_deleted_actors"

# Buckets the OAuth2 server and the SPA session keep per actor. They predate
# the "_" convention above, so they are named here: version history (4.1)
# refuses them, as it refuses every "_" bucket and every "mcp_" and "spa_"
# bucket.
MCP_TOKENS_BUCKET = "mcp_tokens"
MCP_REVOKED_CHAINS_BUCKET = "mcp_revoked_chains"
MCP_PENDING_AUTHORIZATIONS_BUCKET = "mcp_pending_authorizations"
MCP_CLIENTS_BUCKET = "mcp_clients"
SPA_ACCESS_TOKENS_BUCKET = "spa_access_tokens"
SPA_REFRESH_TOKENS_BUCKET = "spa_refresh_tokens"
SPA_REVOKED_CHAINS_BUCKET = "spa_revoked_chains"
#: Bucket-name prefixes the library keeps for itself. Version history
#: refuses these and every ``remote:`` (replica) bucket.
LIBRARY_BUCKET_PREFIXES = ("_", "mcp_", "spa_")
LIBRARY_BUCKETS = frozenset(
    {
        MCP_TOKENS_BUCKET,
        MCP_REVOKED_CHAINS_BUCKET,
        MCP_PENDING_AUTHORIZATIONS_BUCKET,
        MCP_CLIENTS_BUCKET,
        SPA_ACCESS_TOKENS_BUCKET,
        SPA_REFRESH_TOKENS_BUCKET,
        SPA_REVOKED_CHAINS_BUCKET,
    }
)

# TTL Values for Attribute Storage (in seconds)
# =============================================
# These define how long different data types should persist before
# DynamoDB automatically deletes them via TTL.

# OAuth session TTL (for postponed actor creation)
OAUTH_SESSION_TTL = 600  # 10 minutes

# Grace window for retrieving an SPA success session by id (GET
# /oauth/spa/session/<id>): long enough to cover a duplicate fetch (e.g. a
# React StrictMode double-effect) without leaving the session readable for
# its full TTL. Invariant: OAUTH_SESSION_RETRIEVE_GRACE < OAUTH_SESSION_TTL.
OAUTH_SESSION_RETRIEVE_GRACE = 30  # seconds

# SPA token TTLs
SPA_ACCESS_TOKEN_TTL = 3600  # 1 hour
SPA_REFRESH_TOKEN_TTL = 86400 * 14  # 2 weeks (1,209,600 seconds)
# Retention for a *used* refresh token: only needs to outlast realistic replay
# for theft detection, not the full refresh TTL. Bounds used-token accumulation
# and is the horizon past which a reuse is treated as expired, not theft.
SPA_REFRESH_TOKEN_REUSE_WINDOW = 86400 * 2  # 2 days
# Max frequency of the opportunistic expired-token purge, per process.
SPA_TOKEN_PURGE_INTERVAL = 3600  # 1 hour

# MCP token TTLs
MCP_AUTH_CODE_TTL = 600  # 10 minutes
MCP_ACCESS_TOKEN_TTL = 3600  # 1 hour
MCP_REFRESH_TOKEN_TTL = 2592000  # 30 days
# MCP refresh tokens are single-use. A consumed token presented again within
# the grace period rotates again in the same chain (a concurrent request, or a
# client that dropped the previous rotation). Inside the reuse window it is
# treated as theft and the chain is revoked; beyond it, as expired. The
# consumed row is kept, and its storage TTL shortened, for the reuse window.
# The grace period is shared by both refresh ladders (SPA and MCP);
# ActingWebApp.with_refresh_token_grace() sets it per deployment, within
# [0, REFRESH_TOKEN_GRACE_MAX]. The ceiling is Okta's maximum: a longer grace
# widens the window in which a copied token is honoured.
REFRESH_TOKEN_GRACE_DEFAULT = 60  # seconds
REFRESH_TOKEN_GRACE_MAX = 60  # seconds
# The default's pre-3.15 name. Not read by the ladders: the grace in force is
# single_use.refresh_token_grace(config).
MCP_REFRESH_TOKEN_GRACE_PERIOD = REFRESH_TOKEN_GRACE_DEFAULT
MCP_REFRESH_TOKEN_REUSE_WINDOW = 86400 * 2  # 2 days
# Max frequency of the opportunistic expired MCP token purge, per process.
MCP_TOKEN_PURGE_INTERVAL = 3600  # 1 hour

# A revoked refresh-token chain leaves a marker row, written before the sweep,
# that a rotation reads after it minted: a rotation whose consume preceded the
# sweep then deletes what it minted instead of handing out a live pair. The
# marker only has to outlive an in-flight rotation (one request); strict reads
# honour it for this long plus TTL_CLOCK_SKEW_BUFFER.
CHAIN_REVOKED_MARKER_TTL = 300  # 5 minutes

# Index entry TTLs (slightly longer than the data they reference)
# This ensures indexes aren't deleted before the data they point to
INDEX_TTL_BUFFER = 7200  # 2 hours extra buffer for indexes

# id_token replay window TTL (native OIDC grant). Should be >= max id_token
# lifetime so a token cannot be replayed within its own validity window.
ID_TOKEN_REPLAY_TTL = 900  # 15 minutes

# Server-side state nonce TTL (Apple form_post round-trip)
OAUTH_STATE_NONCE_TTL = 600  # 10 minutes

# Mobile exchange-ticket TTL (deep-link → /oauth/spa/token round-trip)
MOBILE_TICKET_TTL = 300  # 5 minutes
APPLE_TICKET_TTL = MOBILE_TICKET_TTL  # backward-compatible alias

# Actor deletion tombstone TTL. Must comfortably outlive every provider's
# webhook retry window, since the whole point is to suppress a late callback
# that arrives after the actor is gone: Stripe retries for up to 3 days, and
# others are comparable. 30 days costs a handful of bytes per deleted actor.
DELETION_TOMBSTONE_TTL = 86400 * 30  # 30 days

# How long one finisher holds an actor's deletion tombstone while it runs the
# wipe (actingweb.deletion_finish). A second finisher that meets a live lease
# answers 503 with Retry-After instead of starting the wipe again; a lease
# that lapsed (a crashed finisher) is taken over. The tombstone itself carries
# no TTL until the wipe is confirmed finished, so a stalled wipe stays visible
# to ``actingweb-deletions report``. Deliberately not configurable.
DELETION_LEASE = 120  # seconds
# The retry hint while a deferred begin holds the claim after its token sweep:
# only actor_deletion_begun and one write are left, so a worker the hook
# started inline is told to retry within seconds, not after the whole lease.
DELETION_BEGIN_TAIL_RETRY = 2  # seconds

# Clock skew buffer for TTL calculations
# DynamoDB TTL can be delayed up to 48 hours, but items may appear
# expired before TTL fires. This buffer prevents premature invalidation.
TTL_CLOCK_SKEW_BUFFER = 3600  # 1 hour buffer for clock skew safety


def _validate_ttl_constants() -> None:
    """Validate TTL constant relationships at import time."""
    assert SPA_REFRESH_TOKEN_TTL > SPA_ACCESS_TOKEN_TTL, (
        "SPA refresh TTL must exceed access TTL"
    )
    assert (
        SPA_ACCESS_TOKEN_TTL < SPA_REFRESH_TOKEN_REUSE_WINDOW < SPA_REFRESH_TOKEN_TTL
    ), (
        "SPA reuse window must outlast a concurrent access token yet stay well "
        "under the full refresh TTL"
    )
    assert MCP_REFRESH_TOKEN_TTL > MCP_ACCESS_TOKEN_TTL, (
        "MCP refresh TTL must exceed access TTL"
    )
    assert (
        MCP_ACCESS_TOKEN_TTL < MCP_REFRESH_TOKEN_REUSE_WINDOW < MCP_REFRESH_TOKEN_TTL
    ), (
        "MCP reuse window must outlast an access token yet stay under the "
        "full refresh TTL"
    )
    assert 0 <= REFRESH_TOKEN_GRACE_DEFAULT <= REFRESH_TOKEN_GRACE_MAX, (
        "The default refresh grace period must be a value the builder accepts"
    )
    assert REFRESH_TOKEN_GRACE_MAX < min(
        SPA_REFRESH_TOKEN_REUSE_WINDOW, MCP_REFRESH_TOKEN_REUSE_WINDOW
    ), "The refresh grace ceiling must be shorter than both reuse windows"
    assert CHAIN_REVOKED_MARKER_TTL > 0, "Chain-revoked marker TTL must be positive"
    assert INDEX_TTL_BUFFER > 0, "Index TTL buffer must be positive"
    assert TTL_CLOCK_SKEW_BUFFER > 0, "Clock skew buffer must be positive"


_validate_ttl_constants()


# Response header carrying the stable machine-readable error code of an SPA
# token-endpoint or fault answer (the body's ``code`` key repeats it). A 401
# that carries it is the library's and final; one without it is not.
ERROR_CODE_HEADER = "X-ActingWeb-Error"
# The X-ActingWeb-Error code of a subscription callback answered 503 because
# another delivery of its sequence is still being handled: a subscriber that
# is working, not failing, so a publisher's breaker does not count it.
CALLBACK_IN_PROGRESS_CODE = "callback_in_progress"

#: The path an earlier release set the SPA hybrid refresh cookie on (the OAuth
#: callback). Expired whenever the cookie is set, and cleared by logout, so a
#: browser never holds two ``refresh_token`` cookies.
LEGACY_REFRESH_COOKIE_PATH = "/oauth/spa/token"
