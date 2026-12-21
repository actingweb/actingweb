#!/usr/bin/env python3
"""
ActingWeb Demo Application using the modern interface.

This demonstrates the new ActingWeb interface with clean, fluent configuration
and decorator-based hooks instead of the old OnAWBase system. This is a pure
ActingWeb protocol demo -- OAuth2, methods, actions, callbacks, properties,
trust, and subscriptions -- not an MCP integration example; see
examples/mcp_quickstart.py for that.
"""

import logging
import os
import sys
from urllib.parse import urlsplit

from dotenv import load_dotenv
from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from actingweb.interface import ActingWebApp

# Load environment variables from .env file before any config is read
load_dotenv()

# A WSGI loader (Serverless/gunicorn importing a dotted module path such as
# examples.demo.application) puts the deployment root on sys.path, not this
# file's own directory -- unlike running this file directly, where Python
# does that automatically. Without this, `from shared_hooks import ...`
# resolves only by accident, depending on how this module was loaded.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from shared_hooks import register_all_shared_hooks  # noqa: E402

# Configure logging
logging.basicConfig(stream=sys.stderr, level=os.getenv("LOG_LEVEL", "INFO"))
LOG = logging.getLogger()
LOG.setLevel(os.getenv("LOG_LEVEL", "INFO"))

# Suppress noisy urllib3 connection pool debug logs
logging.getLogger("urllib3.connectionpool").setLevel(logging.WARNING)

# Create ActingWeb app with fluent configuration
# Property-list item limits (see with_list_item_limits below).
LIST_ITEM_SPAN_THRESHOLD = 390_000
LIST_ITEM_MAX_BYTES = 2 * 2**20

aw_app = (
    ActingWebApp(
        aw_type="urn:actingweb:actingweb.io:actingwebdemo",
        database="dynamodb",
        fqdn=os.getenv("APP_HOST_FQDN", "localhost:5000"),
        proto=os.getenv("APP_HOST_PROTOCOL", "https://"),
    )
    .with_web_ui(enable=True)
    # Defaults to disabled -- this is the code behind demo.actingweb.io, and
    # devtest exposes mutation/read endpoints plus a passphrase OAuth grant
    # that must not be reachable in a live deployment. Set ENABLE_DEVTEST=true
    # for local development only.
    .with_devtest(enable=os.getenv("ENABLE_DEVTEST", "false").lower() == "true")
    .with_bot(
        token=os.getenv("APP_BOT_TOKEN", ""),
        email=os.getenv("APP_BOT_EMAIL", ""),
        secret=os.getenv("APP_BOT_SECRET", ""),
        admin_room=os.getenv("APP_BOT_ADMIN_ROOM", ""),
    )
    .with_unique_creator(enable=True)  # Each user gets one actor
    .with_email_as_creator(enable=True)  # Use email from OAuth as creator
    # ActingWebApp enables MCP by default; explicitly disabled here since
    # this is a pure ActingWeb protocol demo, not an MCP integration example
    # (see examples/mcp_quickstart.py for that).
    .with_mcp(enable=False)
    .add_actor_type(
        name="myself",
        factory=f"{os.getenv('APP_HOST_PROTOCOL', 'https://')}{os.getenv('APP_HOST_FQDN', 'localhost:5000')}/",
        relationship="friend",
    )
    # Property lookup table configuration for large property values
    # This enables reverse lookups (find actor by property value) without a
    # value-size limit
    .with_indexed_properties(["oauthId", "email", "externalUserId"])
    # Property-list item limits, set explicitly so the demo behaves the same
    # on DynamoDB and PostgreSQL (PostgreSQL's own defaults never span and
    # set no ceiling).
    .with_list_item_limits(
        span_threshold=LIST_ITEM_SPAN_THRESHOLD, max_bytes=LIST_ITEM_MAX_BYTES
    )
)

# Local QA only: DEMO_QA_BASIC_AUTH=true leaves OAuth off, so the web UI
# (/<actor_id>/www) signs in with the library's basic auth: the creator and
# passphrase of a throwaway actor made through POST / (see
# examples/demo/README.md, "Local QA account"). Never set in a deployment:
# it turns sign-in through the provider off. Refused unless the host is
# localhost or 127.0.0.1.
DEMO_QA_BASIC_AUTH = os.getenv("DEMO_QA_BASIC_AUTH", "false").lower() == "true"
if DEMO_QA_BASIC_AUTH:
    # Fail closed: the host must be named explicitly (no default stands in
    # for it), and only the development server below, which binds the
    # loopback interface, may serve it. Under a WSGI server (Lambda,
    # gunicorn) the module is imported, never run as __main__.
    _demo_host = urlsplit("//" + os.getenv("APP_HOST_FQDN", "")).hostname
    if _demo_host not in ("localhost", "127.0.0.1"):
        raise RuntimeError(
            "DEMO_QA_BASIC_AUTH is for a local run only: set APP_HOST_FQDN to "
            "localhost:<port> or 127.0.0.1:<port>"
        )
    if __name__ != "__main__":
        raise RuntimeError(
            "DEMO_QA_BASIC_AUTH is for the development server only: run "
            "python examples/demo/application.py"
        )
# The actor factory (POST /) follows the library default unless OPEN_FACTORY
# is set: closed with OAuth (the unauthenticated factory is the only way to
# squat an address), open in local QA mode, where no provider is configured.
_open_factory = os.getenv("OPEN_FACTORY", "").strip().lower()
if _open_factory in ("true", "false"):
    aw_app.with_open_factory(enable=_open_factory == "true")

if not DEMO_QA_BASIC_AUTH:
    # OAuth2 configuration - supports Google and GitHub providers
    aw_app.with_oauth(
        client_id=os.getenv(
            "OAUTH_CLIENT_ID",
            os.getenv("APP_OAUTH_ID", ""),
        ),
        client_secret=os.getenv("OAUTH_CLIENT_SECRET", os.getenv("APP_OAUTH_KEY", "")),
        scope=os.getenv(
            "OAUTH_SCOPE", "openid email profile"
        ),  # Default to Google scopes
        auth_uri=os.getenv(
            "OAUTH_AUTH_URI", "https://accounts.google.com/o/oauth2/v2/auth"
        ),
        token_uri=os.getenv("OAUTH_TOKEN_URI", "https://oauth2.googleapis.com/token"),
        redirect_uri=f"{os.getenv('APP_HOST_PROTOCOL', 'https://')}{os.getenv('APP_HOST_FQDN', 'localhost:5000')}/oauth/callback",
    )
else:
    LOG.warning(
        "DEMO_QA_BASIC_AUTH is on: OAuth is off and /<actor_id>/www uses basic "
        "auth. Local QA only."
    )

# Configure OAuth2 provider and trust relationship settings
oauth_provider = os.getenv("OAUTH_PROVIDER", "google")  # "google" or "github"
try:
    config_obj = aw_app.get_config()
    config_obj.oauth2_provider = oauth_provider
    LOG.info(f"OAuth2 provider configured: {oauth_provider}")

    # Configure trust relationship settings
    config_obj.default_relationship = "friend"
    config_obj.auto_accept_default_relationship = True
    LOG.info(
        f"Trust auto-approval enabled for relationship: {config_obj.default_relationship}"
    )
    LOG.info("Trust requests with other relationships will require manual approval")
except Exception as e:
    LOG.error(f"Failed to configure OAuth2/trust settings: {e}")

# The levels an OAuth2/MCP client may be given (ActingWeb 4.0): an explicit
# list, mcp_client by default. Trusts between actors are not restricted by it.
from actingweb.permission_integration import AccessControlConfig  # noqa: E402

AccessControlConfig(aw_app.get_config()).configure_oauth2_trust_types(
    allowed_trust_types=["mcp_client", "viewer"], default_trust_type="mcp_client"
)

# Initialize OAuth2 state manager at startup
# This ensures the encryption key is created before any OAuth flows begin
try:
    from actingweb.oauth2_server.state_manager import get_oauth2_state_manager

    state_manager = get_oauth2_state_manager(aw_app.get_config())
    LOG.info("OAuth2 state manager initialized successfully")
except Exception as e:
    LOG.warning(f"OAuth2 state manager initialization skipped: {e}")

# Register all shared hooks
register_all_shared_hooks(aw_app)

# Deferred deletion (ActingWeb 4.2), off unless DEMO_DEFERRED_DELETION=true:
# DELETE /<id> closes the account and frees its email at once, and the wipe
# runs here in a background thread. A real deployment hands the id to a
# queue its worker reads; finish_deletion is idempotent, so the worker may
# retry it. finish_deletion meets DeletionInProgress until the begin that
# called the hook has recorded its completion, so it waits and retries.
DEMO_DEFERRED_DELETION = os.getenv("DEMO_DEFERRED_DELETION", "").lower() == "true"
if DEMO_DEFERRED_DELETION:
    import threading
    import time

    from actingweb.db.exceptions import DeletionInProgress

    aw_app.with_deferred_deletion()

    def _finish_in_background(actor_id: str) -> None:
        # The begin holds the claim until its last write, which follows this
        # hook: the first tries meet it, so retry every second for a while.
        for _ in range(120):
            try:
                aw_app.finish_deletion(actor_id)
                LOG.info(f"Deferred deletion of {actor_id} finished")
                return
            except DeletionInProgress as e:
                time.sleep(min(e.retry_after, 1))
            except Exception as e:  # the demo's finisher: logged; report finds it
                LOG.error(f"Deferred deletion of {actor_id} failed: {e}")
                return
        LOG.error(f"Deferred deletion of {actor_id} still in progress; gave up")

    @aw_app.lifecycle_hook("actor_deletion_begun")
    def _start_finisher(actor, **_kwargs):
        threading.Thread(
            target=_finish_in_background, args=(actor.id,), daemon=True
        ).start()

# Create Flask app
app = Flask(__name__, static_url_path="/static")
# The ingress guard for list_item_max_bytes, which is a storage bound only.
# The web UI posts an item as one URL-encoded form field, where a character
# such as "&" or a non-ASCII letter grows to three bytes per byte (%XX), so
# the request and form-field limits allow three times one maximal item plus
# room for the rest of the form. The library refuses an oversized item itself
# with a 413 that names the limit. (A FastAPI deployment uses an ASGI
# body-limit middleware or its reverse proxy's body-size setting.)
_FORM_LIMIT = 3 * LIST_ITEM_MAX_BYTES + 64 * 1024
app.config["MAX_CONTENT_LENGTH"] = _FORM_LIMIT
app.config["MAX_FORM_MEMORY_SIZE"] = _FORM_LIMIT

# Trust proxy headers (X-Forwarded-Proto, X-Forwarded-Host, etc.) from ngrok/reverse proxies
# This ensures request.url uses https:// when behind a proxy that terminates SSL
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)  # type: ignore[assignment]


# Health check endpoint for monitoring
@app.route("/health")
def health_check():
    """Health check endpoint for monitoring."""
    return {
        "status": "healthy",
        "integration": "flask",
    }


# Custom error handlers
@app.errorhandler(404)
def not_found(_error):
    return {"error": "Not found"}, 404


@app.errorhandler(500)
def internal_error(_error):
    return {"error": "Internal server error"}, 500


# Nuke endpoint for test environment cleanup
@app.route("/nuke", methods=["GET"])
def nuke_all_actors():
    """
    Delete all actors and their data from DynamoDB.

    This is a destructive operation intended for test environments only.
    Requires a secret parameter matching the NUKE_SECRET environment variable.

    Usage: GET /nuke?secret=<NUKE_SECRET>
    """
    import hmac

    import boto3
    from flask import request

    from actingweb import actor

    # Verify secret
    nuke_secret = os.getenv("NUKE_SECRET", "")
    if not nuke_secret:
        return {"error": "NUKE_SECRET not configured"}, 503

    provided_secret = request.args.get("secret", "")
    if not provided_secret or not hmac.compare_digest(provided_secret, nuke_secret):
        return {"error": "Invalid or missing secret"}, 403

    # Get config
    config = aw_app.get_config()

    # Scan all actors using boto3
    deleted = []
    skipped = []
    errors = []

    try:
        # Configure boto3 to use local DynamoDB if AWS_DB_HOST is set
        dynamodb_config = {}
        db_host = os.getenv("AWS_DB_HOST")
        if db_host:
            dynamodb_config["endpoint_url"] = db_host

        dynamodb = boto3.resource("dynamodb", **dynamodb_config)

        # Get table name from environment (same as ActingWeb uses)
        table_prefix = os.getenv("AWS_DB_PREFIX", "demo_actingweb")
        table_name = f"{table_prefix}_actors"
        table = dynamodb.Table(table_name)  # type: ignore[attr-defined]

        # Scan all actors
        response = table.scan(ProjectionExpression="id, creator")
        all_actors = response.get("Items", [])

        # Handle pagination
        while "LastEvaluatedKey" in response:
            response = table.scan(
                ProjectionExpression="id, creator",
                ExclusiveStartKey=response["LastEvaluatedKey"],
            )
            all_actors.extend(response.get("Items", []))

        if not all_actors:
            return {
                "status": "complete",
                "message": "No actors found",
                "deleted": 0,
                "skipped": 0,
            }

        for actor_data in all_actors:
            actor_id = actor_data.get("id", "")
            creator = actor_data.get("creator", "")

            # Skip system actors
            if actor_id.startswith("_actingweb_"):
                skipped.append(
                    {"id": actor_id, "creator": creator, "reason": "system actor"}
                )
                continue

            try:
                # Load and delete the actor (this also cleans up properties, attributes, etc.)
                a = actor.Actor(actor_id=actor_id, config=config)
                if a.id:
                    a.delete()
                    deleted.append({"id": actor_id, "creator": creator})
                    LOG.info(f"Nuked actor: {actor_id} ({creator})")
                else:
                    skipped.append(
                        {"id": actor_id, "creator": creator, "reason": "not found"}
                    )
            except Exception as e:
                errors.append({"id": actor_id, "creator": creator, "error": str(e)})
                LOG.error(f"Error deleting actor {actor_id}: {e}")

        return {
            "status": "complete",
            "deleted": len(deleted),
            "skipped": len(skipped),
            "errors": len(errors),
            "details": {
                "deleted": deleted,
                "skipped": skipped,
                "errors": errors,
            },
        }

    except Exception as e:
        LOG.error(f"Nuke operation failed: {e}")
        return {"error": f"Nuke operation failed: {str(e)}"}, 500


# Integrate with Flask
integration = aw_app.integrate_flask(app)

if __name__ == "__main__":
    LOG.info("Starting ActingWeb Demo...")

    # Run in development mode
    # In local QA mode (OAuth off) listen on the loopback interface only.
    app.run(
        host="127.0.0.1" if DEMO_QA_BASIC_AUTH else "0.0.0.0",
        port=int(os.getenv("PORT", "5000")),
        debug=True,
    )
