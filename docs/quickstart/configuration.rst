Configuration Reference
=======================

This page summarizes configuration for building applications with the ActingWeb Python library. Use the fluent `ActingWebApp` API in applications; it produces a `Config` object (``actingweb.config.Config``) that drives behavior.

Quick Start
-----------

.. code-block:: python

    from actingweb.interface import ActingWebApp

    app = ActingWebApp(
        aw_type="urn:actingweb:example.com:myapp",
        database="postgresql",  # or "dynamodb" (default)
        fqdn="myapp.example.com",
        proto="https://"
    ).with_oauth(provider="google", client_id="...", client_secret="...") \
     .with_web_ui(enable=True) \
     .with_devtest(enable=False) \
     .add_actor_type("myself", relationship="friend")

    config = app.get_config()  # actingweb.config.Config

Core Identity
-------------

- ``aw_type``: ActingWeb type URI for your app (required).
- ``fqdn``: Host used for URLs, in the form ``host[:port][/base]`` with no
  scheme and no trailing slash (e.g., ``myapp.example.com``,
  ``localhost:5000``). Surrounding whitespace is stripped; a quote,
  backslash, interior whitespace or control character is rejected at
  startup.
- ``proto``: URL scheme (``https://`` recommended).
- ``version``: The application's version, served at ``/meta/version`` and in
  the ``/meta`` object (``with_app_version("2.3.1")``, 4.0). Unset, it is the
  ActingWeb library's version, as before; the specification defines it as the
  application's, so an application should set its own.

Runtime Switches
----------------

- ``ui``: Enable ``/<actor_id>/www`` web UI (``with_web_ui()``). Also affects browser redirects.
- ``devtest``: Enable development endpoints; MUST be ``False`` in production.
- ``www_auth``: ``basic`` or ``oauth``; set by ``with_oauth()``.
- ``unique_creator``: One actor per creator, enforced by the database (``with_unique_creator()``; **default ``True``** since 4.0, ``with_unique_creator(False)`` opts out). DynamoDB writes a ``<prefix>_creators`` record in the same transaction as each actor create and creator change, and releases it after a delete; PostgreSQL enforces the partial unique index ``ux_actors_creator``. ``trustee``, ``creator`` and the empty creator stay shared. A second actor for a creator raises ``CreatorTaken`` (409; the factory answers 403). A deployment with existing actors runs ``actingweb-unique-creators report``, ``resolve --apply`` and ``enable --apply`` before the deploy: the application refuses to start until the database enforces it (``ActingWebApp.check_ready()``). A store with no actors enables it itself at the first start: on DynamoDB it records the creators backfill, only with ``AWS_DB_PREFIX`` set explicitly (unset or empty, the start is refused naming the prefix and ``enable --apply``); on PostgreSQL it builds ``ux_actors_creator``, which needs a role that may create an index (otherwise the start is refused naming ``enable --apply``). A start that faults reading the store tries each check three times before refusing; the refusal's ``StoreNotReady.unavailable`` is ``True`` when the store did not answer. Code that builds ``Config()`` and creates actors without ``integrate_*`` must call ``check_ready()`` too. Without it, with uniqueness on and ``enable --apply`` not yet run, every actor create and creator change (a rename, a holder replacement) for a non-exempt creator, including the OAuth2 system actor bootstrap, raises ``DbError`` (``database error during actor create``, or ``actor modify`` and ``actor replace holder`` for the changes; 503 through the integrations, and retrying does not clear it) on both backends. Run ``actingweb-unique-creators enable --apply`` first, or call ``check_ready()``, which names the command. See :doc:`../migration/v4.0` ("Creator uniqueness").
- ``force_email_prop_as_creator``: A vouched actor's ``creator`` equals its stored ``_internal`` email (``with_email_as_creator()``; default ``True`` on a bare ``Config()``, ``False`` on ``ActingWebApp`` until the builder is called). Since 4.0 a write of that email to another address renames the creator in the same atomic operation, and a load is one read of the actor row; a write of an address another actor holds raises ``CreatorTaken``. A deployment with actors runs ``actingweb-unique-creators creator-to-email --apply`` before the first start, and again after the deploy: the application refuses to start until it has (``EmailAsCreatorNotReady``; an empty store marks itself ready). Not the ``email`` property, which has not been the source since 2017. See :doc:`../migration/v4.0` ("The creator follows the stored email").
- ``open_factory``: Whether the actor factory (``POST /``) accepts requests (``with_open_factory()``). **Default since 4.0:** closed when a sign-in provider builder was called (``with_oauth``, ``with_github``, ``with_apple_sign_in``, ``with_google_native``, whatever the credentials), open otherwise (a basic-auth deployment); one start-up WARNING says when it is closed by default. ``with_open_factory(True)`` opens it with a provider, ``with_open_factory(False)`` closes it. Closed, ``POST /`` answers 403 naming ``with_open_factory(True)`` (the JSON error body, or the error page for a form), the default ``GET /`` page shows no creation form, ``trustee_root`` instantiation and the form fallback are closed with it (a peer that creates trustees through this factory gets 403, logged as a WARNING), and so is the existing-creator form redirect (which goes to ``/login`` and names no actor id since 4.0). Sign-in through a provider is then the only way to get an actor. An application whose peers create trustees here, whose users create actors with the form, or whose tests ``POST /`` with a provider configured calls ``with_open_factory(True)``. A closed factory is a deviation from the protocol's mandatory factory. A value assigned on the Config survives until ``with_open_factory()`` is called, after which the builder's value wins. "Factory" here means the actor factory (``POST /``), not the authenticator factory functions. See :doc:`../reference/security`.
- ``mcp``: Include MCP capability; toggle via ``with_mcp()``.
- ``sync_subscription_callbacks``: Wait for subscription callbacks on a running event loop too (``with_sync_callbacks()``). **Required for Lambda/serverless deployments** where tasks may be lost when the function freezes. Affects both diff callbacks and resync callbacks. Off the loop a write always waits; on a running loop the setting blocks the loop while callbacks are sent, so leave it off there. See :doc:`deployment` for details.
- ``max_concurrent_callbacks``, ``callback_delivery_budget_seconds``, ``serialize_own_host_callbacks`` (``with_subscription_processing()``, 4.0): one write's callbacks to subscribers on other hosts are sent at most ``max_concurrent_callbacks`` at a time (default 4), subscribers on the publisher's own host one at a time unless ``serialize_own_host_callbacks=False``, and ``callback_delivery_budget_seconds`` (off by default) caps the time one request spends delivering them. ``with_callback_delivery()`` sets these three without turning on incoming subscription processing. A FastAPI deployment whose subscribers call it back through another origin sizes ``with_thread_pool_workers`` to at least the simultaneous writes times one plus the bound. ``max_payload_for_high_granularity``, ``circuit_breaker_threshold`` and ``circuit_breaker_cooldown`` are removed and raise ``RuntimeError``. See :doc:`deployment`, "Callback Delivery by Deployment Shape".
- ``list_item_span_threshold`` and ``list_item_max_bytes``: Property-list item size limits, in bytes of the item's encoded JSON (``with_list_item_limits(span_threshold=..., max_bytes=...)``). ``list_item_max_bytes`` is the largest item the library stores: a larger one raises ``ListItemTooLargeError`` before anything is written, and the REST handlers answer 413. ``list_item_span_threshold`` is the largest item one row holds on a backend with a row cap; an item over it is refused there as well, since the backend would reject the row. The defaults depend on the backend:

  .. list-table::
     :header-rows: 1
     :widths: 30 35 35

     * - Backend
       - ``list_item_span_threshold``
       - ``list_item_max_bytes``
     * - DynamoDB (400 KB row cap)
       - 390,000
       - 2 MiB (2,097,152)
     * - PostgreSQL (no row cap)
       - ``None`` (off)
       - ``None`` (no ceiling)

  An omitted builder argument keeps the backend default and an explicit ``None`` turns that limit off. The threshold ranges from 1 to 390,000 and the ceiling must be positive and at least the threshold; a value outside that raises ``ValueError`` wherever it is set (builder, ``Config(...)``, or assignment). A deployment that develops on PostgreSQL and runs DynamoDB in production sets both explicitly, so the two behave alike. ``list_item_max_bytes`` is a **storage** bound, not an ingress guard: the request-size limit at the deployment's edge (Flask ``MAX_CONTENT_LENGTH``, an ASGI body-limit middleware, a reverse proxy's or gateway's body-size setting) refuses an oversized request before it is read, and is sized to ``list_item_max_bytes`` plus room for the JSON around the item. A custom backend declares its row cap with ``DbProperty.MAX_ROW_BYTES``; without it the defaults are off. See :doc:`../guides/property-lists`.
- ``list_head_fields``: Fields of a spanned list item that a body-free read returns from its head row (``with_list_head_fields(property_lists={...}, attribute_lists={...}, max_bytes=1024)``, 4.0.0). A key is an exact list name or a prefix ending in ``*`` (an exact name wins, then the longest prefix); an attribute key is ``(bucket pattern, name pattern)``. A value names at most 32 top-level fields whose values are JSON scalars. ``max_bytes`` bounds one item's whole head object, as UTF-8 bytes, from 1 to 4,096 (default 1,024); fields past it are cut in declaration order. Unset, no list declares any and every head row is written as before. A declaration that breaks a rule raises ``ValueError`` where it is set, naming the pattern (builder, or ``Config(list_head_fields={...})`` with the same keywords). Every process that writes the lists sets the same declaration, as with the item limits. There is no environment variable. See :doc:`../guides/property-lists` ("Fields of a large item without its body").
- ``versioning``: Version history (``with_versioning(max_versions=None, max_bytes=2 * 1024 * 1024)``, 4.1.0). Off unless the builder is called; off, every ``actor.versions`` call raises ``VersioningNotConfigured`` and nothing is stored. ``max_versions`` is how many versions a take trims its item to, pinned versions aside (``None``: keep every version; a take can pass its own; takes that run at the same time below it can leave more until the item's next take); ``max_bytes`` the largest version content, as JSON text, at most 3,499,650,000 (9,999 body rows of 350,000 bytes; a property's or an attribute's version is also held to its own row's size). Each must be an int of at least 1, and ``max_bytes`` at most that ceiling (``ValueError``). On PostgreSQL it reads through the index of revision ``b8c9d0e1f2a3``, which ``check_ready()`` requires of every 4.1 deployment (``alembic upgrade head``). Turn it on only when every process of the deployment runs 4.1. There is no environment variable. See :doc:`../guides/version-history`.
- ``throttle pacing``: How long a paced DynamoDB write may stand still (``with_throttle_pacing(budget_seconds=20.0)``, 4.1.0). On DynamoDB a bulk delete of property rows, and a single write to an actor's version partition or list side partition, is sent again while the table throttles it, and raises ``DbError`` when its pauses add up to ``budget_seconds`` with nothing getting through (the SDK's own retries come on top). A finite number of at least 0 (``ValueError``); ``0`` turns the waiting off. The setting is for the process and has no effect on PostgreSQL. There is no environment variable. See :doc:`../guides/version-history` ("Storage").
- ``deferred_deletion``: Split an account's deletion into a quick begin and a later finish (``with_deferred_deletion()``, 4.2). Off unless the builder is called; off, ``DELETE /<id>`` wipes in the request as before. On, ``DELETE /<id>`` and ``ActingWebApp.begin_deletion`` close the account (its creator renamed to a reserved ``#closed-…`` value, its passphrase rotated, its email free for a new sign-up at once, its tokens revoked) and wipe nothing; the application's worker, started from the ``actor_deletion_begun`` hook, calls ``ActingWebApp.finish_deletion``. ``begin_deletion`` raises ``DeferredDeletionNotConfigured`` with it off; ``finish_deletion`` and the refusal of a closed account work either way. Start-up logs one WARNING when it is on and no ``actor_deletion_begun`` hook is registered. Turn it on in a second deploy, after every process runs 4.2: a 4.1 process wipes a waiting deletion without the application's worker. There is no environment variable. See :ref:`deferred-deletion`.
- ``refresh_token_grace_period``: Seconds after a refresh token is consumed during which presenting it again rotates again instead of counting as theft (``with_refresh_token_grace(seconds)``). Applies to the SPA (``/oauth/spa/token``) and MCP (``/oauth/token``) refresh grants. Default and maximum 60, minimum 0; a value outside that range, or one that is not an integer, raises ``ValueError`` wherever it is set (builder, ``Config(...)``, or assignment). Set it with the builder: a value assigned on the Config survives only while the builder method is not called; after a builder call the builder's value wins. A lower value narrows the window in which a copied token is honoured; ``0`` means no grace: every reuse inside the reuse window is answered as theft, which also signs out a client's own concurrent duplicate refresh and a retry of a refresh that consumed its token but failed to store the new one, while a request presented at the same moment may still keep its new tokens. See :ref:`spa-refresh-grace`.

Browser Redirect Behavior
-------------------------

The ``ui`` setting (``with_web_ui()``) controls where browsers are redirected:

.. list-table::
   :header-rows: 1
   :widths: 30 20 25 25

   * - Scenario
     - ``with_web_ui()``
     - Redirect
     - Use Case
   * - Unauthenticated browser → ``/<actor_id>``
     - Any
     - ``/login``
     - Consistent login experience
   * - Authenticated browser → ``/<actor_id>``
     - ``True``
     - ``/<actor_id>/www``
     - Server-rendered templates
   * - Authenticated browser → ``/<actor_id>``
     - ``False``
     - ``/<actor_id>/app``
     - Single Page Applications
   * - After OAuth login
     - ``True``
     - ``/<actor_id>/www``
     - Server-rendered templates
   * - After OAuth login
     - ``False``
     - ``/<actor_id>/app``
     - Single Page Applications

API clients (``Accept: application/json``) always receive JSON responses, not redirects.

For SPAs, you must provide ``/login`` and ``/<actor_id>/app`` routes. See :doc:`../guides/spa-authentication`.

OAuth2
------

Configured by ``with_oauth(...)``. Common fields:

- ``provider``: Provider name (``"google"`` or ``"github"``). Multiple calls with different providers configure multiple providers simultaneously.
- ``client_id``, ``client_secret``: Provider credentials.
- ``redirect_uri``: Defaults to ``{proto}{fqdn}/oauth/callback``, the path that handles the callback on both integrations (4.0; the default was ``{proto}{fqdn}/oauth``, which does not).
- ``auth_uri``, ``token_uri``: Authorization and token endpoints.
- ``scope``: Provider-specific scopes.

Multi-provider example:

.. code-block:: python

    app = ActingWebApp(...) \
        .with_oauth(provider="google", client_id="...", client_secret="...") \
        .with_oauth(provider="github", client_id="...", client_secret="...")

When multiple providers are configured, ``config.oauth_providers`` contains per-provider credential dicts. ``config.oauth`` still points to the first provider for backward compatibility.

Sign in with Apple
~~~~~~~~~~~~~~~~~~~

Apple is configured with ``with_apple_sign_in(...)`` (Services ID, Team ID, Key
ID and a ``.p8`` key) and native Google with ``with_google_native(...)``. The
Apple ``.p8`` key is supplied via either environment variable (file path wins):

.. code-block:: bash

    export APPLE_PRIVATE_KEY_PATH=/etc/secrets/AuthKey_KEY1234567.p8
    # or, inline PEM (literal \n sequences are converted to newlines)
    export APPLE_PRIVATE_KEY_PEM="-----BEGIN PRIVATE KEY-----\n...\n-----END PRIVATE KEY-----"

The key is validated eagerly at config-build time. See :doc:`../guides/apple-sign-in`
for the full runbook (Apple Developer Portal setup, audiences, the JWT-bearer
grant, the Android deep-link flow, and ``actor_deleted`` revocation). Apple is
also offered in the LLM-triggered (MCP) OAuth web form.

Actors Registry
---------------

``actors`` maps short names to known actor factories:

.. code-block:: python

    app.add_actor_type("myself", factory=f"{app.proto}{app.fqdn}/", relationship="friend")

Database Backend
----------------

ActingWeb supports two database backends:

- ``database="dynamodb"`` (default) - AWS DynamoDB with PynamoDB ORM
- ``database="postgresql"`` - PostgreSQL with psycopg3 and Alembic migrations

Backend selection is controlled by the ``database`` parameter in ``ActingWebApp()`` or via the ``DATABASE_BACKEND`` environment variable.

**Choosing a Backend:**

.. list-table::
   :header-rows: 1
   :widths: 30 35 35

   * - Feature
     - DynamoDB
     - PostgreSQL
   * - Setup Complexity
     - Low (auto-creates tables; disable in production)
     - Medium (requires migrations)
   * - Local Development
     - DynamoDB Local (Docker)
     - PostgreSQL (Docker/native)
   * - Scaling
     - Automatic, serverless
     - Manual (vertical/horizontal)
   * - Cost Model
     - Pay-per-request or provisioned
     - Instance-based
   * - Query Flexibility
     - Limited (key-based + GSI)
     - Full SQL with JOINs
   * - Latency (local)
     - Higher (network overhead)
     - Lower (direct connection)
   * - Production Management
     - Fully managed (AWS)
     - Self-managed or RDS
   * - Multi-region
     - Built-in global tables
     - Manual replication setup

See :doc:`../reference/database-backends` for detailed comparison and migration guide.

DynamoDB Setup
--------------

Installation
~~~~~~~~~~~~

.. code-block:: bash

    pip install 'actingweb[dynamodb]'

Local Development (DynamoDB Local)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: bash

    docker run -p 8000:8000 amazon/dynamodb-local
    export DATABASE_BACKEND=dynamodb  # Optional, default
    export AWS_ACCESS_KEY_ID=local
    export AWS_SECRET_ACCESS_KEY=local
    export AWS_DEFAULT_REGION=us-east-1
    export AWS_DB_HOST=http://localhost:8000  # PynamoDB host override for local

Point your app to DynamoDB Local via these environment variables (no code changes needed). The library uses its bundled PynamoDB models to create/access required tables at runtime.

Other DynamoDB environment variables:

- ``AWS_DB_PREFIX`` — table-name prefix (default ``demo_actingweb``); every
  table is named ``<prefix>_<kind>``. Must be set **before** the first
  import of any ``actingweb.db.dynamodb`` module — table names are bound
  at import time.
- ``AWS_DB_AUTO_CREATE_TABLES`` — set ``false`` to disable table
  auto-creation entirely (recommended in production with
  infrastructure-as-code-managed tables). Equivalent fluent API:
  ``with_dynamodb(auto_create_tables=False)``. Auto-created tables use
  on-demand (``PAY_PER_REQUEST``) billing.

Production (AWS DynamoDB)
~~~~~~~~~~~~~~~~~~~~~~~~~

- Configure IAM with least-privilege on the app's tables: ``dynamodb:GetItem``, ``PutItem``, ``UpdateItem``, ``DeleteItem``, ``Query``, ``Scan``, and ``BatchWriteItem`` on the properties table (the library deletes property rows in batches; this is not new in 4.0, the list did not name it). By default (uniqueness on) the tables include ``<prefix>_creators``, and the actor table needs ``ConditionCheckItem`` as well; a creator rename also writes the attributes table in the same transaction, so that table needs ``ConditionCheckItem``, ``PutItem`` and ``DeleteItem`` too; an application that opts out with ``with_unique_creator(False)`` needs neither (see :doc:`../migration/v4.0`, "Creator uniqueness"). With reverse lookup on (any indexed property), ``ConditionCheckItem`` is needed on the properties and actor tables whatever the uniqueness setting: an unchanged indexed write that claims a free lookup row checks both in the same transaction; and ``BatchGetItem`` is needed on ``<prefix>_property_lookup_v2``, which the startup check reads at every start (a role without it does not start). The transactions themselves need no action of their own: IAM has no ``TransactWriteItems`` action, a transaction is authorised through the item actions above and ``ConditionCheckItem``.
  With auto-creation enabled (the default) the role also needs
  ``dynamodb:CreateTable`` and ``dynamodb:DescribeTable``; with
  ``AWS_DB_AUTO_CREATE_TABLES=false`` both can be dropped (the uniqueness check reads one consistent item and needs no ``DescribeTable``).
- Ensure tables exist (actor, properties, attributes, subscriptions, trust, and related indexes) before first traffic; the library's DB modules are under ``actingweb.db.dynamodb``.
- Set region/credentials via standard AWS mechanisms (env vars, instance roles, profiles).

PostgreSQL Setup
----------------

Installation
~~~~~~~~~~~~

.. code-block:: bash

    # pip installation
    pip install 'actingweb[postgresql]'

    # poetry installation
    poetry add 'actingweb[postgresql]'

Local Development (Complete Setup)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Step 1: Start PostgreSQL**

.. code-block:: bash

    # Using Docker (recommended)
    docker run -d \
      --name actingweb-postgres \
      -e POSTGRES_USER=actingweb \
      -e POSTGRES_PASSWORD=devpassword \
      -e POSTGRES_DB=actingweb \
      -p 5432:5432 \
      postgres:16-alpine

**Step 2: Configure Environment**

Create a ``.env`` file in your project root:

.. code-block:: bash

    DATABASE_BACKEND=postgresql
    PG_DB_HOST=localhost
    PG_DB_PORT=5432
    PG_DB_NAME=actingweb
    PG_DB_USER=actingweb
    PG_DB_PASSWORD=devpassword

**Step 3: Setup Migration Helper (Recommended)**

.. code-block:: bash

    # Download migration helper script (one-time)
    mkdir -p scripts
    curl -o scripts/migrate_db.py https://raw.githubusercontent.com/actingweb/actingweb/main/scripts/migrate_db.py

The helper script automatically:

- Loads ``.env`` file
- Validates required environment variables
- Finds ``alembic.ini`` in installed actingweb package
- Provides simple migration commands

**Step 4: Run Migrations (REQUIRED)**

.. code-block:: bash

    # Apply all migrations
    python scripts/migrate_db.py upgrade head

    # Verify current version
    python scripts/migrate_db.py current

**Common Migration Commands:**

.. code-block:: bash

    python scripts/migrate_db.py upgrade head    # Apply all pending migrations
    python scripts/migrate_db.py current         # Show current version
    python scripts/migrate_db.py downgrade -1    # Rollback one migration
    python scripts/migrate_db.py history         # Show migration history

**Alternative: Direct Alembic (Advanced Users)**

If you prefer not to use the helper script:

.. code-block:: bash

    python -c "import actingweb; from pathlib import Path; print(Path(actingweb.__file__).parent / 'db' / 'postgresql')" | xargs -I{} alembic -c {}/alembic.ini upgrade head

Production (Managed PostgreSQL)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Environment Configuration:**

.. code-block:: bash

    export DATABASE_BACKEND=postgresql
    export PG_DB_HOST=postgres.example.com
    export PG_DB_PORT=5432
    export PG_DB_NAME=actingweb_prod
    export PG_DB_USER=actingweb
    export PG_DB_PASSWORD=<secure-password>

    # Optional: Connection pool tuning
    export PG_POOL_MIN_SIZE=2       # Minimum pool connections
    export PG_POOL_MAX_SIZE=20      # Maximum pool connections
    export PG_POOL_TIMEOUT=30       # Connection timeout (seconds)

**Migrations in Production:**

Use the same migration helper script or CI/CD-friendly one-liner:

.. code-block:: bash

    # Using helper script
    python scripts/migrate_db.py upgrade head

    # CI/CD one-liner (no .env file)
    python -c "import actingweb; from pathlib import Path; print(Path(actingweb.__file__).parent / 'db' / 'postgresql')" | xargs -I{} alembic -c {}/alembic.ini upgrade head

**Recommended Managed Services:**

- **AWS RDS PostgreSQL** - Fully managed, automatic backups, Multi-AZ
- **Google Cloud SQL** - Managed PostgreSQL with high availability
- **Azure Database for PostgreSQL** - Enterprise-grade managed service
- **DigitalOcean Managed PostgreSQL** - Simple, affordable managed database

**Docker Compose Example:**

.. code-block:: yaml

    services:
      app:
        environment:
          - DATABASE_BACKEND=postgresql
          - PG_DB_HOST=postgres
          - PG_DB_PORT=5432
          - PG_DB_NAME=actingweb
          - PG_DB_USER=actingweb
          - PG_DB_PASSWORD=devpassword
        depends_on:
          postgres:
            condition: service_healthy

      postgres:
        image: postgres:16-alpine
        environment:
          POSTGRES_USER: actingweb
          POSTGRES_PASSWORD: devpassword
          POSTGRES_DB: actingweb
        ports:
          - "5432:5432"
        volumes:
          - postgres_data:/var/lib/postgresql/data
        healthcheck:
          test: ["CMD-SHELL", "pg_isready -U actingweb"]
          interval: 10s
          timeout: 5s
          retries: 5

    volumes:
      postgres_data:

**Common Issues and Solutions:**

**1. "Connection refused" error**

.. code-block:: bash

    # Check PostgreSQL is running
    docker ps | grep postgres
    # Or for native installations
    pg_isready -h localhost -p 5432

**2. "relation does not exist" error**

This means migrations haven't been run yet:

.. code-block:: bash

    python scripts/migrate_db.py upgrade head

**3. "permission denied" errors in queries**

Check your PostgreSQL user has proper permissions:

.. code-block:: sql

    psql -U postgres
    GRANT ALL PRIVILEGES ON DATABASE actingweb TO actingweb;
    GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO actingweb;

**4. "password authentication failed"**

Verify your PG_DB_PASSWORD matches what you set when creating the database:

.. code-block:: bash

    # Reset password
    psql -U postgres -c "ALTER USER actingweb WITH PASSWORD 'newpassword';"
    # Update .env file with new password

Property Reverse Lookup
------------------------

ActingWeb supports efficient reverse lookups (find actor by property value) using a dedicated lookup table. This is particularly useful for OAuth authentication where you need to find an actor by their OAuth provider ID.

**How it works**

Reverse lookup always goes through a dedicated lookup table (the only
mechanism since 4.0). On DynamoDB, lookup rows are keyed by a SHA-256 digest
of the (property name, value) pair — no value-size limit, uniform partition
distribution, and no plaintext values in the lookup table. On PostgreSQL the
``property_lookup`` table is keyed by ``(property_name, value)``.

An indexed property write and its lookup row succeed or fail together: if
the lookup row cannot be written the property write raises ``DbError`` (the
integrations answer 503) instead of leaving a value that reverse lookup can
never find. A value another actor already holds is a logged collision, not a
failure, unless that actor no longer holds it: a lookup row left behind by a
best-effort release (its owner's property is gone or holds another value) is
taken over by the next actor to write the value, logged as
``LOOKUP_TAKEOVER``. The write is conditioned on the value it read, so two
concurrent writers of one indexed property cannot leave the lookup row of the
value that lost. Reverse lookup maps a value to whichever actor holds it; it
is not an identity proof (sign-in resolves by creator).

Configuration
~~~~~~~~~~~~~

Choose the indexed property names via API or environment variable:

.. code-block:: python

    from actingweb.interface import ActingWebApp

    app = ActingWebApp(
        aw_type="urn:actingweb:example.com:myapp",
        fqdn="myapp.example.com"
    ).with_indexed_properties(["oauthId", "email", "externalUserId"])

**Environment Variables:**

.. code-block:: bash

    export INDEXED_PROPERTIES=oauthId,email,externalUserId         # Which properties to index

**Default Configuration:**

- ``INDEXED_PROPERTIES``: ``["oauthId", "email", "externalUserId"]``

Precedence: an explicit ``with_indexed_properties()`` call beats the
environment variable, which beats the library default.

.. note::

   ``USE_PROPERTY_LOOKUP_TABLE=false``, ``Config(use_lookup_table=False)`` and
   ``with_legacy_property_index()`` were removed in 4.0 and fail at
   configure time with a pointer to :doc:`../migration/v4.0` ("One
   reverse-lookup mechanism"). ``USE_PROPERTY_LOOKUP_TABLE=true`` is ignored
   with a ``DeprecationWarning``.

.. note::

   These two lookup paths normalise case differently. The creator lookup
   (``Actor.get_from_creator()``) lowercases any identifier containing
   ``@`` before matching. The indexed-property lookup above matches
   verbatim — it does not lowercase. An application storing an email
   address as an indexed property should store it already lowercased, or a
   mixed-case lookup will miss.

Usage Example
~~~~~~~~~~~~~

Finding an actor by OAuth ID:

.. code-block:: python

    from actingweb.db import get_property

    # Get property database interface with configuration
    db_property = get_property(config)

    # Reverse lookup: find actor by OAuth ID
    actor_id = db_property.get_actor_id_from_property(
        name="oauthId",
        value="github:12345"
    )

    if actor_id:
        print(f"Found actor: {actor_id}")

The lookup happens automatically when you set indexed properties:

.. code-block:: python

    from actingweb.db import get_property

    # Get property database interface
    db_property = get_property(config)

    # Setting an indexed property creates lookup entry automatically
    db_property.set(
        actor_id="actor-123",
        name="oauthId",
        value="github:12345"
    )

    # Lookup table entry is created behind the scenes
    # You can now find the actor by this OAuth ID

Migration Guide
~~~~~~~~~~~~~~~

**New deployments** need nothing: on a store with no properties yet the first
start marks every indexed name ready.

**Startup check.** ``ActingWebApp.check_ready()`` (called by
``integrate_flask`` and ``integrate_fastapi``) refuses to start when a
configured indexed name has property data but no backfill-complete marker.
It raises ``PropertyLookupNotReady`` naming the command that fixes it. The
marker is kept per name on both backends, together with a record of the
indexed-name set the last passing start saw, so adding a name later, or
dropping one for a deploy and restoring it, is refused until that name is
backfilled again.

**Every process on a store configures the same names.** The recorded set is
the last passing start's, whichever process made it (or the union a
``backfill --apply`` or ``mark-complete --apply`` wrote). A process with a
non-empty indexed set that lacks a name (an older version during a rollout, a worker with its own
configuration) writes that name's values with no lookup rows and records the
smaller set, and the next start that has the name refuses until it is
backfilled again. To add an indexed name to a running deployment:

1. Deploy the version that adds it. Its first start refuses, naming the name;
   the old version keeps serving.
2. Run ``actingweb-property-lookup backfill --apply`` and start the new
   version. While any old-version process can still start (a Lambda cold
   start, an autoscaled instance), that start records the smaller set and
   the next new-version start refuses again: finish the rollout before
   relying on new starts, or keep the old version from scaling out.
3. Once the last old-version process has stopped, run ``backfill --apply``
   once more: it indexes the values the old version wrote in between, and
   is idempotent for the rest. New starts pass from then on.

A DynamoDB dry run keeps, in memory, one entry per distinct indexed value it
reads (that is how it predicts two actors sharing one); on a very large table
run ``report`` instead, or the dry run with ``--properties`` one name at a
time.

**Deployments with existing data** run the packaged command with the same
environment as the application:

.. code-block:: bash

    actingweb-property-lookup report                  # per name: rows, markers
    actingweb-property-lookup backfill                # dry run
    actingweb-property-lookup backfill --apply        # write rows, mark, record

The backfill is streaming, rate-limited (``--rps``, ``--read-rcu``),
resumable and idempotent, and reports (without overwriting) any value shared
by two actors (a row whose holder no longer holds the value is taken over,
counted as ``taken-over``); a name with a collision stays unmarked. On PostgreSQL it runs
in primary-key batches that commit alone (run it off-peak on a large table).
A deployment that already ran the 3.13 backfill can mark its names without
rescanning: ``mark-complete --apply`` (it refuses a name that has property
rows and no lookup rows unless ``--force``). ``unmark --apply`` removes a
marker. The marker is an operator assertion that the backfill ran: data
copied into a store by a tool, not written through the library, needs
``backfill --apply`` after the copy.

An application that never uses reverse lookup can call
``with_indexed_properties([])`` instead; nothing is read at startup.

See :doc:`../migration/v4.0` ("One reverse-lookup mechanism") for the full
upgrade path, including dropping the old ``property-index`` GSI and the v1
lookup table.

Size Limits
~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 40 30 30

   * - Configuration
     - DynamoDB Limit
     - PostgreSQL Limit
   * - Lookup Table
     - No limit (fixed-size digest key)
     - About 2.7 KB per value, after compression (the btree row limit of the
       ``(property_name, value)`` key)

On DynamoDB indexed values of any length work. On PostgreSQL the lookup
table's primary key is a btree on ``(property_name, value)``, and the
database refuses a key row larger than about 2,704 bytes after compression.
A large indexed value may exceed it. Writing such a value then raises
``DbError``, because the property and its lookup row succeed or fail
together, and ``actingweb-property-lookup backfill`` reports existing ones as
``UNINDEXABLE`` and leaves the name unmarked until the value is shortened.
Index identifiers (emails, provider ids), not free text.

.. note::
   On DynamoDB, lookup rows are keyed by a SHA-256 digest of
   ``(property name, value)`` and the plaintext value is **not stored** in
   the lookup table — this removes any value-size limit and keeps
   personally identifiable values (emails, OAuth IDs) out of the lookup
   table entirely. Note this is pseudonymisation, not anonymisation: the
   properties table itself still stores values in plaintext.

**Practical Size Limits:**

Beyond those limits, consider these guidelines for optimal performance:

- **DynamoDB**: Hard limit of 400KB per item (applies to entire property record)
- **PostgreSQL**: No hard limit (TEXT column), but very large values impact query performance
- **Recommended**: Keep indexed property values under 10KB for best query performance
- **Performance impact**: Property values over 100KB may cause slower writes and increased memory usage

For extremely large data (>100KB), consider:

1. Storing the data in external storage (S3, Cloud Storage) and keeping only a reference in the property
2. Using a property list, which stores each item as its own row, so the row limit applies per item rather than to the whole dataset (an item over the limit raises ``ListItemTooLargeError``; see ``list_item_max_bytes`` above)
3. Using non-indexed properties for large values that don't require reverse lookups

Best Practices
~~~~~~~~~~~~~~

1. **Choose Indexed Properties Carefully:** Only index properties you need for reverse lookups (e.g., ``oauthId``, ``email``). Each indexed property creates lookup table entries.

2. **Test Configuration Changes:** Property lookup configuration requires restart. Test in staging before production.

3. **Monitor Lookup Table Size:** For DynamoDB, monitor lookup table size and provision adequate capacity. For PostgreSQL, normal table monitoring applies.

4. **Cleanup:** Lookup entries are automatically deleted when properties or actors are deleted. No manual cleanup needed.

Peer Profile Caching
--------------------

ActingWeb can automatically cache profile attributes from peer actors with established trust relationships. This is useful for displaying peer information (display names, emails, etc.) without making repeated API calls.

Configuration
~~~~~~~~~~~~~

Enable peer profile caching via the fluent API:

.. code-block:: python

    from actingweb.interface import ActingWebApp

    app = ActingWebApp(
        aw_type="urn:actingweb:example.com:myapp",
        fqdn="myapp.example.com"
    ).with_peer_profile(attributes=["displayname", "email", "description"])

**Parameters:**

- ``attributes``: List of property names to cache from peer actors.
  Default when enabled: ``["displayname", "email", "description"]``
  Pass an empty list to explicitly disable caching.

**Default Behavior:**

- Profile caching is **disabled by default**
- Must call ``with_peer_profile()`` to enable
- Profiles are stored in the ``peer_profiles`` attribute bucket

Automatic Profile Updates
~~~~~~~~~~~~~~~~~~~~~~~~~

When enabled, profiles are automatically updated:

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Event
     - Action
   * - Trust fully approved (local)
     - Fetch and cache peer profile
   * - Trust fully approved (remote)
     - Fetch and cache peer profile
   * - ``sync_peer()`` completion
     - Refresh cached profile
   * - Trust deleted
     - Delete cached profile

Accessing Peer Profiles
~~~~~~~~~~~~~~~~~~~~~~~

Use the TrustManager to access cached profiles:

.. code-block:: python

    # Get cached profile
    profile = actor.trust.get_peer_profile(peer_id)
    if profile:
        print(f"Connected with {profile.displayname}")
        print(f"Email: {profile.email}")

    # Manual refresh (sync)
    profile = actor.trust.refresh_peer_profile(peer_id)

    # Manual refresh (async - for FastAPI)
    profile = await actor.trust.refresh_peer_profile_async(peer_id)

**PeerProfile Attributes:**

- ``actor_id``: The actor caching this profile
- ``peer_id``: The peer whose profile is cached
- ``displayname``: Human-readable name
- ``email``: Contact email
- ``description``: Actor description
- ``extra_attributes``: Dict of additional configured attributes
- ``fetched_at``: ISO timestamp when profile was fetched
- ``fetch_error``: Error message if fetch failed

Error Handling
~~~~~~~~~~~~~~

Profile fetch failures are handled gracefully:

- If the peer is unavailable, a profile with ``fetch_error`` is stored
- Missing properties are stored as ``None``
- Store failures are logged but don't crash the trust approval flow
- 403/404 responses cache an empty profile to avoid retries

Best Practices
~~~~~~~~~~~~~~

1. **Choose Attributes Carefully:** Only cache attributes you actually need. Each attribute requires a property lookup on the peer.

2. **Handle Missing Data:** Profiles may have ``None`` values for attributes the peer doesn't have. Always check before using:

   .. code-block:: python

       if profile and profile.displayname:
           display_text = profile.displayname
       else:
           display_text = f"Peer {peer_id[:8]}..."

3. **Check for Errors:** The ``fetch_error`` field indicates if the last fetch failed:

   .. code-block:: python

       if profile and profile.fetch_error:
           logger.warning(f"Profile fetch failed: {profile.fetch_error}")

4. **Refresh When Needed:** Use ``refresh_peer_profile()`` after significant peer changes or if cached data might be stale.

Peer Capabilities Caching
-------------------------

ActingWeb can automatically cache methods and actions that peer actors expose. This is useful for discovering what RPC methods and state-modifying actions are available on trusted peers without making repeated API calls.

Configuration
~~~~~~~~~~~~~

Enable peer capabilities caching via the fluent API:

.. code-block:: python

    from actingweb.interface import ActingWebApp

    app = ActingWebApp(
        aw_type="urn:actingweb:example.com:myapp",
        fqdn="myapp.example.com"
    ).with_peer_capabilities(enable=True, max_age_seconds=3600)

**Parameters:**

- ``enable``: Boolean to enable/disable capabilities caching. Default: ``True`` when called.
- ``max_age_seconds``: Maximum age (in seconds) before cached capabilities are considered stale and refetched during ``sync_peer()``. Default: ``3600`` (1 hour). Set to ``0`` to always refetch.

**Default Behavior:**

- Capabilities caching is **disabled by default**
- Must call ``with_peer_capabilities()`` to enable
- Capabilities are stored in the ``peer_capabilities`` attribute bucket

Automatic Capabilities Updates
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

When enabled, capabilities are automatically updated:

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Event
     - Action
   * - Trust fully approved (local)
     - Fetch and cache peer methods/actions
   * - Trust fully approved (remote)
     - Fetch and cache peer methods/actions
   * - ``sync_peer()`` completion
     - Refresh cached capabilities (only if cache is older than ``max_age_seconds``)
   * - ``sync_peer(force_refresh=True)``
     - Always refresh cached capabilities, bypassing staleness check
   * - Trust deleted
     - Delete cached capabilities

Accessing Peer Capabilities
~~~~~~~~~~~~~~~~~~~~~~~~~~~

Use the TrustManager to access cached capabilities:

.. code-block:: python

    # Get all cached capabilities
    capabilities = actor.trust.get_peer_capabilities(peer_id)
    if capabilities:
        print(f"Methods: {capabilities.get_method_names()}")
        print(f"Actions: {capabilities.get_action_names()}")

        # Get specific method
        method = capabilities.get_method("get_data")
        if method:
            print(f"{method.name}: {method.description}")
            print(f"Input schema: {method.input_schema}")

    # Convenience methods for methods/actions only
    methods = actor.trust.get_peer_methods(peer_id)
    actions = actor.trust.get_peer_actions(peer_id)

    # Manual refresh (sync)
    capabilities = actor.trust.refresh_peer_capabilities(peer_id)

    # Manual refresh (async - for FastAPI)
    capabilities = await actor.trust.refresh_peer_capabilities_async(peer_id)

**CachedCapability Attributes:**

- ``name``: Method or action name
- ``description``: Human-readable description
- ``input_schema``: JSON Schema for parameters (optional)
- ``output_schema``: JSON Schema for return value (optional)
- ``capability_type``: ``"method"`` or ``"action"``

**CachedPeerCapabilities Attributes:**

- ``actor_id``: The actor caching this data
- ``peer_id``: The peer whose capabilities are cached
- ``methods``: List of CachedCapability objects for methods
- ``actions``: List of CachedCapability objects for actions
- ``fetched_at``: ISO timestamp when capabilities were fetched
- ``fetch_error``: Error message if fetch failed

Error Handling
~~~~~~~~~~~~~~

Capabilities fetch failures are handled gracefully:

- If the peer is unavailable, a capabilities object with ``fetch_error`` is stored
- 404 responses for ``/methods`` or ``/actions`` are normal (peer may not support them)
- Store failures are logged but don't crash the trust approval flow

Best Practices
~~~~~~~~~~~~~~

1. **Enable Only When Needed:** Capabilities caching adds network requests during trust establishment. Enable only if you need to discover peer methods/actions.

2. **Handle Missing Capabilities:** Check that methods/actions exist before using:

   .. code-block:: python

       method = capabilities.get_method("expected_method")
       if method:
           # Method is available, safe to call
           pass

3. **Check for Errors:** The ``fetch_error`` field indicates if the last fetch failed:

   .. code-block:: python

       if capabilities and capabilities.fetch_error:
           logger.warning(f"Capabilities fetch failed: {capabilities.fetch_error}")

4. **Refresh When Needed:** Use ``refresh_peer_capabilities()`` if cached data might be stale or after a peer upgrade.

Peer Permissions Caching
^^^^^^^^^^^^^^^^^^^^^^^^

When peer permissions caching is enabled, the library automatically caches what permissions
peer actors have granted to your actor. This enables efficient permission checking without
network requests.

.. code-block:: python

    from actingweb.interface import ActingWebApp

    app = ActingWebApp(
        aw_type="urn:actingweb:example.com:myapp",
        fqdn="myapp.example.com"
    ).with_peer_permissions(
        enable=True,
        auto_delete_on_revocation=True,  # Delete replica data the new grant hides
        notify_peer_on_change=True       # Auto-notify peers when their permissions change
    )

**Parameters:**

- ``enable``: Boolean to enable/disable permissions caching. Default: ``True`` when called.
- ``auto_delete_on_revocation``: When ``True``, a permission callback deletes from the
  peer's replica in ``RemotePeerStore`` what the peer's new grant no longer lets this
  actor read (scalars and lists), for a peer whose whole ``properties`` target this
  actor subscribes to. See `Auto-Delete on Permission Revocation`_. Default: ``False``.
- ``notify_peer_on_change``: When ``True``, automatically notify peers when their
  permissions change by sending a callback to their ``/callbacks/permissions/{actor_id}``
  endpoint. This is fire-and-forget (failures are logged but don't block the store
  operation). Default: ``True``.

**Default Behavior:**

- Permissions caching is **disabled by default**
- Must call ``with_peer_permissions()`` to enable
- Permissions are stored in the ``_peer_permissions`` attribute bucket (note the ``_`` prefix for library-internal buckets)
- Auto-delete on revocation is **disabled by default**
- Notify peer on change is **enabled by default**

Automatic Permission Updates
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

When enabled, permissions are automatically updated:

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Event
     - Action
   * - Trust fully approved
     - Fetch and cache peer's granted permissions
   * - ``sync_peer()`` completion
     - Refresh cached permissions
   * - Permission callback received
     - Update cached permissions (with change detection)
   * - Permission changed (with ``auto_delete_on_revocation=True``)
     - Delete the replica's data the new grant no longer lets this actor read
   * - Permissions stored (with ``notify_peer_on_change=True``)
     - Send callback to peer's ``/callbacks/permissions/{actor_id}``
   * - Trust deleted
     - Delete cached permissions

Auto-Delete on Permission Revocation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

When ``auto_delete_on_revocation=True`` is set, a permission callback that changes
the peer's property rules removes from the peer's replica what this actor may no
longer read. This is useful when you're caching remote peer data via subscription
callbacks and want to ensure that revoked data is cleaned up.

**How it works (4.0):**

1. When a permission callback arrives whose property rules differ from the stored
   copy, the library evaluates the **new grant as stored**, with the publisher's own
   matcher and path rules, against every name in the replica. It does not look at
   which patterns changed.
2. Every replica name (scalar or list) the new grant's patterns do not grant ``read``
   for, or that an exclusion covers, is deleted. An object the grant still admits is
   rewritten without its excluded parts. So a pattern removed, a pattern added to
   ``excluded_patterns`` and ``read`` dropped from a pattern that stays all delete
   data.
3. The ``permission_changes`` dict passed to the callback hook says what was deleted
   (``deleted_names``) and, when nothing was evaluated, why (``not_evaluated``).

**Example:** If the old grant read ``["memory_*", "profile_*"]`` and the new one
reads ``["memory_*", "profile_*"]`` with ``excluded_patterns: ["profile_private"]``,
the replica's ``profile_private`` (a list or a scalar) is deleted, and
``deleted_names`` is ``["profile_private"]`` while ``revoked_patterns`` stays empty.

**Limits:**

- A peer this actor subscribes to on its ``properties`` target, at any level, is
  covered.
- When this actor also subscribes to another target of the same peer (its data is
  stored in the same replica), only the lists matching a pattern the grant dropped,
  and that the new grant no longer lets this actor read, are deleted (as before
  4.0), and a change that drops no pattern deletes nothing (``not_evaluated``
  says why): the property grant does not decide the other target's names, and the
  replica does not record which subscription stored a key.
- A grant the library cannot evaluate deletes nothing (``not_evaluated`` names the
  reason, and a WARNING is logged): one with no property rules, rules in the
  ``allowed``/``denied`` shape, rules without ``patterns`` or ``operations``, or
  patterns or operations that are not lists.
- The same evaluation runs when a permission query or ``sync_peer()`` stores a new
  copy, and only when the copy it evaluated is still the stored one.
- A deleted grant override sends a permission callback (the peer is back on its trust
  type's default), so a narrower default is evaluated the same way.

**Callback Hook Data:**

When handling permission callbacks, the hook data includes a ``permission_changes`` dict:

.. code-block:: python

    @app.callback_hook("permissions")
    def on_permissions_callback(actor, name, data):
        changes = data.get("permission_changes", {})

        if changes.get("is_initial"):
            print("First permission callback from this peer")

        if changes.get("deleted_names"):
            # What auto_delete_on_revocation removed from the replica
            print(f"Deleted from the replica: {changes['deleted_names']}")

        if changes.get("not_evaluated"):
            print(f"Replica not cleaned: {changes['not_evaluated']}")

        if changes.get("granted_patterns"):
            print(f"Newly granted: {changes['granted_patterns']}")

        return True

``permission_changes`` carries ``is_initial``, ``granted_patterns``,
``revoked_patterns`` (patterns that disappeared from the grant) and
``has_revocations``. Since 4.0 it also carries ``deleted_names`` (the replica names
deleted or rewritten, empty unless ``auto_delete_on_revocation`` is on; a deletion
caused by an exclusion or a dropped ``read`` is listed here, never in
``revoked_patterns``) and ``not_evaluated`` (why the grant could not be evaluated,
else ``None``).
``has_revocations`` stays the grant comparison, and is also true when something was
deleted. A hook that derives what to delete from ``revoked_patterns`` should read
``deleted_names`` instead: the library has already deleted those names.

Accessing Peer Permissions
~~~~~~~~~~~~~~~~~~~~~~~~~~

Use the PeerPermissionStore to check cached permissions:

.. code-block:: python

    from actingweb.peer_permissions import get_peer_permission_store

    store = get_peer_permission_store(actor.config)

    # Get cached permissions
    perms = store.get_permissions(actor.id, peer_id)
    if perms:
        # Check property access
        if perms.has_property_access("memory_travel", "read"):
            print("Can read memory_travel from peer")

        # Check method access
        if perms.has_method_access("sync_data"):
            print("Can call sync_data on peer")

        # Check tool access (MCP)
        if perms.has_tool_access("search"):
            print("Can use search tool on peer")

**PeerPermissions Attributes:**

- ``actor_id``: The actor caching this data
- ``peer_id``: The peer who granted permissions
- ``properties``: Property permission patterns and operations
- ``methods``: Allowed/denied method patterns
- ``actions``: Allowed/denied action patterns
- ``tools``: Allowed/denied tool patterns (MCP)
- ``resources``: Allowed/denied resource patterns (MCP)
- ``prompts``: Allowed prompt patterns (MCP)
- ``fetched_at``: ISO timestamp when permissions were fetched
- ``fetch_error``: Error message if fetch failed

**Permission Check Methods:**

- ``has_property_access(name, operation)``: Check property permission (operation: read, write, subscribe, delete)
- ``has_method_access(name)``: Check method permission
- ``has_action_access(name)``: Check action permission
- ``has_tool_access(name)``: Check tool permission (MCP)
- ``has_resource_access(uri)``: Check resource permission (MCP)
- ``has_prompt_access(name)``: Check prompt permission (MCP)

Permission Callbacks
~~~~~~~~~~~~~~~~~~~~

When a peer modifies permissions granted to your actor, they can send a permission
callback to notify you immediately. This requires the ``permissioncallback`` option
to be advertised in the peer's ``/meta/actingweb/supported`` endpoint. Since 4.0
an ActingWeb actor advertises ``permissioncallback`` and ``permissionquery``
whenever it serves the endpoints, which is always, not only with caching on.

The callback is sent to::

    POST /{your_actor_id}/callbacks/permissions/{peer_actor_id}

The library automatically handles these callbacks and updates the local cache.

**Effective Permissions in Callbacks:**

Permission callbacks send the full *effective* permissions — base trust-type defaults
merged with per-trust overrides. This ensures the receiving peer can accurately detect
what changed. The ``GET /{actor_id}/permissions/{peer_id}`` endpoint also returns
effective permissions for consistency.

**Incremental Sync on Permission Grant:**

When a permission callback grants access to new property patterns, the library performs
an incremental sync — fetching only the newly granted properties instead of a full
``sync_peer()`` call. This reduces HTTP requests from ~7 to 1-2 per permission grant.

Best Practices
~~~~~~~~~~~~~~

1. **Enable for MCP Applications:** Permission caching is particularly useful for MCP applications that need to check tool/resource permissions frequently.

2. **Handle Missing Permissions:** Always check for permissions before operations:

   .. code-block:: python

       perms = store.get_permissions(actor.id, peer_id)
       if perms and perms.has_property_access("data", "read"):
           # Safe to read
           pass
       else:
           # No cached permissions or access denied
           pass

3. **Graceful Degradation:** If permissions aren't cached, fall back to synchronous fetch or deny access.

4. **Refresh When Needed:** Use manual fetch if cached permissions might be stale:

   .. code-block:: python

       from actingweb.peer_permissions import fetch_peer_permissions_async

       perms = await fetch_peer_permissions_async(actor.id, peer_id, actor.config)

**Permission Query Endpoint:**

The library provides a built-in handler for the ``GET /{actor_id}/permissions/{peer_id}``
endpoint. This allows peers to proactively query what permissions they've been granted,
supporting initial discovery and refresh scenarios.

The endpoint is automatically available when using the ActingWeb framework and requires
no additional configuration. Peers must have a valid trust relationship to query permissions.

This pull-based query endpoint complements the push-based permission callback mechanism,
forming a robust hybrid architecture for permission discovery and synchronization

FastAPI Performance Tuning
--------------------------

When using FastAPI integration, you can configure the thread pool size to optimize performance for your deployment scenario.

Thread Pool Configuration
~~~~~~~~~~~~~~~~~~~~~~~~~~

ActingWeb uses a thread pool to execute synchronous handlers (database operations, HTTP requests) without blocking the async event loop:

.. code-block:: python

    from actingweb.interface import ActingWebApp

    app = ActingWebApp(
        aw_type="urn:actingweb:example.com:myapp",
        fqdn="myapp.example.com"
    ).with_thread_pool_workers(20)

**Tuning Guidelines:**

.. list-table::
   :header-rows: 1
   :widths: 30 15 55

   * - Deployment Scenario
     - Workers
     - Rationale
   * - Default
     - 10
     - Suitable for most applications
   * - Low traffic / Lambda
     - 5-10
     - Reduces memory overhead, matches Lambda concurrency
   * - High traffic / Container
     - 20-50
     - Handles more concurrent requests
   * - Container (CPU-bound)
     - 2-5 per CPU core
     - Balances CPU utilization
   * - Development
     - 5
     - Minimal resource usage

**Memory Overhead:** Approximately 8MB per worker thread on average.

**Valid Range:** 1-100 workers (enforced by validation).

Lambda Deployment
~~~~~~~~~~~~~~~~~

When deploying to AWS Lambda or other serverless platforms, ActingWeb automatically detects the environment and issues a warning if asynchronous subscription callbacks are enabled (the default). This is because fire-and-forget callbacks may be lost when the Lambda function freezes after returning a response.

**Recommended Lambda Configuration:**

.. code-block:: python

    from actingweb.interface import ActingWebApp

    app = ActingWebApp(
        aw_type="urn:actingweb:example.com:myapp",
        fqdn="myapp.example.com"
    ).with_sync_callbacks(enable=True)  # Required for Lambda
     .with_thread_pool_workers(5)       # Optional: reduce memory usage

**Detection:** The library automatically detects Lambda via these environment variables:

- ``AWS_LAMBDA_FUNCTION_NAME``
- ``AWS_EXECUTION_ENV`` (starts with ``AWS_Lambda_``)

**Warning Message:** If running in Lambda without sync callbacks, you'll see::

    WARNING: Running in AWS Lambda with async subscription callbacks enabled.
    Fire-and-forget callbacks may be lost when Lambda function freezes.
    Consider enabling sync callbacks with .with_sync_callbacks()

**Why Sync Callbacks for Lambda:**

- Lambda freezes execution after the response is sent
- Asynchronous (fire-and-forget) callbacks may not complete before freeze
- Synchronous callbacks block until HTTP request completes
- Guarantees callback delivery before function freeze

Logging and Request Correlation
---------------------------------

ActingWeb provides comprehensive logging with automatic request correlation, making it easy to trace requests across distributed actor-to-actor communication.

Quick Setup
~~~~~~~~~~~

.. code-block:: python

    from actingweb.logging_config import (
        configure_actingweb_logging,
        enable_request_context_filter
    )
    import logging

    # Configure base logging
    configure_actingweb_logging(logging.INFO)

    # Enable automatic context injection
    enable_request_context_filter()

This configuration automatically adds request context to every log statement::

    2024-01-15 10:23:45,123 [a1b2c3d4:actor123:peer456] actingweb.handlers:INFO: Property updated

Where:

- ``a1b2c3d4``: Request ID (last 8 chars)
- ``actor123``: Actor handling the request
- ``peer456``: Peer making the request (or ``-`` if creator/trustee)

Convenience Functions
~~~~~~~~~~~~~~~~~~~~~

Pre-configured logging setups:

.. code-block:: python

    from actingweb.logging_config import (
        configure_production_logging,
        configure_development_logging,
        configure_testing_logging
    )

    # Production: WARNING level, minimal output
    configure_production_logging()

    # Development: DEBUG level, verbose output
    configure_development_logging()

    # Testing: WARNING level, suppress most output
    configure_testing_logging()

Per-Component Configuration
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Control logging levels for specific components:

.. code-block:: python

    configure_actingweb_logging(
        level=logging.INFO,            # Default level
        db_level=logging.WARNING,      # Database operations
        auth_level=logging.INFO,       # Authentication
        handlers_level=logging.INFO,   # Request handlers
        proxy_level=logging.DEBUG      # Peer communication
    )

Request Correlation
~~~~~~~~~~~~~~~~~~~

ActingWeb automatically tracks requests through multiple layers:

1. **Incoming Requests**: Extract or generate request ID from ``X-Request-ID`` header
2. **Request Context**: Store request ID, actor ID, and peer ID
3. **Logging**: Automatically inject context into every log statement
4. **Outgoing Requests**: Propagate request IDs to peer actors with parent tracking

This enables easy grepping and request chain tracing:

.. code-block:: bash

    # Find all logs for a specific request
    grep "a1b2c3d4" application.log

    # Find all logs for a specific actor
    grep ":actor123:" application.log

    # Find child requests
    grep "parent_id=a1b2c3d4" application.log

Environment Variables
~~~~~~~~~~~~~~~~~~~~~

Configure logging via environment:

.. code-block:: bash

    export ACTINGWEB_LOG_LEVEL=INFO
    export ACTINGWEB_DB_LOG_LEVEL=WARNING

Legacy Configuration
~~~~~~~~~~~~~~~~~~~~

- ``logLevel``: ``DEBUG``, ``INFO``, or ``WARN``; can be overridden with env var ``LOG_LEVEL``

For detailed information including grepping patterns, request chain tracing, and framework integration, see :doc:`../guides/logging-and-correlation`.

Environment Variables
---------------------

Convenience env vars read by the interface layer:

- ``APP_HOST_FQDN``: Default for ``fqdn`` if not provided.
- ``APP_HOST_PROTOCOL``: Default for ``proto`` if not provided.
- ``LOG_LEVEL``: Overrides logging level.
- ``APP_BOT_TOKEN``, ``APP_BOT_EMAIL``, ``APP_BOT_SECRET``, ``APP_BOT_ADMIN_ROOM``: Used by ``with_bot()``.

URLs and Base Paths
-------------------

- ``root``: Computed as ``{proto}{fqdn}/``. Templates receive ``actor_root`` and ``actor_www`` (see :doc:`../guides/web-ui`).
- Deployments under a base path are supported by integrations; avoid relative paths in templates.

MCP Capability
--------------

- Toggle with ``ActingWebApp.with_mcp(enable=True|False)``.
- When enabled, ``mcp`` appears in supported options returned by meta discovery.
- Set the server name announced in the MCP initialise handshake, and
  reported by ``GET /mcp`` and ``GET /mcp/info``, with
  ``with_mcp(server_name="emm")``. Some clients use this as the default tool
  prefix (``emm:search`` vs ``actingweb:search``). Defaults to ``"actingweb"``.
  The first call sets the process-wide name; later changes won't rename
  already-created per-actor servers.
- Set a server-level orientation string with
  ``with_mcp(instructions="Start with the how_to_use() tool")``. It is emitted
  on the MCP ``InitializeResult.instructions`` field and shown to the LLM on
  initial connection — useful for pointing a new client at an entry-point tool.
  Like ``server_name``, the first call wins for the process-wide singleton.
- Set the version announced as ``serverInfo.version`` in the initialise
  handshake with ``with_mcp(server_version="2.3.1")`` (4.0; any non-empty
  string). Unset, it is the ActingWeb library's version, and
  ``with_app_version()`` does not change it. ``initialize`` is answered
  without authentication unless ``require_auth_for_initialize=True``, so the
  version is public.
- A later ``with_mcp()`` call changes only the options it names; the others
  keep what an earlier call set.
- ``with_mcp(require_auth_for_initialize=True)`` challenges an
  unauthenticated ``initialize`` with 401 and the ``WWW-Authenticate``
  header (503 when the token store is down), so a client starts its OAuth
  flow at the handshake. Off by default: the handshake is answered and the
  first authenticated method is challenged.
- ``with_mcp(require_pkce=False)`` restores the 4.0.0rc1 PKCE rule of the
  built-in authorisation server (a challenge from public clients only, at
  the authorise step). The default requires one from every client; see
  :doc:`../guides/oauth2-setup`.
- Resources declared with a URI template (``@mcp_resource(uri_template=
  "notes://{id}")``) are listed by ``resources/templates/list`` as
  ``uriTemplate``, under the same permissions, and stay in
  ``resources/list`` as well.
- ``/.well-known/openid-configuration`` serves the same document as
  ``/.well-known/oauth-authorization-server``, for clients that look only
  there.

Notes
-----

- Always use ``ActorInterface`` in applications; the internal ``Actor`` class is for framework use.
- Prefer property lists for large or growing collections; see :doc:`../sdk/developer-api` for guidance.
