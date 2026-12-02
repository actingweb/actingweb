=============
Interface API
=============

Public developer‑facing modules under ``actingweb.interface``.

ActingWebApp
------------

.. automodule:: actingweb.interface.app
   :members:
   :undoc-members:
   :show-inheritance:

ActorInterface
--------------

.. automodule:: actingweb.interface.actor_interface
   :members:
   :undoc-members:
   :show-inheritance:

Version History
---------------

.. automodule:: actingweb.versions
   :members: VersionStore, ItemVersions, ElementVersions, VersionInfo, Version, VersionedItem, NewestVersion, content_digest, CURRENT, VersioningError, VersioningNotConfigured, NothingToVersion, NotVersionable, VersionNotFound, VersionHeadsUnreadable, VersionTooLarge, VersionKeyExists, VersionRenamePending
   :show-inheritance:

Property Lists
--------------

.. automodule:: actingweb.interface.property_store
   :members:
   :undoc-members:
   :show-inheritance:

List pages (4.1)
~~~~~~~~~~~~~~~~

What ``page()`` returns and the error it raises for a malformed or foreign
marker (:doc:`../guides/property-lists`, "Reading a page"). Both are
exported from ``actingweb``.

.. automodule:: actingweb.list_core
   :members: ListPage, ListMarkerError
   :show-inheritance:
   :noindex:

Hooks Registry
--------------

.. automodule:: actingweb.interface.hooks
   :members:
   :undoc-members:
   :show-inheritance:
   :noindex:

Integrations
------------

.. automodule:: actingweb.interface.integrations.fastapi_integration
   :members:
   :undoc-members:
   :show-inheritance:

.. automodule:: actingweb.interface.integrations.flask_integration
   :members:
   :undoc-members:
   :show-inheritance:

Runtime Context
---------------

.. automodule:: actingweb.runtime_context
   :members:
   :undoc-members:
   :show-inheritance:

Authentication
--------------

.. autofunction:: actingweb.auth.check_and_verify_auth
   :noindex:
