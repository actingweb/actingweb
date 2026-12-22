"""
Shared pytest fixtures for ActingWeb REST integration tests.

These fixtures provide:
- Docker services (DynamoDB)
- Test harness application
- HTTP client with base URL
- Actor factory with automatic cleanup
- Trust relationship helpers
- Mock for trust verification (to avoid 408 timeouts)
- Worker-specific isolation for parallel test execution
"""

import os
import subprocess
import time
from typing import Any

import filelock
import pytest
import requests

# An integration-only run does not load tests/conftest.py (see the module).
from tests._lookup_probe import (  # noqa: F401
    _stub_dynamodb_backfill_probe,  # pyright: ignore[reportUnusedImport]
    _stub_email_as_creator_probe,  # pyright: ignore[reportUnusedImport]
    _stub_pg_creator_index_probe,  # pyright: ignore[reportUnusedImport]
    _stub_property_lookup_probe,  # pyright: ignore[reportUnusedImport]
    _stub_unique_creator_probe,  # pyright: ignore[reportUnusedImport]
    real_dynamodb_backfill_probe,  # pyright: ignore[reportUnusedImport]
    real_email_probe,  # pyright: ignore[reportUnusedImport]
    real_lookup_probe,  # pyright: ignore[reportUnusedImport]
    real_pg_index_probe,  # pyright: ignore[reportUnusedImport]
    real_unique_probe,  # pyright: ignore[reportUnusedImport]
)


def _prewarm_botocore():
    """
    Pre-warm botocore's service model cache.

    Botocore lazily loads AWS service model files on first use. When multiple
    pytest-xdist workers start simultaneously and all try to load these files
    at the same time, it can cause a deadlock in os.listdir().

    This function forces botocore to load the DynamoDB service model upfront,
    before parallel workers start their test apps.
    """
    try:
        import boto3

        # Create a dummy client to force service model loading
        # This populates botocore's internal caches
        boto3.client(
            "dynamodb",
            region_name="us-east-1",
            endpoint_url="http://localhost:8001",
            aws_access_key_id="test",
            aws_secret_access_key="test",
        )
    except Exception:
        # If this fails, tests will still work (just potentially slower)
        pass


@pytest.fixture(scope="session", autouse=True)
def prewarm_aws_client(tmp_path_factory):
    """
    Pre-warm botocore client before parallel workers start.

    Uses a file lock to ensure only one worker does the warming,
    while others wait. This prevents the race condition where multiple
    workers try to load botocore service models simultaneously.
    """
    # Get a shared lock file path that all workers can access
    root_tmp_dir = tmp_path_factory.getbasetemp().parent
    lock_file = root_tmp_dir / "botocore_prewarm.lock"
    warmup_done = root_tmp_dir / "botocore_warmup_done"

    lock = filelock.FileLock(str(lock_file), timeout=30)

    try:
        with lock:
            if not warmup_done.exists():
                # First worker to acquire lock does the warming
                _prewarm_botocore()
                warmup_done.touch()
    except filelock.Timeout:
        # Lock timeout - another worker may be stuck
        # Wait for warmup_done marker with polling
        for _ in range(30):
            if warmup_done.exists():
                break
            time.sleep(1)
        else:
            # Continue anyway - tests may be slower but will work
            print("Warning: Botocore pre-warming timeout, continuing anyway")

    yield


def pytest_collection_modifyitems(items):
    """Auto-mark all tests in this directory with 'integration' marker."""
    for item in items:
        # Check if test is in the integration directory
        if "integration" in str(item.fspath):
            item.add_marker(pytest.mark.integration)


def get_worker_id(request) -> str:
    """
    Get the xdist worker ID for this test process.

    Returns:
        Worker ID string (e.g., 'gw0', 'gw1', 'master')
    """
    if hasattr(request.config, "workerinput"):
        return request.config.workerinput["workerid"]
    return "master"


def get_worker_number(worker_id: str) -> int:
    """
    Extract numeric worker number from worker ID.

    Args:
        worker_id: Worker ID string (e.g., 'gw0', 'gw1', 'master')

    Returns:
        Worker number (0 for master, 1-N for workers)
    """
    if worker_id == "master":
        return 0
    if worker_id.startswith("gw"):
        try:
            return int(worker_id[2:]) + 1
        except ValueError:
            return 0
    return 0


def cleanup_dynamodb_tables(worker_info: dict) -> None:
    """
    Clean up DynamoDB tables for this worker.

    Args:
        worker_info: Worker configuration dict with 'db_prefix'
    """
    import boto3

    from actingweb.db.dynamodb._ensure import reset_ensure_cache

    # Tables are deleted in-process below; the process-wide ensure_table()
    # memo must forget them or later accessors would skip re-creation.
    reset_ensure_cache()

    client = boto3.client(
        "dynamodb",
        region_name="us-west-1",
        endpoint_url=TEST_DYNAMODB_HOST,
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )

    # List and delete worker-specific tables
    try:
        response = client.list_tables()
        my_prefix = worker_info["db_prefix"]
        my_tables = [
            t for t in response.get("TableNames", []) if t.startswith(my_prefix)
        ]

        for table_name in my_tables:
            try:
                client.delete_table(TableName=table_name)
                # Wait for deletion to complete
                waiter = client.get_waiter("table_not_exists")
                waiter.wait(
                    TableName=table_name, WaiterConfig={"Delay": 1, "MaxAttempts": 10}
                )
            except Exception as e:
                print(f"Warning: Could not delete table {table_name}: {e}")
    except Exception as e:
        print(f"Warning: Could not list/delete DynamoDB tables: {e}")


# Test configuration
# Database backend selection
DATABASE_BACKEND = os.environ.get("DATABASE_BACKEND", "dynamodb")

# DynamoDB configuration
# Use AWS_DB_HOST from environment if set (for CI), otherwise use local default
TEST_DYNAMODB_HOST = os.environ.get("AWS_DB_HOST", "http://localhost:8001")

# PostgreSQL configuration
TEST_POSTGRES_HOST = os.environ.get("PG_DB_HOST", "localhost")
TEST_POSTGRES_PORT = os.environ.get("PG_DB_PORT", "5433")
TEST_POSTGRES_DB = os.environ.get("PG_DB_NAME", "actingweb_test")
TEST_POSTGRES_USER = os.environ.get("PG_DB_USER", "actingweb")
TEST_POSTGRES_PASSWORD = os.environ.get("PG_DB_PASSWORD", "testpassword")

TEST_APP_HOST = "localhost"
# Filled by the test_app fixture: its ActingWeb config.
TEST_APP_CONFIG: dict[str, Any] = {}
# Base ports - will be offset by worker number for parallel execution
BASE_APP_PORT = 5555
BASE_PEER_PORT = 5556
BASE_WWW_PORT = 5557
BASE_CLOSED_FACTORY_PORT = 5559
BASE_UNIQUE_CREATOR_PORT = 5560


@pytest.fixture(scope="session")
def worker_info(request) -> dict:
    """
    Provide worker-specific configuration for parallel test execution.

    Returns:
        Dict with 'worker_id', 'worker_num', 'db_prefix', 'port_offset'
    """
    worker_id = get_worker_id(request)
    worker_num = get_worker_number(worker_id)

    return {
        "worker_id": worker_id,
        "worker_num": worker_num,
        "db_prefix": f"test_w{worker_num}_",
        "port_offset": worker_num * 10,  # Each worker gets 10 ports
    }


@pytest.fixture(scope="session")
def docker_services():
    """
    Start database services (DynamoDB or PostgreSQL) via Docker Compose.

    If services are already running (e.g., in CI), skips docker-compose setup.
    Yields after services are ready, cleans up on session end.

    Note: Services are shared across all workers for parallel execution.
    Worker isolation is achieved through database table prefixes (DynamoDB)
    or schema prefixes (PostgreSQL).
    """
    # Determine which services to start based on DATABASE_BACKEND
    services_to_start = []
    if DATABASE_BACKEND == "dynamodb":
        services_to_start.append("dynamodb-test")
    elif DATABASE_BACKEND == "postgresql":
        services_to_start.append("postgres-test")

    # Check if services are already running
    services_already_running = False

    if DATABASE_BACKEND == "dynamodb":
        try:
            response = requests.get(f"{TEST_DYNAMODB_HOST}/", timeout=2)
            if response.status_code in [200, 400]:  # DynamoDB responds with 400 to /
                print(f"DynamoDB already running at {TEST_DYNAMODB_HOST}")
                services_already_running = True
        except requests.exceptions.ConnectionError:
            pass
    elif DATABASE_BACKEND == "postgresql":
        try:
            import psycopg

            conninfo = f"host={TEST_POSTGRES_HOST} port={TEST_POSTGRES_PORT} dbname={TEST_POSTGRES_DB} user={TEST_POSTGRES_USER} password={TEST_POSTGRES_PASSWORD}"
            with psycopg.connect(conninfo) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    print(
                        f"PostgreSQL already running at {TEST_POSTGRES_HOST}:{TEST_POSTGRES_PORT}"
                    )
                    services_already_running = True
        except Exception:
            pass

    started_docker_compose = False
    if not services_already_running:
        # Start Docker Compose with specific services
        service_args = " ".join(services_to_start)
        print(f"Starting {DATABASE_BACKEND} via docker-compose")
        subprocess.run(
            f"docker-compose -f docker-compose.test.yml up -d {service_args}",
            shell=True,
            check=True,
            cwd=os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
        )
        started_docker_compose = True

        # Wait for service to be ready
        max_retries = 30
        if DATABASE_BACKEND == "dynamodb":
            for _ in range(max_retries):
                try:
                    response = requests.get(f"{TEST_DYNAMODB_HOST}/", timeout=2)
                    if response.status_code in [200, 400]:
                        break
                except requests.exceptions.ConnectionError:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("DynamoDB failed to start within 30 seconds")
        elif DATABASE_BACKEND == "postgresql":
            for _ in range(max_retries):
                try:
                    import psycopg

                    conninfo = f"host={TEST_POSTGRES_HOST} port={TEST_POSTGRES_PORT} dbname={TEST_POSTGRES_DB} user={TEST_POSTGRES_USER} password={TEST_POSTGRES_PASSWORD}"
                    with psycopg.connect(conninfo) as conn:
                        with conn.cursor() as cur:
                            cur.execute("SELECT 1")
                            break
                except Exception:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("PostgreSQL failed to start within 30 seconds")

    yield

    # Cleanup: Stop Docker Compose only if we started it
    if started_docker_compose:
        print(f"Stopping docker-compose services: {services_to_start}")
        service_args = " ".join(services_to_start)
        subprocess.run(
            f"docker-compose -f docker-compose.test.yml down {service_args}",
            shell=True,
            check=False,
            cwd=os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
        )


@pytest.fixture(scope="session", autouse=True)
def setup_database(docker_services, worker_info):
    """
    Set up database for testing based on DATABASE_BACKEND.

    For PostgreSQL: Runs migrations to create tables with worker-specific schema.
    For DynamoDB: Pre-cleanup stale tables from previous failed runs.

    Sets the backend env vars FIRST: pynamodb model classes freeze
    AWS_DB_PREFIX / AWS_DB_HOST into Meta at import time, and importing
    anything under actingweb.db.dynamodb (e.g. the ensure-cache reset in
    cleanup_dynamodb_tables) imports every model module via the package
    __init__. If the env is not set before that first import, every model
    binds to the default prefix and to real AWS for the whole process.
    """
    os.environ["DATABASE_BACKEND"] = DATABASE_BACKEND
    if DATABASE_BACKEND == "dynamodb":
        os.environ["AWS_ACCESS_KEY_ID"] = "test"
        os.environ["AWS_SECRET_ACCESS_KEY"] = "test"
        os.environ["AWS_DB_HOST"] = TEST_DYNAMODB_HOST
        os.environ["AWS_DB_PREFIX"] = worker_info["db_prefix"]

    if DATABASE_BACKEND == "postgresql":
        # Point THIS process at the worker's schema before anything can touch
        # PostgreSQL. The connection pool (actingweb/db/postgresql/connection.py)
        # is a module-level global whose `configure` hook binds each physical
        # connection's search_path *at connection-creation time*, from the env
        # as it is right then. Individual app fixtures (test_app, www_test_app)
        # set PG_DB_PREFIX themselves, but a fixture that does not (e.g.
        # test_mcp_resource_regression's regression_test_app) would let the pool
        # be created with no prefix -- binding its connections to the bare
        # `public` schema, which CI also migrates, so queries there return zero
        # rows with no error rather than failing loudly. The pool then holds a
        # mix of correctly- and wrongly-bound connections and reads flake
        # depending on which one is checked out. Setting it here, in the
        # session-scoped database fixture, makes the worker schema authoritative
        # for every later consumer. Mirrors the AWS_DB_PREFIX line above.
        os.environ["PG_DB_HOST"] = TEST_POSTGRES_HOST
        os.environ["PG_DB_PORT"] = TEST_POSTGRES_PORT
        os.environ["PG_DB_NAME"] = TEST_POSTGRES_DB
        os.environ["PG_DB_USER"] = TEST_POSTGRES_USER
        os.environ["PG_DB_PASSWORD"] = TEST_POSTGRES_PASSWORD
        os.environ["PG_DB_PREFIX"] = worker_info["db_prefix"]
        os.environ["PG_DB_SCHEMA"] = "public"

        # Discard any pool built before the prefix above was in place. Setting
        # the env is not enough on its own: a pool created earlier in this
        # worker (unit tests do not use this fixture, and any PostgreSQL access
        # creates the pool on first use) already holds connections bound to the
        # bare `public` schema, and psycopg_pool never re-runs `configure` on
        # them. The pool would then hold a MIX of public-bound and
        # worker-schema-bound connections, and which one a query checks out is
        # load-dependent -- so a write could land in `public` while the read
        # went to the worker schema and came back empty, with no error. That is
        # not hypothetical: it produced an intermittent MCP trust-resolution
        # failure (empty trust list -> fail-closed -32003) reproducible with
        # `-n 4 --cov` on PostgreSQL, and it left stray rows behind in `public`.
        # Nothing else in this worker is using the database yet at this point
        # (this is the session-scoped fixture, before any app fixture starts a
        # server), so closing here is safe.
        try:
            from actingweb.db.postgresql.connection import close_pool

            close_pool()
        except Exception:  # pragma: no cover - defensive, backend may be absent
            pass

        # Pre-cleanup: Drop schema from previous failed run
        schema_name = f"{worker_info['db_prefix']}public"

        if schema_name != "public":
            try:
                import psycopg
                from psycopg import sql

                conninfo = f"host={TEST_POSTGRES_HOST} port={TEST_POSTGRES_PORT} dbname={TEST_POSTGRES_DB} user={TEST_POSTGRES_USER} password={TEST_POSTGRES_PASSWORD}"

                with psycopg.connect(conninfo) as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                                sql.Identifier(schema_name)
                            )
                        )
                    conn.commit()
                    print(f"Pre-cleanup: Dropped stale schema {schema_name}")
            except Exception as e:
                print(f"Pre-cleanup warning for schema {schema_name}: {e}")

        # Set environment for migration
        migration_env = os.environ.copy()
        migration_env["PG_DB_HOST"] = TEST_POSTGRES_HOST
        migration_env["PG_DB_PORT"] = TEST_POSTGRES_PORT
        migration_env["PG_DB_NAME"] = TEST_POSTGRES_DB
        migration_env["PG_DB_USER"] = TEST_POSTGRES_USER
        migration_env["PG_DB_PASSWORD"] = TEST_POSTGRES_PASSWORD
        migration_env["PG_DB_PREFIX"] = worker_info["db_prefix"]
        migration_env["PG_DB_SCHEMA"] = "public"

        # Run migrations
        migrations_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
            "actingweb",
            "db",
            "postgresql",
        )

        print(
            f"Running Alembic migrations for worker {worker_info['worker_id']} with schema {schema_name}"
        )
        subprocess.run(
            ["poetry", "run", "alembic", "upgrade", "head"],
            cwd=migrations_dir,
            env=migration_env,
            check=True,
            capture_output=True,
        )
    elif DATABASE_BACKEND == "dynamodb":
        # Pre-cleanup: Remove stale tables from previous failed runs
        cleanup_dynamodb_tables(worker_info)

    yield

    # Post-cleanup
    if DATABASE_BACKEND == "postgresql":
        schema_name = f"{worker_info['db_prefix']}public"
        try:
            import psycopg
            from psycopg import sql

            conninfo = f"host={TEST_POSTGRES_HOST} port={TEST_POSTGRES_PORT} dbname={TEST_POSTGRES_DB} user={TEST_POSTGRES_USER} password={TEST_POSTGRES_PASSWORD}"

            with psycopg.connect(conninfo) as conn:
                with conn.cursor() as cur:
                    # Only drop non-public schemas (worker-specific schemas)
                    if schema_name != "public":
                        cur.execute(
                            sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                                sql.Identifier(schema_name)
                            )
                        )
                conn.commit()
                print(f"Post-cleanup: Dropped schema {schema_name}")
        except Exception as e:
            print(f"Error cleaning up schema {schema_name}: {e}")
    elif DATABASE_BACKEND == "dynamodb":
        # Post-cleanup: Remove tables created during tests
        cleanup_dynamodb_tables(worker_info)


@pytest.fixture(scope="session")
def test_app(docker_services, setup_database, worker_info):  # pylint: disable=unused-argument
    """
    Start the test harness FastAPI application for the test session.

    Uses worker-specific port and database prefix for parallel execution.
    Returns the base URL for making requests.
    """
    from threading import Thread

    import uvicorn

    from .test_harness import create_test_app

    # Worker-specific configuration
    test_app_port = BASE_APP_PORT + worker_info["port_offset"]
    test_app_url = f"http://{TEST_APP_HOST}:{test_app_port}"

    # Set environment based on database backend
    os.environ["DATABASE_BACKEND"] = DATABASE_BACKEND

    if DATABASE_BACKEND == "dynamodb":
        # Set environment for DynamoDB with worker-specific prefix
        os.environ["AWS_ACCESS_KEY_ID"] = "test"
        os.environ["AWS_SECRET_ACCESS_KEY"] = "test"
        os.environ["AWS_DB_HOST"] = TEST_DYNAMODB_HOST
        os.environ["AWS_DB_PREFIX"] = worker_info["db_prefix"]
    elif DATABASE_BACKEND == "postgresql":
        # Set environment for PostgreSQL with worker-specific schema prefix
        os.environ["PG_DB_HOST"] = TEST_POSTGRES_HOST
        os.environ["PG_DB_PORT"] = TEST_POSTGRES_PORT
        os.environ["PG_DB_NAME"] = TEST_POSTGRES_DB
        os.environ["PG_DB_USER"] = TEST_POSTGRES_USER
        os.environ["PG_DB_PASSWORD"] = TEST_POSTGRES_PASSWORD
        os.environ["PG_DB_PREFIX"] = worker_info["db_prefix"]
        os.environ["PG_DB_SCHEMA"] = "public"

    # Create app
    fastapi_app, test_aw_app = create_test_app(
        fqdn=f"{TEST_APP_HOST}:{test_app_port}",
        proto="http://",
        enable_oauth=True,
        enable_mcp=True,
        enable_devtest=True,
        versioning=True,
    )
    # The app's config, for fixtures that act through the library (an
    # owner's OAuth2 client, which no HTTP route creates).
    TEST_APP_CONFIG["config"] = test_aw_app.get_config()

    # Run in background thread with uvicorn
    def run_app():
        uvicorn.run(
            fastapi_app,
            host="0.0.0.0",
            port=test_app_port,
            log_level="error",  # Suppress logs during tests
        )

    thread = Thread(target=run_app, daemon=True)
    thread.start()

    # Wait for app to be ready with improved reliability
    max_retries = 30
    for _ in range(max_retries):
        try:
            response = requests.get(f"{test_app_url}/", timeout=2)
            if response.status_code in [200, 404]:
                break
        except requests.exceptions.ConnectionError:
            pass
        time.sleep(0.5)  # Faster polling for quicker startup detection
    else:
        raise RuntimeError(
            f"Test app failed to start on port {test_app_port} within 30 seconds"
        )

    # Warmup: make a few requests to ensure the app is fully initialized
    # This helps prevent race conditions when the first real request hits
    for _ in range(3):
        try:
            requests.get(f"{test_app_url}/", timeout=2)
        except requests.exceptions.RequestException:
            pass
        time.sleep(0.1)

    return test_app_url


@pytest.fixture(scope="session")
def www_test_app(docker_services, setup_database, worker_info):  # pylint: disable=unused-argument
    """
    Start a test harness FastAPI application WITHOUT OAuth for www template testing.

    Uses worker-specific port for parallel execution.
    This allows testing www templates with basic auth instead of OAuth redirects.
    Returns the base URL for making requests.
    """
    from threading import Thread

    import uvicorn

    from .test_harness import create_test_app

    # Worker-specific port for www testing
    www_test_port = BASE_WWW_PORT + worker_info["port_offset"]
    www_test_url = f"http://{TEST_APP_HOST}:{www_test_port}"

    # Set environment based on database backend (uses same prefix as test_app for this worker)
    os.environ["DATABASE_BACKEND"] = DATABASE_BACKEND

    if DATABASE_BACKEND == "dynamodb":
        os.environ["AWS_ACCESS_KEY_ID"] = "test"
        os.environ["AWS_SECRET_ACCESS_KEY"] = "test"
        os.environ["AWS_DB_HOST"] = TEST_DYNAMODB_HOST
        os.environ["AWS_DB_PREFIX"] = worker_info["db_prefix"]
    elif DATABASE_BACKEND == "postgresql":
        os.environ["PG_DB_HOST"] = TEST_POSTGRES_HOST
        os.environ["PG_DB_PORT"] = TEST_POSTGRES_PORT
        os.environ["PG_DB_NAME"] = TEST_POSTGRES_DB
        os.environ["PG_DB_USER"] = TEST_POSTGRES_USER
        os.environ["PG_DB_PASSWORD"] = TEST_POSTGRES_PASSWORD
        os.environ["PG_DB_PREFIX"] = worker_info["db_prefix"]
        os.environ["PG_DB_SCHEMA"] = "public"

    # Create app WITHOUT OAuth
    fastapi_app, _ = create_test_app(
        fqdn=f"{TEST_APP_HOST}:{www_test_port}",
        proto="http://",
        enable_oauth=False,  # Disable OAuth for www testing
        enable_mcp=False,
        enable_devtest=True,
    )

    # Run in background thread with uvicorn
    def run_app():
        uvicorn.run(fastapi_app, host="0.0.0.0", port=www_test_port, log_level="error")

    thread = Thread(target=run_app, daemon=True)
    thread.start()

    # Wait for app to be ready with improved reliability
    max_retries = 30
    for _ in range(max_retries):
        try:
            response = requests.get(f"{www_test_url}/", timeout=2)
            if response.status_code in [200, 404]:
                break
        except requests.exceptions.ConnectionError:
            pass
        time.sleep(0.5)  # Faster polling for quicker startup detection
    else:
        raise RuntimeError(
            f"WWW test app failed to start on port {www_test_port} within 30 seconds"
        )

    # Warmup: make a few requests to ensure the app is fully initialized
    for _ in range(3):
        try:
            requests.get(f"{www_test_url}/", timeout=2)
        except requests.exceptions.RequestException:
            pass
        time.sleep(0.1)

    return www_test_url


@pytest.fixture(scope="session")
def peer_app(docker_services, setup_database, worker_info):  # pylint: disable=unused-argument
    """
    Start a second test harness FastAPI application on a different port.

    Uses worker-specific port for parallel execution.
    This acts as a peer actor for testing trust relationships.
    Returns the base URL for making requests.
    """
    from threading import Thread

    import uvicorn

    from .test_harness import create_test_app

    # Worker-specific port for peer app
    peer_app_port = BASE_PEER_PORT + worker_info["port_offset"]
    peer_app_url = f"http://{TEST_APP_HOST}:{peer_app_port}"

    # Environment already set by test_app fixture (shares same database prefix for this worker)
    # Create peer app
    fastapi_app, _ = create_test_app(
        fqdn=f"{TEST_APP_HOST}:{peer_app_port}",
        proto="http://",
        enable_oauth=True,
        enable_mcp=True,
        enable_devtest=True,
    )

    # Run in background thread with uvicorn
    def run_app():
        uvicorn.run(fastapi_app, host="0.0.0.0", port=peer_app_port, log_level="error")

    thread = Thread(target=run_app, daemon=True)
    thread.start()

    # Wait for app to be ready with improved reliability
    max_retries = 30
    for _ in range(max_retries):
        try:
            response = requests.get(f"{peer_app_url}/", timeout=2)
            if response.status_code in [200, 404]:
                break
        except requests.exceptions.ConnectionError:
            pass
        time.sleep(0.5)  # Faster polling for quicker startup detection
    else:
        raise RuntimeError(
            f"Peer app failed to start on port {peer_app_port} within 30 seconds"
        )

    # Warmup: make a few requests to ensure the app is fully initialized
    # This is especially important for peer_app which receives trust requests
    for _ in range(3):
        try:
            requests.get(f"{peer_app_url}/", timeout=2)
        except requests.exceptions.RequestException:
            pass
        time.sleep(0.1)

    return peer_app_url


@pytest.fixture
def http_client(test_app: str, peer_app: str) -> requests.Session:
    """
    HTTP client for making requests to the test app.

    Returns a requests.Session with base_url and peer_url set.
    """
    session = requests.Session()
    session.base_url = test_app  # type: ignore  # Custom attribute for convenience
    session.peer_url = peer_app  # type: ignore  # Custom attribute for peer server
    return session


class ActorManager:
    """Helper class for managing test actors with automatic cleanup."""

    def __init__(self, base_url: str, worker_id: str = "master"):
        self.base_url = base_url
        self.worker_id = worker_id
        self.actors: list[dict] = []
        self._counter = 0

    def create(self, creator: str, passphrase: str | None = None) -> dict:
        """
        Create a test actor with unique email for parallel execution.

        If creator doesn't contain a UUID, adds a unique suffix based on worker ID
        and counter to ensure uniqueness across parallel workers.

        Returns:
            Dict with 'id', 'url', 'creator', 'passphrase'
        """
        import uuid

        # Make email unique by adding worker ID and counter if not already unique
        if "@" in creator and "_" not in creator.split("@")[0]:
            # Extract email parts
            local, domain = creator.split("@", 1)
            # Add worker ID and counter for uniqueness
            unique_id = uuid.uuid4().hex[:8]
            self._counter += 1
            unique_creator = (
                f"{local}_{self.worker_id}_{self._counter}_{unique_id}@{domain}"
            )
        else:
            # Already has unique identifier or not an email
            unique_creator = creator

        body = {"creator": unique_creator}
        if passphrase:
            body["passphrase"] = passphrase

        response = requests.post(
            f"{self.base_url}/",
            json=body,
            headers={"Content-Type": "application/json"},
        )

        if response.status_code != 201:
            raise RuntimeError(
                f"Failed to create actor: {response.status_code} {response.text}"
            )

        actor = {
            "id": response.json()["id"],
            "url": response.headers["Location"],
            "creator": response.json()["creator"],
            "passphrase": response.json()["passphrase"],
        }

        self.actors.append(actor)
        return actor

    def cleanup(self):
        """Delete all created actors."""
        for actor in self.actors:
            try:
                requests.delete(
                    actor["url"],
                    auth=(actor["creator"], actor["passphrase"]),
                )
            except Exception:
                pass  # Best effort cleanup


@pytest.fixture
def actor_factory(test_app: str, worker_info: dict):
    """
    Factory fixture for creating test actors with automatic cleanup.

    Generates unique actor emails per worker for parallel test execution.

    Usage:
        def test_something(actor_factory):
            actor = actor_factory.create("test@example.com")
            # actor["id"], actor["url"], actor["passphrase"] available
            # Email will be automatically made unique with worker ID
    """
    manager = ActorManager(test_app, worker_info["worker_id"])
    yield manager
    manager.cleanup()


@pytest.fixture(scope="class")
def class_actor_factory(test_app: str, worker_info: dict):
    """As ``actor_factory``, but its actors live until the class ends: for a
    test class whose numbered methods share the actors its first method
    creates (``actor_factory`` deletes them when that method ends)."""
    manager = ActorManager(test_app, worker_info["worker_id"])
    yield manager
    manager.cleanup()


@pytest.fixture
def oauth2_client(test_app, worker_info):
    """
    Create an authenticated OAuth2 client for testing OAuth2-protected endpoints.

    An actor's owner creates the client for that actor (4.0: an anonymously
    registered client may not use ``client_credentials``), and the client
    holds a ``client_credentials`` token bound to that actor.

    Returns:
        OAuth2TestHelper instance with valid access token
    """
    from .utils.oauth2_helper import create_owner_client

    return create_owner_client(
        test_app,
        TEST_APP_CONFIG["config"],
        worker_id=worker_info["worker_id"],
        client_name="Test Fixture Client",
    )


@pytest.fixture
def trust_helper():
    """
    Helper fixture for establishing trust relationships between actors.

    Usage:
        def test_trust(actor_factory, trust_helper):
            actor1 = actor_factory.create("user1@example.com")
            actor2 = actor_factory.create("user2@example.com")
            trust = trust_helper.establish(actor1, actor2, "friend")
    """

    class TrustHelper:
        def establish(
            self,
            from_actor: dict,
            to_actor: dict,
            relationship: str = "friend",
            approve: bool = True,
        ) -> dict:
            """
            Establish trust from from_actor to to_actor.

            Returns:
                Trust relationship dict with 'secret', 'url', etc.
            """
            # Initiate trust from from_actor
            response = requests.post(
                f"{from_actor['url']}/trust",
                json={
                    "url": to_actor["url"],
                    "relationship": relationship,
                },
                auth=(from_actor["creator"], from_actor["passphrase"]),
            )

            if response.status_code != 201:
                raise RuntimeError(f"Failed to initiate trust: {response.status_code}")

            trust = response.json()
            trust["url"] = response.headers["Location"]

            # Approve trust at to_actor if requested
            if approve:
                reciprocal_url = (
                    f"{to_actor['url']}/trust/{relationship}/{from_actor['id']}"
                )
                response = requests.put(
                    reciprocal_url,
                    json={"approved": True},
                    auth=(to_actor["creator"], to_actor["passphrase"]),
                )

                if response.status_code != 204:
                    raise RuntimeError(
                        f"Failed to approve trust from to_actor: {response.status_code}"
                    )

                # Also approve from from_actor's side to establish mutual trust
                peer_id = trust["peerid"]
                from_actor_approval_url = (
                    f"{from_actor['url']}/trust/{relationship}/{peer_id}"
                )
                response = requests.put(
                    from_actor_approval_url,
                    json={"approved": True},
                    auth=(from_actor["creator"], from_actor["passphrase"]),
                )

                if response.status_code not in [200, 204]:
                    raise RuntimeError(
                        f"Failed to approve trust from from_actor: {response.status_code}"
                    )

            return trust

    return TrustHelper()


# Base port for subscriber app
BASE_SUBSCRIBER_PORT = 5558


@pytest.fixture(scope="session")
def subscriber_app(docker_services, setup_database, worker_info):  # pylint: disable=unused-argument
    """
    Start a subscriber test app with subscription processing enabled.

    Uses a different port than test_app and peer_app.
    Returns the base URL for making requests.
    """
    from threading import Thread

    import uvicorn

    from .test_harness import create_test_app

    subscriber_port = BASE_SUBSCRIBER_PORT + worker_info["port_offset"]
    subscriber_url = f"http://{TEST_APP_HOST}:{subscriber_port}"

    # Environment already set by test_app fixture
    fastapi_app, _ = create_test_app(
        fqdn=f"{TEST_APP_HOST}:{subscriber_port}",
        proto="http://",
        enable_oauth=True,
        enable_mcp=False,
        enable_devtest=True,
        enable_subscription_processing=True,
        subscription_config={
            "auto_sequence": True,
            "auto_storage": True,
            "auto_cleanup": True,
            "gap_timeout_seconds": 2.0,  # Shorter for testing
            "max_pending": 50,
        },
    )

    # Run in background thread with uvicorn
    def run_app():
        uvicorn.run(
            fastapi_app, host="0.0.0.0", port=subscriber_port, log_level="error"
        )

    thread = Thread(target=run_app, daemon=True)
    thread.start()

    # Wait for app to be ready
    max_retries = 30
    for _ in range(max_retries):
        try:
            response = requests.get(f"{subscriber_url}/", timeout=2)
            if response.status_code in [200, 404]:
                break
        except requests.exceptions.ConnectionError:
            pass
        time.sleep(0.5)
    else:
        raise RuntimeError(
            f"Subscriber app failed to start on port {subscriber_port} within 30 seconds"
        )

    # Warmup
    for _ in range(3):
        try:
            requests.get(f"{subscriber_url}/", timeout=2)
        except requests.exceptions.RequestException:
            pass
        time.sleep(0.1)

    return subscriber_url


# The wire apps (the subscription wire harness, tests/integration/_wire.py):
# two apps shaped like the consumer, both recording. 5561 and 5562.
BASE_WIRE_PORT = 5561
BASE_WIRE_PEER_PORT = 5562
BASE_WIRE_OTHER_PORT = 5563
# The fourth: OAuth2 and MCP on, its provider a stand-in it serves itself
# (tests/integration/_oauth_stub.py). The last free port of a worker's ten.
BASE_WIRE_OAUTH_PORT = 5564


def _start_wire_app(name: str, port: int, *, oauth: bool = False):
    """Start one recording wire app on ``port``; return its ``WireHost``.

    ``oauth``: OAuth2 and MCP on, with the stand-in provider (``wire_oauth``).
    """
    import socket
    from threading import Thread

    import uvicorn

    from ._wire import WireHost
    from .test_harness import create_test_app

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            raise RuntimeError(f"{name}: port {port} is already in use")

    oauth_stub = None
    if oauth:
        from ._oauth_stub import new_apple_signing_key_pem

        oauth_stub = new_apple_signing_key_pem()

    url = f"http://{TEST_APP_HOST}:{port}"
    fastapi_app, aw_app = create_test_app(
        fqdn=f"{TEST_APP_HOST}:{port}",
        proto="http://",
        enable_oauth=False,
        enable_mcp=oauth,
        oauth_stub=oauth_stub,
        enable_devtest=True,
        enable_subscription_processing=True,
        subscription_config={
            "auto_sequence": True,
            "auto_storage": True,
            "auto_cleanup": True,
            "gap_timeout_seconds": 2.0,
            "max_pending": 5,
        },
        sync_callbacks=False,  # the consumer's shape off Lambda
        peer_capabilities=True,
        peer_permissions=True,
        peer_profile=True,
        record=name,
    )

    def run_app():
        uvicorn.run(fastapi_app, host="0.0.0.0", port=port, log_level="error")

    Thread(target=run_app, daemon=True).start()
    for _ in range(60):
        try:
            if requests.get(f"{url}/", timeout=2).status_code in (200, 404):
                break
        except requests.exceptions.ConnectionError:
            pass
        time.sleep(0.5)
    else:
        raise RuntimeError(f"{name} failed to start on port {port}")
    return WireHost(name, url, aw_app.get_config())


@pytest.fixture(scope="session")
def wire_app(docker_services, setup_database, test_app, worker_info):  # pylint: disable=unused-argument
    """The first wire app (the environment is set by ``test_app``)."""
    return _start_wire_app("wire_app", BASE_WIRE_PORT + worker_info["port_offset"])


@pytest.fixture(scope="session")
def wire_peer_app(docker_services, setup_database, test_app, worker_info):  # pylint: disable=unused-argument
    """The second wire app, for the two-host topology."""
    return _start_wire_app(
        "wire_peer_app", BASE_WIRE_PEER_PORT + worker_info["port_offset"]
    )


@pytest.fixture(scope="session")
def wire_other_app(docker_services, setup_database, test_app, worker_info):  # pylint: disable=unused-argument
    """A third recorded wire app: a host a request names, which must receive
    nothing (the security plan's access and trust rows)."""
    return _start_wire_app(
        "wire_other_app", BASE_WIRE_OTHER_PORT + worker_info["port_offset"]
    )


@pytest.fixture(scope="session")
def wire_oauth(docker_services, setup_database, test_app, worker_info):  # pylint: disable=unused-argument
    """The fourth wire app: OAuth2 (Google and Apple, both the stand-in) and
    MCP on (the grant rows ``WG14`` to ``WG17``)."""
    return _start_wire_app(
        "wire_oauth", BASE_WIRE_OAUTH_PORT + worker_info["port_offset"], oauth=True
    )


@pytest.fixture
def wire_pair(wire_app, wire_peer_app, worker_info):
    """A factory for a publisher A and a subscriber B with trust, grant and
    subscription, in one of two topologies; torn down through the library.

    Returns a ``WirePairFactory``: calling it, ``make(topology, *, grant,
    subtarget, granularity, warm_capabilities, relationship, subscribe)``,
    returns a ``Scenario``; ``relationship`` is ``friend`` or one of the
    consumer's types (``subscriber``, ``subscriber_adopted``),
    ``subscribe=False`` stops before B subscribes. ``topology`` is
    ``same_host`` (both on ``wire_app``) or ``two_hosts`` (B on
    ``wire_peer_app``). ``add_peer(scenario, name, relationship, *,
    approve, to)`` adds a third actor on ``wire_app`` with a trust to B
    (``to="B"``) or to A (``to="A"``), named in the scenario (its id,
    creator and trust secret), and returns it with its trust secret.
    ``add_subscriber(scenario, name, *, host, ...)`` adds another subscriber
    of A (trust, grant, subscription, warm cache) on ``"app"`` or
    ``"peer"``; ``subscribe(scenario, subscriber, ...)`` gives a subscriber
    one more subscription; ``deleted(actor)`` tells the teardown a row
    deleted that actor itself.
    """
    import uuid

    from actingweb.db import get_subscription_suspension

    from ._wire import Scenario, WireActor, WireHost, all_names

    created: list[WireActor] = []
    # Actors a row deleted on purpose: the teardown does not miss them.
    gone: set[str] = set()

    def create(name: str, host: WireHost) -> WireActor:
        creator = f"{name.lower()}_{uuid.uuid4().hex[:8]}@example.test"
        response = requests.post(f"{host.url}/", json={"creator": creator})
        assert response.status_code == 201, response.text
        actor = WireActor(name, host, response.json())
        created.append(actor)
        return actor

    def make(
        topology: str = "same_host",
        *,
        grant: list[str] | dict[str, Any] | None = None,
        subtarget: str = "",
        granularity: str = "high",
        warm_capabilities: bool = True,
        relationship: str = "friend",
        subscribe: bool = True,
        resource: str = "",
    ) -> Scenario:
        a = create("A", wire_app)
        b = create("B", wire_app if topology == "same_host" else wire_peer_app)
        secrets: dict[str, str] = {
            a.passphrase: "A.passphrase",
            b.passphrase: "B.passphrase",
        }
        secret = connect(
            a,
            b,
            relationship=relationship,
            grant=grant,
            subscribe=subscribe,
            subtarget=subtarget,
            resource=resource,
            granularity=granularity,
            warm_capabilities=warm_capabilities,
        )
        secrets[secret] = "trust:A-B"

        names = all_names([a, b])
        names[a.creator] = "A.creator"
        names[b.creator] = "B.creator"
        scenario = Scenario(a, [b], names, secrets)
        scenario.relationship = relationship
        scenario.trust_secret = secret
        return scenario

    def connect(
        a: WireActor,
        b: WireActor,
        *,
        relationship: str,
        grant: list[str] | dict[str, Any] | None,
        subscribe: bool,
        subtarget: str,
        resource: str,
        granularity: str,
        warm_capabilities: bool,
    ) -> str:
        """B trusts A, both approve, A grants, B subscribes; the trust secret."""
        # B asks A for trust; both sides approve (the trust helper's shape).
        response = requests.post(
            f"{b.url}/trust",
            json={"url": a.url, "relationship": relationship},
            auth=b.basic,
        )
        assert response.status_code == 201, response.text
        secret = response.json()["secret"]
        assert (
            requests.put(
                f"{a.url}/trust/{relationship}/{b.id}",
                json={"approved": True},
                auth=a.basic,
            ).status_code
            == 204
        )
        response = requests.put(
            f"{b.url}/trust/{relationship}/{a.id}",
            json={"approved": True},
            auth=b.basic,
        )
        assert response.status_code in (200, 204), response.text

        # A grants B what it may read (the permission callback reaches B now).
        if grant is not None:
            response = requests.put(
                f"{a.url}/trust/{relationship}/{b.id}/permissions",
                json={"properties": grant},
                auth=a.basic,
            )
            assert response.status_code in (200, 201, 204), response.text

        # B subscribes at A (the consumer's lifecycle hook does this).
        if subscribe:
            add_subscription(
                a, b, subtarget=subtarget, resource=resource, granularity=granularity
            )

        # A's cache of B's capabilities, as a mutual pair would have it. Cold,
        # a resume schedules a background refresh that races the resync
        # callback and the recording's nesting flips between runs.
        if warm_capabilities:
            from actingweb.peer_capabilities import PeerCapabilities

            assert PeerCapabilities(a.interface(), b.id).refresh()
        return secret

    def add_subscription(
        a: WireActor,
        b: WireActor,
        *,
        subtarget: str = "",
        resource: str = "",
        granularity: str = "high",
    ) -> None:
        body: dict[str, Any] = {
            "peerid": a.id,
            "target": "properties",
            "subtarget": subtarget,
            "granularity": granularity,
        }
        if resource:
            body["resource"] = resource
        response = requests.post(f"{b.url}/subscriptions", json=body, auth=b.basic)
        assert response.status_code in (201, 204), response.text

    def add_subscriber(
        scenario: Scenario,
        name: str,
        *,
        host: str = "app",
        grant: list[str] | dict[str, Any] | None = None,
        subtarget: str = "",
        resource: str = "",
        granularity: str = "high",
        subscribe: bool = True,
    ) -> WireActor:
        sub = create(name, wire_app if host == "app" else wire_peer_app)
        secret = connect(
            scenario.publisher,
            sub,
            relationship=scenario.relationship,
            grant=grant,
            subscribe=subscribe,
            subtarget=subtarget,
            resource=resource,
            granularity=granularity,
            warm_capabilities=True,
        )
        scenario.subscribers.append(sub)
        scenario.name(sub.id, name)
        scenario.name(sub.creator, f"{name}.creator")
        scenario.name(sub.passphrase, f"{name}.passphrase", secret=True)
        scenario.name(secret, f"trust:A-{name}", secret=True)
        return sub

    def add_peer(
        scenario: Scenario,
        name: str,
        relationship: str = "friend",
        *,
        approve: bool = True,
        to: str = "B",
    ) -> tuple[WireActor, str]:
        other = scenario.subscribers[0] if to == "B" else scenario.publisher
        peer = create(name, wire_app)
        response = requests.post(
            f"{peer.url}/trust",
            json={"url": other.url, "relationship": relationship},
            auth=peer.basic,
        )
        assert response.status_code == 201, response.text
        secret = response.json()["secret"]
        if approve:
            assert (
                requests.put(
                    f"{other.url}/trust/{relationship}/{peer.id}",
                    json={"approved": True},
                    auth=other.basic,
                ).status_code
                == 204
            )
            response = requests.put(
                f"{peer.url}/trust/{relationship}/{other.id}",
                json={"approved": True},
                auth=peer.basic,
            )
            assert response.status_code in (200, 204), response.text
        scenario.name(peer.id, name)
        scenario.name(peer.creator, f"{name}.creator")
        scenario.name(peer.passphrase, f"{name}.passphrase", secret=True)
        scenario.name(secret, f"trust:{name}-{to}", secret=True)
        return peer, secret

    def add_actor(scenario: Scenario, name: str) -> WireActor:
        actor = create(name, wire_app)
        scenario.name(actor.id, name)
        scenario.name(actor.creator, f"{name}.creator")
        scenario.name(actor.passphrase, f"{name}.passphrase", secret=True)
        return actor

    class WirePairFactory:
        """``wire_pair``'s value: call it for a pair; ``add_peer`` for a third
        actor with a trust, ``add_actor`` for one without, ``add_subscriber``
        for another subscriber of A, ``subscribe`` for one more subscription,
        ``deleted`` for an actor the row deletes itself."""

        def add_subscriber(
            self, scenario: Scenario, name: str, **kwargs: Any
        ) -> WireActor:
            return add_subscriber(scenario, name, **kwargs)

        def subscribe(
            self, scenario: Scenario, subscriber: WireActor, **kwargs: Any
        ) -> None:
            add_subscription(scenario.publisher, subscriber, **kwargs)

        def deleted(self, actor: WireActor) -> None:
            gone.add(actor.id)

        def add_actor(self, scenario: Scenario, name: str) -> WireActor:
            return add_actor(scenario, name)

        def __call__(self, *args: Any, **kwargs: Any) -> Scenario:
            return make(*args, **kwargs)

        def add_peer(
            self,
            scenario: Scenario,
            name: str,
            relationship: str = "friend",
            *,
            approve: bool = True,
            to: str = "B",
        ) -> tuple[WireActor, str]:
            return add_peer(scenario, name, relationship, approve=approve, to=to)

    yield WirePairFactory()

    # Teardown through the library, by id: suspension rows first (an actor a
    # row deleted over REST already has none; resuming first keeps a
    # suspended target from muting the deletion's own diffs), then the
    # actors. Fails loudly on a leftover.
    leftovers: list[str] = []
    for actor in created:
        suspension_store = get_subscription_suspension(actor.host.config, actor.id)
        for target, subtarget in suspension_store.get_all_suspended():
            suspension_store.resume(target, subtarget or None)
    for actor in created:
        try:
            actor.interface().delete()
        except AssertionError:
            if actor.id not in gone:
                leftovers.append(f"{actor.name} already gone")
    from actingweb.actor import Actor

    for actor in created:
        probe = Actor(config=actor.host.config)
        probe.get(actor_id=actor.id)
        if probe.id:
            leftovers.append(f"{actor.name} still loads")
        store = get_subscription_suspension(actor.host.config, actor.id)
        if store.get_all_suspended():
            leftovers.append(f"{actor.name} has suspension rows")
    assert not leftovers, leftovers


@pytest.fixture
def callback_sender():
    """
    Helper fixture for sending subscription callbacks.

    Handles callback wrapper format per protocol spec.
    """
    from datetime import UTC, datetime

    class CallbackSender:
        def send(
            self,
            to_actor: dict,
            from_actor_id: str,
            subscription_id: str,
            sequence: int,
            data: dict,
            trust_secret: str,
            callback_type: str = "diff",
        ) -> requests.Response:
            """Send a subscription callback."""
            callback_url = f"{to_actor['url']}/callbacks/subscriptions/{from_actor_id}/{subscription_id}"

            payload = {
                "id": from_actor_id,
                "target": "properties",
                "sequence": sequence,
                "timestamp": datetime.now(UTC).isoformat(),
                "granularity": "high",
                "subscriptionid": subscription_id,
                "data": data,
            }

            if callback_type == "resync":
                payload["type"] = "resync"

            return requests.post(
                callback_url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {trust_secret}",
                    "Content-Type": "application/json",
                },
            )

        def send_out_of_order(
            self,
            to_actor: dict,
            from_actor_id: str,
            subscription_id: str,
            sequences: list[int],
            trust_secret: str,
        ) -> list[requests.Response]:
            """Send multiple callbacks with specified sequence order."""
            responses = []
            for seq in sequences:
                resp = self.send(
                    to_actor=to_actor,
                    from_actor_id=from_actor_id,
                    subscription_id=subscription_id,
                    sequence=seq,
                    data={"test_seq": seq},
                    trust_secret=trust_secret,
                )
                responses.append(resp)
            return responses

    return CallbackSender()


@pytest.fixture
def remote_store_verifier():
    """
    Helper fixture for verifying RemotePeerStore contents.
    """

    class RemoteStoreVerifier:
        def get_stored_data(
            self,
            actor_url: str,
            actor_auth: tuple[str, str],
            peer_id: str,
        ) -> dict:
            """Get all data stored for a peer in the remote store."""
            # Access internal attributes via devtest endpoint
            bucket = f"remote:{peer_id}"
            response = requests.get(
                f"{actor_url}/devtest/attributes/{bucket}",
                auth=actor_auth,
            )
            if response.status_code == 200:
                return response.json()
            return {}

        def verify_data_exists(
            self,
            actor_url: str,
            actor_auth: tuple[str, str],
            peer_id: str,
            key: str,
        ) -> bool:
            """Check if specific data exists in remote store."""
            data = self.get_stored_data(actor_url, actor_auth, peer_id)
            return key in data

        def verify_list_exists(
            self,
            actor_url: str,
            actor_auth: tuple[str, str],
            peer_id: str,
            list_name: str,
        ) -> bool:
            """Check if a list exists in the remote store (its ``-meta`` row
            since 4.0; ``:meta`` for a list still in the old layout)."""
            data = self.get_stored_data(actor_url, actor_auth, peer_id)
            return f"list:{list_name}-meta" in data or f"list:{list_name}:meta" in data

        def get_callback_state(
            self,
            actor_url: str,
            actor_auth: tuple[str, str],
            peer_id: str,
            subscription_id: str,
        ) -> dict:
            """Get callback processor state for a subscription."""
            bucket = "_callback_state"
            key = f"state:{peer_id}:{subscription_id}"
            response = requests.get(
                f"{actor_url}/devtest/attributes/{bucket}/{key}",
                auth=actor_auth,
            )
            if response.status_code == 200:
                return response.json()
            return {}

        def get_all_callback_state(
            self,
            actor_url: str,
            actor_auth: tuple[str, str],
        ) -> dict:
            """Get all callback state for an actor."""
            bucket = "_callback_state"
            response = requests.get(
                f"{actor_url}/devtest/attributes/{bucket}",
                auth=actor_auth,
            )
            if response.status_code == 200:
                return response.json()
            return {}

    return RemoteStoreVerifier()


# Outside the 10-port block each worker takes from 5555 (port_offset).
BASE_DEFERRED_PORT = 5755


@pytest.fixture(scope="session")
def deferred_app(docker_services, setup_database, worker_info):  # pylint: disable=unused-argument
    """A test harness with ``with_deferred_deletion()`` on its own worker
    port (4.2); returns ``(url, aw_app)``."""
    from threading import Thread

    import uvicorn

    from .test_harness import create_test_app

    port = BASE_DEFERRED_PORT + worker_info["port_offset"]
    url = f"http://{TEST_APP_HOST}:{port}"
    fastapi_app, aw_app = create_test_app(
        fqdn=f"{TEST_APP_HOST}:{port}",
        proto="http://",
        enable_oauth=False,
        enable_mcp=False,
        enable_devtest=True,
        deferred_deletion=True,
    )
    Thread(
        target=lambda: uvicorn.run(
            fastapi_app, host="0.0.0.0", port=port, log_level="error"
        ),
        daemon=True,
    ).start()
    for _ in range(30):
        try:
            if requests.get(f"{url}/", timeout=2).status_code in [200, 404]:
                break
        except requests.exceptions.ConnectionError:
            pass
        time.sleep(0.5)
    else:
        raise RuntimeError(f"Deferred-deletion app failed to start on port {port}")
    return url, aw_app


@pytest.fixture(scope="session")
def closed_factory_app(docker_services, setup_database, worker_info):  # pylint: disable=unused-argument
    """A test harness with ``with_open_factory(False)`` on its own worker port."""
    from threading import Thread

    import uvicorn

    from .test_harness import create_test_app

    port = BASE_CLOSED_FACTORY_PORT + worker_info["port_offset"]
    url = f"http://{TEST_APP_HOST}:{port}"

    fastapi_app, _ = create_test_app(
        fqdn=f"{TEST_APP_HOST}:{port}",
        proto="http://",
        enable_oauth=False,
        enable_mcp=False,
        enable_devtest=True,
        open_factory=False,
    )

    Thread(
        target=lambda: uvicorn.run(
            fastapi_app, host="0.0.0.0", port=port, log_level="error"
        ),
        daemon=True,
    ).start()

    for _ in range(30):
        try:
            if requests.get(f"{url}/", timeout=2).status_code in [200, 404]:
                break
        except requests.exceptions.ConnectionError:
            pass
        time.sleep(0.5)
    else:
        raise RuntimeError(f"Closed-factory app failed to start on port {port}")
    return url


@pytest.fixture(scope="module")
def unique_creator_store(docker_services, setup_database, worker_info):  # pylint: disable=unused-argument
    """An empty store of this module's own, for the creator-uniqueness tests
    (``tests/integration/_isolated_store.py`` says why). Yields a config with
    ``unique_creator`` on; enforcement itself is not enabled."""
    from actingweb.config import Config

    from ._isolated_store import isolated_store

    with isolated_store(DATABASE_BACKEND, worker_info["db_prefix"]):
        yield Config(
            database=DATABASE_BACKEND,
            fqdn="test.example.com",
            proto="https://",
            aw_type="urn:actingweb:test:unique_creator",
            unique_creator=True,
            force_email_prop_as_creator=False,
        )


@pytest.fixture
def fresh_store(unique_creator_store):
    """The isolated store, emptied before the test."""
    from ._isolated_store import wipe_store

    wipe_store(DATABASE_BACKEND)
    return unique_creator_store


@pytest.fixture
def enforced_store(fresh_store):
    """The isolated store, emptied and with enforcement enabled."""
    from ._isolated_store import enable_enforcement

    enable_enforcement(fresh_store)
    return fresh_store


@pytest.fixture(scope="module")
def unique_creator_app(unique_creator_store, worker_info):
    """A harness with ``with_unique_creator()`` on the isolated store, on its
    own worker port; stopped when the module ends. Tests take
    ``enforced_store`` as well, so each starts on an empty, enabled store."""
    from threading import Thread

    import uvicorn

    from ._isolated_store import enable_enforcement, wipe_store
    from .test_harness import create_test_app

    port = BASE_UNIQUE_CREATOR_PORT + worker_info["port_offset"]
    url = f"http://{TEST_APP_HOST}:{port}"
    wipe_store(DATABASE_BACKEND)
    enable_enforcement(unique_creator_store)
    fastapi_app, _ = create_test_app(
        fqdn=f"{TEST_APP_HOST}:{port}",
        proto="http://",
        enable_oauth=False,
        enable_mcp=False,
        enable_devtest=True,
        unique_creator=True,
    )
    server = uvicorn.Server(
        uvicorn.Config(fastapi_app, host="0.0.0.0", port=port, log_level="error")
    )
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(30):
        try:
            if requests.get(f"{url}/", timeout=2).status_code in [200, 404]:
                break
        except requests.exceptions.ConnectionError:
            pass
        time.sleep(0.5)
    else:
        raise RuntimeError(f"Unique-creator app failed to start on port {port}")
    yield url
    server.should_exit = True
    thread.join(timeout=10)
