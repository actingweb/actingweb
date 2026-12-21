=======================================
ActingWeb Caching Implementation Guide
=======================================

Overview
========

**Audience**: contributors extending ActingWeb's internal caching, not
application developers. The module-level structures shown below
(``_token_cache``, ``_trust_cache``) are library internals
in ``actingweb/handlers/mcp.py``, not a public API — an application built on
``pip install actingweb`` cannot import or configure them.

This document provides guidance for implementing caching in ActingWeb
endpoints. It is based on the MCP endpoint, which caches what authentication
resolves (the validated token and the client's trust relationship) and
nothing of the actor: since 4.0 every MCP request loads its own actor (one
strongly consistent row read), because a shared actor object carried stale
state between requests (its row, ``_internal``, properties and subscription
list). Cache what a request *resolves*, never an object a request mutates
or reads state through.

Cache Architecture
===================

Core Components
----------------

.. code-block:: python

    # Global cache structure (as implemented in handlers/mcp.py)
    _token_cache: dict[str, dict[str, Any]] = {}  # token -> validation data
    _trust_cache: dict[tuple[str, str], dict[str, Any]] = {}  # (actor_id, client_id)
    _cache_ttl = 300  # 5 minutes
    _TRUST_CACHE_TTL = _cache_ttl  # a resolved trust
    _TRUST_CACHE_NEGATIVE_TTL = 10.0  # a cached "no trust"

    # Trust cache entry structure
    cache_entry = {
        'trust': trust_relationship_or_none,
        'cached_at': time.time(),
        'config': config,  # the application that filled it
    }

Every entry records the ``Config`` of the application that filled it, and an
entry another application filled is a miss: the caches are module globals,
and two applications in one process may hold the same actor id.

The caches are internal to the MCP handler, not an extension point. An entry
of the token cache is honoured only when its ``"config"`` is the handler's
own ``Config`` object (an identity test) and it is younger than
``_cache_ttl``, and no actor is cached (4.0). Code in front of ``/mcp`` that
needs to know whether a token is valid calls the token manager,
``get_actingweb_token_manager(config).validate_access_token(token)`` from
``actingweb.oauth2_server.token_manager``, not the cache; it returns
``(actor_id, client_id, token_data)`` or ``None``, and raises
``TokenStoreUnavailable`` when the token store cannot be read.

Code that needs to know whether the library will answer a token from this
cache, without reading the dict, calls ``actingweb.mcp.is_token_cached(token,
config)``. It is advisory. True means this process holds a fresh entry: the
handler will start from it and not read the token store, unless the actor
row turns out to be gone, in which case it drops the entry and validates the
token against the store after all. It still loads the actor and its trust,
and a token revoked in another process stays cached here until its entry
expires. False means "not cached in this process", which is every token on a
fresh worker or a cold function instance, never "invalid"; let the request
through and the handler validates it, once. The query reads no store and
changes no entry. ``actingweb.mcp.cached_token_actor_id(token, config)``
answers by the same rule which actor the entry belongs to (or ``None``), for
a guard that must check the account, a suspension say, when the token store
says "invalid" or cannot be read and the handler would still serve the token
from its cache. A closed account (4.2, a deferred deletion begun) is
refused after the actor loads, so a cached token of it is answered 403; the
helpers still report it cached, as they do not read the actor row: check
``ActorInterface.closed`` or the deletion record when the guard must know.

Cache Key Strategy
-------------------

Use composite keys whenever the cached value depends on more than one
identity. The key must match the cardinality of the data being cached: the
MCP trust cache stores one trust relationship per (actor, client) pair, so
its key is that tuple — an actor-only key would let one client's trust
serve another client on the same actor (this was a real authorization
bypass, fixed in v3.13.0rc3).

.. code-block:: python

    # Token cache: the token itself (opaque, unique per client)
    token_key = token

    # Trust cache: (actor_id, client_id) tuple — one trust row per client.
    # Tuples avoid delimiter-escaping problems that f"{a}:{b}" string keys have.
    trust_key = (actor_id, client_id)

Implementation Pattern
=======================

1. Cache-Enabled Authentication
--------------------------------

.. code-block:: python

    def authenticate(self) -> Any:
        """Cache what validation resolved, never the actor (4.0)."""
        token = self.extract_token()
        if not token:
            return None

        generation = _current_cache_generation()  # before any storage read
        entry = _token_cache.get(token)
        if (
            entry is not None
            and time.time() - entry["cached_at"] < _cache_ttl
            and entry["config"] is self.config  # this application's entry
        ):
            actor = load_actor(entry["actor_id"])  # one row read per request
            if actor is not None:
                return actor
            _token_cache.pop(token, None)  # the actor is gone: validate again

        validated = self.validate_token_in_storage(token)
        if not validated:
            return None
        actor = load_actor(validated.actor_id)
        if actor is None:
            return None

        # Only what validation resolved, and only if no revocation landed
        # while it was being read (check and write under the eviction's lock).
        with _cache_generation_lock:
            if _cache_fill_still_valid(generation):
                _token_cache[token] = {
                    "actor_id": validated.actor_id,
                    "client_id": validated.client_id,
                    "cached_at": time.time(),
                    "config": self.config,
                }
        return actor

2. Cached Database Queries
----------------------------

.. code-block:: python

    def get_trust_relationships_cached(self, actor_id: str) -> List[Dict[str, Any]]:
        """Cache trust relationships for faster repeated access"""

        cache_key = f"{actor_id}:trust_relationships"

        # Check cache first
        if cache_key in _trust_cache:
            entry = _trust_cache[cache_key]
            if time.time() - entry['timestamp'] < entry['ttl']:
                return entry['data']
            else:
                del _trust_cache[cache_key]

        # Cache miss - query database
        trust_list = self.actor.trust.get()
        relationships = []
        for trust in trust_list:
            relationships.append({
                'peer': trust['peer'],
                'type': trust.get('type', 'friend'),
                'relationship': trust.get('relationship', 'friend'),
                'established_via': trust.get('established_via'),
            })

        # Cache the results
        _trust_cache[cache_key] = {
            'data': relationships,
            'timestamp': time.time(),
            'ttl': _cache_ttl
        }

        return relationships

3. Cache Invalidation
------------------------

Invalidate actor-wide by scanning for every key whose actor component
matches. Always iterate a **snapshot** of the keys (``cache.copy()``): module
caches are mutated from concurrent worker threads, and scanning the live
dict while another thread inserts raises
``RuntimeError: dictionary changed size during iteration``. Use
``pop(key, None)`` rather than ``del`` so a concurrent delete cannot raise.

A fill that read storage before a revocation must not write after it: take
a generation snapshot before the read, and check it and write under the
same lock the eviction holds while it pops and bumps the generation
(``_cache_generation_lock`` in ``handlers/mcp.py``).

.. code-block:: python

    def _evict_trust_entries_for_actor(actor_id: str) -> None:
        """Remove every (actor_id, client_id) trust entry for the actor."""
        for key in [k for k in list(_trust_cache) if k[0] == actor_id]:
            _trust_cache.pop(key, None)

    def evict_mcp_caches_for_actor(actor_id: str) -> int:
        """Drop every token and trust entry of the actor (one revocation
        covers every client of the actor)."""
        with _cache_generation_lock:
            ...  # pop the actor's tokens and trust entries
            _bump_cache_generation()

Endpoints to Optimize
======================

High Priority (Frequent Access)
---------------------------------

1. **OAuth2 Endpoints** (``oauth2_endpoints.py``)

   - ``/oauth/authorize`` - Cache authorization checks
   - ``/oauth/token`` - Cache token validation
   - ``/oauth/userinfo`` - Cache user profile data

2. **Properties Handler** (``properties.py``)

   - ``GET /{actor}/properties`` - Cache property lists
   - ``GET /{actor}/properties/{prop}`` - Cache individual properties

3. **Trust Handler** (``trust.py``)

   - ``GET /{actor}/trust`` - Cache trust relationship lists
   - Trust validation during requests

4. **Base Handler Authentication** (``base_handler.py``)

   - Token validation (not the actor itself: an actor object is built
     per request)
   - Permission checks

Medium Priority
------------------

1. **Subscriptions Handler** (``subscriptions.py``)

   - Subscription list retrieval
   - Event routing decisions

2. **Methods Handler** (``methods.py``)

   - Available methods discovery
   - Method permission checks

3. **Actions Handler** (``actions.py``)

   - Action permission validation
   - Action metadata retrieval

Cache Configuration
======================

TTL Guidelines
-----------------

.. code-block:: python

    # Authentication and tokens (short TTL for security)
    AUTH_CACHE_TTL = 300  # 5 minutes

    # Properties (longer TTL, less frequent changes)
    PROPERTY_CACHE_TTL = 1800  # 30 minutes

    # Trust relationships (medium TTL)
    TRUST_CACHE_TTL = 600  # 10 minutes

    # Static data (longest TTL)
    METADATA_CACHE_TTL = 3600  # 1 hour

Memory Management
--------------------

.. code-block:: python

    def cleanup_expired_cache() -> None:
        """Periodic cleanup of expired cache entries"""
        current_time = time.time()

        # Clean token cache
        expired_keys = [
            k for k, v in _token_cache.items()
            if current_time - v['timestamp'] > v['ttl']
        ]
        for key in expired_keys:
            del _token_cache[key]

        # Repeat for other caches...

    # Call periodically or implement LRU eviction
    def setup_cache_cleanup():
        import threading
        import time

        def cleanup_worker():
            while True:
                time.sleep(60)  # Clean every minute
                cleanup_expired_cache()

        cleanup_thread = threading.Thread(target=cleanup_worker, daemon=True)
        cleanup_thread.start()

Performance Monitoring
=========================

Cache Hit Rate Tracking
--------------------------

.. code-block:: python

    _cache_stats = {
        'token_hits': 0,
        'token_misses': 0,
        'trust_hits': 0,
        'trust_misses': 0,
    }

    def record_cache_hit(cache_type: str):
        _cache_stats[f'{cache_type}_hits'] += 1

    def record_cache_miss(cache_type: str):
        _cache_stats[f'{cache_type}_misses'] += 1

    def get_cache_hit_rate(cache_type: str) -> float:
        hits = _cache_stats.get(f'{cache_type}_hits', 0)
        misses = _cache_stats.get(f'{cache_type}_misses', 0)
        total = hits + misses
        return (hits / total * 100) if total > 0 else 0

Performance Logging
-----------------------

.. code-block:: python

    def log_cache_performance(endpoint: str, duration: float, cache_hit: bool):
        """Log performance metrics for monitoring"""
        status = "HIT" if cache_hit else "MISS"
        logging.info(f"CACHE {status} {endpoint}: {duration:.1f}ms")

        # Optional: Send to metrics system
        if hasattr(self, 'metrics_client'):
            self.metrics_client.timing(f'cache.{endpoint}.duration', duration)
            self.metrics_client.incr(f'cache.{endpoint}.{status.lower()}')

Security Considerations
==========================

Token Security
-----------------

.. code-block:: python

    def secure_token_key(token: str, actor_id: str) -> str:
        """Create secure cache key without storing full token"""
        # Use first 16 chars of SHA256 hash for security
        token_hash = hashlib.sha256(token.encode()).hexdigest()[:16]
        return f"{token_hash}:{actor_id}"

Cache Data Sanitization
--------------------------

.. code-block:: python

    def sanitize_for_cache(data: Dict[str, Any]) -> Dict[str, Any]:
        """Remove sensitive data before caching"""
        sensitive_fields = ['password', 'secret', 'private_key', 'token']

        sanitized = {}
        for key, value in data.items():
            if key.lower() not in sensitive_fields:
                sanitized[key] = value

        return sanitized

Testing Cache Implementation
===============================

Unit Tests
-------------

.. code-block:: python

    def test_cache_hit_performance():
        """Test that cache hits are significantly faster"""

        # First call (cache miss)
        start = time.time()
        result1 = handler.get_data_cached()
        miss_duration = time.time() - start

        # Second call (cache hit)
        start = time.time()
        result2 = handler.get_data_cached()
        hit_duration = time.time() - start

        # Cache hit should be at least 10x faster
        assert hit_duration < miss_duration / 10
        assert result1 == result2

    def test_cache_expiration():
        """Test that cache entries expire correctly"""

        # Set short TTL for test
        handler._cache_ttl = 1

        result1 = handler.get_data_cached()
        time.sleep(2)  # Wait for expiration
        result2 = handler.get_data_cached()

        # Should have made fresh database call
        assert handler.db_call_count == 2

Load Testing
---------------

.. code-block:: python

    def benchmark_endpoint_performance():
        """Benchmark cached vs uncached performance"""

        import concurrent.futures
        import statistics

        def make_request():
            start = time.time()
            response = client.get("/endpoint")
            return time.time() - start

        # Test with cache
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
            cached_times = list(executor.map(lambda x: make_request(), range(100)))

        # Clear cache and test without
        handler.clear_cache()
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
            uncached_times = list(executor.map(lambda x: make_request(), range(100)))

        print(f"Cached median: {statistics.median(cached_times):.3f}s")
        print(f"Uncached median: {statistics.median(uncached_times):.3f}s")
        print(f"Improvement: {statistics.median(uncached_times) / statistics.median(cached_times):.1f}x")

Implementation Checklist
===========================

When adding caching to an endpoint:

- Identify cacheable data and access patterns
- Choose appropriate cache keys and TTL values
- Implement cache-enabled methods with fallback
- Add cache invalidation logic for data mutations
- Include performance logging and hit rate tracking
- Add unit tests for cache behavior
- Document cache behavior and maintenance requirements
- Consider memory usage and implement cleanup
- Validate security implications of cached data
- Monitor performance improvements in production

Common Pitfalls
===================

1. **Caching Mutable Data**: Don't cache references to mutable objects
2. **Missing Invalidation**: Always invalidate cache when underlying data changes
3. **Security Leaks**: Never cache sensitive data like passwords or tokens
4. **Memory Leaks**: Implement proper cache cleanup and size limits
5. **Cache Stampede**: Use cache warming or locking for expensive operations
6. **Stale Data**: Choose appropriate TTL values for data freshness requirements
7. **Key Collisions**: Use sufficiently unique cache keys with proper prefixing

Future Enhancements
=======================

1. **Distributed Caching**: Consider Redis for multi-instance deployments
2. **Cache Warming**: Pre-populate cache with frequently accessed data
3. **Intelligent Prefetching**: Predict and cache likely-needed data
4. **Cache Partitioning**: Separate caches by data type and access patterns
5. **Metrics Integration**: Send cache metrics to monitoring systems
6. **Configuration Management**: Make cache settings configurable per environment
