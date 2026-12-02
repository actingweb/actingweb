=================
ActorInterface
=================

Overview
--------

ActingWeb provides two actor classes:

- ``actingweb.actor.Actor``: low‑level, internal implementation (not for apps)
- ``actingweb.interface.ActorInterface``: high‑level, public API for apps

Always use ``ActorInterface`` in applications for a stable, developer‑friendly API with error handling and type hints.

Quick Start
-----------

.. code-block:: python

   from actingweb.interface import ActingWebApp, ActorInterface

   app = (
       ActingWebApp(
           aw_type="urn:actingweb:example.com:myapp",
           database="dynamodb",
           fqdn="myapp.example.com"
       ).with_web_ui().with_devtest()
   )

   @app.lifecycle_hook("actor_created")
   def on_actor_created(actor: ActorInterface, **kwargs):
       actor.properties.email = actor.creator

   # app.run(port=5000)  # or integrate with Flask/FastAPI

Creating and Loading Actors
---------------------------

.. code-block:: python

   # Create. Pass hooks=app.hooks so lifecycle hooks (e.g. "actor_created")
   # fire on creation; omit it and the actor is created but no lifecycle hook
   # runs. (Creating over REST via the factory endpoint always runs the hooks.)
   actor = ActorInterface.create(
       creator="user@example.com", config=app.get_config(), hooks=app.hooks
   )

   # Load by id
   actor2 = ActorInterface.get_by_id(actor.id, config=app.get_config())

   # Load by creator
   actor3 = ActorInterface.get_by_creator("user@example.com", config=app.get_config())

``create()`` also takes ``auth_method`` (default ``"app"``): a trust assertion
that the application vouches for ``creator``. Pass ``auth_method="factory"``
for anything created from unauthenticated input; such an actor is replaced when
a sign-in later proves the address. See :doc:`../guides/authentication`.

Properties (Key–Value)
----------------------

``actor.properties`` behaves like a dict with convenience accessors:

.. code-block:: python

   # Set
   actor.properties.email = "user@example.com"
   actor.properties["settings"] = {"theme": "dark"}

   # Get
   email = actor.properties.email
   theme = actor.properties.get("settings", {}).get("theme")

   # Exists / iterate
   if "email" in actor.properties:
       for k, v in actor.properties.items():
           print(k, v)

PropertyStore Methods
~~~~~~~~~~~~~~~~~~~~~

- ``get(key, default=None)``: Fetch with default
- ``set(key, value)``: Set value
- ``delete(key)``: Remove property
- ``update(mapping)``: Bulk update
- ``to_dict()``: Convert to plain dict
- ``replace_if_equal(key, expected, value)``, ``set_if_absent(key, value)``,
  ``delete_if_equal(key, expected)`` (4.1): conditional writes, below

Conditional writes (4.1)
~~~~~~~~~~~~~~~~~~~~~~~~

A conditional write happens only when the property holds what the caller
read, and says whether it wrote:

.. code-block:: python

   read = actor.properties["profile"]           # the stored string
   if not actor.properties.replace_if_equal("profile", read, new_profile):
       ...                                      # another writer won; read again

   actor.properties.set_if_absent("created_by", "import")
   actor.properties.delete_if_equal("draft", read_draft)

``expected`` is the stored string, as ``actor.properties[key]`` returns it
(a value written as an object is stored as its JSON text); ``value`` is
encoded as a plain write encodes it. ``False`` covers "holds something
else" and "does not exist" alike, and drops the store object's cached value
so the next read is from the store. A write that happened runs the put hook
first (``replace_if_equal``, ``set_if_absent``; the hook's value is what is
stored) and registers the diff the plain write registers; ``delete_if_equal``
runs no hook, as a Python delete runs none. Versioning need not be on.

Refused with ``ValueError`` before anything is written: a reverse-lookup
indexed name (the conditional backend calls do no lookup maintenance; use a
plain write), a ``list:`` name, a name with a control character, a value a
write stores as a delete (``None``, ``""``), and an ``expected`` that is not
a string. ``set_if_absent`` on a name a list holds raises
``ListNameTakenError``. A fault raises ``DbError``; a diff fault after the
write raises ``DbErrorAfterWrite``. The views handed to hooks and tools for
a peer or a client (``as_peer()``, ``as_client()``) have no conditional
write.

The three names are methods, so ``actor.properties.replace_if_equal`` no
longer reads a property of that name; ``actor.properties["replace_if_equal"]``
does.

Version history (4.1)
---------------------

``actor.versions`` keeps explicit snapshots of the actor's properties,
attributes and list elements, once ``with_versioning()`` is configured:

.. code-block:: python

   item = actor.versions.property("profile")
   info = item.take()                     # the current value
   actor.properties["profile"] = item.get(info.id).content   # write it back

See :doc:`../guides/version-history`.

Trust and Subscriptions
-----------------------

Trust relationships and subscriptions are available via:

.. code-block:: python

   # Trust
   rel = actor.trust.create_relationship(peer_url="https://peer/actor123", relationship="friend")
   if rel is None:
       raise RuntimeError("Failed to create trust relationship")
   for r in actor.trust.relationships:
       print(r.peer_id, r.relationship)

   # Subscriptions
   actor.subscriptions.subscribe_to_peer(peer_id=rel.peer_id, target="properties")
   actor.subscriptions.notify_subscribers(target="properties", data={"status": "active"})

Peer Profile Caching
~~~~~~~~~~~~~~~~~~~~

When peer profile caching is enabled (via ``app.with_peer_profile()``), you can access cached profile attributes:

.. code-block:: python

   # Get cached profile
   profile = actor.trust.get_peer_profile(peer_id)
   if profile:
       print(f"Connected with {profile.displayname}")
       print(f"Email: {profile.email}")

   # Manual refresh
   profile = actor.trust.refresh_peer_profile(peer_id)

   # Async refresh (FastAPI)
   profile = await actor.trust.refresh_peer_profile_async(peer_id)

See :doc:`../guides/trust-relationships` for details on enabling and configuring profile caching.

Peer Capabilities Caching
~~~~~~~~~~~~~~~~~~~~~~~~~

When peer capabilities caching is enabled (via ``app.with_peer_capabilities()``), you can discover what methods and actions trusted peers expose:

.. code-block:: python

   # Get cached capabilities (methods + actions)
   capabilities = actor.trust.get_peer_capabilities(peer_id)
   if capabilities:
       print(f"Methods: {capabilities.get_method_names()}")
       print(f"Actions: {capabilities.get_action_names()}")

       # Get specific method
       method = capabilities.get_method("get_data")
       if method:
           print(f"{method.name}: {method.description}")

   # Convenience methods
   methods = actor.trust.get_peer_methods(peer_id)  # Just methods
   actions = actor.trust.get_peer_actions(peer_id)  # Just actions

   # Manual refresh
   capabilities = actor.trust.refresh_peer_capabilities(peer_id)

   # Async refresh (FastAPI)
   capabilities = await actor.trust.refresh_peer_capabilities_async(peer_id)

See :doc:`../guides/trust-relationships` for details on enabling and configuring capabilities caching.

Peer Permissions Caching
~~~~~~~~~~~~~~~~~~~~~~~~

When peer permissions caching is enabled (via ``app.with_peer_permissions()``), you can check what permissions peers have granted to your actor. The ``notify_peer_on_change`` option (default ``True``) automatically notifies peers when you change their permissions. See :doc:`../quickstart/configuration` for all options.

.. code-block:: python

   from actingweb.peer_permissions import get_peer_permission_store

   store = get_peer_permission_store(actor.config)

   # Get cached permissions
   perms = store.get_permissions(actor.id, peer_id)
   if perms:
       # Check property access
       if perms.has_property_access("memory_travel", "read"):
           # Can read this property from peer
           pass

       # Check method access
       if perms.has_method_access("sync_data"):
           # Can call this method on peer
           pass

       # Check MCP tool access
       if perms.has_tool_access("search"):
           # Can use this tool on peer
           pass

   # Manual refresh
   from actingweb.peer_permissions import fetch_peer_permissions
   perms = fetch_peer_permissions(actor, peer_id)

   # Async refresh (FastAPI)
   from actingweb.peer_permissions import fetch_peer_permissions_async
   perms = await fetch_peer_permissions_async(actor, peer_id)

**PeerPermissions Access Methods:**

- ``has_property_access(name, operation)`` - Check property permission (operation: read, write, subscribe, delete)
- ``has_method_access(name)`` - Check method permission
- ``has_action_access(name)`` - Check action permission
- ``has_tool_access(name)`` - Check MCP tool permission
- ``has_resource_access(uri)`` - Check MCP resource permission
- ``has_prompt_access(name)`` - Check MCP prompt permission

See :doc:`../guides/trust-relationships` for details on enabling and configuring permissions caching.

Next
----

- Hooks: :doc:`../guides/hooks`
- Large collections: :doc:`../guides/property-lists`
- Trust details: :doc:`../guides/trust-relationships`
- Subscriptions: :doc:`../guides/subscriptions`
