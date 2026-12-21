"""
MCP handler for ActingWeb.

This handler provides the /mcp endpoint that serves MCP functionality for ActingWeb actors,
enabling AI language models to interact with actor functionality through the
Model Context Protocol.

The /mcp endpoint is exposed at the root level (like /bot) and uses authentication
to determine the actor context. MCP is a server-wide feature - either the entire
ActingWeb server supports MCP (and thus all actors can be accessed via MCP), or
MCP is not available at all.
"""

import copy
import hashlib
import json
import logging
import re
import threading
import time
from typing import Any

from ..db.exceptions import CreatorTaken, DbError
from ..faults import FaultClass, classify_fault, find_db_error

# Global cache for MCP client info during session establishment
_mcp_client_info_cache: dict[str, dict[str, Any]] = {}
# Upper bound on cached clientInfo entries; oldest are evicted first.
MCP_CLIENT_INFO_CACHE_MAX = 1000
# Guards every read and write of _mcp_client_info_cache: the pruning
# iterates it, and threaded servers run initializes concurrently.
_mcp_client_info_lock = threading.Lock()

# clientInfo fields that name the client; capped like a trust row's name.
_CLIENT_INFO_NAME_FIELDS = ("name", "version", "title")
# Any other string (a URL, an implementation name) gets a looser cap.
_CLIENT_INFO_OTHER_MAX_LEN = 200


def _sanitize_client_info_value(value: Any, depth: int = 0) -> Any:
    """Sanitise every string inside a clientInfo value, nested included."""
    if isinstance(value, str):
        return sanitize_client_name(value, max_len=_CLIENT_INFO_OTHER_MAX_LEN)
    if depth >= 3:
        return None
    if isinstance(value, dict):
        return {
            sanitize_client_name(str(k), max_len=64): _sanitize_client_info_value(
                v, depth + 1
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_sanitize_client_info_value(v, depth + 1) for v in value]
    return value


def _sanitized_client_info(client_info: dict[str, Any]) -> dict[str, Any]:
    """A copy of ``clientInfo`` with every string in it sanitised.

    ``clientInfo`` arrives in an unauthenticated ``initialize`` and reaches
    applications through ``MCPContext.client_info``, often rendered into
    text an LLM reads. ``name`` (always present), ``version`` and ``title``
    are capped like a trust row's client name; every other string, nested
    ones included (``implementation``, ``icons``), is stripped the same way
    with a looser cap. Nesting deeper than three levels is dropped.
    """
    info: dict[str, Any] = _sanitize_client_info_value(client_info)
    info["name"] = sanitize_client_name(client_info.get("name"))
    for field in _CLIENT_INFO_NAME_FIELDS[1:]:
        if field in client_info:
            info[field] = sanitize_client_name(client_info.get(field))
    return info


# Imports after MCP availability check
from .. import __version__, aw_web_request  # noqa: E402
from .. import config as config_class  # noqa: E402
from ..client_text import sanitize_client_name  # noqa: E402
from ..interface.actor_interface import ActorInterface  # noqa: E402
from ..interface.hooks import HookRegistry  # noqa: E402
from ..mcp.protocol import (  # noqa: E402
    DEFAULT_NEGOTIATED_VERSION,
    LATEST_PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    is_supported_protocol_version,
    negotiate_protocol_version,
    supports_structured_content,
    unsupported_version_message,
)
from ..oauth2_server.token_manager import TokenStoreUnavailable  # noqa: E402
from ..runtime_context import RuntimeContext  # noqa: E402
from .base_handler import BaseHandler  # noqa: E402

logger = logging.getLogger(__name__)


class _UnparseableBody:
    """Marker type of :data:`UNPARSEABLE_BODY`."""

    def __repr__(self) -> str:
        return "UNPARSEABLE_BODY"


#: What the integrations pass to :meth:`MCPHandler.post` when the request body
#: is empty or is not JSON. The handler answers it with HTTP 400 and JSON-RPC
#: ``-32700 Parse error``, before authentication, in the same pre-auth branch
#: that answers ``-32600`` for a body that is JSON but not an object.
UNPARSEABLE_BODY = _UnparseableBody()

# Global caches for MCP performance optimization
# token -> {"actor_id", "client_id", "token_data", "cached_at", "config"}.
# No actor is cached: every request loads its own ``Actor``, so nothing a hook
# reads through it (the row, ``_internal``, properties, the subscription list)
# outlives the request.
_token_cache: dict[str, dict[str, Any]] = {}
# (actor_id, client_id) -> {"trust": relationship-or-None, "cached_at": float,
# "config": Config}. Keyed per actor/client pair: one trust row exists per
# client, and an actor-only key let one client's resolved trust serve another
# client on the same actor (authorization bypass). The value wraps the
# relationship so the entry carries its own timestamp; "trust" may be None
# (cached negative).
#
# Both caches are module globals keyed without the application, so each entry
# records the ``Config`` that filled it and an entry filled by another
# application in the same process is a miss: otherwise one application would
# accept a token or a trust another one validated whenever both hold the
# actor id.
_trust_cache: dict[tuple[str, str], dict[str, Any]] = {}
_cache_ttl = 300  # 5 minutes cache TTL

# Per-entry TTL of a resolved (positive) trust entry, checked against its
# "cached_at". The token entry expires on the same clock, and an active
# client re-resolves its trust each time its token entry does; this bounds
# the entries whose tokens went quiet, and a trust type re-typed on another
# worker (whose eviction this process never saw).
_TRUST_CACHE_TTL: float = _cache_ttl
# Cached-None ("negative") entries get their own, short, knob. Under
# fail-closed authorization, a cached None pins a denial for the entry's
# TTL -- without a short bound here, a transient lookup miss (notably
# DynamoDB eventual consistency on the very first request right after a
# client registers) would pin that denial for the full 5-minute
# _cache_ttl instead of resolving itself within seconds.
_TRUST_CACHE_NEGATIVE_TTL: float | None = 10.0

# Cleanup scheduling: run cache cleanup at most once every N seconds. (The
# previous `time.time() % 20 == 0` float comparison was effectively never
# true, so cleanup never ran and entries accumulated.) A monotonic deadline
# rather than a request counter, because the counter would need a lock to
# stay correct under concurrent worker threads incrementing it -- a racing
# double-run of this deadline check is harmless (cleanup is idempotent),
# so no lock is needed.
_CLEANUP_INTERVAL_SECONDS = 20.0
_next_cleanup_at = 0.0

# Cache statistics for performance monitoring
_cache_stats = {
    "token_hits": 0,
    "token_misses": 0,
    "trust_hits": 0,
    "trust_misses": 0,
}


def _trust_cache_key(actor_id: str, client_id: str) -> tuple[str, str]:
    """Construct the trust-cache key: one entry per (actor, client) pair.

    Every read and write of ``_trust_cache`` must go through this helper so
    the two authentication paths cannot diverge on key shape.
    """
    return (actor_id, client_id)


def _load_actor(actor_id: str, config: Any) -> Any:
    """Load ``actor_id`` for an MCP request: one read of the actor row.

    A hit is attribute for attribute what ``Actor(actor_id, config)`` gives;
    on a miss ``id`` is ``None``.
    ``actingweb.actor.Actor`` is read when called, so a test's patch of it
    lands here.
    """
    from .. import actor as actor_module

    core_actor = actor_module.Actor(config=config)  # closed: internal
    core_actor.get(actor_id=actor_id)
    return core_actor


def _trust_entry_expired(entry: dict[str, Any], now: float) -> bool:
    """Whether a trust entry is past its TTL: negative and positive differ."""
    ttl = _TRUST_CACHE_NEGATIVE_TTL if entry.get("trust") is None else _TRUST_CACHE_TTL
    return ttl is not None and now - entry.get("cached_at", 0.0) > ttl


def _trust_cache_get(trust_key: tuple[str, str], config: Any) -> tuple[bool, Any]:
    """Look up a trust entry, honoring per-entry TTLs. Returns ``(hit, trust)``.

    A hit with ``trust=None`` is a valid cached negative result, so callers
    must branch on the hit flag, never on the truthiness of the trust value.
    An entry filled by another application (``config``) is a miss and is left
    in place.
    """
    entry = _trust_cache.get(trust_key)
    if entry is None or entry.get("config") is not config:
        return False, None
    if _trust_entry_expired(entry, time.time()):
        _trust_cache.pop(trust_key, None)
        return False, None
    return True, entry.get("trust")


def _trust_cache_put(
    trust_key: tuple[str, str], trust_relationship: Any, config: Any
) -> None:
    """Store a resolved trust (or None) with its resolution timestamp and the
    application that resolved it."""
    _trust_cache[trust_key] = {
        "trust": trust_relationship,
        "cached_at": time.time(),
        "config": config,
    }


def _evict_trust_entries_for_actor(actor_id: str) -> None:
    """Remove every (actor_id, client_id) trust entry for the actor.

    Scans a ``.copy()`` of the cache: these module dicts are mutated from
    concurrent worker threads with no lock, and ``.copy()`` is a single C-level
    operation that yields an independent dict, unlike iterating the live dict
    (or ``list(d)``, which iterates it), which can raise
    ``RuntimeError: dictionary changed size during iteration`` if another
    thread mutates it mid-scan.
    """
    for key in [k for k in _trust_cache.copy() if k[0] == actor_id]:
        _trust_cache.pop(key, None)


# --- Unsupported-protocol-version rejection telemetry ------------------------
#
# The rejection is answered on an UNAUTHENTICATED path, so anything logged there
# is a lever an anonymous caller can pull at will. That rules out logging every
# rejection at WARNING, and it also happens to rule *in* the more useful
# behaviour: the signal worth alerting on was never the individual rejection.
#
# Per thoughts/todo/mcp-2026-07-28-dual-era-support.md, ONE rejection per origin
# is the healthy dual-era handshake — the client learns we are a legacy-era
# server and falls back to `initialize`. A SUSTAINED stream from one origin is
# the actionable case: a client retrying instead of falling back, i.e.
# modern-only. So the one-off is recorded at INFO and only a run of them
# escalates to WARNING, which makes the distinction in code rather than leaving
# it to whoever reads the logs, and bounds the volume at roughly one WARNING per
# origin per window.
_UNSUPPORTED_VERSION_WINDOW_SECONDS = 300.0
_UNSUPPORTED_VERSION_ESCALATE_AT = 5
# Hard cap on tracked origins. The key is derived from client-supplied headers,
# so an anonymous caller can mint unlimited distinct origins; without a cap this
# dict would be a memory lever, which would be a worse bug than the log-volume
# one it exists to fix.
_UNSUPPORTED_VERSION_MAX_ORIGINS = 512
# origin -> (count within window, window start, last seen)
#
# `last seen` exists only so eviction can pick the least *active* origin. Using
# the window start conflates "oldest window" with "least active" and gets it
# exactly backwards: an origin's window start never moves, so the longer a
# genuinely sustained client keeps being rejected, the more eviction-prone its
# entry becomes — a flood of one-shot origins would evict precisely the entry
# whose count is the signal this whole mechanism exists to raise. Caught in
# review on PR #129.
_unsupported_version_origins: dict[str, tuple[int, float, float]] = {}
_unsupported_version_lock = threading.Lock()


def _record_unsupported_version_rejection(origin: str) -> tuple[int, bool]:
    """Count one rejection for ``origin``. Returns ``(count, escalate)``.

    ``escalate`` is True exactly once per window, on the rejection that crosses
    :data:`_UNSUPPORTED_VERSION_ESCALATE_AT` — so a client hammering the
    endpoint produces one WARNING per window, not one per request.
    """
    now = time.time()
    with _unsupported_version_lock:
        # Prune first: this is what keeps the dict bounded in the normal case,
        # and the cap below is the backstop for a burst of distinct origins.
        expired = [
            key
            for key, (_, started, _last) in _unsupported_version_origins.items()
            if now - started > _UNSUPPORTED_VERSION_WINDOW_SECONDS
        ]
        for key in expired:
            _unsupported_version_origins.pop(key, None)

        entry = _unsupported_version_origins.get(origin)
        if entry is None:
            if len(_unsupported_version_origins) >= _UNSUPPORTED_VERSION_MAX_ORIGINS:
                # Least *recently seen*, not oldest window — see the comment on
                # the dict. A one-shot origin that handshook four minutes ago is
                # the right thing to drop; the client still actively retrying is
                # not, and under a flood of fresh one-shots it would otherwise
                # be the first to go.
                stalest = min(
                    _unsupported_version_origins,
                    key=lambda k: _unsupported_version_origins[k][2],
                )
                _unsupported_version_origins.pop(stalest, None)
            _unsupported_version_origins[origin] = (1, now, now)
            return (1, False)

        count = entry[0] + 1
        # Window start is deliberately preserved: the window is a fixed span
        # from the first rejection, not a sliding one, so a client retrying
        # forever re-escalates every window instead of never escalating again.
        _unsupported_version_origins[origin] = (count, entry[1], now)
        return (count, count == _UNSUPPORTED_VERSION_ESCALATE_AT)


def _reset_unsupported_version_telemetry() -> None:
    """Drop all per-origin rejection state. For tests and process reuse."""
    with _unsupported_version_lock:
        _unsupported_version_origins.clear()


# Monotonic counter bumped by every eviction, anywhere.
#
# Eviction alone is not enough, and the gap is a plain time-of-check race: a
# request can read a token or a trust relationship from storage, a revocation
# can then delete that row *and* run its eviction, and the in-flight request
# then writes the result it read a moment earlier back into the cache. The
# revoked credential is live again for a full TTL, and the eviction reported
# success. Raised as a P1 by Codex review on PR #130.
#
# The counter closes it: a request snapshots it before the storage reads that
# feed the caches, and declines to populate them if it has moved by the time it
# would insert. Deliberately **global** rather than per-actor: the actor is not
# known until after the read that needs guarding, so there is nothing per-actor
# to snapshot beforehand. The cost of the coarseness is that an unrelated
# revocation elsewhere makes one request skip its cache fill — that request
# still succeeds, it just pays full price. Revocations are rare and cache
# misses are cheap; a resurrected credential is neither.
_cache_generation = 0
# Re-entrant: an eviction holds it across its pops and its bump (which takes
# it again), and a fill holds it across its validity check and its write, so
# no fill can check before an eviction's bump and write after its pops.
_cache_generation_lock = threading.RLock()


def _current_cache_generation() -> int:
    return _cache_generation


def _bump_cache_generation() -> None:
    global _cache_generation
    with _cache_generation_lock:
        _cache_generation += 1


# Token-only evictions (refresh-token rotation replacing one access token)
# do not move the global generation: that would cancel every in-flight fill
# in the process once per refresh of any client. They record the evicted
# token instead, and only a fill of that token is refused. Entries are kept
# long enough to outlive any storage read and then pruned.
_token_eviction_seq = 0
_token_evictions: dict[str, tuple[int, float]] = {}
_TOKEN_EVICTION_KEEP_SECONDS = 120
# The highest sequence number pruned so far. A fill that snapshotted before
# it may have missed a pruned eviction of its own token (a storage read that
# stalled past the keep time), so it is refused; the next request re-reads.
_token_eviction_pruned_through = 0


def _current_token_eviction_seq() -> int:
    return _token_eviction_seq


def _record_token_eviction(token: str) -> None:
    global _token_eviction_seq, _token_eviction_pruned_through
    now = time.time()
    with _cache_generation_lock:
        _token_eviction_seq += 1
        _token_evictions[token] = (_token_eviction_seq, now)
        stale = [
            (t, seq)
            for t, (seq, at) in _token_evictions.items()
            if now - at > _TOKEN_EVICTION_KEEP_SECONDS
        ]
        for t, seq in stale:
            del _token_evictions[t]
            _token_eviction_pruned_through = max(_token_eviction_pruned_through, seq)


def _token_fill_still_valid(token: str, seq_at_read: int | None) -> bool:
    """False when ``token`` alone was evicted while this request read it.

    Also False when the read began before an eviction record that has since
    been pruned: that record may have been this token's.
    """
    if seq_at_read is None:
        return True
    if seq_at_read < _token_eviction_pruned_through:
        return False
    entry = _token_evictions.get(token)
    return entry is None or entry[0] <= seq_at_read


def _cache_fill_still_valid(generation_at_read: int | None) -> bool:
    """False when an eviction landed while this request was reading storage."""
    if generation_at_read is None:
        return True
    return generation_at_read == _cache_generation


def evict_mcp_caches_for_actor(actor_id: str) -> int:
    """Drop every MCP cache entry belonging to ``actor_id``. Returns the count.

    The eviction hook for changes that invalidate an actor's cached identity or
    authorization but do **not** arrive holding a token: a revoked-all, a
    deleted trust relationship, a downgraded permission.
    :meth:`MCPHandler.clear_token_from_cache` is the token-keyed counterpart and
    ends up doing the same actor-wide work once it has resolved the actor.

    **Actor-wide is not overreach, it is required.** One revocation (a
    revoked-all, a deleted trust, a downgraded permission), or one re-typing of
    a client's trust on re-authorisation
    (:mod:`actingweb.interface.trust_manager`), covers every client of the
    actor, so every token and every ``(actor, client)`` trust entry of the
    actor goes.

    Only closes the window in the process that runs it. Other workers keep
    serving their own entries until TTL — see §1 of
    ``thoughts/todo/mcp-cache-lifecycle-and-revocation.md``, deliberately out of
    scope here.
    """
    evicted = 0

    # Under the lock fills take for their check and write: otherwise a fill
    # that checked before the bump could write after the pops, and the
    # revoked entry would live for its TTL.
    with _cache_generation_lock:
        for token in [
            token
            for token, data in _token_cache.copy().items()
            if data.get("actor_id") == actor_id
        ]:
            _token_cache.pop(token, None)
            evicted += 1

        trust_keys = [k for k in _trust_cache.copy() if k[0] == actor_id]
        _evict_trust_entries_for_actor(actor_id)
        evicted += len(trust_keys)

        # Bumped unconditionally, not only when something was evicted: an
        # in-flight request may be about to insert an entry that did not exist
        # yet when this ran, which is exactly the race the counter exists to
        # stop.
        _bump_cache_generation()

    if evicted:
        logger.debug("Evicted %d MCP cache entries for actor %s", evicted, actor_id)
    return evicted


# Tools already warned about a declared output_schema with no structuredContent,
# so the warning fires once per tool per process rather than on every call.
_output_schema_warned: set[str] = set()


def _warn_missing_structured_content_once(tool_name: str | None) -> None:
    """Warn once per tool that it declares an output schema but returns none.

    Spec-conforming clients reject such a result outright with
    ``Tool X has an output schema but did not return structured content``, so
    this is an unambiguous author error rather than a style preference.
    """
    key = tool_name or "<unknown>"
    if key in _output_schema_warned:
        return
    _output_schema_warned.add(key)
    logger.warning(
        "Tool '%s' declares an output_schema but returned no 'structuredContent'. "
        "Strict MCP clients reject this result. Return an explicit "
        "'structuredContent' key from the hook (and serialize the same object "
        "into a text content block for clients that ignore it).",
        key,
    )


# Tools already warned about an output_schema that stops at the action hook.
_hook_output_schema_warned: set[str] = set()


def _warn_hook_output_schema_not_advertised_once(hook: Any, tool_name: str) -> None:
    """Warn when a hook declares an ``output_schema`` MCP will not advertise.

    A hook's output schema can be supplied three ways and only one reaches MCP:
    ``@mcp_tool(output_schema=S)`` sets ``_mcp_metadata``, which ``tools/list``
    reads. ``@app.action_hook(..., output_schema=S)`` — and the ``TypedDict``
    return-annotation auto-derivation — set ``_hook_metadata`` instead, and
    nothing bridges the two. An author who declares a schema either of those
    ways reasonably believes their tool advertises ``outputSchema``. It does
    not, silently, and the missing-``structuredContent`` warning stays quiet for
    them too because it is gated on the same metadata.

    Warning is deliberately all this does. **Merging the two would newly
    advertise ``outputSchema`` for every ``TypedDict``-annotated tool**, and
    every one of those that does not also return ``structuredContent`` would
    start failing on spec-conforming clients — breaking a population that works
    today. That decision belongs with the ``structuredContent`` research, not
    here: ``thoughts/todo/action-hook-output-schema-not-visible-to-mcp.md``.

    Unlike the missing-``structuredContent`` warning, this condition is knowable
    at listing time and cannot false-positive: either the hook metadata carries
    a schema the MCP metadata lacks, or it does not.
    """
    if tool_name in _hook_output_schema_warned:
        return
    try:
        from ..interface.hooks import get_hook_metadata

        hook_metadata = get_hook_metadata(hook)
    except Exception:  # pragma: no cover - metadata lookup must not break listing  # folds DbError: no DB access
        return
    if not hook_metadata:
        return
    # `is None`, not falsiness: `output_schema={}` is a valid JSON Schema and an
    # explicit declaration, so it is exactly as invisible to MCP as any other —
    # and exactly as worth warning about. Codex review, PR #130.
    declared = getattr(hook_metadata, "output_schema", None)
    if declared is None:
        return

    _hook_output_schema_warned.add(tool_name)
    logger.warning(
        "Tool '%s' declares an output_schema on its hook, but MCP will not "
        "advertise it: `outputSchema` in tools/list comes from @mcp_tool, and "
        "an output_schema set on @action_hook (or derived from a TypedDict "
        "return annotation) is stored separately and never bridged. Pass "
        "output_schema= to @mcp_tool as well if the schema is meant to reach "
        "clients. See thoughts/todo/action-hook-output-schema-not-visible-to-mcp.md",
        tool_name,
    )


def _warn_if_output_schema_unsatisfied(
    out: dict[str, Any],
    negotiated_version: str,
    output_schema: dict[str, Any] | None,
    tool_name: str | None,
) -> None:
    """Warn when a schema-declaring tool produced a result a client will reject.

    The ``supports_structured_content`` clause is load-bearing. Below
    2025-06-18 the version gate suppresses ``structuredContent`` even when the
    hook sets it explicitly, so without this clause every *correctly written*
    tool would warn on every call from every old client — training authors to
    ignore the warning, which is exactly why it lives at call time rather than
    at ``tools/list``. Below that revision there is nothing the author can fix
    and nothing the client will reject.

    Errors are exempt because both reference clients skip output-schema
    validation entirely when ``isError`` is set.
    """
    if (
        output_schema
        and supports_structured_content(negotiated_version)
        and not out.get("isError")
        and "structuredContent" not in out
    ):
        _warn_missing_structured_content_once(tool_name)


def _registry_has_mcp_kind(
    hooks: HookRegistry | None, hook_map: str, kind: str
) -> bool:
    """True if any hook in ``hooks.<hook_map>`` is MCP-exposed as ``kind``.

    An in-memory scan of the registry -- no database -- which is what makes
    it acceptable on the unauthenticated ``/mcp/info`` endpoint.
    """
    if not hooks:
        return False
    from ..mcp.decorators import get_mcp_metadata, is_mcp_exposed

    for _name, hook_list in getattr(hooks, hook_map).items():
        for hook in hook_list:
            if is_mcp_exposed(hook):
                metadata = get_mcp_metadata(hook)
                if metadata and metadata.get("type") == kind:
                    return True
    return False


def registry_has_mcp_tools(hooks: HookRegistry | None) -> bool:
    """Whether the registry exposes at least one MCP tool."""
    return _registry_has_mcp_kind(hooks, "_action_hooks", "tool")


def registry_has_mcp_resources(hooks: HookRegistry | None) -> bool:
    """Whether the registry exposes at least one MCP resource."""
    return _registry_has_mcp_kind(hooks, "_method_hooks", "resource")


def registry_has_mcp_prompts(hooks: HookRegistry | None) -> bool:
    """Whether the registry exposes at least one MCP prompt."""
    return _registry_has_mcp_kind(hooks, "_method_hooks", "prompt")


def mcp_server_name(config: config_class.Config) -> str:
    """The name announced in ``initialize``, ``GET /mcp`` and ``/mcp/info``.

    ``getattr`` rather than an attribute read: several suites build the
    handler config from ``Mock()``.
    """
    return getattr(config, "mcp_server_name", None) or "actingweb"


def build_mcp_info(
    config: config_class.Config, hooks: HookRegistry | None
) -> dict[str, Any]:
    """The ``GET /mcp/info`` document, shared by both integrations.

    This endpoint is unauthenticated and is the ``resource_documentation``
    target of the OAuth discovery chain, so every field is derived from
    config scalars or the in-memory hook registry -- it must stay free of
    database reads, and it deliberately carries no library version.
    """
    base_url = f"{config.proto}{config.fqdn}"
    supported_features = [
        feature
        for feature, present in (
            ("tools", registry_has_mcp_tools(hooks)),
            ("resources", registry_has_mcp_resources(hooks)),
            ("prompts", registry_has_mcp_prompts(hooks)),
        )
        if present
    ]
    return {
        "mcp_enabled": bool(getattr(config, "mcp", False)),
        "mcp_endpoint": "/mcp",
        "server_name": mcp_server_name(config),
        "description": getattr(config, "desc", None) or "",
        "authentication": {
            "type": "oauth2",
            "provider": "actingweb",
            "required_scopes": ["mcp"],
            "flow": "authorization_code",
            "auth_url": f"{base_url}/oauth/authorize",
            "token_url": f"{base_url}/oauth/token",
            "callback_url": f"{base_url}/oauth/callback",
            "registration_endpoint": f"{base_url}/oauth/register",
            "authorization_endpoint": f"{base_url}/oauth/authorize",
            "token_endpoint": f"{base_url}/oauth/token",
            "discovery_url": f"{base_url}/.well-known/oauth-authorization-server",
            "resource_discovery_url": f"{base_url}/.well-known/oauth-protected-resource",
            "enabled": True,
        },
        "supported_features": supported_features,
    }


#: The trust row's client name before any client named itself.
_PLACEHOLDER_CLIENT_NAME = "MCP Client"

#: A URI template expression (RFC 6570), as ``{id}``.
_TEMPLATE_EXPRESSION = re.compile(r"\{[^{}]+\}")


def mcp_www_authenticate(base_url: str) -> str:
    """Build the 401 challenge for the MCP endpoint.

    MCP's authorization spec (2025-06-18 onwards) requires the challenge to
    point at the protected-resource metadata per RFC 9728 section 5.1, via a
    ``resource_metadata`` parameter. Without it a spec-conformant client has
    no discovery pointer: it either guesses the well-known location or
    reports the resource metadata as missing/malformed and never starts the
    OAuth flow, which looks to the user like "it never asked me to sign in".

    ``error="invalid_token"`` stays so clients drop cached tokens (RFC 6750
    section 3.1), and the non-standard ``authorization_uri`` stays for
    clients that already keyed off it.
    """
    return (
        'Bearer realm="ActingWeb MCP", error="invalid_token", '
        'error_description="Authentication required", '
        f'resource_metadata="{base_url}/.well-known/oauth-protected-resource/mcp", '
        f'authorization_uri="{base_url}/oauth/authorize"'
    )


def format_resource_read_result(
    result: Any, uri: str, metadata: dict[str, Any]
) -> dict[str, Any]:
    """The ``resources/read`` result for what a resource hook returned.

    Shared by the sync and async handlers, so Flask and FastAPI answer the
    same: a ``dict`` with a ``contents`` key passes through unchanged;
    another ``dict`` is indented JSON (``json.dumps`` raises ``TypeError``
    on a value it cannot serialise); a ``str`` is sent as it is; anything
    else as ``str()``. ``mimeType`` is the decorator's ``mime_type``,
    ``application/json`` when undeclared.
    """
    if isinstance(result, dict) and "contents" in result:
        return result
    if isinstance(result, dict):
        text = json.dumps(result, indent=2)
    else:
        text = str(result)
    return {
        "contents": [
            {
                "uri": uri,
                # Output key follows the MCP spec; the decorator says mime_type.
                "mimeType": metadata.get("mime_type", "application/json"),
                "text": text,
            }
        ]
    }


def format_call_tool_result(
    result: Any,
    negotiated_version: str,
    output_schema: dict[str, Any] | None = None,
    tool_name: str | None = None,
) -> dict[str, Any]:
    """Normalize a tool hook's return value into a ``CallToolResult`` shape.

    Shared by the sync (Flask) and async (FastAPI) handlers so both format
    ``tools/call`` responses identically.

    ``output_schema`` and ``tool_name`` are optional and used only to warn when
    a tool declares a schema but returns no ``structuredContent``. They default
    to ``None`` so existing two-argument calls keep working unchanged.

    - A dict containing ``content`` is treated as MCP-formatted: ``content`` and
      ``isError`` are forwarded, and a hook-supplied ``_meta`` is preserved.
      ``structuredContent`` is emitted **only** when the hook sets that key
      explicitly, and only when it is a JSON object (a dict) — MCP requires an
      object there. A non-object value is dropped with a warning, except
      ``None``, which is treated as equivalent to omitting the key: it carries
      no payload, both reference clients read a null ``structuredContent`` as
      absent, and ``{"structuredContent": x or None}`` is a legitimate way to
      express "nothing structured this time". The key is left off the response
      entirely rather than emitted as ``null`` — some clients discard text
      blocks whenever the key is *present*, null included.
      Extra top-level keys are never promoted: a hook that wants
      structured output must name it. Per the spec's backwards-compatibility
      guidance, a hook emitting ``structuredContent`` should also serialize the
      same data into a text ``content`` block, since some clients ignore
      ``structuredContent`` entirely and others discard text blocks when it is
      present.
    - The version gate suppresses ``structuredContent`` entirely below
      2025-06-18 — **including an explicit one**. A request with no
      ``MCP-Protocol-Version`` header negotiates 2025-03-26, so the text
      ``content`` block is the only payload that always arrives.
    - Anything else is wrapped as a single text content item (legacy behavior).
      This branch honours exactly one wire field: an ``isError`` the hook set
      explicitly. It is never *inferred* — a dict carrying an ``"error"`` key
      but no ``"isError"`` is still reported as a success, because inferring it
      would silently change the shape of every app that returns
      ``{"error": ...}`` on its normal error path. Note two asymmetries with the
      content branch, both deliberate: ``_meta`` is **not** preserved here, and
      the text is ``str(result)`` of the *whole* dict, so an honoured ``isError``
      also appears inside that text. The text serialization is deliberately left
      byte-identical to previous releases.
    """
    if isinstance(result, dict) and "content" in result:
        out: dict[str, Any] = {
            "content": result["content"],
            "isError": bool(result.get("isError", False)),
        }
        meta = result.get("_meta")
        if isinstance(meta, dict):
            out["_meta"] = meta

        if supports_structured_content(negotiated_version):
            explicit_struct = result.get("structuredContent")
            if isinstance(explicit_struct, dict):
                out["structuredContent"] = explicit_struct
            elif explicit_struct is not None:
                logger.warning(
                    "Tool result set 'structuredContent' to %s, but MCP requires a JSON "
                    "object; the field was dropped.",
                    type(explicit_struct).__name__,
                )
        _warn_if_output_schema_unsatisfied(
            out, negotiated_version, output_schema, tool_name
        )
        return out

    # Legacy handling: wrap non-MCP results in a text content item.
    # Read isError before the rebind below, which replaces a non-dict result
    # with a wrapper dict that has no isError key.
    is_error = (
        result["isError"] if isinstance(result, dict) and "isError" in result else None
    )
    if not isinstance(result, dict):
        result = {"result": result}
    # str(result) is unchanged from previous releases on purpose; consumers wrap
    # batch responses around this exact serialization.
    out = {"content": [{"type": "text", "text": str(result)}]}
    if is_error is not None:
        out["isError"] = bool(is_error)
    _warn_if_output_schema_unsatisfied(
        out, negotiated_version, output_schema, tool_name
    )
    return out


# What a model is told when a tool hook raises (``_tool_failure_result``).
# The texts are fixed: consumers' instructions to their models are written
# against them, so changing one is a consumer-visible change.
TOOL_FAULT_TEXTS: dict[FaultClass, str] = {
    FaultClass.RETRYABLE: (
        "The service is temporarily unavailable. Try again shortly."
    ),
    FaultClass.STORED: (
        "A change was saved, but the tool did not finish. "
        "Check the current state before calling it again."
    ),
    FaultClass.PERMANENT: (
        "The request could not be stored. Trying again will not help."
    ),
    FaultClass.CONFLICT: (
        "That address already belongs to another account. Use a different one."
    ),
}
TOOL_FAILURE_TEXT = "The tool failed. The error was logged."


def _token_cache_entry_is_fresh(entry: Any, config: Any, now: float) -> bool:
    """Whether a token-cache entry is one this handler would use: younger
    than the TTL and written under this ``Config`` object.

    Pure: no counter, no eviction. The handler's cache hit and the public
    ``actingweb.mcp.is_token_cached`` both call it, so they cannot drift.
    """
    return (
        isinstance(entry, dict)
        and now - entry.get("cached_at", 0) < _cache_ttl
        and entry.get("config") is config
    )


class MCPHandler(BaseHandler):
    """
    Handler for the /mcp endpoint.

    This handler:
    1. Authenticates the request to determine the actor
    2. Loads the appropriate actor instance based on auth context
    3. Creates or retrieves the MCP server for that actor
    4. Delegates the request to the FastMCP server
    """

    def __init__(
        self,
        webobj: aw_web_request.AWWebObj = aw_web_request.AWWebObj(),
        # No import-time ``Config()`` default (see BaseHandler): the handler
        # takes the application's config, which ActingWebApp builds with MCP
        # on unless .with_mcp(enable=False) was called.
        config: config_class.Config | None = None,
        hooks: HookRegistry | None = None,
    ) -> None:
        super().__init__(webobj, config, hooks)
        # Protocol version in effect for the current request. Resolved per
        # request from the MCP-Protocol-Version header (post-initialize) and
        # consulted when formatting version-gated response fields.
        self._negotiated_version: str = DEFAULT_NEGOTIATED_VERSION

    def _cleanup_expired_cache_entries(self) -> None:
        """Remove expired entries from all caches.

        Scans a ``.copy()`` of each cache dict: they are mutated from
        concurrent worker threads with no lock, and ``.copy()`` yields an
        independent dict unaffected by later mutation (unlike iterating the
        live dict, which can raise
        ``RuntimeError: dictionary changed size during iteration``).
        """
        current_time = time.time()

        # Clean token cache
        expired_tokens = [
            token
            for token, data in _token_cache.copy().items()
            if current_time - data.get("cached_at", 0) > _cache_ttl
        ]
        for token in expired_tokens:
            _token_cache.pop(token, None)

        # Clean trust cache, each entry by its own TTL
        expired_trusts = [
            key
            for key, entry in _trust_cache.copy().items()
            if _trust_entry_expired(entry, current_time)
        ]
        for key in expired_trusts:
            _trust_cache.pop(key, None)

        if expired_tokens or expired_trusts:
            logger.debug(
                f"Cleaned up {len(expired_tokens)} expired tokens and {len(expired_trusts)} expired trust entries from MCP cache"
            )

    def _mcp_disabled_response(self) -> dict[str, Any]:
        """404 for every /mcp request when the app hasn't called .with_mcp().

        The Flask/FastAPI integrations register the /mcp route
        unconditionally (so config.mcp can be toggled without restarting
        route setup), so this handler is the actual gate.
        """
        self.response.set_status(404, "Not Found")
        return self.error_response(
            404, "MCP support is not enabled for this application"
        )

    def get(self) -> dict[str, Any]:
        """
        Handle GET requests to /mcp endpoint.

        **An unauthenticated GET must be a 401 challenge, not a document.**
        The MCP authorization spec has clients discover the authorization
        server by making an unauthenticated request to the MCP endpoint and
        reading ``WWW-Authenticate``. This handler used to answer any GET with
        a bespoke 200 discovery document, so a conformant client trying to log
        in got a JSON body where the protected-resource metadata should be and
        failed on the missing ``resource`` field, without ever reaching the
        real metadata. (Codex reported exactly that: "Protected resource
        metadata missing required resource field".)

        A GET carrying ``Accept: text/event-stream`` is the spec's
        server-to-client stream opener, and it needs the same 401 when
        unauthenticated.

        The document did not move — an authenticated GET still receives it
        here. It is not duplicated anywhere: ``/mcp/info`` is a separate,
        differently-shaped info endpoint (it is what the protected-resource
        metadata's ``resource_documentation`` points at, which is a
        documentation pointer, not a copy of this body). An unauthenticated
        caller that wants server metadata should read
        ``/.well-known/oauth-protected-resource/mcp``, which is where the
        challenge now sends it.
        """
        if not self.config.mcp:
            return self._mcp_disabled_response()
        try:
            try:
                authenticated = self.authenticate_and_get_actor_cached()
            except TokenStoreUnavailable:
                return self._token_store_unavailable_response()
            if not authenticated:
                base_url = f"{self.config.proto}{self.config.fqdn}"
                self.response.headers["WWW-Authenticate"] = mcp_www_authenticate(
                    base_url
                )
                self.response.set_status(401, "Unauthorized")
                return {
                    "error": "invalid_token",
                    "error_description": "Authentication required for MCP access",
                }

            # The Streamable HTTP transport allows a stream or 405 for a GET
            # that opens the server-to-client stream; this server offers no
            # such stream. A 200 here made Claude Code reopen it in a loop
            # (4.0).
            request = getattr(self, "request", None)
            headers = (getattr(request, "headers", None) or {}) if request else {}
            accept = str(headers.get("Accept") or headers.get("accept") or "")
            if "text/event-stream" in accept.lower():
                self.response.headers["Allow"] = "POST"
                self.response.set_status(405, "Method Not Allowed")
                return {
                    "error": "method_not_allowed",
                    "error_description": "This server offers no server-to-client "
                    "stream; send requests with POST",
                }

            # Same derivations as initialize and /mcp/info, so the three
            # can no longer disagree.
            return {
                "version": LATEST_PROTOCOL_VERSION,
                "server_name": mcp_server_name(self.config),
                "capabilities": {
                    "tools": self._has_mcp_tools(),
                    "resources": self._has_mcp_resources(),
                    "prompts": self._has_mcp_prompts(),
                },
                "transport": {
                    "type": "http",
                    "endpoint": "/mcp",
                    "supported_versions": list(SUPPORTED_PROTOCOL_VERSIONS),
                },
                "authentication": {
                    "required": True,
                    "type": "oauth2",
                    "discovery_url": f"{self.config.proto}{self.config.fqdn}/.well-known/oauth-protected-resource",
                },
            }

        except DbError:
            raise
        except Exception as e:
            logger.error(
                f"Error handling MCP GET request: {type(e).__name__}: {e}",
                exc_info=True,
            )
            return self.error_response(500, "Internal server error")

    def _reject_non_object_body(self, data: Any) -> dict[str, Any]:
        """Answer a POST body that is not a single JSON-RPC object.

        The framework integrations pass along whatever ``json.loads`` returned,
        so ``data`` can be a list (a JSON-RPC batch), a string or a number.
        Every one of those used to reach ``data.get(...)`` inside
        :meth:`post` and then again in its ``except`` clause, so the
        ``AttributeError`` escaped the handler and became a ``500``.

        The answer is HTTP ``400`` with JSON-RPC ``-32600 Invalid Request`` and
        ``id: null`` — the one place JSON-RPC requires a null id, because no
        request id could be read. A body that is empty or not JSON
        (:data:`UNPARSEABLE_BODY`) is ``-32700 Parse error`` instead; both are
        answered before authentication.

        Batches are declined rather than processed. MCP 2025-06-18 removed
        batching, but 2025-03-26, which this server still negotiates, required
        servers to receive them; that gap is recorded in
        ``thoughts/todo/mcp-batch-receive.md``.
        """
        if data is UNPARSEABLE_BODY:
            # The log line names the kind, never the body bytes.
            logger.info("MCP POST rejected: body is empty or not JSON")
            self.response.set_status(400, "Bad Request")
            return self._create_jsonrpc_error(None, -32700, "Parse error")
        kind = "array (batch)" if isinstance(data, list) else type(data).__name__
        logger.info("MCP POST rejected: body is a JSON %s, not an object", kind)
        self.response.set_status(400, "Bad Request")
        message = (
            "Invalid Request: JSON-RPC batches are not supported; "
            "send one message per request"
            if isinstance(data, list)
            else "Invalid Request: the body must be a JSON-RPC object"
        )
        return self._create_jsonrpc_error(None, -32600, message)

    def post(self, data: Any) -> dict[str, Any]:
        """
        Handle POST requests to /mcp endpoint.

        Handles MCP JSON-RPC protocol. ``initialize`` is answered without
        authentication unless ``with_mcp(require_auth_for_initialize=True)``;
        every other method except ``ping`` and notifications requires it.
        """
        if not self.config.mcp:
            return self._mcp_disabled_response()
        # One JSON-RPC object per POST. Anything else — a batch array above
        # all — is rejected before the ``try``, so the error path below, which
        # reads ``data.get("id")``, never sees a list. See
        # :meth:`_reject_non_object_body`.
        if not isinstance(data, dict):
            return self._reject_non_object_body(data)
        try:
            method = data.get("method")
            params = data.get("params", {})
            request_id = data.get("id")

            # initialize establishes the version (it carries no
            # MCP-Protocol-Version header), so handle it before header
            # validation — otherwise a client sending a bad version header on
            # initialize would be rejected before it could learn what to use.
            if method == "initialize":
                return self._handle_initialize(request_id, params)

            # Everything else: resolve/validate the negotiated protocol
            # version from the header (sets self._negotiated_version; returns
            # 400 if the header is present but unsupported). The transport
            # requires that 400 for *every* message with an unsupported
            # header, so it runs before the no-reply branches below too — a
            # notification or client response with a bad header is refused,
            # not accepted.
            version_error = self._resolve_request_protocol_version(request_id)
            if version_error is not None:
                return version_error

            # A notification (no ``id``) gets 202 and no body, whatever it
            # is. Answering one with a JSON-RPC response is what breaks
            # strict clients; see :meth:`_accept_notification`.
            if (
                request_id is None
                and isinstance(method, str)
                and method.startswith("notifications/")
            ):
                return self._accept_notification(method)

            # A JSON-RPC *response* from the client (no ``method``; a
            # ``result`` or an ``error``) is not answered either — 202, no
            # body. See :meth:`_accept_client_response`.
            if method is None and ("result" in data or "error" in data):
                return self._accept_client_response(request_id)

            # Other methods that don't require authentication
            if method == "notifications/initialized":
                return self._handle_notifications_initialized(request_id, params)
            elif method == "ping":
                return self._handle_ping(request_id, params)

            # All other methods require authentication
            try:
                actor = self.authenticate_and_get_actor_cached()
            except TokenStoreUnavailable:
                return self._token_store_unavailable_response(request_id)
            if not actor:
                return self._authentication_required_response(request_id)

            # Extract and update client info if provided in the request
            # MCP clients send clientInfo with many requests, not just initialize
            self._update_actor_client_info(actor, data)

            # MCP access is controlled granularly through individual permission types
            # (tools, resources, prompts) - no need for separate MCP access check

            if method == "tools/list":
                return self._handle_tools_list(request_id, actor)
            elif method == "resources/list":
                return self._handle_resources_list(request_id, actor)
            elif method == "resources/templates/list":
                return self._handle_resource_templates_list(request_id, actor)
            elif method == "prompts/list":
                return self._handle_prompts_list(request_id, actor)
            elif method == "tools/call":
                return self._handle_tool_call(request_id, params, actor)
            elif method == "prompts/get":
                return self._handle_prompt_get(request_id, params, actor)
            elif method == "resources/read":
                return self._handle_resource_read(request_id, params, actor)
            else:
                return self._create_jsonrpc_error(
                    request_id, -32601, f"Method not found: {method}"
                )

        except DbError as e:  # folds DbError: answered by _db_fault_response
            return self._db_fault_response(data.get("id"), e)
        except Exception as e:
            return self._failure_response(data.get("id"), "Internal error", e)

    def _has_mcp_tools(self) -> bool:
        """Check if server has any MCP-exposed tools."""
        return registry_has_mcp_tools(self.hooks)

    def _has_mcp_resources(self) -> bool:
        """Check if server has any MCP-exposed resources."""
        return registry_has_mcp_resources(self.hooks)

    def _has_mcp_prompts(self) -> bool:
        """Check if server has any MCP-exposed prompts."""
        return registry_has_mcp_prompts(self.hooks)

    def _handle_initialize(
        self, request_id: Any, params: dict[str, Any]
    ) -> dict[str, Any]:
        """Handle MCP initialize request."""
        # Negotiate the protocol version: echo the client's requested version
        # when we support it, otherwise return our latest supported version
        # (per the MCP lifecycle spec). Record it for the rest of the request.
        negotiated_version = negotiate_protocol_version(params.get("protocolVersion"))
        self._negotiated_version = negotiated_version

        # with_mcp(require_auth_for_initialize=True): the handshake itself is
        # challenged, so a client starts its OAuth flow here rather than at
        # its first method. Before the client-info cache is written: an
        # unauthenticated initialize then seeds nothing.
        authenticated: Any = None
        if getattr(self.config, "mcp_require_auth_for_initialize", False):
            try:
                authenticated = self.authenticate_and_get_actor_cached()
            except TokenStoreUnavailable:
                return self._token_store_unavailable_response(request_id)
            if not authenticated:
                return self._authentication_required_response(request_id)

        # Store client info for later use during OAuth2 authentication
        raw_client_info = params.get("clientInfo", {})
        if raw_client_info and isinstance(raw_client_info, dict):
            # clientInfo is unauthenticated, client-supplied text: sanitise it
            # before it is cached, logged or written anywhere.
            client_info = _sanitized_client_info(raw_client_info)
            # Cached under the client's Mcp-Session-Id, which the client
            # chooses; lookups prefer the token key below, which is tied to a
            # credential.
            self._store_mcp_client_info_temporarily(client_info)
            logger.info(f"MCP client initialize: {client_info.get('name', '')}")

            # On an authenticated initialize, name the trust row and cache
            # the info under the bearer token as well.
            try:
                actor = authenticated or self.authenticate_and_get_actor_cached()
                if actor:
                    logger.debug(
                        "Found authenticated actor during initialize, storing client info in trust relationship"
                    )
                    owner = getattr(actor, "id", None)
                    token_key = self._token_client_info_key()
                    if token_key:
                        self._cache_client_info(token_key, client_info, owner=owner)
                    session_key = self._get_session_key()
                    if session_key and owner:
                        self._cache_client_info(session_key, client_info, owner=owner)
                    self._update_trust_with_client_info(actor, client_info)
            except TokenStoreUnavailable as e:
                # initialize itself does not need the token store; the trust
                # row is named on the client's next authenticated initialize.
                logger.warning(
                    f"Token store unavailable during initialize; client info "
                    f"not recorded: {e}"
                )
            except Exception as e:  # folds DbError: client-info recording is best-effort; initialize needs no DB
                logger.warning(
                    f"Could not record client info on initialize: "
                    f"{type(e).__name__}: {e}"
                )

        # Build capabilities based on what's actually available
        capabilities: dict[str, Any] = {}

        # listChanged is false for all three (4.0): this server never sends
        # a notifications/*/list_changed, so a client must not wait for one.
        if self._has_mcp_tools():
            capabilities["tools"] = {"listChanged": False}

        if self._has_mcp_resources():
            capabilities["resources"] = {
                "subscribe": False,  # We don't support resource subscriptions yet
                "listChanged": False,
            }

        if self._has_mcp_prompts():
            capabilities["prompts"] = {"listChanged": False}

        # Server identity and orientation come from the app's with_mcp(...)
        # configuration (carried on Config). The server name is what some
        # clients use as the default tool prefix; instructions are surfaced to
        # the LLM on initial connection.
        server_name = mcp_server_name(self.config)
        result: dict[str, Any] = {
            "protocolVersion": negotiated_version,
            "capabilities": capabilities,
            "serverInfo": {
                "name": server_name,
                "version": getattr(self.config, "mcp_server_version", None)
                or __version__,
            },
        }
        instructions = getattr(self.config, "mcp_instructions", None)
        if instructions:
            result["instructions"] = instructions

        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": result,
        }

    def _require_mcp_peer_id(
        self, actor: Any, request_id: Any
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Resolve the current request's peer id, or a ready no-trust denial.

        Returns ``(peer_id, None)`` once a trust relationship resolved during
        authentication, or ``(None, denial_response)`` when it did not -- an
        authenticated token that resolves to no trust relationship is a
        security condition (fail-closed), distinct from "permission
        subsystem unavailable" (also fail-closed since 3.14.4, which
        callers implement separately around evaluator construction/use
        so the two denials stay distinguishable).

        Callers must use the returned denial verbatim and must not evaluate
        it inside the evaluator ``try/except``: ``RuntimeContext`` access
        here does not raise, but nesting the denial return inside that
        block would report a no-trust request as an evaluator fault.

        Shared by both the sync (``MCPHandler``) and async
        (``AsyncMCPHandler``) single-item gates (``tools/call``,
        ``prompts/get``, ``resources/read``) so the two transports cannot
        diverge on this decision.
        """
        peer_id = self._current_mcp_peer_id(actor)
        if not peer_id:
            return None, self._create_jsonrpc_error(
                request_id,
                -32003,
                "Access denied: no trust relationship resolved for this client",
            )
        return peer_id, None

    def _current_mcp_peer_id(self, actor: Any) -> str | None:
        """The peer id resolved during authentication, or ``None`` if none was.

        The single place the "did a trust relationship resolve for this
        request?" question is answered. Both fail-closed shapes go through it
        -- ``_require_mcp_peer_id`` for the single-item gates, which returns a
        JSON-RPC error, and ``_peer_id_for_list`` for the ``*/list`` handlers,
        which return an empty result instead -- so the two cannot drift apart
        on the decision itself, only on how they report it.
        """
        mcp_context = RuntimeContext(actor).get_mcp_context()
        peer_id = mcp_context.peer_id if mcp_context else None
        return peer_id or None

    def _peer_id_for_list(self, actor: Any, list_name: str) -> str | None:
        """Peer id for a ``*/list`` handler, or ``None`` meaning "fail closed".

        A list request from a client with no resolved trust is not a
        protocol-level error -- the client simply sees nothing -- so callers
        return an empty result rather than ``-32003``. Callers evaluate this
        before constructing the permission evaluator, for the reason spelled
        out in ``_require_mcp_peer_id``.
        """
        peer_id = self._current_mcp_peer_id(actor)
        if not peer_id:
            logger.warning(
                f"No trust relationship resolved for actor {actor.id}; "
                f"returning empty {list_name}"
            )
            return None
        return peer_id

    def _handle_tools_list(self, request_id: Any, actor: Any) -> dict[str, Any]:
        """Handle MCP tools/list request with permission filtering and client filtering."""
        tools = []

        if self.hooks:
            from ..mcp.decorators import get_mcp_metadata, is_mcp_exposed
            from ..permission_evaluator import (
                PermissionResult,
                PermissionType,
                get_permission_evaluator,
            )

            # No trust relationship resolved for this client -> fail-closed:
            # an empty list, not every tool.
            peer_id = self._peer_id_for_list(actor, "tools/list")
            if not peer_id:
                return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": []}}

            # Fail closed: without an evaluator no tool can be shown. A
            # DbError still propagates to the 503, so a client can tell an
            # outage from a denial.
            try:
                evaluator = get_permission_evaluator(self.config)
            except DbError:
                raise
            except Exception:
                logger.error(
                    "Permission evaluator unavailable during tools/list; "
                    "answering an empty list",
                    exc_info=True,
                )
                return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": []}}

            # Detect client type for filtering
            client_type = None
            try:
                from ..runtime_context import get_client_info_from_context

                client_info = get_client_info_from_context(actor)
                if client_info and client_info.get("name"):
                    client_name = client_info["name"].lower()
                    # Classify client type based on name patterns
                    if any(
                        pattern in client_name
                        for pattern in ["openai", "chatgpt", "gpt"]
                    ):
                        client_type = "chatgpt"
                    elif any(
                        pattern in client_name for pattern in ["claude", "anthropic"]
                    ):
                        client_type = "claude"
                    elif "cursor" in client_name:
                        client_type = "cursor"
                    elif "mcp-inspector" in client_name:
                        client_type = "mcp_inspector"
                    else:
                        client_type = "universal"
                    # Client type detected (no logging needed for routine operation)
                else:
                    # Fallback: this client's own live clientInfo, if cached
                    fallback_client_info = self._resolve_live_client_info(
                        getattr(actor, "id", None)
                    )
                    if fallback_client_info:
                        if fallback_client_info.get("name"):
                            client_name = fallback_client_info["name"].lower()
                            if any(
                                pattern in client_name
                                for pattern in ["openai", "chatgpt", "gpt"]
                            ):
                                client_type = "chatgpt"
                            elif any(
                                pattern in client_name
                                for pattern in ["claude", "anthropic"]
                            ):
                                client_type = "claude"
                            elif "cursor" in client_name:
                                client_type = "cursor"
                            elif "mcp-inspector" in client_name:
                                client_type = "mcp_inspector"
                            else:
                                client_type = "universal"
                            # Client type detected (no logging needed for routine operation)

                    if not client_type:
                        client_type = "universal"
            except DbError:
                raise
            except Exception as e:
                logger.debug(f"Could not detect client type for tools filtering: {e}")
                client_type = "universal"

            # Discover MCP tools from action hooks
            for action_name, hooks in self.hooks._action_hooks.items():
                for hook in hooks:
                    if not is_mcp_exposed(hook):
                        continue
                    metadata = get_mcp_metadata(hook)
                    if not (metadata and metadata.get("type") == "tool"):
                        continue

                    tool_name = metadata.get("name") or action_name

                    # Filter by client restrictions
                    allowed_clients = metadata.get("allowed_clients")
                    if allowed_clients and client_type:
                        if client_type not in allowed_clients:
                            logger.debug(
                                f"Tool '{tool_name}' filtered out for client type '{client_type}' (allowed: {allowed_clients})"
                            )
                            continue

                    # Filter by visibility_predicate (per-actor gating)
                    visibility_predicate = metadata.get("visibility_predicate")
                    if visibility_predicate is not None:
                        try:
                            if not visibility_predicate(actor):
                                logger.debug(
                                    f"Tool '{tool_name}' filtered out by visibility_predicate for actor {getattr(actor, 'id', '?')}"
                                )
                                continue
                        except DbError:
                            raise
                        except Exception as e:
                            logger.warning(
                                f"visibility_predicate for tool '{tool_name}' raised {e}; treating as not visible (fail-closed)"
                            )
                            continue

                    # Filter by permissions. An evaluation error skips the
                    # tool (fail closed); a DbError propagates to the 503.
                    try:
                        decision = evaluator.evaluate_permission(
                            actor.id,
                            peer_id,
                            PermissionType.TOOLS,
                            tool_name,
                            operation="use",
                        )
                    except DbError:
                        raise
                    except Exception:
                        logger.error(
                            f"Error evaluating tool permission for '{tool_name}'; "
                            f"leaving it out of tools/list",
                            exc_info=True,
                        )
                        continue
                    if decision != PermissionResult.ALLOWED:
                        logger.debug(
                            f"Tool '{tool_name}' filtered out for peer {peer_id} (actor {actor.id})"
                        )
                        continue

                    # Description precedence (most specific wins):
                    #   1. description_predicate(actor) — per-actor override.
                    #      Used by feature-flagged tools to keep feature names out
                    #      of descriptions for actors without the feature.
                    #   2. client_descriptions[client_type] — per-client override.
                    #   3. metadata["description"] — static base description.
                    description = None
                    description_predicate = metadata.get("description_predicate")
                    if description_predicate is not None:
                        try:
                            override = description_predicate(actor)
                            if override is not None:
                                description = override
                        except DbError:
                            raise
                        except Exception as e:
                            logger.warning(
                                f"description_predicate for tool '{tool_name}' raised {e}; falling back to static description"
                            )

                    if description is None:
                        client_descriptions = metadata.get("client_descriptions", {})
                        if client_type and client_type in client_descriptions:
                            description = client_descriptions[client_type]
                        else:
                            description = (
                                metadata.get("description")
                                or f"Execute {action_name} action"
                            )

                    tool_def = {
                        "name": tool_name,
                        "description": description,
                    }

                    title = metadata.get("title")
                    if title:
                        tool_def["title"] = title

                    # MCP requires inputSchema on every tool; a client
                    # rejects the whole list over one without it (4.0).
                    input_schema = metadata.get("input_schema")
                    tool_def["inputSchema"] = input_schema or {
                        "type": "object",
                        "properties": {},
                    }

                    output_schema = metadata.get("output_schema")
                    if output_schema:
                        tool_def["outputSchema"] = output_schema
                    else:
                        _warn_hook_output_schema_not_advertised_once(hook, tool_name)

                    # Add annotations if present (for ChatGPT safety evaluation)
                    annotations = metadata.get("annotations")
                    if annotations:
                        tool_def["annotations"] = annotations

                    # @mcp_tool(meta=...) is listed as MCP `_meta`, a fresh
                    # copy per listing so a caller mutating the response
                    # never reaches the declared metadata.
                    tool_meta = metadata.get("meta")
                    if tool_meta:
                        tool_def["_meta"] = copy.deepcopy(tool_meta)

                    tools.append(tool_def)

        # Apply client-specific formatting for tools/list response
        tools_result = {"tools": tools}

        # Get client info from trust relationship to determine formatting
        try:
            from ..runtime_context import get_client_info_from_context

            client_info = get_client_info_from_context(actor)

            # Fallback: Check global client info cache if trust relationship doesn't have client info yet
            if not client_info:
                fallback_client_info = self._resolve_live_client_info(
                    getattr(actor, "id", None)
                )
                if fallback_client_info:
                    if fallback_client_info.get("name"):
                        client_info = {
                            "name": fallback_client_info["name"],
                            "version": fallback_client_info.get("version", ""),
                            "platform": "",
                            "type": "mcp",
                        }
                        logger.debug(
                            f"Using fallback client info from cache: {client_info}"
                        )

            if client_info and client_info.get("name"):
                client_name = client_info["name"].lower()

                # Apply ChatGPT-specific formatting if needed
                if any(
                    pattern in client_name for pattern in ["openai", "chatgpt", "gpt"]
                ):
                    # ChatGPT MCP specification requires direct JSON structure for tools/list (not JSON-encoded text)
                    logger.debug(
                        f"Applying ChatGPT formatting for tools/list: {len(tools)} tools (client: {client_name})"
                    )
                    return {"jsonrpc": "2.0", "id": request_id, "result": tools_result}
        except DbError:
            raise
        except Exception as e:
            logger.debug(
                f"Could not apply client-specific formatting for tools/list: {e}"
            )
            # Fall back to standard formatting

        return {"jsonrpc": "2.0", "id": request_id, "result": tools_result}

    def _permitted_resources(
        self, actor: Any, method: str
    ) -> list[tuple[str, str, dict[str, Any]]]:
        """The resources this client may read, as ``(method_name,
        uri_template, metadata)``: one enumeration for ``resources/list``
        and ``resources/templates/list``, so both apply the same
        permissions. Fail closed: no trust row or no evaluator is an empty
        list; an item whose evaluation errors is left out."""
        permitted: list[tuple[str, str, dict[str, Any]]] = []
        if not self.hooks:
            return permitted
        from ..mcp.decorators import get_mcp_metadata, is_mcp_exposed
        from ..permission_evaluator import (
            PermissionResult,
            PermissionType,
            get_permission_evaluator,
        )

        # No trust relationship resolved for this client -> fail-closed:
        # an empty list.
        peer_id = self._peer_id_for_list(actor, method)
        if not peer_id:
            return permitted

        # Fail closed: see tools/list.
        try:
            evaluator = get_permission_evaluator(self.config)
        except DbError:
            raise
        except Exception:
            logger.error(
                f"Permission evaluator unavailable during {method}; "
                "answering an empty list",
                exc_info=True,
            )
            return permitted

        # Discover MCP resources from method hooks
        for method_name, hooks in self.hooks._method_hooks.items():
            for hook in hooks:
                if not is_mcp_exposed(hook):
                    continue
                metadata = get_mcp_metadata(hook)
                if not (metadata and metadata.get("type") == "resource"):
                    continue

                # Decorator stores 'uri_template'; fall back to actingweb://{method_name}
                uri_template = (
                    metadata.get("uri_template") or f"actingweb://{method_name}"
                )

                # Filter by permissions; an evaluation error skips the
                # resource (fail closed).
                try:
                    decision = evaluator.evaluate_permission(
                        actor.id,
                        peer_id,
                        PermissionType.RESOURCES,
                        uri_template,
                        operation="read",
                    )
                except DbError:
                    raise
                except Exception:
                    logger.error(
                        f"Error evaluating resource permission for "
                        f"'{uri_template}'; leaving it out of {method}",
                        exc_info=True,
                    )
                    continue
                if decision != PermissionResult.ALLOWED:
                    logger.debug(
                        f"Resource '{uri_template}' filtered out for peer {peer_id} (actor {actor.id})"
                    )
                    continue
                permitted.append((method_name, uri_template, metadata))
        return permitted

    @staticmethod
    def _resource_fields(method_name: str, metadata: dict[str, Any]) -> dict[str, Any]:
        return {
            "name": metadata.get("name") or method_name.replace("_", " ").title(),
            "description": metadata.get("description")
            or f"Access {method_name} resource",
            # Output key follows MCP spec; decorator uses 'mime_type'
            "mimeType": metadata.get("mime_type", "application/json"),
        }

    def _handle_resources_list(self, request_id: Any, actor: Any) -> dict[str, Any]:
        """Handle MCP resources/list request with permission filtering.

        Templated resources are listed here too (as well as by
        ``resources/templates/list``), so a client that never calls the
        templates method loses nothing."""
        resources = [
            {"uri": uri_template, **self._resource_fields(method_name, metadata)}
            for method_name, uri_template, metadata in self._permitted_resources(
                actor, "resources/list"
            )
        ]
        return {"jsonrpc": "2.0", "id": request_id, "result": {"resources": resources}}

    def _handle_resource_templates_list(
        self, request_id: Any, actor: Any
    ) -> dict[str, Any]:
        """Handle MCP resources/templates/list: the permitted resources
        whose declared ``uri_template`` holds a ``{...}`` expression. A
        resource declared only by a regex (``uri_pattern``) is not a
        template and is not listed here."""
        templates = [
            {
                "uriTemplate": uri_template,
                **self._resource_fields(method_name, metadata),
            }
            for method_name, uri_template, metadata in self._permitted_resources(
                actor, "resources/templates/list"
            )
            if _TEMPLATE_EXPRESSION.search(str(metadata.get("uri_template") or ""))
        ]
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {"resourceTemplates": templates},
        }

    def _handle_prompts_list(self, request_id: Any, actor: Any) -> dict[str, Any]:
        """Handle MCP prompts/list request with permission filtering."""
        prompts = []

        if self.hooks:
            from ..mcp.decorators import get_mcp_metadata, is_mcp_exposed
            from ..permission_evaluator import (
                PermissionResult,
                PermissionType,
                get_permission_evaluator,
            )

            # No trust relationship resolved for this client -> fail-closed:
            # an empty list.
            peer_id = self._peer_id_for_list(actor, "prompts/list")
            if not peer_id:
                return {"jsonrpc": "2.0", "id": request_id, "result": {"prompts": []}}

            # Fail closed: see tools/list.
            try:
                evaluator = get_permission_evaluator(self.config)
            except DbError:
                raise
            except Exception:
                logger.error(
                    "Permission evaluator unavailable during prompts/list; "
                    "answering an empty list",
                    exc_info=True,
                )
                return {"jsonrpc": "2.0", "id": request_id, "result": {"prompts": []}}

            # Discover MCP prompts from method hooks
            for method_name, hooks in self.hooks._method_hooks.items():
                for hook in hooks:
                    if not is_mcp_exposed(hook):
                        continue
                    metadata = get_mcp_metadata(hook)
                    if not (metadata and metadata.get("type") == "prompt"):
                        continue

                    prompt_name = metadata.get("name") or method_name

                    # Filter by permissions; an evaluation error skips the
                    # prompt (fail closed).
                    try:
                        decision = evaluator.evaluate_permission(
                            actor.id,
                            peer_id,
                            PermissionType.PROMPTS,
                            prompt_name,
                            operation="invoke",
                        )
                    except DbError:
                        raise
                    except Exception:
                        logger.error(
                            f"Error evaluating prompt permission for "
                            f"'{prompt_name}'; leaving it out of prompts/list",
                            exc_info=True,
                        )
                        continue
                    if decision != PermissionResult.ALLOWED:
                        logger.debug(
                            f"Prompt '{prompt_name}' filtered out for peer {peer_id} (actor {actor.id})"
                        )
                        continue

                    prompt_def = {
                        "name": prompt_name,
                        "description": metadata.get("description")
                        or f"Generate prompt for {method_name}",
                    }

                    # Add arguments if provided
                    arguments = metadata.get("arguments")
                    if arguments:
                        prompt_def["arguments"] = arguments

                    prompts.append(prompt_def)

        return {"jsonrpc": "2.0", "id": request_id, "result": {"prompts": prompts}}

    def _handle_tool_call(
        self, request_id: Any, params: dict[str, Any], actor: Any
    ) -> dict[str, Any]:
        """Handle MCP tools/call request."""
        tool_name = params.get("name")
        arguments = params.get("arguments", {})

        if not tool_name:
            return self._create_jsonrpc_error(request_id, -32602, "Missing tool name")

        if not self.hooks:
            return self._create_jsonrpc_error(
                request_id, -32603, "No hooks registry available"
            )

        # No trust relationship resolved for this client -> fail-closed. This
        # check happens before the evaluator try/except below so its denial
        # message stays distinct from an evaluator fault.
        peer_id, denial = self._require_mcp_peer_id(actor, request_id)
        if denial is not None:
            return denial
        assert peer_id is not None

        # Check permission before finding/dispatching the hook. An evaluator
        # that raises here (permission subsystem unavailable) is a denial
        # too, since 3.14.4; only the message differs from the no-trust one.
        try:
            from ..permission_evaluator import (
                PermissionResult,
                PermissionType,
                get_permission_evaluator,
            )

            evaluator = get_permission_evaluator(self.config)
            decision = evaluator.evaluate_permission(
                actor.id, peer_id, PermissionType.TOOLS, tool_name, operation="use"
            )
            if decision != PermissionResult.ALLOWED:
                return self._create_jsonrpc_error(
                    request_id,
                    -32003,
                    f"Access denied: You don't have permission to use tool '{tool_name}'",
                )
        except DbError:
            raise
        except Exception as e:
            # Fail closed: an evaluator that raises cannot vouch for this
            # request, and serving it anyway would hand out whatever the broken
            # subsystem was guarding. Same policy as authenticated_views.py.
            logger.error(
                f"Permission system error checking tool '{tool_name}': {e}. "
                f"Denying access as security precaution.",
                exc_info=True,
            )
            return self._create_jsonrpc_error(
                request_id,
                -32003,
                f"Access denied: unable to verify permission to use tool '{tool_name}'",
            )

        # Find the corresponding action hook
        from ..mcp.decorators import get_mcp_metadata, is_mcp_exposed

        for action_name, hooks in self.hooks._action_hooks.items():
            for hook in hooks:
                if is_mcp_exposed(hook):
                    metadata = get_mcp_metadata(hook)
                    if metadata and metadata.get("type") == "tool":
                        mcp_tool_name = metadata.get("name") or action_name
                        if mcp_tool_name == tool_name:
                            try:
                                # Actor is already an ActorInterface from authenticate_and_get_actor_cached()
                                # No need to wrap it again

                                # Execute the action hook
                                # An ``async def`` tool runs through the
                                # bridge, as on /actions (4.0).
                                result = self.hooks._execute_hook_in_sync_context(
                                    hook, actor, action_name, arguments
                                )
                            except Exception as e:  # folds DbError: a tool result
                                return self._tool_failure_result(
                                    request_id, str(tool_name), e
                                )
                            # Formatted outside the try: the tool ran (and
                            # may have written), so a result that cannot be
                            # formatted is the server's error, not a failure
                            # the model should answer by calling it again.
                            return {
                                "jsonrpc": "2.0",
                                "id": request_id,
                                "result": format_call_tool_result(
                                    result,
                                    self._negotiated_version,
                                    output_schema=metadata.get("output_schema"),
                                    tool_name=tool_name,
                                ),
                            }

        return self._create_jsonrpc_error(
            request_id, -32601, f"Tool not found: {tool_name}"
        )

    def _handle_prompt_get(
        self, request_id: Any, params: dict[str, Any], actor: Any
    ) -> dict[str, Any]:
        """Handle MCP prompts/get request."""
        prompt_name = params.get("name")
        arguments = params.get("arguments", {})

        if not prompt_name:
            return self._create_jsonrpc_error(request_id, -32602, "Missing prompt name")

        if not self.hooks:
            return self._create_jsonrpc_error(
                request_id, -32603, "No hooks registry available"
            )

        # No trust relationship resolved for this client -> fail-closed,
        # evaluated before the evaluator try/except below so the two
        # denials stay distinguishable in logs.
        peer_id, denial = self._require_mcp_peer_id(actor, request_id)
        if denial is not None:
            return denial
        assert peer_id is not None

        # Check permission before finding/dispatching the hook
        try:
            from ..permission_evaluator import (
                PermissionResult,
                PermissionType,
                get_permission_evaluator,
            )

            evaluator = get_permission_evaluator(self.config)
            decision = evaluator.evaluate_permission(
                actor.id,
                peer_id,
                PermissionType.PROMPTS,
                prompt_name,
                operation="invoke",
            )
            if decision != PermissionResult.ALLOWED:
                return self._create_jsonrpc_error(
                    request_id,
                    -32003,
                    f"Access denied: You don't have permission to use prompt '{prompt_name}'",
                )
        except DbError:
            raise
        except Exception as e:
            # Fail closed: an evaluator that raises cannot vouch for this
            # request, and serving it anyway would hand out whatever the broken
            # subsystem was guarding. Same policy as authenticated_views.py.
            logger.error(
                f"Permission system error checking prompt '{prompt_name}': {e}. "
                f"Denying access as security precaution.",
                exc_info=True,
            )
            return self._create_jsonrpc_error(
                request_id,
                -32003,
                f"Access denied: unable to verify permission to use prompt '{prompt_name}'",
            )

        # Find the corresponding method hook
        from ..mcp.decorators import get_mcp_metadata, is_mcp_exposed

        for method_name, hooks in self.hooks._method_hooks.items():
            for hook in hooks:
                if is_mcp_exposed(hook):
                    metadata = get_mcp_metadata(hook)
                    if metadata and metadata.get("type") == "prompt":
                        mcp_prompt_name = metadata.get("name") or method_name
                        if mcp_prompt_name == prompt_name:
                            try:
                                # Actor is already an ActorInterface from authenticate_and_get_actor_cached()
                                # No need to wrap it again

                                # Execute the method hook
                                result = self.hooks._execute_hook_in_sync_context(
                                    hook, actor, method_name, arguments
                                )

                                # Convert result to string for prompt
                                if isinstance(result, dict):
                                    if "prompt" in result:
                                        prompt_text = str(result["prompt"])
                                    else:
                                        prompt_text = str(result)
                                else:
                                    prompt_text = str(result)

                                return {
                                    "jsonrpc": "2.0",
                                    "id": request_id,
                                    "result": {
                                        "description": metadata.get(
                                            "description",
                                            f"Generated prompt for {method_name}",
                                        ),
                                        "messages": [
                                            {
                                                "role": "user",
                                                "content": {
                                                    "type": "text",
                                                    "text": prompt_text,
                                                },
                                            }
                                        ],
                                    },
                                }
                            except DbError:
                                raise
                            except Exception as e:
                                return self._failure_response(
                                    request_id,
                                    "Prompt generation failed",
                                    e,
                                    what=f"prompt {prompt_name!r}",
                                )

        return self._create_jsonrpc_error(
            request_id, -32601, f"Prompt not found: {prompt_name}"
        )

    def _handle_resource_read(
        self, request_id: Any, params: dict[str, Any], actor: Any
    ) -> dict[str, Any]:
        """Handle MCP resources/read request."""
        uri = params.get("uri")

        if not uri:
            return self._create_jsonrpc_error(
                request_id, -32602, "Missing resource URI"
            )

        if not self.hooks:
            return self._create_jsonrpc_error(
                request_id, -32603, "No hooks registry available"
            )

        # No trust relationship resolved for this client -> fail-closed,
        # evaluated before the evaluator try/except below (and
        # before the outer try, so the general exception handler at the
        # bottom of this method cannot intercept it either).
        peer_id, denial = self._require_mcp_peer_id(actor, request_id)
        if denial is not None:
            return denial
        assert peer_id is not None

        try:
            # Check permission before accessing resource
            try:
                from ..permission_evaluator import (
                    PermissionResult,
                    PermissionType,
                    get_permission_evaluator,
                )

                evaluator = get_permission_evaluator(self.config)
                decision = evaluator.evaluate_permission(
                    actor.id,
                    peer_id,
                    PermissionType.RESOURCES,
                    uri,
                    operation="read",
                )
                if decision != PermissionResult.ALLOWED:
                    return self._create_jsonrpc_error(
                        request_id,
                        -32003,
                        f"Access denied: You don't have permission to access resource '{uri}'",
                    )
            except DbError:
                raise
            except Exception as e:
                # Fail closed: an evaluator that raises cannot vouch for this
                # request, and serving it anyway would hand out whatever the broken
                # subsystem was guarding. Same policy as authenticated_views.py.
                logger.error(
                    f"Permission system error checking resource '{uri}': {e}. "
                    f"Denying access as security precaution.",
                    exc_info=True,
                )
                return self._create_jsonrpc_error(
                    request_id,
                    -32003,
                    f"Access denied: unable to verify permission to access resource '{uri}'",
                )

            # Find the corresponding resource hook
            from ..mcp.uri import resolve_resource, resource_arguments

            found = resolve_resource(str(uri), self.hooks._method_hooks)
            if found is not None:
                method_name, hook, metadata, variables = found
                try:
                    result = self.hooks._execute_hook_in_sync_context(
                        hook,
                        actor,
                        method_name,
                        resource_arguments(params, variables, str(uri)),
                    )
                    return {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": format_resource_read_result(result, uri, metadata),
                    }
                except DbError:
                    raise
                except Exception as e:
                    return self._failure_response(
                        request_id,
                        "Resource read failed",
                        e,
                        what=f"resource {uri!r}",
                    )

            return self._create_jsonrpc_error(
                request_id, -32601, f"Resource not found: {uri}"
            )

        except DbError as e:  # folds DbError: answered by _db_fault_response
            return self._db_fault_response(request_id, e)
        except Exception as e:
            return self._failure_response(
                request_id, "Resource read failed", e, what=f"resource {uri!r}"
            )

    def _accept_notification(self, method: str) -> dict[str, Any]:
        """Accept a JSON-RPC notification without answering it.

        A notification carries no ``id``, and JSON-RPC forbids a response to
        one. The MCP streamable-HTTP transport spells out what that means
        over HTTP: the server replies ``202 Accepted`` with an **empty
        body**.

        This used to answer ``200`` with
        ``{"jsonrpc": "2.0", "id": null, "result": {}}``. ``null`` is not a
        valid response id, so that body is not a JSON-RPC message at all. A
        lenient client ignores it; a strict one rejects it and tears down the
        transport before the session is usable — which is what the Codex CLI
        does (``rmcp``: *data did not match any variant of untagged enum
        JsonRpcMessage, when send initialized notification*), leaving the
        server unreachable rather than merely noisy.

        The empty dict is the signal to the framework integration: paired
        with the 202 it means "no body", and both integrations turn it into a
        bodyless response.
        """
        logger.info("MCP notification accepted: %r", method)
        self.response.set_status(202, "Accepted")
        return {}

    def _accept_client_response(self, request_id: Any) -> dict[str, Any]:
        """Accept a JSON-RPC response sent by the client, without answering it.

        The streamable-HTTP transport lets a client POST a *response* — the
        reply to a request the server sent it — and gives it the same answer
        as a notification: ``202 Accepted``, empty body. This server sends no
        requests to clients, so nothing is waiting for the response and it is
        dropped.

        It used to fall through to the authenticated dispatch, which answered
        ``401`` with a JSON-RPC error — a reply to a reply, the same protocol
        violation :meth:`_accept_notification` fixes.
        """
        logger.info("MCP client response accepted and dropped: id=%r", request_id)
        self.response.set_status(202, "Accepted")
        return {}

    def _handle_notifications_initialized(
        self, request_id: Any, params: dict[str, Any]
    ) -> dict[str, Any]:
        """Handle ``notifications/initialized`` **sent as a request**.

        Sending it with an ``id`` is a client bug — the method is a
        notification — but it has always been answered here and some clients
        rely on that, so the lenient branch stays. The spec-correct path, no
        ``id``, is handled by :meth:`_accept_notification` before dispatch
        ever reaches this method.
        """
        logger.info("MCP client initialization completed")

        return {"jsonrpc": "2.0", "id": request_id, "result": {}}

    def _handle_ping(self, request_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        """Handle MCP ping request."""
        # Ping is used for keepalive/connectivity testing
        # Return empty result to confirm server is alive
        logger.debug("MCP ping received")

        return {"jsonrpc": "2.0", "id": request_id, "result": {}}

    def _create_jsonrpc_error(
        self, request_id: Any, code: int, message: str
    ) -> dict[str, Any]:
        """Create a JSON-RPC error response."""
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        }

    def _resolve_request_protocol_version(
        self, request_id: Any
    ) -> dict[str, Any] | None:
        """Resolve the protocol version for the current request.

        Reads the ``MCP-Protocol-Version`` header that clients send on
        requests after ``initialize`` and stores the result on
        ``self._negotiated_version``. Per the MCP HTTP transport spec: when the
        header is absent, assume :data:`DEFAULT_NEGOTIATED_VERSION`; when it is
        present but unsupported, respond with HTTP 400.

        Returns a JSON-RPC error response (and sets HTTP 400) when the header is
        unsupported, otherwise ``None``.
        """
        header_value: str | None = None
        if self.request and self.request.headers:
            # ActingWeb wraps framework headers into a plain dict whose key
            # casing depends on the framework: FastAPI lowercases
            # (``mcp-protocol-version``), werkzeug title-cases
            # (``Mcp-Protocol-Version``), and a hand-built dict may use the
            # spec's ``MCP-Protocol-Version``. Matching only the first and
            # last meant Flask never saw the header at all — every Flask
            # request was treated as 2025-03-26 and an unsupported version
            # was never refused. HTTP header names are case-insensitive, so
            # match them that way.
            for name, value in self.request.headers.items():
                if isinstance(name, str) and name.lower() == "mcp-protocol-version":
                    header_value = value
                    break

        if not header_value:
            self._negotiated_version = DEFAULT_NEGOTIATED_VERSION
            return None

        if not is_supported_protocol_version(header_value):
            # DO NOT "fix" this to a spec-shaped -32022 (UnsupportedProtocolVersion)
            # with a data.supported array. This response IS the signal dual-era
            # clients use to detect a legacy-era server: the 2026-07-28 revision
            # says a code outside the MCP-reserved -32020..-32099 range means
            # "anything else identifies a legacy server", and the client then
            # falls back to `initialize`. Answering -32022 instead identifies us
            # as a MODERN server, so the client stops falling back and retries a
            # modern-shaped request declaring a version that requires
            # `initialize` — incoherent, and a working fallback becomes a retry
            # loop. Supported versions go in the message string (which no client
            # branches on) and never in `data`.
            # thoughts/todo/mcp-2026-07-28-dual-era-support.md
            #
            # Telemetry, per-origin and level-graded — see the comment on
            # _record_unsupported_version_rejection(). The one-off is the
            # healthy handshake and lands at INFO; a run of them from one origin
            # is the documented trigger for dual-era support and escalates once
            # per window. Both name the origin, without which "N rejections"
            # cannot distinguish one client retrying from N clients each doing
            # the normal thing once.
            origin = self._rejection_origin()
            count, escalate = _record_unsupported_version_rejection(origin)
            if escalate:
                logger.warning(
                    "MCP client at origin %r has been rejected %d times in %ds "
                    "for unsupported MCP-Protocol-Version %r (supported: %s). "
                    "It is retrying rather than falling back to `initialize`, "
                    "which is what a MODERN-ONLY client does. This is the "
                    "documented trigger for adding dual-era support — see "
                    "thoughts/todo/mcp-2026-07-28-dual-era-support.md.",
                    origin,
                    count,
                    int(_UNSUPPORTED_VERSION_WINDOW_SECONDS),
                    header_value,
                    ", ".join(SUPPORTED_PROTOCOL_VERSIONS),
                )
            elif count == 1:
                logger.info(
                    "Rejecting unsupported MCP-Protocol-Version %r from origin "
                    "%r (supported: %s). A single rejection is the normal "
                    "legacy-server handshake; the client should now fall back "
                    "to `initialize`.",
                    header_value,
                    origin,
                    ", ".join(SUPPORTED_PROTOCOL_VERSIONS),
                )
            self.response.set_status(400, "Bad Request")
            return self._create_jsonrpc_error(
                request_id,
                -32600,
                unsupported_version_message(header_value),
            )

        self._negotiated_version = header_value
        return None

    def _rejection_origin(self) -> str:
        """Best available "which client is this" label, on a pre-auth path.

        **Not `remote_addr`, and that is deliberate.** Two call sites in this
        codebase read ``getattr(self.request, "remote_addr", "unknown")``, but
        nothing ever *sets* it: ``AWWebObj``/``AWRequest`` take only url, params,
        body, headers and cookies, and neither the Flask nor the FastAPI
        integration passes an address. Both existing reads therefore always
        evaluate to the literal ``"unknown"``. Following that pattern here would
        have produced a constant, which is worse than no field — it looks like
        an origin.

        So the origin is built from headers that genuinely arrive:
        ``Mcp-Session-Id`` when the client sends one (per-connection, and the
        most specific thing available), otherwise the ``User-Agent``, which is
        what actually names the client *implementation* — and "which client
        implementation went modern-only" is the question this telemetry exists
        to answer.

        Both are client-supplied and therefore spoofable. That is acceptable
        precisely because nothing here is a security decision: a spoofed origin
        can only mislabel a log line, and the counter it feeds is capped.
        """
        headers = getattr(self.request, "headers", None) or {}
        session_id = self._resolve_transport_session_id()
        if session_id:
            return f"session:{session_id[:64]}"
        user_agent = ""
        if isinstance(headers, dict):
            for key, value in headers.items():
                if isinstance(key, str) and key.lower() == "user-agent":
                    user_agent = str(value)
                    break
        else:  # pragma: no cover - framework header objects are dict-like here
            user_agent = str(headers.get("User-Agent", "") or "")
        if user_agent:
            return f"ua:{user_agent[:64]}"
        return "unidentified"

    def _resolve_transport_session_id(self) -> str | None:
        """Per-MCP-connection id from the ``Mcp-Session-Id`` header, else ``None``.

        Returns the raw header value (without the ``mcp-session:`` cache-namespacing
        prefix that ``_get_session_key()`` adds) so it can be surfaced on
        ``MCPContext.transport_session_id`` as the MCP-protocol identifier.

        Callers should treat ``None`` as "this transport doesn't expose a
        per-connection id; the transport-level guard is inactive — use the
        client-id guard alone." There is no fallback: without the header
        there is no per-connection identifier to return.
        """
        try:
            headers = getattr(self.request, "headers", None)
            if headers is not None:
                # Flask/Starlette header objects are case-insensitive;
                # scan keys defensively for plain-dict request stubs.
                session_id = headers.get("Mcp-Session-Id")
                if not session_id and isinstance(headers, dict):
                    for k, v in headers.items():
                        if isinstance(k, str) and k.lower() == "mcp-session-id":
                            session_id = v
                            break
                if session_id:
                    return str(session_id)
        except Exception:  # folds DbError: no DB access
            logger.debug("Mcp-Session-Id header lookup failed", exc_info=True)
        return None

    def _resolve_live_client_info(
        self, actor_id: str | None = None
    ) -> dict[str, Any] | None:
        """Live ``clientInfo`` of this client's ``initialize``, if cached.

        Looked up by this request's bearer token first, then by its
        ``Mcp-Session-Id``. The token key is tied to a credential; the session
        id is chosen by the client, so on an authenticated request
        (``actor_id`` given) a session entry is trusted only as far as its
        owner:

        - an entry an authenticated ``initialize`` of this actor wrote (or
          that this actor claimed) is used, and its age is reset, so an active
          session keeps it past the ten-minute expiry and across token
          rotation, when the new token has no entry of its own;
        - an entry owned by another actor is ignored;
        - an unowned entry (an unauthenticated ``initialize``) is claimed for
          this actor on first use. From then on no ``initialize`` but its
          owner's can replace it while it is fresh, and each use moves it to
          the newest end of the size-bound eviction order.

        Residual: once an entry has expired (ten minutes without use), an
        unauthenticated ``initialize`` that knows the session id can seed a
        new one before the victim's next request claims it.
        """
        token_key = self._token_client_info_key()
        if token_key:
            info = MCPHandler.get_stored_client_info(token_key)
            if info:
                return info
        session_key = self._get_session_key()
        if not session_key:
            return None
        if actor_id is None:
            return MCPHandler.get_stored_client_info(session_key)
        return MCPHandler._claim_client_info(session_key, actor_id)

    def authenticate_and_get_actor_cached(self) -> Any:
        """
        Authenticate the request and return an actor built for it.

        Two caches, both per process and bound to this application's config:

        1. Token validation results, keyed by token, for 5 minutes. A hit skips
           the two token-store reads, never the actor-row read.
        2. Trust relationships per ``(actor_id, client_id)`` pair; positive
           entries for 5 minutes, negative ones for 10 seconds.

        No actor is cached: every call loads the actor row and returns a fresh
        ``ActorInterface``, so a hook never sees state another request left on
        a shared object. A cached token whose actor row is gone is dropped and
        the request takes the full path; only that path, after the token has
        been validated against storage, may create the actor (the OAuth2
        bridge). Expired entries are swept periodically.
        """
        # Clean up expired cache entries periodically. A racing double-run of
        # this check across concurrent worker threads is harmless (cleanup is
        # idempotent), so the deadline is read/written without a lock.
        global _next_cleanup_at
        now = time.time()
        if now >= _next_cleanup_at:
            _next_cleanup_at = now + _CLEANUP_INTERVAL_SECONDS
            self._cleanup_expired_cache_entries()

        auth_header = self.get_auth_header()
        if not auth_header or not auth_header.startswith("Bearer "):
            logger.debug("No Bearer token found in Authorization header")
            return None

        bearer_token = auth_header[7:]  # Remove "Bearer " prefix
        current_time = time.time()

        try:
            # Snapshot before the storage reads that feed the caches below,
            # the token-cache read included. If a revocation lands while we
            # are reading, none of what we read gets cached — see the comment
            # on _cache_generation.
            generation_at_read = _current_cache_generation()
            token_seq_at_read = _current_token_eviction_seq()

            cached_data = _token_cache.get(bearer_token)
            if cached_data is not None and _token_cache_entry_is_fresh(
                cached_data, self.config, current_time
            ):
                _cache_stats["token_hits"] += 1
                actor_id = cached_data["actor_id"]
                client_id = cached_data["client_id"]
                token_data = cached_data["token_data"]

                # A cached token never creates an actor.
                actor_interface = self._get_or_create_actor(
                    actor_id, token_data, create=False
                )
                if actor_interface is not None:
                    # Trust from cache or lookup, keyed per (actor, client)
                    # pair so one client's trust can never serve another
                    # client on the same actor. A hit may carry trust=None
                    # (cached negative), which must still yield an empty
                    # peer_id below.
                    trust_key = _trust_cache_key(actor_id, client_id)
                    trust_hit, trust_relationship = _trust_cache_get(
                        trust_key, self.config
                    )
                    if trust_hit:
                        _cache_stats["trust_hits"] += 1
                    else:
                        _cache_stats["trust_misses"] += 1
                        trust_relationship = self._lookup_mcp_trust_relationship(
                            actor_interface, client_id, token_data
                        )
                        with _cache_generation_lock:
                            if _cache_fill_still_valid(generation_at_read):
                                _trust_cache_put(
                                    trust_key, trust_relationship, self.config
                                )
                    self._check_trust_client_invariant(
                        actor_id, client_id, trust_relationship
                    )

                    # Log cache performance periodically
                    total_requests = sum(_cache_stats.values())
                    if total_requests > 0 and total_requests % 10 == 0:
                        logger.debug(
                            f"MCP cache stats - Token hits: {_cache_stats['token_hits']}, Trust hits: {_cache_stats['trust_hits']}"
                        )

                    self._set_mcp_runtime_context(
                        actor_interface,
                        actor_id,
                        client_id,
                        token_data,
                        trust_relationship,
                    )
                    return actor_interface

                # The row is gone (deleted elsewhere, or never created): drop
                # this token's entry and validate against storage. The drop
                # records an eviction of this token, which would refuse this
                # request's own fill below, so snapshot again after it.
                logger.debug(
                    f"Cached MCP token for actor {actor_id} has no actor row; "
                    "validating it again"
                )
                self.clear_token_from_cache(bearer_token, actor_wide=False)
                token_seq_at_read = _current_token_eviction_seq()
            else:
                _cache_stats["token_misses"] += 1

            from ..oauth2_server.oauth2_server import get_actingweb_oauth2_server

            oauth2_server = get_actingweb_oauth2_server(self.config)

            # Validate ActingWeb token (not Google token)
            token_validation = oauth2_server.validate_mcp_token(bearer_token)
            if not token_validation:
                logger.debug("ActingWeb token validation failed")
                return None

            actor_id, client_id, token_data = token_validation

            # Get or create actor (the bridge create runs only here)
            actor_interface = self._get_or_create_actor(actor_id, token_data)
            if not actor_interface:
                return None

            # Cache the token validation result, now that it has an actor
            with _cache_generation_lock:
                if _cache_fill_still_valid(
                    generation_at_read
                ) and _token_fill_still_valid(bearer_token, token_seq_at_read):
                    _token_cache[bearer_token] = {
                        "actor_id": actor_id,
                        "client_id": client_id,
                        "token_data": token_data,
                        "cached_at": current_time,
                        "config": self.config,
                    }

            # Lookup and cache trust relationship per (actor, client) pair
            trust_relationship = self._lookup_mcp_trust_relationship(
                actor_interface, client_id, token_data
            )
            with _cache_generation_lock:
                if _cache_fill_still_valid(generation_at_read):
                    _trust_cache_put(
                        _trust_cache_key(actor_id, client_id),
                        trust_relationship,
                        self.config,
                    )
            self._check_trust_client_invariant(actor_id, client_id, trust_relationship)

            # Mark client as peer_approved on successful authentication (if not already)
            self._mark_client_peer_approved(
                actor_interface, client_id, trust_relationship
            )

            self._set_mcp_runtime_context(
                actor_interface, actor_id, client_id, token_data, trust_relationship
            )

            logger.debug(
                f"Successfully authenticated MCP client {client_id} -> actor {actor_id} with trust context"
            )
            return actor_interface

        except TokenStoreUnavailable:
            # A store fault is not an invalid token: the callers answer 503
            # so a consumer's guard fails closed and the client retries.
            raise
        except DbError as e:
            # Any other backend fault is the same: not an invalid token. A
            # None here would answer 401 with WWW-Authenticate and send the
            # client through a fresh OAuth flow during a throttle.
            raise TokenStoreUnavailable("actor or trust read") from e
        except Exception as e:
            logger.error(f"Error during ActingWeb token authentication: {e}")
            return None

    def _set_mcp_runtime_context(
        self,
        actor_interface: ActorInterface,
        actor_id: str,
        client_id: str,
        token_data: dict[str, Any],
        trust_relationship: Any,
    ) -> None:
        """Store the MCP authentication on the request's actor, for permission
        checking and client identification."""
        runtime_context = RuntimeContext(actor_interface)
        runtime_context.set_mcp_context(
            client_id=client_id,
            trust_relationship=trust_relationship,
            peer_id=trust_relationship.peerid if trust_relationship else "",
            token_data=token_data,
            transport_session_id=self._resolve_transport_session_id(),
            client_info=self._resolve_live_client_info(actor_id),
        )

    def _race_winner(self, actor_id: str) -> Any:
        """The actor a concurrent request finished creating as ``actor_id``,
        or None: the row exists, carries its marker, is not closed and is
        not being deleted. An unmarked row is a create whose marker write
        failed and whose rollback did too; a tombstoned one is mid-deletion.
        The closed check is repeated on the row read after the tombstone, so
        a park between the two is not handed out."""
        from ..db.creator_rules import is_parked
        from ..deletion import DeletionStatus, read_tombstone

        winner = _load_actor(actor_id, self.config)  # closed: checked
        if not winner.id or winner.store is None or not winner.store.loaded:
            return None
        if is_parked(winner.creator):
            return None
        if not winner.store.auth_method:
            return None
        # Strict (the K rule): an unreadable tombstone store raises DbError,
        # answered 503, rather than counting a possibly mid-deletion row as
        # the winner.
        status, _ = read_tombstone(actor_id, self.config)
        if status == DeletionStatus.DELETED:
            return None
        # Read again after the tombstone: a begin writes its marker and then
        # parks, so a park after the tombstone read shows only here.
        fresh = _load_actor(actor_id, self.config)  # closed: checked
        if (
            not fresh.id
            or fresh.store is None
            or not fresh.store.loaded
            or is_parked(fresh.creator)
        ):
            return None
        return fresh

    def _get_or_create_actor(
        self,
        actor_id: str,
        token_data: dict[str, Any],
        create: bool = True,
    ) -> ActorInterface | None:
        """Load the request's actor; with ``create``, bridge-create it when the
        row is missing (only after the token was validated against storage).
        """
        from .. import actor as actor_module
        from ..db.creator_rules import is_parked

        core_actor = _load_actor(actor_id, self.config)  # closed: checked

        if is_parked(core_actor.creator):
            # Closed (4.2): answered as a token that is not valid, cached or
            # not, and never the bridge create below.
            logger.debug(
                f"MCP token for actor {actor_id} refused (closed: deletion begun)"
            )
            return None
        # Check the row exists in storage, not just that a store was built
        if core_actor.actor and len(core_actor.actor) > 0:
            logger.debug(f"Successfully loaded core actor {actor_id} from storage")
        elif not create:
            return None
        else:
            logger.warning(
                f"Actor {actor_id} not found in ActingWeb storage - creating actor to bridge OAuth2 authentication"
            )

            # A deleted actor is never brought back: a token cached on another
            # worker can outlive the actor by its cache TTL, and recreating
            # the id here would also clear the deletion tombstone. Only an
            # explicit Actor.create(actor_id=...) does that. An unreadable
            # tombstone store raises DbError (503).
            from ..deletion import DeletionStatus, read_tombstone

            status, _ = read_tombstone(actor_id, self.config)
            if status == DeletionStatus.DELETED:
                logger.warning(
                    f"Actor {actor_id} was deleted; not recreating it for a "
                    "bearer token that outlived it"
                )
                return None

            # Try to create the actor if it doesn't exist
            try:
                user_email = token_data.get("email") or token_data.get(
                    "user_email", f"oauth2-user-{actor_id}@unknown.domain"
                )

                new_actor = actor_module.Actor(config=self.config)  # closed: internal
                actor_url = f"{self.config.proto}{self.config.fqdn}/{actor_id}"
                try:
                    created_actor = new_actor.create(
                        url=actor_url,
                        creator=user_email,
                        passphrase="",  # OAuth2 actors don't need passphrases
                        actor_id=actor_id,
                        auth_method="oauth2_bearer",
                    )
                except CreatorTaken:  # folds DbError: _race_winner decides below
                    # with_unique_creator: the creator is held. A concurrent
                    # request for this id is the race winner below; another
                    # actor holding the address is not, and is never loaded.
                    created_actor = False

                if created_actor:
                    logger.info(
                        f"Successfully created ActingWeb actor {actor_id} for OAuth2 user {user_email}"
                    )
                    core_actor = _load_actor(actor_id, self.config)  # closed: internal
                else:
                    # A concurrent request created it first, or None.
                    core_actor = self._race_winner(actor_id)
                if core_actor is None or not core_actor.id:
                    logger.error(f"Failed to create ActingWeb actor {actor_id}")
                    return None

            except DbError:
                raise
            except Exception as e:
                logger.error(f"Error creating ActingWeb actor {actor_id}: {e}")
                return None

        registry = getattr(self.config, "service_registry", None)
        return ActorInterface(core_actor=core_actor, service_registry=registry)

    def _lookup_mcp_trust_relationship(
        self, actor: ActorInterface, client_id: str, token_data: dict[str, Any]
    ) -> Any:
        """
        Lookup trust relationship for MCP client, by exact client identity.

        This method finds the trust relationship that was created during OAuth2
        authentication, which links the MCP client to the actor with appropriate
        permissions. Resolution is authorization-boundary-exact: no substring or
        prefix matching, so a peer id from an unrelated trust cannot satisfy a
        different client's lookup.

        Args:
            actor: ActorInterface instance
            client_id: OAuth2 client ID
            token_data: Token validation data

        Returns:
            Trust relationship instance or None
        """
        try:
            from ..oauth2_server.trust_lookup import find_client_trust

            # Arm 1: exact oauth_client_id match (every row created since the
            # field was introduced). Arm 2: exact peer-id equality for legacy
            # rows without it, against the shape the client-credentials flow
            # wrote ("{source}:{normalized}:{normalized}"); never containment
            # or a bare segment compare, so a peer id crafted through the
            # ordinary /trust peer protocol cannot occupy this slot. Legacy
            # rows from the interactive-authorize flow with a real email and
            # no oauth_client_id are a known residual lockout risk,
            # documented in the migration guide.
            trust = find_client_trust(actor.trust.relationships, client_id, actor.id)
            if trust is not None:
                how = (
                    "oauth_client_id"
                    if getattr(trust, "oauth_client_id", None) == client_id
                    else "legacy peer-id"
                )
                logger.debug(f"Found MCP trust for client {client_id} ({how} match)")
                return trust

            logger.warning(
                f"No trust found for MCP client {client_id} on actor {actor.id}; "
                "requests will be denied. Likely cause: the trust row's "
                "established_via/oauth_client_id fields do not match this "
                "client (see the migration guide for how to check)."
            )
            return None

        except DbError:
            raise
        except Exception as e:
            logger.error(f"Error looking up MCP trust relationship: {e}")
            return None

    def _check_trust_client_invariant(
        self, actor_id: str, client_id: str, trust_relationship: Any
    ) -> None:
        """Log at ERROR when a resolved trust cannot be reconciled with the
        authenticated client id.

        Detection aid only — never denies. Live peer ids embed the user's
        email (``oauth2_client:<normalized_email>:<client_id>``), so only the
        peer id's prefix segment is logged, never the full peer id or any
        token data. Client ids may appear normalized inside peer ids
        (``@`` -> ``_at_``, ``.`` -> ``_dot_``, ``:`` -> ``_colon_``), so the
        reconciliation is format-aware.
        """
        if trust_relationship is None:
            return
        try:
            if getattr(trust_relationship, "oauth_client_id", None) == client_id:
                return
            peer_id = str(getattr(trust_relationship, "peerid", ""))
            normalized_client = (
                client_id.replace("@", "_at_")
                .replace(".", "_dot_")
                .replace(":", "_colon_")
            )
            if client_id in peer_id or normalized_client in peer_id:
                return
            peer_prefix = peer_id.split(":", 1)[0] if peer_id else ""
            logger.error(
                f"MCP trust/client identity mismatch: trust resolved for actor "
                f"{actor_id} cannot be reconciled with authenticated client "
                f"{client_id} (peer id prefix: '{peer_prefix}')"
            )
        except Exception:  # folds DbError: no DB access
            logger.debug("MCP trust/client invariant check failed", exc_info=True)

    def get_auth_header(self) -> str | None:
        """Get Authorization header from request."""
        if (
            hasattr(self, "request")
            and self.request
            and hasattr(self.request, "headers")
            and self.request.headers
        ):
            auth_header = self.request.headers.get(
                "Authorization"
            ) or self.request.headers.get("authorization")
            return str(auth_header) if auth_header is not None else None
        return None

    def initiate_oauth2_redirect(self) -> dict[str, Any]:
        """
        Initiate OAuth2 redirect to Google (placeholder for Phase 3).

        Returns OAuth2 authorization URL for Google that the client should redirect to.
        After user consent, Google will redirect back with authorization code.
        """
        # This will be implemented in Phase 3
        google_oauth_url = "https://accounts.google.com/o/oauth2/v2/auth"
        client_id = "your-google-client-id"  # From config
        redirect_uri = "https://your-domain.com/mcp/oauth/callback"
        scope = "openid email profile"

        auth_url = (
            f"{google_oauth_url}?"
            f"client_id={client_id}&"
            f"redirect_uri={redirect_uri}&"
            f"scope={scope}&"
            f"response_type=code&"
            f"access_type=offline"
        )

        return {
            "error": "authentication_required",
            "auth_url": auth_url,
            "message": "Please authenticate with Google to access MCP",
        }

    def _update_actor_client_info(self, actor, request_data: dict[str, Any]) -> None:
        """
        Extract and update client info from MCP request data.

        MCP clients send clientInfo with many requests, not just initialize.
        This method ensures we always have the latest client information stored.
        """
        try:
            # Check for clientInfo in request params (common in tools/call, etc.)
            client_info = None

            # Look for clientInfo in request params
            params = request_data.get("params", {})
            if isinstance(params, dict) and "clientInfo" in params:
                client_info = params["clientInfo"]

            # Look for clientInfo at top level (sometimes sent this way)
            elif "clientInfo" in request_data:
                client_info = request_data["clientInfo"]

            if client_info and isinstance(client_info, dict):
                self._update_trust_with_client_info(actor, client_info)

        except DbError:
            raise
        except Exception as e:
            logger.debug(f"Could not update client info from request: {e}")
            # Non-critical, don't raise exception

    def _update_trust_with_client_info(
        self, actor, client_info: dict[str, Any]
    ) -> None:
        """
        Update trust relationship with MCP client metadata instead of storing in actor properties.

        This replaces the old actor-level storage with proper trust relationship attributes.

        Args:
            actor: ActorInterface instance
            client_info: Client information dictionary from MCP initialize
        """
        try:
            # Try to find the current trust relationship for this actor
            runtime_context = RuntimeContext(actor)
            mcp_context = runtime_context.get_mcp_context()

            if not mcp_context or not mcp_context.peer_id:
                logger.debug(
                    "No MCP context or peer_id in runtime context, cannot update trust with client info"
                )
                return

            peer_id = mcp_context.peer_id

            # Extract client metadata from client_info. Client-supplied text:
            # sanitised before it reaches the trust row.
            incoming_name = sanitize_client_name(client_info.get("name")) or ""
            client_version = sanitize_client_name(client_info.get("version")) or None

            # Get platform info from User-Agent or client info
            client_platform = None
            if hasattr(self.request, "headers") and self.request.headers:
                client_platform = self.request.headers.get("User-Agent")
            if not client_platform and "implementation" in client_info:
                impl = client_info["implementation"]
                if isinstance(impl, dict):
                    client_platform = (
                        f"{impl.get('name', 'Unknown')} {impl.get('version', '')}"
                    )
            client_platform = sanitize_client_name(client_platform, max_len=200) or None

            # Check if client info has actually changed before updating
            trust_rel = mcp_context.trust_relationship
            existing_name = (
                getattr(trust_rel, "client_name", None) if trust_rel else None
            )
            existing_version = (
                getattr(trust_rel, "client_version", None) if trust_rel else None
            )
            existing_platform = (
                getattr(trust_rel, "client_platform", None) if trust_rel else None
            )

            # The first name an authenticated request set is kept: clients
            # sharing one registration's trust row (a connector and its CLI)
            # would otherwise rename it, and write it, on every request. The
            # placeholder and an empty name are not a first name.
            first_name = (
                existing_name
                if isinstance(existing_name, str)
                and existing_name
                and existing_name != _PLACEHOLDER_CLIENT_NAME
                else None
            )
            client_name = first_name or incoming_name or _PLACEHOLDER_CLIENT_NAME

            # Skip update if client info hasn't changed
            if (
                existing_name == client_name
                and existing_version == client_version
                and existing_platform == client_platform
            ):
                return

            # Update the trust relationship with client metadata and connection timestamp
            from datetime import datetime

            from ..trust import canonical_connection_method

            # The request's own core actor: a second load would cost a read.
            core_actor = actor.core_actor
            # Get the relationship type from the trust relationship
            relationship = getattr(
                mcp_context.trust_relationship, "relationship", "mcp_client"
            )
            established_via = getattr(
                mcp_context.trust_relationship, "established_via", "oauth2_client"
            )

            # Update last connection timestamp
            now_iso = datetime.utcnow().isoformat()

            success = core_actor.modify_trust_and_notify(
                relationship=relationship,
                peerid=peer_id,
                client_name=client_name,
                client_version=client_version,
                client_platform=client_platform,
                last_accessed=now_iso,
                last_connected_via=canonical_connection_method(established_via),
            )
            if success:
                logger.info(
                    f"Updated trust relationship {peer_id} with client info: {client_name}"
                )
            else:
                logger.warning(
                    f"Failed to update trust relationship {peer_id} with client info"
                )

        except Exception as e:  # folds DbError: non-critical metadata write
            logger.error(f"Could not update trust with client info: {e}")
            # Non-critical, don't raise exception

    def _authentication_required_response(self, request_id: Any) -> dict[str, Any]:
        """401 with the MCP ``WWW-Authenticate`` challenge (RFC 9728
        discovery pointer), for a method that needs a signed-in client."""
        base_url = f"{self.config.proto}{self.config.fqdn}"
        self.response.headers["WWW-Authenticate"] = mcp_www_authenticate(base_url)
        self.response.set_status(401, "Unauthorized")
        return self._create_jsonrpc_error(
            request_id, -32002, "Authentication required for MCP access"
        )

    def _token_store_unavailable_response(
        self, request_id: Any = None
    ) -> dict[str, Any]:
        """503 for a token-store fault during authentication.

        A 401 here would tell the client its token is invalid (it would
        re-authenticate against the same broken store) and would let a
        consumer's own guard read the fault as "not our user".
        """
        logger.warning("MCP token store unavailable during authentication")
        self.response.headers["Retry-After"] = "5"
        self.response.set_status(503, "Service Unavailable")
        return self._create_jsonrpc_error(
            request_id, -32603, "Token store temporarily unavailable; retry"
        )

    def _tool_failure_result(
        self, request_id: Any, tool_name: str, exc: Exception
    ) -> dict[str, Any]:
        """The ``tools/call`` answer for a tool hook that raised (4.0).

        A failure while the tool runs is a result with ``isError: true``,
        which the model reads; MCP keeps protocol errors for a request that
        could not be dispatched. The text is fixed by the failure's class:
        the exception's own text can name an actor and goes to the log only.
        A ``ToolError`` is the exception: its text is the author's message
        to the model. No status and no header is set, so the answer is an
        ordinary 200.

        Only the hook call ends here. A fault in authentication or in the
        permission check still answers through ``_db_fault_response``, and
        a result that cannot be formatted is the handler's own error.
        """
        from ..interface.authenticated_views import (
            PermissionError as ViewPermissionError,
        )
        from ..mcp.errors import ToolError, fault_behind, fault_log_level
        from ..single_use import StoreFault

        # Exception text is logged as its repr: it can carry a caller's
        # argument, and a newline in it must not start a log line.
        fault = classify_fault(exc)
        if isinstance(exc, ToolError):
            text = str(exc) or TOOL_FAILURE_TEXT
            # An author who caught a store fault and says what was done (the
            # guide's advice) must not hide the outage from the one alarm a
            # 200 leaves. The line starts as an unwrapped fault's does, so
            # one alert pattern matches both.
            behind = fault_behind(exc)
            if behind is not None:
                logger.log(
                    fault_log_level(behind),
                    f"Tool '{tool_name}' failed with a store fault "
                    f"({behind.kind}): {str(behind.error)!r}; the tool "
                    f"reported {text!r}",
                )
            else:
                logger.info(f"Tool '{tool_name}' reported an error: {text!r}")
        elif fault is not None:
            text = TOOL_FAULT_TEXTS[fault.kind]
            cause = fault.error.__cause__
            detail = f"{type(cause).__name__}: {str(cause)!r}" if cause else "no cause"
            # A wait for a deletion and a creator conflict are answers, not
            # outages: the integrations log them below ERROR too.
            logger.log(
                fault_log_level(fault),
                f"Tool '{tool_name}' failed with a store fault "
                f"({fault.kind}): {str(fault.error)!r} ({detail})",
            )
        elif isinstance(exc, (TokenStoreUnavailable, StoreFault)):
            # Store faults that are not a DbError: the token store, and a
            # single-use consume that could not be confirmed.
            text = TOOL_FAULT_TEXTS[FaultClass.RETRYABLE]
            logger.error(
                f"Tool '{tool_name}' failed with a store fault "
                f"({type(exc).__name__}): {str(exc)!r}"
            )
        elif isinstance(exc, ViewPermissionError):
            # A refusal by an authenticated view, which a caller can trigger
            # at will: no ERROR and no traceback per call. Not the builtin
            # of the same name, which is an operating-system failure.
            text = TOOL_FAILURE_TEXT
            logger.warning(
                f"Tool '{tool_name}' failed: {type(exc).__name__}: {str(exc)!r}"
            )
        else:
            text = TOOL_FAILURE_TEXT
            logger.error(
                f"Tool '{tool_name}' failed: {type(exc).__name__}: {str(exc)!r}",
                exc_info=True,
            )
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {"content": [{"type": "text", "text": text}], "isError": True},
        }

    def _failure_response(
        self, request_id: Any, label: str, exc: Exception, *, what: str = ""
    ) -> dict[str, Any]:
        """A JSON-RPC error for an exception outside a tool call (4.0).

        ``prompts/get`` and ``resources/read`` have no ``isError`` result, so
        a hook that raises there stays a protocol error. Its message is the
        fixed ``label``: the exception's own text goes to the log only,
        with ``what`` failed (the prompt or the resource). A hook that
        wrapped a store fault (``raise ... from e``) gets the fault's answer.
        """
        fault = find_db_error(exc)
        if fault is not None:
            return self._db_fault_response(request_id, fault)
        subject = f" ({what})" if what else ""
        logger.error(
            f"{label}{subject}: {type(exc).__name__}: {str(exc)!r}", exc_info=True
        )
        return self._create_jsonrpc_error(request_id, -32603, label)

    def _db_fault_response(self, request_id: Any, exc: DbError) -> dict[str, Any]:
        """A JSON-RPC error for a database fault in a method.

        The status and headers come from the shared mapping (``_errors``):
        503 with ``Retry-After`` for a transient fault, 500 for one a retry
        cannot fix. The body carries fixed text, never the fault's, which can
        name an actor.
        """
        from ..interface.integrations._errors import (
            db_error_answer,
            log_db_error,
            reason_phrase,
        )

        status, headers, body = db_error_answer(exc)
        log_db_error(exc)
        for key, value in headers.items():
            self.response.headers[key] = value
        self.response.set_status(status, reason_phrase(status))
        return self._create_jsonrpc_error(request_id, -32603, body["message"])

    def _store_mcp_client_info_temporarily(self, client_info: dict[str, Any]) -> None:
        """Cache an unauthenticated ``initialize``'s clientInfo for this session.

        Only under the client's ``Mcp-Session-Id``: without one there is no
        key that belongs to this client alone, and nothing is cached.
        """
        session_key = self._get_session_key()
        if session_key:
            self._cache_client_info(session_key, client_info)

    @staticmethod
    def _cache_client_info(
        key: str, client_info: dict[str, Any], owner: str | None = None
    ) -> None:
        """Insert into the bounded, age-pruned client-info cache.

        ``owner`` is the actor of an authenticated ``initialize``. A fresh
        owned entry is replaced only by a write from the same owner: neither
        an unauthenticated ``initialize`` nor another actor's authenticated
        one naming that session can overwrite what its owner recorded.
        """
        global _mcp_client_info_cache

        current_time = time.time()
        with _mcp_client_info_lock:
            existing = _mcp_client_info_cache.get(key)
            if (
                existing is not None
                and existing.get("owner")
                and existing.get("owner") != owner
                and current_time - existing["timestamp"] < 600
            ):
                return
            _mcp_client_info_cache.pop(key, None)
            _mcp_client_info_cache[key] = {
                "client_info": client_info,
                "timestamp": current_time,
                "owner": owner,
            }

            # Clean up old entries (older than 10 minutes), then bound the
            # size; dict order is insertion order, so the first keys are the
            # oldest.
            expired_keys = [
                k
                for k, data in _mcp_client_info_cache.items()
                if current_time - data["timestamp"] > 600
            ]
            for k in expired_keys:
                del _mcp_client_info_cache[k]
            while len(_mcp_client_info_cache) > MCP_CLIENT_INFO_CACHE_MAX:
                del _mcp_client_info_cache[next(iter(_mcp_client_info_cache))]

    def _get_session_key(self) -> str | None:
        """Cache key for this MCP connection's clientInfo, or None.

        ``mcp-session:<Mcp-Session-Id>`` when the client sends the MCP
        HTTP-streamable session header, which is per connection and distinct
        across concurrent sessions sharing one credential. None otherwise.

        There is deliberately no fallback. The old one,
        ``remote_addr + hash(User-Agent[:50])``, was shared by every client
        with the same User-Agent prefix (nothing sets ``remote_addr``), so an
        unauthenticated ``initialize`` could supply another user's client
        name. An authenticated request without the header is keyed by its
        token instead (:meth:`_token_client_info_key`).
        """
        session_id = self._resolve_transport_session_id()
        if session_id:
            return f"mcp-session:{session_id}"
        return None

    def _token_client_info_key(self) -> str | None:
        """Cache key derived from this request's bearer token, or None."""
        auth_header = self.get_auth_header()
        if not auth_header or not auth_header.startswith("Bearer "):
            return None
        digest = hashlib.sha256(auth_header[7:].encode("utf-8")).hexdigest()
        return f"token:{digest[:32]}"

    @staticmethod
    def _claim_client_info(key: str, actor_id: str) -> dict[str, Any] | None:
        """A session entry for an authenticated request of ``actor_id``.

        See :meth:`_resolve_live_client_info`: owned by this actor, or
        unowned and claimed now; its age is reset. None when absent, expired
        or owned by another actor.
        """
        with _mcp_client_info_lock:
            data = _mcp_client_info_cache.get(key)
            if data is None:
                return None
            now = time.time()
            if now - data["timestamp"] >= 600:
                _mcp_client_info_cache.pop(key, None)
                return None
            owner = data.get("owner")
            if owner is not None and owner != actor_id:
                return None
            data["owner"] = actor_id
            data["timestamp"] = now
            # Move it to the newest end: the size bound evicts in insertion
            # order, and an entry in use must not be the first to go.
            _mcp_client_info_cache.pop(key)
            _mcp_client_info_cache[key] = data
            return data["client_info"]

    @classmethod
    def get_stored_client_info(cls, session_key: str) -> dict[str, Any] | None:
        """Retrieve stored client info for a session key."""
        global _mcp_client_info_cache
        with _mcp_client_info_lock:
            data = _mcp_client_info_cache.get(session_key)
            if data is None:
                return None
            if time.time() - data["timestamp"] < 600:  # 10 minutes
                return data["client_info"]
            _mcp_client_info_cache.pop(session_key, None)
        return None

    @classmethod
    def clear_token_from_cache(cls, token: str, actor_wide: bool = True) -> bool:
        """
        Clear a specific token from the MCP authentication cache.

        This should be called during logout to ensure revoked tokens are immediately
        invalidated in the cache, preventing authentication via cached token data.

        Args:
            token: The token to remove from cache
            actor_wide: When True (revocation, logout), also evict every
                token and trust entry of the owning actor. Refresh-token
                rotation passes False: the actor's authorization did not
                change, only one access token was replaced, and evicting the
                actor would make every hourly refresh a cold path for every
                client on it.

        Returns:
            True if token was found and removed, False if not found in cache
        """
        global _token_cache, _trust_cache

        token_found = False

        if not actor_wide:
            # Under the fills' lock, as evict_mcp_caches_for_actor() is.
            with _cache_generation_lock:
                token_found = _token_cache.pop(token, None) is not None
                # An in-flight authentication must not re-cache what it read
                # just before the delete; only a fill of this token is refused.
                _record_token_eviction(token)
            return token_found

        # Remove token from cache
        with _cache_generation_lock:
            return cls._clear_token_actor_wide(token)

    @classmethod
    def _clear_token_actor_wide(cls, token: str) -> bool:
        """The actor-wide half of :meth:`clear_token_from_cache`, run under
        the cache lock."""
        token_found = False
        if token in _token_cache:
            # Get actor_id before removing token data to clean associated caches
            cached_data = _token_cache[token]
            actor_id = cached_data.get("actor_id")

            del _token_cache[token]
            token_found = True

            # Also clear the actor's other tokens and its trust entries to
            # force re-authentication. Actor-wide by design: a revocation
            # covers every client on the actor. Delegated rather than
            # repeated, so the two cannot drift.
            if actor_id:
                evict_mcp_caches_for_actor(actor_id)
        else:
            # Nothing cached under this token, but a revocation still happened;
            # bump so an in-flight authentication cannot cache what it read
            # just before it.
            _bump_cache_generation()

        return token_found

    def _mark_client_peer_approved(
        self, actor_interface, client_id: str, trust_relationship
    ) -> None:
        """
        Mark OAuth2 client as peer_approved on successful authentication.

        This sets peer_approved=True for OAuth2 clients that have successfully
        authenticated with correct credentials, completing the bilateral trust.

        Args:
            actor_interface: ActorInterface instance
            client_id: OAuth2 client ID that authenticated successfully
            trust_relationship: Found trust relationship (may be None)
        """
        try:
            if not trust_relationship:
                logger.debug(
                    f"No trust relationship found to mark as peer_approved for client {client_id}"
                )
                return

            # Check if this is an OAuth2 client trust that needs peer approval
            peer_id = getattr(trust_relationship, "peerid", "")
            established_via = getattr(trust_relationship, "established_via", "")

            logger.debug(
                f"Checking peer approval for client {client_id}: peer_id={peer_id}, established_via={established_via}"
            )

            if established_via != "oauth2_client":
                # Not an OAuth2 client trust - no need to update peer_approved
                logger.debug(
                    f"Trust relationship established_via='{established_via}' is not 'oauth2_client', skipping peer approval"
                )
                return

            # Check current peer_approved status
            current_peer_approved = getattr(trust_relationship, "peer_approved", False)
            logger.debug(
                f"Current peer_approved status for client {client_id}: {current_peer_approved}"
            )

            if current_peer_approved:
                # Already marked as peer_approved
                logger.debug(f"OAuth2 client {client_id} already peer_approved")
                return

            # Mark as peer_approved since authentication was successful, on
            # the request's own core actor (a second load would cost a read).
            core_actor = actor_interface.core_actor
            success = core_actor.modify_trust_and_notify(
                peerid=peer_id,
                relationship=getattr(trust_relationship, "relationship", "mcp_client"),
                peer_approved=True,
            )
            if success:
                logger.info(
                    f"Marked OAuth2 client {client_id} as peer_approved after successful authentication"
                )
            else:
                logger.warning(
                    f"Failed to mark OAuth2 client {client_id} as peer_approved"
                )

        except Exception as e:  # folds DbError: non-critical; next auth retries
            logger.error(f"Error marking client {client_id} as peer_approved: {e}")
            # Non-critical - client can still access with existing permissions

    def error_response(self, status_code: int, message: str) -> dict[str, Any]:
        """Create an error response."""
        if status_code == 401:
            # Add WWW-Authenticate header for ActingWeb OAuth2 server
            try:
                base_url = f"{self.config.proto}{self.config.fqdn}"
                www_auth = mcp_www_authenticate(base_url)
                if hasattr(self, "response") and self.response:
                    self.response.headers["WWW-Authenticate"] = www_auth
            except Exception as e:  # folds DbError: no DB access
                logger.error(f"Error adding WWW-Authenticate header: {e}")
                if hasattr(self, "response") and self.response:
                    self.response.headers["WWW-Authenticate"] = (
                        'Bearer realm="ActingWeb MCP", error="invalid_token"'
                    )

        return {"error": True, "status_code": status_code, "message": message}
