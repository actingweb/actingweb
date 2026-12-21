===========================
Database Backends Reference
===========================

ActingWeb supports two production-ready database backends: **DynamoDB** and **PostgreSQL**.
This document provides a detailed comparison to help you choose the right backend for your use case.

Quick Comparison
----------------

.. list-table::
   :header-rows: 1
   :widths: 25 35 40

   * - Feature
     - DynamoDB
     - PostgreSQL
   * - **Setup Complexity**
     - Low (auto-creates tables; disable via ``AWS_DB_AUTO_CREATE_TABLES=false`` in production)
     - Medium (requires Alembic migrations)
   * - **Local Development**
     - DynamoDB Local (Docker)
     - PostgreSQL (Docker or native install)
   * - **Installation**
     - ``pip install 'actingweb[dynamodb]'``
     - ``pip install 'actingweb[postgresql]'``
   * - **Scaling**
     - Automatic, serverless
     - Manual (vertical/horizontal scaling)
   * - **Cost Model**
     - Pay-per-request or provisioned throughput
     - Instance-based (compute + storage)
   * - **Query Flexibility**
     - Key-based with Global Secondary Indexes
     - Full SQL with JOINs, aggregations, CTEs
   * - **Latency (local)**
     - Higher (network overhead to AWS)
     - Lower (direct database connection)
   * - **Latency (same region)**
     - Very low (<10ms)
     - Very low (<5ms)
   * - **Production Management**
     - Fully managed by AWS
     - Self-managed or RDS/Cloud SQL
   * - **Multi-region**
     - Built-in global tables
     - Manual replication (streaming/logical)
   * - **Transactions**
     - Limited (single table, conditions)
     - Full ACID transactions
   * - **Backup/Restore**
     - Point-in-time recovery built-in
     - pg_dump or continuous archiving
   * - **TTL/Cleanup**
     - Built-in automatic TTL deletion (enable TTL on ``attributes.ttl_timestamp``)
     - Self-contained opportunistic purge (no cron required)
   * - **Connection Pooling**
     - Not applicable (HTTP API)
     - Built-in (psycopg3 ConnectionPool)

When to Use DynamoDB
--------------------

**Best For:**

- **AWS-centric deployments**: Already using AWS Lambda, API Gateway, etc.
- **Global distribution**: Need multi-region active-active setup with minimal effort
- **Variable traffic**: Traffic patterns with large spikes or long idle periods
- **Serverless architecture**: Zero server management, automatic scaling
- **Key-value workloads**: Simple lookups by actor ID, property name, trust relationship
- **Pay-per-use economics**: Want to pay only for actual usage, not idle capacity

**Advantages:**

1. **Zero administration**: No servers to manage, no capacity planning
2. **Automatic scaling**: Handles traffic spikes without intervention
3. **Global tables**: Multi-region replication with conflict resolution
4. **Built-in TTL**: Automatic cleanup of expired data
5. **On-demand pricing**: Pay only for requests (or use provisioned capacity)
6. **High availability**: 99.99% SLA within region, 99.999% for global tables

**Considerations:**

1. **Cost at scale**: Can become expensive with sustained high traffic (>100k requests/day)
2. **AWS lock-in**: Difficult to migrate away from AWS ecosystem
3. **Index management**: Global Secondary Indexes have cost and design implications

**Example Use Cases:**

- Serverless web application on AWS Lambda
- Mobile backend with global user base
- IoT platform with burst traffic patterns
- Microservices with variable load

When to Use PostgreSQL
----------------------

**Best For:**

- **Predictable traffic**: Steady load or known capacity requirements
- **Cost optimization**: High-traffic apps where instance-based pricing is cheaper
- **Multi-cloud/on-prem**: Want to avoid cloud vendor lock-in
- **Existing PostgreSQL expertise**: Team already knows PostgreSQL
- **Transaction requirements**: Need complex multi-table transactions

**Advantages:**

1. **Lower latency**: Direct connection pool reduces overhead
2. **Cost efficiency**: Fixed monthly cost regardless of request volume
3. **Rich ecosystem**: Extensive tools, extensions (PostGIS, full-text search, etc.)
4. **ACID transactions**: Full transactional guarantees across operations
5. **No vendor lock-in**: Works on any cloud or on-premises
6. **Advanced features**: Triggers, stored procedures, custom functions

**Considerations:**

1. **Manual scaling**: Must provision capacity and handle scaling yourself
2. **Database management**: Need to manage backups, updates, monitoring
3. **Connection limits**: Connection pooling required for high concurrency
4. **Migration setup**: Must run Alembic migrations before first use
5. **TTL cleanup**: Handled by the library's self-contained opportunistic purge
   (see `Expired Token Cleanup (TTL)`_); no pg_cron required for ActingWeb's own
   token tables

**Example Use Cases:**

- Traditional web application with steady traffic
- Reporting/analytics requirements
- Multi-tenant SaaS application
- Enterprise deployment with on-premises requirements

Performance Characteristics
---------------------------

Actor Operations
~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 30 20 20 30

   * - Operation
     - DynamoDB
     - PostgreSQL
     - Notes
   * - Actor create
     - 5-15ms
     - 2-5ms
     - PostgreSQL faster for local/same-region
   * - Actor read
     - 5-10ms
     - 1-3ms
     - Both very fast for key-based lookup
   * - Actor update
     - 5-10ms
     - 2-4ms
     - PostgreSQL slightly faster
   * - Property write
     - 5-10ms
     - 1-3ms
     - PostgreSQL benefits from connection pooling
   * - Property read
     - 5-10ms
     - 1-2ms
     - Both efficient for primary key lookup
   * - Trust list
     - 10-20ms
     - 2-5ms
     - PostgreSQL better for complex queries

Scaling Characteristics
~~~~~~~~~~~~~~~~~~~~~~~

**DynamoDB:**

- Horizontal scaling: Automatic partition management
- Read capacity: Auto-scales to millions of requests/second
- Write capacity: Auto-scales to millions of requests/second
- Latency: Consistent regardless of table size
- Limits: 400KB item size, 100 items and 4 MB per transaction

**PostgreSQL:**

- Vertical scaling: Larger instances for more CPU/RAM
- Horizontal scaling: Read replicas, sharding (manual setup)
- Connection pooling: Essential for Lambda/serverless (use external pool like RDS Proxy)
- Latency: Can degrade with very large tables without proper indexing
- Limits: 1GB per row, no practical transaction limit

Cost Analysis
-------------

Example: 1 million requests/day
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**DynamoDB Costs (us-east-1):**

.. code-block:: text

    On-Demand Pricing:
    - 1M writes/day × $1.25/million = $1.25/day = $37.50/month
    - 3M reads/day × $0.25/million = $0.75/day = $22.50/month
    - Storage: 10GB × $0.25/GB = $2.50/month
    Total: ~$63/month

    Provisioned Capacity (if steady load):
    - 12 WCU × 730 hours × $0.00065 = $5.69/month
    - 35 RCU × 730 hours × $0.00013 = $3.32/month
    - Storage: 10GB × $0.25/GB = $2.50/month
    Total: ~$12/month (62% savings with provisioned)

With creator uniqueness on (the default since 4.0) an actor create, delete or
creator change costs about 4-6 write units on DynamoDB instead of 1 (see
:ref:`creator-uniqueness-backends`); the figures above assume the opt-out.

**PostgreSQL Costs (AWS RDS):**

.. code-block:: text

    db.t4g.small (2 vCPU, 2GB RAM):
    - Instance: $0.017/hour × 730 hours = $12.41/month
    - Storage: 20GB SSD × $0.115/GB = $2.30/month
    - Backup storage: 20GB × $0.095/GB = $1.90/month
    Total: ~$17/month

    db.t4g.medium (2 vCPU, 4GB RAM):
    - Instance: $0.034/hour × 730 hours = $24.82/month
    - Storage: 50GB SSD × $0.115/GB = $5.75/month
    - Backup storage: 50GB × $0.095/GB = $4.75/month
    Total: ~$35/month

**Analysis**: For this traffic level, PostgreSQL is more cost-effective. DynamoDB becomes competitive only with:
- Highly variable traffic (benefit from on-demand)
- Global replication requirements
- Zero-ops preference (worth the premium)

Expired Token Cleanup (TTL)
---------------------------

ActingWeb's SPA/mobile session tokens (the ``/oauth/spa/token`` flow) are stored
in the ``attributes`` table with a ``ttl_timestamp``. Access tokens are
short-lived (1 hour); refresh tokens rotate, and a *used* refresh token's TTL is
shortened to a bounded reuse-detection window (``SPA_REFRESH_TOKEN_REUSE_WINDOW``,
2 days) so consumed tokens do not accumulate. Expired rows still need to be
deleted from storage. How that happens depends on the backend:

**PostgreSQL — automatic, no configuration required.**
The library purges expired token rows itself. The ``/oauth/spa/token`` endpoint
opportunistically calls ``OAuth2SessionManager.maybe_purge_expired_tokens()``,
which runs at most once per ``SPA_TOKEN_PURGE_INTERVAL`` (1 hour) per process and
issues a single set-based ``DELETE`` backed by the ``idx_attributes_ttl`` partial
index (cost scales with the number of expired rows, not table size). No pg_cron
or scheduled job is needed for ActingWeb's own token tables. Applications may
still call ``purge_expired_tokens()`` directly from a scheduled job if they want
a deterministic cadence.

**DynamoDB — enable native TTL on the table (one-time setup).**
DynamoDB deletes expired items automatically, but **TTL must be enabled on the
attributes table**, pointed at the ``ttl_timestamp`` attribute. The library does
not (and cannot reliably) enable this for you, and a full-table ``Scan`` to purge
is deliberately avoided, so without this step expired tokens are never removed,
and the chain-revoked marker buckets grow by one row per logout or revocation
with nothing warning about it.

.. important::

   Enabling TTL on the shared ``attributes`` table is **safe** even though that
   table also holds permanent data (internal store, cached values, application
   attributes). DynamoDB TTL deletes an item *only* when its ``ttl_timestamp``
   attribute is present and in the past. ActingWeb writes ``ttl_timestamp`` only
   for temporary data that is *meant* to expire — SPA access/refresh tokens,
   OAuth login sessions, mobile exchange tickets, state nonces, index
   entries, and the chain-revoked markers a logout or revocation writes
   (``spa_revoked_chains``, ``mcp_revoked_chains``, 5 minutes). Every permanent write goes through ``set_attr`` with no ``ttl``, so
   those items have **no** ``ttl_timestamp`` and are never eligible for TTL
   deletion. (If your own code calls ``set_attr(..., ttl_seconds=...)`` it is
   likewise opting that item into expiry — don't pass a TTL for data you want to
   keep.)

Enable it once per environment:

.. code-block:: bash

   aws dynamodb update-time-to-live \
       --table-name <PREFIX>_attributes \
       --time-to-live-specification "Enabled=true, AttributeName=ttl_timestamp"

The table name is ``<AWS_DB_PREFIX>_attributes`` (default prefix
``demo_actingweb``). TTL deletion is asynchronous (AWS removes items within ~48h
of expiry), which is fine for token cleanup. The ``ttl_timestamp`` is written
with a clock-skew buffer so items are never deleted before they are logically
expired.

Migration Between Backends
---------------------------

ActingWeb provides full migration tooling to switch backends without data loss.

DynamoDB → PostgreSQL
~~~~~~~~~~~~~~~~~~~~~

See :doc:`../guides/postgresql-migration` for complete migration guide.

**Summary:**

1. Install PostgreSQL and run Alembic migrations
2. Export DynamoDB data: ``python scripts/migrate_dynamodb_to_postgresql.py export``
3. Import to PostgreSQL: ``python scripts/migrate_dynamodb_to_postgresql.py import``
4. Validate: ``python scripts/migrate_dynamodb_to_postgresql.py validate``
5. Update configuration: ``DATABASE_BACKEND=postgresql``
6. Deploy and verify

**Downtime**: Can be zero with blue-green deployment strategy.

PostgreSQL → DynamoDB
~~~~~~~~~~~~~~~~~~~~~

Reverse migration is possible but requires custom export logic:

1. Export PostgreSQL to JSON (use ``pg_dump`` or custom script)
2. Transform data to DynamoDB format (handle composite keys)
3. Import using boto3 batch writes
4. Enable DynamoDB TTL on attributes table
5. Update configuration: ``DATABASE_BACKEND=dynamodb``

Implementation Details
----------------------

Table Schema Mapping
~~~~~~~~~~~~~~~~~~~~~

ActingWeb uses the same logical schema for both backends:

.. list-table::
   :header-rows: 1
   :widths: 20 30 30 20

   * - Table
     - Primary Key
     - DynamoDB Implementation
     - PostgreSQL Implementation
   * - actors
     - ``id``
     - Hash key: ``id``
     - Primary key: ``id``
   * - properties
     - ``(id, name)``
     - Hash key: ``id``, Range: ``name``
     - Composite key: ``(id, name)``
   * - attributes
     - ``(id, bucket_name)``
     - Hash key: ``id``, Range: ``bucket_name``
     - Composite key: ``(id, bucket_name)``
   * - trusts
     - ``(id, peerid)``
     - Hash key: ``id``, Range: ``peerid``
     - Composite key: ``(id, peerid)``
   * - peertrustees
     - ``(id, peerid)``
     - Hash key: ``id``, Range: ``peerid``
     - Composite key: ``(id, peerid)``
   * - subscriptions
     - ``(id, peer_sub_id)``
     - Hash key: ``id``, Range: ``peer_sub_id``
     - Composite key: ``(id, peer_sub_id)``
   * - subscription_diffs
     - ``(id, subid_seqnr)``
     - Hash key: ``id``, Range: ``subid_seqnr``
     - Composite key: ``(id, subid_seqnr)``
   * - subscription_suspensions
     - ``(id, target_key)``
     - Hash key: ``id``, Range: ``target_key``
     - Composite key: ``(id, target_key)``
   * - property_lookup_v2
     - ``lookup_key``
     - Hash key: ``lookup_key`` (SHA-256 digest)
     - Primary key: ``lookup_key``

.. _required-dynamodb-tables:

Required DynamoDB tables
~~~~~~~~~~~~~~~~~~~~~~~~

By default the library creates any missing table on first use. Deployments
that manage tables via infrastructure-as-code set
``AWS_DB_AUTO_CREATE_TABLES=false`` and drop ``CreateTable``/``DescribeTable``
from the runtime IAM role — see :doc:`../migration/v3.13`. In that mode
**every table below must already exist**; the library will not create them
and (by design, to avoid an ``AccessDenied`` per accessor construction) will
not tell you they are missing.

All names take the ``AWS_DB_PREFIX`` prefix (default ``demo_actingweb``).

.. list-table::
   :header-rows: 1
   :widths: 34 22 22 22

   * - Table
     - Hash key
     - Range key
     - Required when
   * - ``<prefix>_actors``
     - ``id``
     - —
     - Always (GSI ``creator-index`` on ``creator``)
   * - ``<prefix>_attributes``
     - ``id``
     - ``bucket_name``
     - Always
   * - ``<prefix>_peertrustees``
     - ``id``
     - ``peerid``
     - Always
   * - ``<prefix>_properties``
     - ``id``
     - ``name``
     - Always (no GSI; reverse lookup uses the table below)
   * - ``<prefix>_subscriptions``
     - ``id``
     - ``peer_sub_id``
     - Always
   * - ``<prefix>_subscriptiondiffs``
     - ``id``
     - ``subid_seqnr``
     - Always
   * - ``<prefix>_subscription_suspensions``
     - ``id``
     - ``target_key``
     - Always
   * - ``<prefix>_trusts``
     - ``id``
     - ``peerid``
     - Always (GSI ``secret-index`` on ``secret``)
   * - ``<prefix>_property_lookup_v2``
     - ``lookup_key``
     - —
     - Always (reverse lookup; also holds the readiness markers)
   * - ``<prefix>_creators``
     - ``creator``
     - —
     - With creator uniqueness (the default; not with
       ``with_unique_creator(False)``)

Notes:

- ``<prefix>_creators`` is created by ``actingweb-unique-creators enable
  --apply`` when it does not exist, whatever the auto-create setting, and
  then filled; the role that runs the command needs ``DescribeTable`` and
  ``CreateTable`` for that. A deployment that declares its tables in a template can declare
  it there instead (hash key ``creator``, a string; no range key) before
  running the command, which then only fills it. Either way the application
  does not start until the command has written the backfill-complete item
  (see "Creator uniqueness" below).

- ``<prefix>_subscription_suspensions`` is easy to miss: before 3.13 its
  accessor had no auto-create guard, so long-lived deployments may never have
  created it. Since 4.0 a suspension check that cannot read the table is
  not taken for "not suspended": a write that has subscribers answers 503
  until the table exists. Deleting an actor, purging its relationships and
  creating one under an explicit id treat a missing table as holding no
  suspensions. Create it (leave auto-creation on, or create it with the
  others).
- ``<prefix>_subscriptiondiffs`` is read and written by every actor
  deletion and purge since 4.0; a missing table holds no diffs.
- ``<prefix>_property_lookup`` (v1, no ``_v2``) and the ``property-index``
  GSI on ``<prefix>_properties`` are no longer read (the legacy reverse
  lookup was removed in 4.0). Neither is created or required; drop them once
  the backfill is verified (:doc:`../migration/v4.0`, "One reverse-lookup
  mechanism").
- ``<prefix>_property_lookup_v2`` also holds reserved rows that record
  backfill readiness: ``#meta#backfill#<name>`` (one per indexed name) and
  ``#meta#configured`` (the indexed-name set the last passing start saw).
  Real keys are 64-character hex digests, so the reserved keys cannot
  collide. The startup check reads them with one consistent ``BatchGetItem``
  and writes them with ``PutItem`` (no ``DescribeTable``, no scan, except
  a paged ``Scan`` of the properties table, run only when a name is not
  marked, that stops at the first row belonging to an actor; it needs
  ``dynamodb:Scan`` on the properties table, and without it the check is
  refused as "could not be checked").
  The runtime role therefore needs ``BatchGetItem`` on the v2 table
  whatever the auto-create setting (the marker read happens at every
  start), and ``PutItem`` to write the markers, in addition to the actions
  listed in :doc:`../quickstart/configuration`.
- An indexed property write is one ``TransactWriteItems`` of up to three
  items (the property, its lookup row, and the old value's lookup row when
  the value changed), about twice the write units of a plain put. Writes of
  non-indexed names are plain puts. The transaction needs
  ``dynamodb:PutItem`` and ``dynamodb:DeleteItem`` on both the properties
  and the lookup table.
- All auto-created tables use ``PAY_PER_REQUEST`` billing.

Verify the precondition instead of reading source — run this with operator
credentials (the ones that *do* have ``DescribeTable``), using the same
``AWS_DB_PREFIX``/region as the app::

    poetry run python -m actingweb.db.verify_tables

    # Just print the required names, no AWS calls:
    poetry run python -m actingweb.db.verify_tables --list

It only reads — nothing is created. Exit code ``0`` means all present, ``1``
means one or more missing (each named), ``2`` means the check could not run.

PostgreSQL needs no equivalent: its schema is created by Alembic migrations
(``alembic upgrade head``).

Index Strategy
~~~~~~~~~~~~~~

**DynamoDB:**

- Global Secondary Indexes (GSI) for non-key lookups:
  ``actors`` has a GSI on the ``creator`` field, ``trusts`` on the
  ``secret`` field (token lookups).
- ``properties`` reverse lookups use the dedicated digest-keyed
  ``property_lookup_v2`` table; the properties table has no value GSI.

**PostgreSQL:**

- B-tree indexes on frequently queried columns:
  - ``CREATE INDEX idx_actors_creator ON actors(creator)``
  - ``CREATE INDEX idx_trusts_secret ON trusts(secret)``
  - ``CREATE INDEX idx_attributes_ttl ON attributes(ttl_timestamp)`` (for cleanup)
- A partial index for attribute list range reads (4.0, revision
  ``a7b8c9d0e1f2``): ``CREATE INDEX ix_attributes_list_rows ON attributes
  (id, bucket, name COLLATE "C") WHERE starts_with(name, 'list:')``
- ``attributes.bucket_name`` and ``attributes.name`` are ``TEXT`` since revision
  ``a7b8c9d0e1f2`` (an attribute list's item row name carries a rank key of up
  to 180 characters); ``check_ready()`` raises ``AttributeSchemaNotReady``
  until the revision is applied.
- A name index in byte order (4.1, revision ``b8c9d0e1f2a3``):
  ``CREATE INDEX ix_properties_name_c ON properties (id, name COLLATE "C")``.
  Version history reads an actor's versions by name range through it.
  ``check_ready()`` requires it on every deployment, with versioning on or
  off, and refuses an index of that name that is INVALID or defined
  otherwise (``PropertySchemaNotReady``) until ``alembic upgrade head``
  has built it.

Version history storage (4.1)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Versions live in a hidden partition of the properties table,
``{actor_id}$ver``, for attributes and list elements too: one marker row
per item (``vn/<scope>``), one head row per version (``v/<scope>/h/<id>``,
with the content when it is at most 4 KB) and, for larger content, body
rows of 350,000 bytes (``v/<scope>/c/<id>/<nnnn>``), and since 4.2 one
cut-off floor row per actor that mints a cut-off (``v/f/floor``). The store
uses only
``get``, ``set``, ``get_range``, ``get_last_in_range``, ``batch_delete`` and
the three conditional property writes, so a custom backend needs no new
method. ``get_range`` and ``get_last_in_range`` must compare names in byte
order, as the protocol states. Table scans (the orphan report, the
reverse-lookup backfill) read version rows too and grow with history.

Connection Management
~~~~~~~~~~~~~~~~~~~~~

**DynamoDB:**

- Stateless HTTP API (no connections to manage)
- PynamoDB handles retries and exponential backoff
- Works well with AWS Lambda (cold starts not affected)

**PostgreSQL:**

- Connection pooling via psycopg3 ``ConnectionPool``
- Default pool: min=2, max=10 connections
- Configure via environment variables:
  - ``PG_POOL_MIN_SIZE``
  - ``PG_POOL_MAX_SIZE``
  - ``PG_POOL_TIMEOUT``
- For AWS Lambda: Consider RDS Proxy for connection management

Fault Contract
~~~~~~~~~~~~~~

Since 4.0 both backends answer a database fault the same way, and
``actingweb.db.protocols`` states it once for every method:

- **Absence is an answer.** A read that finds nothing answers ``None``,
  ``[]`` or ``{}``.
- **A fault raises.** A throttle, a timeout, a lost connection or a query
  error raises ``actingweb.db.exceptions.DbError``, chained to the backend's
  exception. It is never answered like absence.
- **``strict=False`` folds.** Every ``get``, ``fetch`` and ``get_bucket``
  takes it: the fault is logged at ERROR and answered as absence. Only reads
  that display something pass it.
- **Deletes on a loaded handle are confirmed.** True means the row is gone
  after the call, including a row that was already absent; a fault raises.
- **Conditional operations keep their meaning.** ``delete_attr_conditional``,
  ``conditional_update_attr`` and the ``*_if_*`` methods answer True only
  when *this* call changed the row, which single-use consumption needs; a
  fault answers False for the two attribute methods (a caller tells the two
  apart with ``get_attr_strict``, or passes ``strict=True`` to
  ``conditional_update_attr``, which raises ``DbError`` from the backend's
  exception; a custom backend's ``conditional_update_attr`` must take the
  keyword: the subscriber's callback pending queue passes it, and a backend
  without it raises ``TypeError`` there). ``create_attr_if_absent`` and
  ``Attributes.delete_attr_if_data_equals`` **raise** ``DbError`` on a fault,
  because a retried create or a sweep must tell a lost race from an outage. A
  custom ``DbAttribute`` backend implements ``create_attr_if_absent`` (see
  :doc:`../migration/v4.0`); two callers writing identical data both get True,
  so a caller that needs one winner stores a nonce.
- **Conditional compares are by JSON value.** Every conditional attribute
  compare (``conditional_update_attr``, ``create_attr_if_absent``'s
  read-back, ``set_attr_if_data_equals`` and ``delete_attr_if_data_equals``)
  uses JSON value equality on both backends: key order and number spelling
  do not matter, and booleans, numbers, strings and null are distinct (a
  stored ``true`` is not ``1``). A custom backend must compare the same way;
  no parity test enforces it.
- **Writes raise.** A ``create``, ``modify`` or ``set`` that faults raises;
  False is kept for the documented refusals (missing arguments or handle, an
  id that is taken).
- **Sequence numbers are allocated atomically.**
  ``DbSubscription.increment_seq()`` adds 1 in one update and returns the new
  number, so concurrent changes to one subscription never share a number. A
  number that gets no diff stays a gap; the subscriber detects it at the next
  diff and polls or resyncs, as the protocol's "Callback Delivery Semantics"
  section describes.

Two library folds are deliberate: a subscription callback's handlers run at
most once (a fault recording the sequence after they ran is logged), and the
owner's sign-in sweeps the ``factory`` actors beside it on a best-effort basis
(a fault is logged and the next sign-in retries). ``DbSubscriptionSuspension
.is_suspended`` raises on a fault like every other read.

``Attributes.get_bucket()`` and ``get_attr()`` follow the same rule;
``InternalStore`` (``actor.store``) is the one wrapper that folds, and its
``loaded`` property tells an empty bucket from one that could not be read.

Both integrations answer a ``DbError`` that reaches them with **503**,
``Retry-After: 5`` and a fixed body
(``{"error": "temporarily_unavailable", ...}``); the exception text goes to
the log only. A backend error a retry cannot fix (a validation, size or
constraint error, or an attribute key another bucket holds:
``AttributeKeyCollision``) answers **500** without ``Retry-After``. Code
that builds its own answer for a fault (a webhook, a WebSocket handler, a
background job) asks ``actingweb.faults.classify_fault(exc)`` for the same
classification: retryable (with the delay), stored, permanent or conflict,
or ``None`` when the exception is not a store fault. Inside an MCP tool a
fault is answered as a tool result instead (see "When a Tool Fails" in the
MCP guide). One refusal a
retry does not clear still answers 503: an actor create or creator change
refused because creator uniqueness is on and the database does not enforce
it yet (an ERROR names ``actingweb-unique-creators enable --apply``).
``check_ready()`` stops an integrated application from starting in that
state; a creators table or ``ux_actors_creator`` index removed after
startup answers the same 503 until it is restored. ``CreatorTaken``,
a ``DbError`` subclass for a creator another actor holds, answers **409**: the
actor backends raise it under ``with_unique_creator()``, and PostgreSQL also
whenever the ``ux_actors_creator`` index exists (see
:ref:`creator-uniqueness-backends`).

.. _creator-uniqueness-backends:

Creator uniqueness
~~~~~~~~~~~~~~~~~~

By default (``with_unique_creator()``; ``with_unique_creator(False)`` opts out) each backend holds one actor per creator other
than ``trustee``, ``creator`` and the empty string (the rules are in
``actingweb.db.creator_rules``):

- **DynamoDB** keeps a ``<prefix>_creators`` table (hash key ``creator``,
  attribute ``actor_id``). An actor create puts the actor and the record in
  one ``TransactWriteItems``, each conditioned on not existing; a creator
  change updates the actor (conditioned on the old creator) and puts the new
  record in one transaction, then deletes the old record only if it names
  this actor; a delete removes the actor (conditioned on the creator it was
  loaded with, and re-read once if another process renamed it since), then
  the record of the creator it had, if it names it. A
  ``TransactionConflict`` is retried twice with the same client request
  token. ``actingweb-unique-creators enable`` creates and backfills the
  table and then writes the item ``#meta#backfill``, which the startup check
  requires.
- **PostgreSQL** relies on the partial unique index ``ux_actors_creator``
  on ``actors (creator) WHERE lower(creator) NOT IN ('trustee', 'creator',
  '')``, built ``CONCURRENTLY`` by ``actingweb-unique-creators enable``. It
  is not in the Alembic metadata, and ``migrations/env.py`` filters it out
  of autogenerate. ``ix_actors_creator`` stays: a parameterised
  ``creator = %s`` cannot use the partial index.

A closed account (4.2, a deferred deletion begun) has the creator
``#closed-<32 hex>``: a new random value per park, so it never collides, and
on DynamoDB no record is written for it (the park runs with uniqueness off,
as a hand-back does, then releases the old creator's record). On PostgreSQL
the parked value sits in ``ux_actors_creator`` like any other creator. The
factory and the trustee route refuse a creator of that form, and
``actingweb-unique-creators report`` lists closed accounts as ``closed``,
not as collisions.

Both implement ``replace_creator_holder`` (the sign-in's atomic swap from a
``factory`` actor to its successor), ``get_creator_holder`` (the
consistent lookup of the one holder) and ``release_stale_creator`` (the
sign-in's repair of a record whose actor is gone or renamed; PostgreSQL
has no separate record and returns False). ``python -m
actingweb.db.verify_tables`` includes the ``creators`` table by default
(``--no-unique-creator`` for an application that opts out).

Data Types
~~~~~~~~~~

**JSON Storage:**

- DynamoDB: Native map/list types
- PostgreSQL: JSONB column type (efficient binary storage)

**Timestamps:**

- Both: Unix epoch as BIGINT for consistency
- PostgreSQL: Could use native TIMESTAMP but uses BIGINT for compatibility

**Composite Keys:**

- DynamoDB: Separate hash and range key fields
- PostgreSQL: Concatenated with ``:`` separator (e.g., ``peerid:subid``)

Recommendations by Scenario
----------------------------

Serverless/Lambda Deployment
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Recommend: DynamoDB**

- Zero cold start impact (HTTP API)
- Automatic scaling with Lambda concurrency
- No connection management needed
- Pay-per-use aligns with Lambda pricing model

Traditional Server Deployment
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Recommend: PostgreSQL**

- Better cost efficiency for steady load
- Simpler connection management with long-lived processes
- Lower latency with persistent connections
- Easier debugging with SQL query logs

Multi-Region Deployment
~~~~~~~~~~~~~~~~~~~~~~~

**Recommend: DynamoDB Global Tables**

- Built-in multi-region replication
- Automatic conflict resolution
- <100ms cross-region latency
- PostgreSQL multi-region requires manual setup (streaming replication, logical replication)

High-Traffic Application (>1M requests/day)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Recommend: PostgreSQL** (if predictable traffic)

- Fixed monthly cost
- Better cost efficiency at scale
- Lower per-request latency
- Connection pooling handles high concurrency

**Recommend: DynamoDB** (if variable/spiky traffic)

- Automatic scaling for burst traffic
- No capacity planning needed
- Pay only for actual usage

Development/Testing
~~~~~~~~~~~~~~~~~~~

**Either backend works well:**

- DynamoDB Local: ``docker run -p 8000:8000 amazon/dynamodb-local``
- PostgreSQL: ``docker run -p 5432:5432 postgres:16-alpine``
- Both support rapid iteration and testing

See Also
--------

- :doc:`../quickstart/configuration` - Configuration reference for both backends
- :doc:`../guides/postgresql-migration` - DynamoDB to PostgreSQL migration guide
- :doc:`../guides/database-maintenance` - TTL and cleanup configuration
- :doc:`../quickstart/local-dev-setup` - Local development setup
- :doc:`../contributing/backend-testing` - Testing strategy for dual backends
