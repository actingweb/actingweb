============================
Database Maintenance Guide
============================

Overview
--------

ActingWeb stores temporary data (tokens, sessions, auth codes) in the database's
attribute storage. This data has defined lifetimes and should be automatically
cleaned up to prevent unbounded database growth.

This guide explains how to configure your deployment for proper data lifecycle
management with both **DynamoDB** and **PostgreSQL** backends.

.. note::

   ActingWeb is designed for serverless and containerized deployments where many
   instances may scale concurrently. Do **not** put *heavy* cleanup (full-bucket
   scans, multi-table sweeps) on your serving path, as that impacts cold start
   time and request latency.

.. note::

   **SPA/mobile session tokens are cleaned up automatically — no configuration
   required on PostgreSQL.** As of the token-rotation hardening, the
   ``/oauth/spa/token`` endpoint runs a self-contained, *throttled* purge
   (``OAuth2SessionManager.maybe_purge_expired_tokens()`` — at most once per hour
   per process, a single indexed ``DELETE``). This is a deliberate exception to
   the rule above: it is cheap and bounded, not a full scan. The scheduled
   cleanup described below therefore covers the **other** temporary data —
   OAuth login sessions, MCP tokens, and orphaned index entries — and remains the
   recommended approach for those. On DynamoDB, native TTL handles all of it
   (including SPA tokens) once enabled.

.. note::

   **MCP tokens are purged the same way since 3.15.** ``/oauth/token`` runs
   ``ActingWebTokenManager.maybe_purge_expired_tokens()`` — at most once per
   hour per process — which deletes TTL-expired rows from all seven MCP token
   buckets (access tokens, refresh tokens, provider tokens, auth codes and
   their three global indexes) on PostgreSQL. Consumed refresh tokens are
   re-stamped to a two-day TTL when they rotate, so this purge is what removes
   them there. On DynamoDB the call is a no-op and native TTL does the work.
   The scheduled ``cleanup_expired_tokens()`` remains useful for orphaned
   index entries; it also removes consumed refresh tokens past the reuse
   window and TTL-expired provider-token rows. Since 3.15.1 it reads every row
   strictly, so a store fault never passes for "the row is gone": a row or an
   index it cannot read is left alone and counted under the ``skipped`` key of
   the returned dictionary, and the next run retries it. An index row whose
   token is gone or past its storage TTL is removed together with any actor row
   still left for it.

Backend Selection
-----------------

Choose the appropriate section based on your database backend:

- **DynamoDB**: Use DynamoDB's built-in TTL feature (zero-overhead, automatic) —
  required for all temporary data, including SPA tokens
- **PostgreSQL**: SPA session tokens and (since 3.15) MCP tokens are purged
  automatically by the library; use pg_cron or scheduled cleanup scripts for
  the remaining temporary data (OAuth sessions, orphaned index entries)

Reverse-Lookup Readiness and Backfill
-------------------------------------

Reverse lookup (find an actor by an indexed property value) needs one row in
the lookup table per indexed value. A deployment that held data before the
table existed, or before a name was indexed, has values with no lookup row.
``actingweb-property-lookup`` backfills them and records that it did, per
indexed name; the application's startup check refuses a store whose names are
not all marked.

.. code-block:: bash

    # With the same environment as the application:
    actingweb-property-lookup report              # rows and markers per name
    actingweb-property-lookup backfill            # dry run
    actingweb-property-lookup backfill --apply    # write rows, then mark
    actingweb-property-lookup mark-complete --apply   # already backfilled (3.13)
    actingweb-property-lookup unmark --apply      # roll a name back

On DynamoDB the backfill scans the properties table (``--read-rcu`` and
``--rps`` bound reads and writes, ``--segments`` sets parallelism, and a
checkpoint file resumes an interrupted run). On PostgreSQL it inserts in
primary-key batches that commit alone, so run it off-peak on a large table
(``--batch-size``, ``--pause``). Both are idempotent. A lookup row whose
holder no longer holds the value is moved to the actor that does
(``taken-over`` in the summary, ``would-take-over`` in a dry run); on
PostgreSQL a stale row two current holders share stays a collision. After a verified run on
DynamoDB, the old ``<prefix>_property_lookup`` (v1) table and the
``property-index`` GSI on the properties table are no longer read and can be
dropped. See :doc:`../migration/v4.0` ("One reverse-lookup mechanism").

Stalled Deletions
-----------------

An actor's wipe that stopped part-way leaves a live actor row under its
deletion tombstone. The next ``DELETE`` or sign-in to it finishes it;
``actingweb-deletions`` finds the ones nobody comes back for (see
:doc:`../reference/actor-deletion`).

.. code-block:: bash

    # With the same environment as the application:
    actingweb-deletions report                  # stalled, in progress, legacy
    actingweb-deletions report ACTOR_ID
    actingweb-deletions resume                  # dry run
    actingweb-deletions resume --apply          # finish the stalled ones
    actingweb-deletions resume ACTOR_ID --apply # one, also a legacy one
    actingweb-deletions clear ACTOR_ID --apply  # a stray tombstone on a live actor

``legacy, review`` is a tombstone written before 4.0, which records no
reason: either a ``DELETE`` that stalled (``resume`` it) or a live actor whose
create failed to clear it (``clear`` it). A finished tombstone whose actor id
is live again (re-created without the tombstone cleared) reports the same
way; ``resume`` treats it as a new deletion of that actor, with a fresh
finish and retention. ``resume`` runs no application hooks
and prints the ids it finished, so run your own ``actor_deleted_complete``
cleanup for them; peers are notified as each tombstone recorded
(``--no-notify-peers`` turns it off for all). A legacy tombstone records no
choice, so ``resume ACTOR_ID --apply`` notifies its peers unless you pass
``--no-notify-peers``; review whose actor it was (a replaced squatter's
peers were chosen by the squatter) before resuming one. The resume records
the deletion on the tombstone, so if it stalls again it reports as
``stalled``, not ``legacy, review``. A tombstone whose actor row is gone
while a finisher holds its lease reports as ``in progress``: that finisher
marks it finished. An ``unfinished`` one is classified again just before
``resume`` cleans it up: if its id was created again since the scan,
``resume`` leaves it alone and prints ``id in use again``; whatever the old
deletion left under the id (client index rows, a subscription a peer created
after its last wipe) is not removed, and ``actingweb-verify-orphans`` does not
find it yet. On
PostgreSQL ``resume --apply``
also purges expired tombstone and email-verification index rows; DynamoDB
expires them with its TTL. Pass ``--no-unique-creator`` when the application
runs without ``with_unique_creator()``, so a finished actor's creator record
is handled as the application would. Exit codes: 0 nothing left, 1 work left
(or a dry run with work), 2 the tombstone store cannot be read.

**Deferred deletions (4.2).** With ``with_deferred_deletion()`` a deletion
whose begin is complete waits for the application's worker. ``report``
lists it as ``waiting``, with its ``begun_at``, and it does not make the exit
code 1; ``report --max-wait SECONDS`` does, for each one that has waited
longer (a worker that stopped). A deferred deletion whose begin is not
complete is ``stalled``. ``resume`` skips every deferred deletion, waiting
or stalled, and its exit code ignores them, unless the id is named:
``resume ACTOR_ID --apply`` then wipes it here, without the application's
hooks and without its ``before_wipe``. ``clear`` refuses a deferred
deletion's marker and a closed account (its creator parked). The scan
makes one point read less per unfinished deferred deletion (it has no TTL to
check), so its cost with many waiting deletions is one actor-row read each.


Cost: one read of the tombstone bucket (every tombstone in the retention
window, and on PostgreSQL expired ones until purged) and, per unfinished
tombstone, one point read of the tombstone (an expired one is skipped) and
one actor-row read; ``resume`` adds one full wipe per stalled actor, and the
same two reads again per unfinished one.

Version History (4.1)
---------------------

``actingweb-versions`` reports and erases version history
(:doc:`version-history`), with versioning on or off and without the
application's builder. Run it with the application's environment, as every
operator command:

.. code-block:: bash

   # Items, versions, content bytes and orphan body rows, per actor
   actingweb-versions report --actor <actor_id>
   actingweb-versions report                 # every actor with versions (a table scan)

   # Erase: a dry run first, then --apply
   actingweb-versions purge --actor <actor_id>
   actingweb-versions purge --ids-file erasure-requests.txt --live --apply

Each id is printed as ``live`` or ``gone``. A live actor's history is erased
only with ``--live`` (an erasure request); a gone actor's rows are what a
take that raced its delete, or a 4.0.x process that deleted it, left behind.
``actingweb-deletions resume`` purges the versions of an unfinished deletion
before it marks it finished.

``actingweb-check-ready --versioning`` reports the version-history gate (on
PostgreSQL, the index ``ix_properties_name_c`` of revision
``b8c9d0e1f2a3``) after the store-layout gate; without the flag the gate is
not reported, as the application does not apply it without
``with_versioning()``.

Version rows are rows of the properties table: full-table scans (the orphan
report, the reverse-lookup backfill, ``report`` without ``--actor``) read
them and grow with history. A backup or copy of one actor includes its
partitions ``{actor_id}$ver`` and ``{actor_id}$aux``; version rows written
after an actor is created under a supplied id are cleared by that create.

Peer State Written Before 4.0
------------------------------

Before 4.0 a callback was accepted without authentication and a peer could
reach another peer's paths (see the 4.0 ``SECURITY`` entries in the
changelog). What such requests wrote survives the upgrade.
``actingweb-peer-state`` finds it and, with ``--apply``, removes it.

.. code-block:: bash

    # With the same environment as the application, after every instance
    # runs 4.0, in a quiet period:
    actingweb-peer-state report                 # every actor
    actingweb-peer-state report ACTOR_ID
    actingweb-peer-state prune                  # dry run
    actingweb-peer-state prune --apply          # remove what report lists
    actingweb-peer-state prune ACTOR_ID --apply --rps 50

What it lists, per actor (names compared whole; a peer id may contain
``:``):

- ``peer-permissions``: a stored copy of permissions for a peer the actor has
  no trust with;
- ``future-permissions``: a trusted peer's stored copy whose timestamp is
  more than five minutes ahead (or does not parse), which made every later
  update look older; with ``--apply`` it is rebuilt as below;
- ``callback-state``: sequence or pending state for a subscription the actor
  never made;
- ``remote-data``: peer data (``remote:<peer>``) for a peer with no trust,
  or with no subscription the actor made to it;
- ``remote-unknown``: a ``remote:`` bucket whose name the library does not
  build for a peer id; reported, never removed;
- ``permissions-copy``, only with ``--all-permissions``: every other stored
  permission copy. A forged copy for a peer the actor trusts (a pre-4.0
  unauthenticated callback with a current timestamp) looks like a real one.
  With ``--apply`` the command rebuilds each removed copy right after
  removing it, before the next removal, by a permission query to its peer,
  and prints ``rebuilt`` or ``not rebuilt``.
  Without a copy, the peer's next permission callback is taken for its first
  and a pattern revoked in it deletes no stored peer data; for a peer listed
  as ``not rebuilt``, run the query again once it answers (``fetch_peer_permissions``
  and ``PeerPermissionStore.store_permissions``).

``remote-data`` covers data an application stored for a trusted peer through
``RemotePeerStore`` without a subscription the actor made to it: the library
removes that data too when the last subscription to the peer goes, so an
application that keeps peer data that way runs ``report`` first.

It never rebuilds a replica: removed peer data comes back with the next
subscription callback or sync. It runs no application hook. Running
application processes keep the permissions they cached until restarted:
restart them after ``prune --apply``. A row created between the command's
read and its delete (a trust or subscription made at that moment) is misread
as stale and removed; the next callback writes it again, which is why it is
run in a quiet period. Exit codes: 0 nothing found, 1 rows found (report or
dry run) or removed, 2 a store could not be read, a delete failed, or a
removed copy was not rebuilt.

Cost, per actor: one read each of its trust rows, its subscriptions, its
attribute bucket names and the two buckets; ``--rps`` (default 10, ``0`` for
no limit) bounds reads and deletes per second.

DynamoDB Billing Mode for Auto-Created Tables
---------------------------------------------

Tables auto-created by ActingWeb **before v3.13** were PROVISIONED with
tiny fixed capacities inherited from old defaults — typically
``<prefix>_property_lookup`` (2 read units / 1 write unit per second — a
hard throughput wall on the login path) and ``<prefix>_peertrustees``.
Since v3.13 auto-created tables are on-demand, but **existing tables are
never changed automatically**. Convert them in place:

.. code-block:: bash

    # Find provisioned stragglers
    for t in $(aws dynamodb list-tables --query 'TableNames[]' --output text); do
      aws dynamodb describe-table --table-name "$t" \
        --query 'Table.[TableName,BillingModeSummary.BillingMode]' --output text
    done

    # Convert (allowed once per table per 24 hours)
    aws dynamodb update-table --table-name <prefix>_peertrustees \
      --billing-mode PAY_PER_REQUEST

.. warning::

   Never delete and recreate a table to change its billing mode — every
   ActingWeb table holds live data (the lookup table backs the login
   path). ``update-table`` converts in place with no downtime.

For fully infrastructure-as-code-managed deployments, disable
auto-creation (``AWS_DB_AUTO_CREATE_TABLES=false`` or
``with_dynamodb(auto_create_tables=False)``) and drop
``dynamodb:CreateTable`` / ``dynamodb:DescribeTable`` from the runtime
role.

DynamoDB TTL Configuration
--------------------------

ActingWeb stores a ``ttl_timestamp`` field on temporary data. You must enable
DynamoDB TTL on your attributes table for automatic cleanup.

.. important::

   The ``attributes`` table also holds **permanent** data (internal store,
   cached values, application attributes), but enabling TTL on it is safe.
   DynamoDB TTL deletes an item *only* when its ``ttl_timestamp`` is present and
   in the past. ActingWeb sets ``ttl_timestamp`` **only** on data that is meant
   to expire — SPA access/refresh tokens, OAuth login sessions, mobile exchange
   tickets, state nonces, and index entries (4-5 internal write paths). All
   permanent writes use ``set_attr`` with no TTL, so they have no
   ``ttl_timestamp`` and DynamoDB TTL never touches them.

Why TTL?
~~~~~~~~

- Zero runtime overhead in your Lambda functions
- DynamoDB handles deletion automatically in the background
- No impact on cold start time or request latency
- Works reliably at any scale
- Only items with an explicit ``ttl_timestamp`` are ever deleted

Enabling TTL
~~~~~~~~~~~~

**Using AWS CLI:**

.. code-block:: bash

    aws dynamodb update-time-to-live \
      --table-name {your_prefix}_attributes \
      --time-to-live-specification "Enabled=true, AttributeName=ttl_timestamp"

**Using Terraform:**

.. code-block:: hcl

    resource "aws_dynamodb_table" "actingweb_attributes" {
      name           = "${var.prefix}_attributes"
      billing_mode   = "PAY_PER_REQUEST"
      hash_key       = "id"
      range_key      = "bucket_name"

      attribute {
        name = "id"
        type = "S"
      }

      attribute {
        name = "bucket_name"
        type = "S"
      }

      ttl {
        attribute_name = "ttl_timestamp"
        enabled        = true
      }
    }

**Using CloudFormation:**

.. code-block:: yaml

    ActingWebAttributesTable:
      Type: AWS::DynamoDB::Table
      Properties:
        TableName: !Sub "${Prefix}_attributes"
        AttributeDefinitions:
          - AttributeName: id
            AttributeType: S
          - AttributeName: bucket_name
            AttributeType: S
        KeySchema:
          - AttributeName: id
            KeyType: HASH
          - AttributeName: bucket_name
            KeyType: RANGE
        BillingMode: PAY_PER_REQUEST
        TimeToLiveSpecification:
          AttributeName: ttl_timestamp
          Enabled: true

Verification
~~~~~~~~~~~~

Verify TTL is enabled on your table:

.. code-block:: bash

    aws dynamodb describe-time-to-live --table-name {your_prefix}_attributes

Expected output:

.. code-block:: json

    {
        "TimeToLiveDescription": {
            "TimeToLiveStatus": "ENABLED",
            "AttributeName": "ttl_timestamp"
        }
    }

Scheduled Cleanup Lambda
------------------------

While DynamoDB TTL handles most cleanup automatically, orphaned index entries
may remain when the primary data is deleted. Deploy a scheduled cleanup Lambda
to handle these cases.

Key Requirements
~~~~~~~~~~~~~~~~

- Deploy as a **separate Lambda function** from your serving Lambdas
- Trigger via EventBridge/CloudWatch Events on a schedule (e.g., daily)
- Do NOT call cleanup methods from your request handling code
- Set appropriate timeout (5 minutes recommended)

Cleanup Handler Example
~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: python

    """
    cleanup_handler.py - Database maintenance Lambda

    Deploy as a separate Lambda from your serving function.
    Triggered by EventBridge on a schedule (daily recommended).
    """

    import logging
    from actingweb.config import Config
    from actingweb.oauth_session import OAuth2SessionManager
    from actingweb.oauth2_server.token_manager import ActingWebTokenManager

    logger = logging.getLogger(__name__)


    def handler(event, context):
        """
        Clean up expired tokens and orphaned index entries.

        Returns:
            dict: Cleanup results
        """
        # Initialize with your application's config
        config = Config(
            database="dynamodb",
            # ... your config settings ...
        )

        results = {}

        # Clean up OAuth sessions
        session_mgr = OAuth2SessionManager(config)
        results["oauth_sessions"] = session_mgr.clear_expired_sessions()

        # Clean up SPA tokens. The library already purges these opportunistically
        # from the token endpoint, so this is optional / belt-and-suspenders.
        # purge_expired_tokens() is the efficient indexed delete (PostgreSQL);
        # on DynamoDB native TTL does the work and this returns 0.
        results["spa_tokens"] = session_mgr.purge_expired_tokens()

        # Clean up MCP tokens and indexes
        token_mgr = ActingWebTokenManager(config)
        results["mcp_tokens"] = token_mgr.cleanup_expired_tokens()

        logger.info(f"Cleanup complete: {results}")

        return {
            "statusCode": 200,
            "body": results
        }

Serverless Framework Deployment
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: yaml

    # serverless.yml
    functions:
      cleanup:
        handler: cleanup_handler.handler
        timeout: 300  # 5 minutes
        memorySize: 256
        events:
          - schedule:
              rate: cron(0 3 * * ? *)  # Daily at 03:00 UTC
              enabled: true
        environment:
          AWS_DB_PREFIX: ${self:custom.dbPrefix}

AWS SAM Template
~~~~~~~~~~~~~~~~

.. code-block:: yaml

    # template.yaml
    CleanupFunction:
      Type: AWS::Serverless::Function
      Properties:
        Handler: cleanup_handler.handler
        Runtime: python3.11
        Timeout: 300
        MemorySize: 256
        Events:
          DailyCleanup:
            Type: Schedule
            Properties:
              Schedule: cron(0 3 * * ? *)
              Enabled: true

Required IAM Permissions
~~~~~~~~~~~~~~~~~~~~~~~~

The cleanup Lambda needs these DynamoDB permissions:

.. code-block:: yaml

    # IAM policy for cleanup Lambda
    - Effect: Allow
      Action:
        - dynamodb:Query
        - dynamodb:GetItem
        - dynamodb:DeleteItem
      Resource:
        - !GetAtt ActingWebAttributesTable.Arn

**Recommended Schedule:** Daily at low-traffic time (e.g., 03:00 UTC)

Monitoring
----------

Set up CloudWatch alarms to detect issues:

Table Size Monitoring
~~~~~~~~~~~~~~~~~~~~~

Alert if the attributes table item count grows beyond expected threshold
(indicates TTL may not be working):

.. code-block:: yaml

    # CloudWatch alarm for table size
    TableSizeAlarm:
      Type: AWS::CloudWatch::Alarm
      Properties:
        AlarmName: ActingWeb-AttributeTableSize
        MetricName: ItemCount
        Namespace: AWS/DynamoDB
        Statistic: Average
        Period: 86400  # 24 hours
        EvaluationPeriods: 1
        Threshold: 100000  # Adjust based on your expected volume
        ComparisonOperator: GreaterThanThreshold
        Dimensions:
          - Name: TableName
            Value: !Ref ActingWebAttributesTable

Cleanup Lambda Monitoring
~~~~~~~~~~~~~~~~~~~~~~~~~

Alert if the cleanup Lambda fails:

.. code-block:: yaml

    CleanupErrorAlarm:
      Type: AWS::CloudWatch::Alarm
      Properties:
        AlarmName: ActingWeb-CleanupLambdaErrors
        MetricName: Errors
        Namespace: AWS/Lambda
        Statistic: Sum
        Period: 3600
        EvaluationPeriods: 1
        Threshold: 1
        ComparisonOperator: GreaterThanOrEqualToThreshold
        Dimensions:
          - Name: FunctionName
            Value: !Ref CleanupFunction

TTL Deletion Monitoring
~~~~~~~~~~~~~~~~~~~~~~~

Monitor DynamoDB's ``TimeToLiveDeletedItemCount`` metric to verify TTL is
actively cleaning up data:

.. code-block:: bash

    aws cloudwatch get-metric-statistics \
      --namespace AWS/DynamoDB \
      --metric-name TimeToLiveDeletedItemCount \
      --dimensions Name=TableName,Value={your_prefix}_attributes \
      --start-time $(date -u -d '7 days ago' +%Y-%m-%dT%H:%M:%SZ) \
      --end-time $(date -u +%Y-%m-%dT%H:%M:%SZ) \
      --period 86400 \
      --statistics Sum

Troubleshooting with CloudWatch Logs Insights
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**Query cleanup Lambda results:**

.. code-block:: text

    fields @timestamp, @message
    | filter @message like /Cleanup complete/
    | sort @timestamp desc
    | limit 20

**Find cleanup errors:**

.. code-block:: text

    fields @timestamp, @message
    | filter @message like /Error/ or @message like /error/
    | filter @logStream like /cleanup/
    | sort @timestamp desc
    | limit 50

**Monitor token creation rate (if logging enabled):**

.. code-block:: text

    fields @timestamp, @message
    | filter @message like /Stored access token/ or @message like /Created refresh token/
    | stats count() as token_count by bin(1h)

PostgreSQL Cleanup Configuration
---------------------------------

PostgreSQL doesn't have automatic TTL deletion like DynamoDB, but ActingWeb stores
a ``ttl_timestamp`` field (indexed by ``idx_attributes_ttl``) that is used for
cleanup.

.. note::

   **SPA/mobile session tokens require no setup here** — the library purges them
   itself from the ``/oauth/spa/token`` endpoint (see the Overview note). The
   options below remain worthwhile for the *other* temporary data (OAuth login
   sessions, MCP tokens, orphaned index entries), or if you simply prefer a
   deterministic, centrally-scheduled sweep of all expired rows. The same
   indexed ``DELETE`` the library runs can be scheduled here too.

There are three approaches: pg_cron extension, external cron job, or scheduled
Lambda/Cloud Function.

Option 1: pg_cron Extension (Recommended)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

**pg_cron** is a PostgreSQL extension that runs scheduled jobs inside the database.

**Installation:**

.. code-block:: sql

    -- Enable pg_cron extension (requires superuser)
    CREATE EXTENSION pg_cron;

**Schedule cleanup job:**

.. code-block:: postgresql

    -- Run cleanup daily at 03:00 UTC
    SELECT cron.schedule(
        'actingweb-ttl-cleanup',
        '0 3 * * *',
        $$
        DELETE FROM attributes
        WHERE ttl_timestamp IS NOT NULL
          AND ttl_timestamp < EXTRACT(EPOCH FROM NOW())::BIGINT
        $$
    );

**Verify job is scheduled:**

.. code-block:: sql

    SELECT * FROM cron.job WHERE jobname = 'actingweb-ttl-cleanup';

**View job run history:**

.. code-block:: sql

    SELECT *
    FROM cron.job_run_details
    WHERE jobid = (SELECT jobid FROM cron.job WHERE jobname = 'actingweb-ttl-cleanup')
    ORDER BY start_time DESC
    LIMIT 10;

**Notes:**

- pg_cron is available on AWS RDS PostgreSQL 12.5+, Google Cloud SQL, and Azure Database
- Runs inside the database process (zero external infrastructure)
- Automatic retries on failure
- Job history tracking built-in

Option 2: External Cron Job
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Run a scheduled script from cron/systemd timer:

**cleanup_postgres.sh:**

.. code-block:: bash

    #!/bin/bash
    # cleanup_postgres.sh - Scheduled PostgreSQL cleanup

    PGPASSWORD="$PG_DB_PASSWORD" psql \
      -h "$PG_DB_HOST" \
      -p "$PG_DB_PORT" \
      -U "$PG_DB_USER" \
      -d "$PG_DB_NAME" \
      -c "DELETE FROM attributes WHERE ttl_timestamp IS NOT NULL AND ttl_timestamp < EXTRACT(EPOCH FROM NOW())::BIGINT;"

    echo "Cleanup completed at $(date)"

**Crontab entry:**

.. code-block:: text

    # Run daily at 03:00
    0 3 * * * /path/to/cleanup_postgres.sh >> /var/log/actingweb-cleanup.log 2>&1

**Systemd timer (alternative):**

.. code-block:: ini

    # /etc/systemd/system/actingweb-cleanup.timer
    [Unit]
    Description=ActingWeb PostgreSQL Cleanup Timer

    [Timer]
    OnCalendar=daily
    OnCalendar=03:00
    Persistent=true

    [Install]
    WantedBy=timers.target

.. code-block:: ini

    # /etc/systemd/system/actingweb-cleanup.service
    [Unit]
    Description=ActingWeb PostgreSQL Cleanup

    [Service]
    Type=oneshot
    ExecStart=/path/to/cleanup_postgres.sh
    User=actingweb
    Environment="PG_DB_HOST=localhost"
    Environment="PG_DB_PASSWORD=secretpassword"

Enable: ``systemctl enable --now actingweb-cleanup.timer``

Option 3: Cloud Function/Lambda
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Deploy a serverless function for PostgreSQL cleanup:

**AWS Lambda Example:**

.. code-block:: python

    """
    cleanup_postgres_handler.py - PostgreSQL maintenance Lambda
    """

    import os
    import logging
    from psycopg import connect

    logger = logging.getLogger(__name__)

    def handler(event, context):
        """Clean up expired PostgreSQL attributes."""
        conn = connect(
            host=os.environ["PG_DB_HOST"],
            port=int(os.environ["PG_DB_PORT"]),
            dbname=os.environ["PG_DB_NAME"],
            user=os.environ["PG_DB_USER"],
            password=os.environ["PG_DB_PASSWORD"],
        )

        try:
            with conn.cursor() as cur:
                cur.execute("""
                    DELETE FROM attributes
                    WHERE ttl_timestamp IS NOT NULL
                      AND ttl_timestamp < EXTRACT(EPOCH FROM NOW())::BIGINT
                """)
                deleted_count = cur.rowcount
                conn.commit()

            logger.info(f"Deleted {deleted_count} expired attributes")

            return {
                "statusCode": 200,
                "body": {"deleted": deleted_count}
            }
        finally:
            conn.close()

**Serverless Framework deployment:**

.. code-block:: yaml

    # serverless.yml
    functions:
      postgresCleanup:
        handler: cleanup_postgres_handler.handler
        timeout: 300
        memorySize: 256
        events:
          - schedule:
              rate: cron(0 3 * * ? *)  # Daily at 03:00 UTC
        environment:
          PG_DB_HOST: ${env:PG_DB_HOST}
          PG_DB_PORT: 5432
          PG_DB_NAME: actingweb
          PG_DB_USER: actingweb
          PG_DB_PASSWORD: ${env:PG_DB_PASSWORD}

PostgreSQL Monitoring
~~~~~~~~~~~~~~~~~~~~~

**Check for expired records awaiting cleanup:**

.. code-block:: sql

    SELECT COUNT(*)
    FROM attributes
    WHERE ttl_timestamp IS NOT NULL
      AND ttl_timestamp < EXTRACT(EPOCH FROM NOW())::BIGINT;

**Monitor table size:**

.. code-block:: sql

    SELECT
        pg_size_pretty(pg_total_relation_size('attributes')) AS total_size,
        (SELECT COUNT(*) FROM attributes) AS row_count,
        (SELECT COUNT(*) FROM attributes WHERE ttl_timestamp IS NOT NULL) AS ttl_rows
    FROM pg_class
    WHERE relname = 'attributes';

**Create monitoring view:**

.. code-block:: sql

    CREATE VIEW attribute_cleanup_status AS
    SELECT
        COUNT(*) FILTER (WHERE ttl_timestamp IS NULL) AS permanent_rows,
        COUNT(*) FILTER (WHERE ttl_timestamp IS NOT NULL AND ttl_timestamp >= EXTRACT(EPOCH FROM NOW())::BIGINT) AS active_ttl_rows,
        COUNT(*) FILTER (WHERE ttl_timestamp IS NOT NULL AND ttl_timestamp < EXTRACT(EPOCH FROM NOW())::BIGINT) AS expired_rows,
        pg_size_pretty(pg_total_relation_size('attributes')) AS table_size
    FROM attributes;

**Query the view:**

.. code-block:: sql

    SELECT * FROM attribute_cleanup_status;

Cleanup Script with Application Context
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

For cleanup that requires application logic (OAuth sessions, MCP tokens):

.. code-block:: python

    """
    cleanup_postgres_app.py - Application-aware PostgreSQL cleanup

    Run via cron or cloud scheduler.
    """

    import logging
    from actingweb.config import Config
    from actingweb.oauth_session import OAuth2SessionManager
    from actingweb.oauth2_server.token_manager import ActingWebTokenManager

    logger = logging.getLogger(__name__)

    def main():
        # Initialize with PostgreSQL backend
        config = Config(
            database="postgresql",
            # ... your config settings ...
        )

        results = {}

        # Clean up OAuth sessions
        session_mgr = OAuth2SessionManager(config)
        results["oauth_sessions"] = session_mgr.clear_expired_sessions()

        # Clean up SPA tokens. The library already purges these opportunistically
        # from the token endpoint, so this is optional / belt-and-suspenders.
        # purge_expired_tokens() is the efficient indexed delete (PostgreSQL);
        # on DynamoDB native TTL does the work and this returns 0.
        results["spa_tokens"] = session_mgr.purge_expired_tokens()

        # Clean up MCP tokens
        token_mgr = ActingWebTokenManager(config)
        results["mcp_tokens"] = token_mgr.cleanup_expired_tokens()

        logger.info(f"PostgreSQL cleanup complete: {results}")
        return results

    if __name__ == "__main__":
        main()

Orphaned Row Scan
------------------

The cleanup above removes rows with a defined *lifetime* (tokens, sessions).
It does not find rows left behind when ``Actor.delete()`` is interrupted, or
written by a caller for an actor id that never existed — those rows have no
TTL to expire on. ``actingweb-verify-orphans``
(:mod:`actingweb.maintenance.verify_orphans`, also runnable as
``python scripts/verify_orphans.py``) is a separate tool for that case; see
:doc:`../reference/actor-deletion` ("Finding orphaned rows") for what it
does and the edge cases it exists to get right.
A leaked property-list side partition (spanned items' body rows under
``{actor_id}$aux``, left by a pre-4.0 actor delete during a rolling
deploy or by a write that landed after an actor delete) is reported under
that raw key once its actor is gone. An attribute list's side rows are
different: they live in the bucket ``<bucket>$aux`` under the actor's own
id (4.0), so they are attribute rows like any other, deleted with the
actor's buckets and reported under the actor id when orphaned.
An actor's version-history partition (``{actor_id}$ver``, 4.1) is treated
the same way: it belongs to its actor and is reported under that raw key
once the actor is gone (a take that raced the actor's delete, or a 4.0.x
process that deleted the actor). ``actingweb-versions purge`` removes it
(below).

Its operational envelope is different enough from the rest of this guide to
call out explicitly:

- **Needs an operator credential, not the application's runtime role.** The
  full-table scans it performs require ``Scan``/``Query`` read permission on
  the actor, property, attribute and trust tables. A serving-path IAM role
  or PostgreSQL user, locked down to the application's own access patterns,
  deliberately lacks this — do not widen that role to accommodate the scan.
  Run it under a separate operator credential instead.
- **A long-running, checkpointed CLI, not a scheduled job.** Unlike the
  cleanup Lambda pattern above, this is meant for a persistent shell session
  against a large table, with ``--rps`` throttling and a
  ``--checkpoint-file`` for resuming an interrupted run. Do not invoke it
  from a lambda-like runtime. The checkpoint is kept when orphans are
  found; a re-run against a fully-complete checkpoint scans nothing and
  exits 3 with a ``REPLAYED FROM CHECKPOINT`` warning — delete the
  checkpoint file after cleaning up, then re-run for a fresh scan.
- **Classifies; does not replace anything above.** It reports orphaned rows
  for manual review — there is no delete flag. It answers a different
  question than the TTL cleanup in this guide (expired-but-still-referenced
  rows) and than ``actingweb-verify-property-lists`` (per-actor list index
  corruption; with ``--attributes`` also the attribute lists in each
  actor's ``remote:<peer_id>`` replica buckets and the buckets named with
  ``--bucket``, see :doc:`property-lists`): "does this row's actor still
  exist at all."

Data Lifecycle Reference
------------------------

The following table shows TTL values for different data types:

.. list-table:: Data Lifecycle Reference
   :widths: 25 15 60
   :header-rows: 1

   * - Data Type
     - TTL
     - Notes
   * - OAuth sessions
     - 10 minutes
     - Postponed actor creation flow
   * - SPA access tokens
     - 1 hour
     - Web app authentication
   * - SPA refresh tokens (unused)
     - 2 weeks
     - Web app token refresh
   * - SPA refresh tokens (used)
     - 2 days
     - Shortened on rotation to the reuse-detection window
   * - MCP auth codes
     - 10 minutes
     - OAuth2 authorization flow
   * - MCP access tokens
     - 1 hour
     - MCP client authentication
   * - MCP refresh tokens
     - 30 days
     - MCP client token refresh
   * - Index entries
     - +2 hours
     - Buffer over data TTL

These values are defined in ``actingweb/constants.py``:

.. code-block:: python

    # OAuth session TTL (for postponed actor creation)
    OAUTH_SESSION_TTL = 600  # 10 minutes

    # SPA token TTLs
    SPA_ACCESS_TOKEN_TTL = 3600  # 1 hour
    SPA_REFRESH_TOKEN_TTL = 86400 * 14  # 2 weeks (unused refresh token)
    SPA_REFRESH_TOKEN_REUSE_WINDOW = 86400 * 2  # 2 days (retention after rotation)
    SPA_TOKEN_PURGE_INTERVAL = 3600  # opportunistic purge throttle (per process)

    # MCP token TTLs
    MCP_AUTH_CODE_TTL = 600  # 10 minutes
    MCP_ACCESS_TOKEN_TTL = 3600  # 1 hour
    MCP_REFRESH_TOKEN_TTL = 2592000  # 30 days

    # Index buffer
    INDEX_TTL_BUFFER = 7200  # 2 hours

Rollout Guide
-------------

When deploying TTL support to an existing application:

1. **Update Library**: Upgrade to ActingWeb version with TTL support

2. **Deploy Code First**: Deploy your application code
   - TTL timestamps are stored but DynamoDB doesn't act on them yet
   - This is a safe, non-breaking change

3. **Enable DynamoDB TTL**: Apply the TTL configuration
   - Run the AWS CLI command or apply Terraform/CloudFormation
   - DynamoDB begins background cleanup

4. **Deploy Cleanup Lambda**: Deploy the scheduled cleanup Lambda
   - Handles orphaned index entries
   - Run immediately after deployment to clean existing data

5. **Enable Monitoring**: Set up CloudWatch alarms
   - Table size monitoring
   - Cleanup Lambda error alerts
   - TTL deletion metrics

See Also
--------

- :doc:`../sdk/attributes-buckets` - Attribute storage system details
- :doc:`../quickstart/deployment` - General deployment guide
- :doc:`authentication` - Authentication configuration
- :doc:`../reference/actor-deletion` - Orphaned row scan and actor deletion
  guarantees
