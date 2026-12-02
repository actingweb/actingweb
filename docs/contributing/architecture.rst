======================
Codebase Architecture
======================

**Audience**: Contributors who want to understand the ActingWeb codebase structure.

This document provides an overview of the ActingWeb codebase architecture and module responsibilities.

Directory Structure
===================

.. code-block::

    actingweb/
    ├── __init__.py              # Package initialization
    ├── actor.py                 # Core Actor class
    ├── config.py                # Configuration management
    ├── property.py              # Property storage
    ├── trust.py                 # Trust relationships
    ├── subscription.py          # Event subscriptions
    ├── oauth.py                 # Legacy OAuth
    ├── oauth2.py                # OAuth2 implementation
    ├── aw_proxy.py              # Peer HTTP communication
    ├── aw_web_obj.py            # Web request/response abstraction
    ├── on_aw.py                 # Base hook class
    │
    ├── handlers/                # HTTP request handlers
    │   ├── base_handler.py      # Common handler functionality
    │   ├── properties.py        # Property endpoints
    │   ├── trust.py             # Trust endpoints
    │   ├── subscription.py      # Subscription endpoints
    │   ├── callbacks.py         # Callback endpoints
    │   ├── methods.py           # Method endpoints
    │   ├── actions.py           # Action endpoints
    │   ├── factory.py           # Actor creation
    │   ├── oauth.py             # OAuth endpoints
    │   ├── oauth2_callback.py   # OAuth2 callback
    │   ├── meta.py              # Actor metadata
    │   ├── www.py               # Web UI
    │   └── devtest.py           # Development/testing
    │
    ├── interface/               # Modern developer API
    │   ├── app.py               # ActingWebApp fluent API
    │   ├── actor_interface.py   # ActorInterface wrapper
    │   ├── property_store.py    # PropertyStore dict-like API
    │   ├── trust_manager.py     # TrustManager API
    │   ├── subscription_manager.py  # SubscriptionManager API
    │   ├── hook_registry.py     # Hook registration
    │   ├── authenticated_views.py   # Permission-enforced access
    │   └── integrations/        # Framework integrations
    │       ├── base_integration.py  # Shared integration logic
    │       ├── flask_integration.py # Flask support
    │       └── fastapi_integration.py # FastAPI support
    │
    └── db/                      # Database abstraction layer
        ├── __init__.py          # Config-aware DB accessors
        ├── protocols.py         # Database interface protocols
        ├── dynamodb/            # DynamoDB backend
        │   ├── actor.py         # Actor storage
        │   ├── property.py      # Property storage
        │   ├── trust.py         # Trust storage
        │   └── subscription.py  # Subscription storage
        └── postgresql/          # PostgreSQL backend
            ├── actor.py         # Actor storage
            ├── property.py      # Property storage
            ├── trust.py         # Trust storage
            └── subscription.py  # Subscription storage

Core Classes
============

Actor
-----

**File**: ``actingweb/actor.py``

The central class representing a user's instance. Responsibilities:

- Actor lifecycle (creation, deletion)
- Property storage access
- Trust relationship management
- Subscription management
- Peer communication

.. code-block:: python

    # Simplified sketch -- not the real Actor signatures. See
    # actingweb/actor.py and docs/sdk/developer-api.rst for the real API.
    class Actor:
        id: str              # Unique actor ID
        config: Config       # Configuration
        property: Property   # Property storage

        def get_properties(self) -> Dict
        def set_property(self, name: str, value: Any)
        def get_trust_relationships(self) -> List[Dict]
        def create_trust(self, ...) -> Dict
        # ... async variants for peer communication

Config
------

**File**: ``actingweb/config.py``

Application-wide configuration. Responsibilities:

- Database configuration
- Authentication settings
- Feature toggles
- Actor type definitions

Property
--------

**File**: ``actingweb/property.py``

Low-level property storage. Responsibilities:

- CRUD operations on properties
- JSON serialization
- Database abstraction

Trust
-----

**File**: ``actingweb/trust.py``

Trust relationship storage. Responsibilities:

- Trust CRUD operations
- Permission storage
- Relationship type management

Subscription
------------

**File**: ``actingweb/subscription.py``

Event subscription storage. Responsibilities:

- Subscription CRUD
- Diff management
- Callback tracking

Developer API Layer
===================

The ``interface/`` module provides the modern developer API:

ActingWebApp
------------

**File**: ``actingweb/interface/app.py``

Fluent configuration API. Responsibilities:

- Application configuration
- Framework integration
- Hook registration
- Trust type definitions

ActorInterface
--------------

**File**: ``actingweb/interface/actor_interface.py``

High-level actor wrapper. Responsibilities:

- Clean API for actor operations
- Access to PropertyStore, TrustManager, SubscriptionManager
- Authenticated view creation

PropertyStore
-------------

**File**: ``actingweb/interface/property_store.py``

Dictionary-like property access. Responsibilities:

- Pythonic property access (``actor.properties["key"]``)
- Automatic JSON serialization
- Change notification (register_diffs)
- Hook execution

TrustManager
------------

**File**: ``actingweb/interface/trust_manager.py``

Trust relationship operations. Responsibilities:

- Trust CRUD with lifecycle hooks
- Permission checking
- Async peer communication

SubscriptionManager
-------------------

**File**: ``actingweb/interface/subscription_manager.py``

Subscription operations. Responsibilities:

- Subscription CRUD
- Diff management with wrapper classes
- Async peer subscription

Handler Layer
=============

Handlers process HTTP requests and delegate to the developer API:

BaseHandler
-----------

**File**: ``actingweb/handlers/base_handler.py``

Common handler functionality:

- Authentication (basic, bearer, passphrase)
- Response formatting (JSON, HTML)
- Loading the request's actor (built per request; no handler keeps one)
- Error responses

Specialized Handlers
--------------------

Each handler type has specific responsibilities:

- **PropertiesHandler**: Property CRUD, lists, metadata
- **TrustHandler**: Trust CRUD, verification protocol
- **SubscriptionHandler**: Subscription CRUD, diffs
- **CallbacksHandler**: Incoming peer callbacks
- **MethodsHandler**: Custom method hooks
- **ActionsHandler**: Custom action hooks
- **FactoryHandler**: Actor creation
- **OAuthHandler**: OAuth flow
- **OAuth2CallbackHandler**: OAuth2 callback processing

Framework Integrations
======================

BaseActingWebIntegration
------------------------

**File**: ``actingweb/interface/integrations/base_integration.py``

Shared integration logic:

- Handler class selection
- Route mapping
- OAuth discovery metadata

FlaskActingWebIntegration
-------------------------

**File**: ``actingweb/interface/integrations/flask_integration.py``

Flask-specific integration:

- Route registration
- Request/response adaptation
- Template rendering

FastAPIActingWebIntegration
---------------------------

**File**: ``actingweb/interface/integrations/fastapi_integration.py``

FastAPI-specific integration:

- Async route handlers
- Pydantic models
- OpenAPI documentation

Data Flow
=========

Request Processing
------------------

.. code-block::

    HTTP Request
        │
        ▼
    Framework (Flask/FastAPI)
        │
        ▼
    Integration (builds AWWebObj)
        │
        ▼
    Handler (processes request)
        │
        ▼
    Developer API (ActorInterface, etc.)
        │
        ▼
    Core Classes (Actor, Property, etc.)
        │
        ▼
    Database (DynamoDB)

Hook Execution
--------------

.. code-block::

    Handler receives request
        │
        ▼
    Handler calls developer API method
        │
        ▼
    Developer API executes registered hooks
        │
        ▼
    Hook function receives ActorInterface
        │
        ▼
    Hook performs business logic
        │
        ▼
    Result returned through chain

Inter-Actor Communication
-------------------------

ActingWeb enables distributed communication between actors. This section shows the
complete flow when Actor A establishes trust with Actor B, creates subscriptions,
and receives callbacks when Actor B's data changes.

**1. Trust Establishment**

.. code-block::

    Actor A                                          Actor B
    ─────────                                        ─────────
    TrustHandler.post()
      └─> TrustManager.create_relationship()
            └─> Actor.create_reciprocal_trust()
                  ├─> GET {B}/                       ← Verify peer exists
                  ├─> Create local trust (approved=True)
                  └─> POST {B}/trust/{rel}  ────────> TrustRelationshipHandler.post()
                                                        └─> create_verified_trust()
                                                              ├─> GET {A}/trust/{rel}/{B}
                                                              └─> Create local trust record

    [trust_initiated hook]                          [trust_request_received hook]

    If auto-approved:
      modify_trust_and_notify() ─────────────────────> [trust_fully_approved_remote hook]
                                                        └─> Can trigger sync_peer_async()

**2. Subscription Creation (A subscribes to B)**

.. code-block::

    Actor A                                          Actor B
    ─────────                                        ─────────
    SubscriptionRootHandler.post()
      └─> subscribe_to_peer()
            └─> create_remote_subscription()
                  └─> POST {B}/subscriptions/{A} ──> SubscriptionRelationshipHandler.post()
                        [callback=True locally]         └─> create_local_subscription()
                                                              [callback=False - sends TO A]

**3. Peer Sync (A pulls data from B after trust approval)**

.. code-block::

    Actor A                                          Actor B
    ─────────                                        ─────────
    sync_peer_async(peer_id=B)
      ├─> Optionally: refresh_peer_profile_async()
      ├─> Optionally: refresh_peer_capabilities_async()
      ├─> Optionally: fetch_peer_permissions_async() ──> GET {B}/permissions/{A}
      └─> For each subscription:
            sync_subscription_async()
              ├─> GET {B}/subscriptions/{A}/{subid}  ──> Returns diffs
              ├─> CallbackProcessor.process_callback()
              ├─> RemotePeerStore.apply_callback_data(data, subtarget=, resource=)
              ├─> PUT {B}/subscriptions/{A}/{subid}  ──> Clear processed diffs
              └─> rebuild_subscription() when a rebuild is owed and due

**4. Property Change Callback (B notifies A in real-time)**

.. code-block::

    Actor B (publisher)                              Actor A (subscriber)
    ───────────────────                              ────────────────────
    Property changed (PUT /properties/foo; the value stored after the hooks;
    a delete is the encoded "" from every writer; a nested write passes the
    parent's whole value as ``whole``; a clear registers one diff for every
    deleted name before deleting)
    or list edited (build_list_diff(): {"list", "operation", "length", ...})
      └─> previous = previous_for_resource_subscribers(...)  # read only when
      │     a resource-level subscription exists (memoised subscription list)
      └─> register_diffs(target="properties", subtarget="foo", previous=...)
            ├─> Check if subscription suspended
            ├─> Get subscriptions (callback=False - inbound)
            └─> For each subscription:
                  ├─> Shape the blob to the subscription's level
                  │     (whole target: {"foo": blob}; subtarget: blob)
                  ├─> Filter by peer permissions (a list diff as a unit)
                  ├─> add_diff() to subscription
                  └─> callback_subscription()
                        └─> POST {A}/callbacks/subscriptions/{B}/{subid}
                                                    └─> CallbacksHandler.post()
                                                          └─> CallbackProcessor.process_callback_sync()
                                                                ├─> RemotePeerStore.apply_callback_data()
                                                                │     out_of_step → ProcessResult.REBUILD
                                                                ├─> [subscription data hook]
                                                                └─> REBUILD: SubscriptionManager.rebuild_subscription()
                                                                      ├─> GET {B} subscription sequence + baseline
                                                                      ├─> RemotePeerStore.apply_resync_data()
                                                                      └─> PUT {B}/subscriptions/{A}/{subid}  (clear to sequence)

**5. Permission Change Callback (B grants/revokes permissions to A)**

.. code-block::

    Actor B                                          Actor A
    ─────────                                        ─────────
    Permission modified for A
      └─> POST {A}/callbacks/permissions/{B}  ────> CallbacksHandler.post()
                                                      ├─> detect_permission_changes()
                                                      ├─> If auto_delete_on_revocation:
                                                      │     replica_revocation.plan_cleanup()
                                                      │     (new grant, publisher's matcher)
                                                      │     → apply_revoked() → deleted_names
                                                      ├─> PeerPermissionStore.store_permissions()
                                                      └─> [permissions callback hook]

**6. Subscription Suspension & Resync**

.. code-block::

    Actor B                                          Actor A
    ─────────                                        ─────────
    subscriptions.suspend(target, subtarget)
      └─> Diffs NOT registered during suspension

    ... bulk operations ...

    subscriptions.resume(target, subtarget)
      └─> For each affected subscription:
            └─> callback_subscription_resync()
                  └─> POST resync callback ────────> CallbackProcessor._handle_resync()
                                                      └─> Clear pending, reset state
                                                      └─> RemotePeerStore.apply_resync_data()

    Actor.request_resync(target, subtarget)           (a bulk list update over 25 changes)
      └─> resync to each subscriber that may read subtarget, no suspension;
          a peer without resync support gets "clear" then "extend" per list

List storage and replicas
~~~~~~~~~~~~~~~~~~~~~~~~~

Property lists, attribute lists and replica lists share one format, held in
``actingweb/list_core.py``:

- ``ListCore`` implements the list (rank-keyed item rows, handles, spanned
  items, ``append_once()``, ``verify()``, ``compact()``) over a
  ``ListStorage`` protocol: point, range, paged range (``page()``) and
  prefix reads, conditional
  creates, compare-and-set and batch deletes, each on a main and a side
  (``$aux``) location.
- ``ListProperty`` (``property_list.py``) is ``ListCore`` over
  ``PropertyListStorage``: rows in the properties table, side rows under
  ``{actor_id}$aux``, plus the v1 dense-index format and its migration.
- ``ListAttribute`` (``attribute_list.py``) is ``ListCore`` over
  ``AttributeListStorage``: rows in an attribute bucket, side rows in
  ``{bucket}$aux``, reading the pre-4.0 attribute layout in place and
  converting it on the first change. ``AttributeListStore``
  (``attribute_list_store.py``) is the per-bucket accessor behind
  ``actor.attribute_lists(bucket)``. The backend supplies the ten
  ``ATTRIBUTE_LIST_PRIMITIVES``; every attribute write is conditioned on its
  bucket (``AttributeKeyCollision``).

The receiver (``RemotePeerStore`` in ``remote_storage.py``) stores a peer's
replica in ``remote:{peer_id}``: scalars as attributes, lists as
``ListAttribute``. ``apply_callback_data()`` binds a list diff to the key it
arrived under, applies it with the list's own operations, and reports a diff
it cannot apply (``ReplicaOutOfStep`` inside, ``ReplicaApplyResult.out_of_step``
outside). The callback handler records that on the ``ProcessedCallback``;
``CallbackProcessor`` marks the rebuild owed and answers ``REBUILD`` when the
one-a-minute interval allows (``begin_rebuild()`` reserves the attempt). The
rebuild (``SubscriptionManager.rebuild_subscription``) reads the
subscription's sequence, fetches a baseline that matches it, applies it with
``apply_resync_data()``, deletes what it no longer carries, and clears the
publisher's diffs up to the sequence. ``replica_revocation.py`` computes what
a changed grant removes from the same replica.

Key Implementation Files
------------------------

The following table maps components to their implementation files:

+---------------------------+------------------------------------------------+----------------------------------+
| Component                 | File                                           | Purpose                          |
+===========================+================================================+==================================+
| Trust handling            | ``actingweb/actor.py:922-1250``                | Trust creation/verification      |
+---------------------------+------------------------------------------------+----------------------------------+
| Trust handler             | ``actingweb/handlers/trust.py``                | HTTP endpoints                   |
+---------------------------+------------------------------------------------+----------------------------------+
| Subscription              | ``actingweb/subscription.py``                  | Subscription storage             |
+---------------------------+------------------------------------------------+----------------------------------+
| Subscription handler      | ``actingweb/handlers/subscription.py``         | HTTP endpoints                   |
+---------------------------+------------------------------------------------+----------------------------------+
| Subscription manager      | ``actingweb/interface/subscription_manager.py``| High-level API                   |
+---------------------------+------------------------------------------------+----------------------------------+
| Callback processor        | ``actingweb/callback_processor.py``            | Sequencing, gaps, resync         |
+---------------------------+------------------------------------------------+----------------------------------+
| Remote storage            | ``actingweb/remote_storage.py``                | Store peer data locally          |
+---------------------------+------------------------------------------------+----------------------------------+
| List core                 | ``actingweb/list_core.py``                     | List format over ListStorage     |
+---------------------------+------------------------------------------------+----------------------------------+
| Property lists            | ``actingweb/property_list.py``                 | ListProperty, build_list_diff    |
+---------------------------+------------------------------------------------+----------------------------------+
| Attribute lists           | ``actingweb/attribute_list.py``,               | ListAttribute, AttributeListStore|
|                           | ``actingweb/attribute_list_store.py``          |                                  |
+---------------------------+------------------------------------------------+----------------------------------+
| Replica revocation        | ``actingweb/replica_revocation.py``            | Replica cleanup on grant change  |
+---------------------------+------------------------------------------------+----------------------------------+
| Peer permissions          | ``actingweb/peer_permissions.py``              | Cache what peers grant us        |
+---------------------------+------------------------------------------------+----------------------------------+
| Callback sender           | ``actingweb/callback_sender.py``               | Concurrent delivery, per write   |
+---------------------------+------------------------------------------------+----------------------------------+
| Suspension                | ``actingweb/db/*/subscription_suspension.py``  | Pause diff registration          |
+---------------------------+------------------------------------------------+----------------------------------+

Database Layer
==============

ActingWeb uses a pluggable database architecture supporting both DynamoDB and PostgreSQL backends.

Config-Aware DB Accessors
--------------------------

**For Contributors**: When working with database classes, use the config-aware accessor functions from ``actingweb.db`` instead of directly instantiating classes. This ensures proper configuration injection.

**Recommended Pattern**:

.. code-block:: python

    from actingweb.db import get_property, get_actor, get_trust

    # Good - configuration is automatically injected
    db_property = get_property(config)
    db_actor = get_actor(config)
    db_trust = get_trust(config)

**Avoid Direct Instantiation**:

.. code-block:: python

    # Avoid - bypasses configuration injection (and raises TypeError: since
    # 4.0 the constructor requires the keyword-only indexed_properties)
    db_property = config.DbProperty.DbProperty(indexed_properties=["email"])

**Why This Matters**:

- The indexed property names (``indexed_properties``) must come from the app-level configuration
- ``DbProperty`` and ``DbPropertyList`` require ``indexed_properties`` and read no
  environment variable, so a directly-constructed accessor cannot silently disagree
  with app-level configuration — the factory injects the resolved config
- Accessor functions provide type-safe, testable interfaces
- Clearer dependency on configuration

**Available Accessors**:

- ``get_property(config)`` - Property database operations
- ``get_property_list(config)`` - Batch property operations
- ``get_actor(config)`` - Actor database operations
- ``get_actor_list(config)`` - Batch actor operations
- ``get_trust(config)`` - Trust database operations
- ``get_trust_list(config)`` - Batch trust operations
- ``get_peer_trustee(config)`` - PeerTrustee operations
- ``get_subscription(config)`` - Subscription operations
- ``get_attribute(config)`` - Attribute/bucket operations

See ``actingweb/db/__init__.py`` for complete list with documentation.

Key Design Patterns
===================

1. **Layered Architecture**

   Core → Developer API → Handlers → Integrations

2. **Dependency Injection**

   Handlers receive webobj, config, hooks
   DB classes receive configuration via accessor functions

3. **Adapter Pattern**

   AWWebObj adapts framework-specific requests

4. **Wrapper Pattern**

   ActorInterface wraps Actor with clean API

5. **Hook Pattern**

   Extensible business logic via decorators

6. **Factory Pattern**

   DB accessor functions create properly configured instances

See Also
========

- :doc:`../sdk/handler-architecture` - Handler internals
- :doc:`../sdk/developer-api` - Developer API guide
- :doc:`../guides/subscriptions` - Subscription guide
- :doc:`../guides/trust-relationships` - Trust relationships guide
- :doc:`style-guide` - Code style conventions
- :doc:`testing` - Testing guide
