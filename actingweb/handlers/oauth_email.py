"""
OAuth2 email input handler for ActingWeb.

This handler manages the email input form when OAuth2 providers cannot provide
an email address. It allows users to manually enter their email to complete
actor creation.

Also handles email verification via GET /oauth/email?verify=<token>.
"""

import json
import logging
import time
from typing import TYPE_CHECKING, Any, Optional

from ..db.creator_rules import normalise_creator
from ..db.exceptions import DbError
from ..secret_compare import secret_equals
from .base_handler import BaseHandler

if TYPE_CHECKING:
    from .. import aw_web_request
    from .. import config as config_class
    from ..interface.hooks import HookRegistry

logger = logging.getLogger(__name__)


def _deletion_blocks_sign_in(actor_id: str, config: Any) -> bool:
    """Whether a tombstone stands on ``actor_id``: the emailed code never
    signs in to an actor whose wipe is under way or stalled (a provider
    sign-in finishes that wipe instead). A store fault raises ``DbError``
    (503), as the provider sign-in's read does."""
    from .. import deletion

    status, _ = deletion.read_tombstone(actor_id, config)
    return status == deletion.DeletionStatus.DELETED


#: Longest verification token accepted before the store is asked; the
#: generated ones are 43 characters (``secrets.token_urlsafe(32)``).
_MAX_VERIFY_TOKEN_LENGTH = 128


def code_page_html(
    challenge_id: str,
    message: str,
    error: str = "",
    start_over_url: str = "/",
    action: str = "/oauth/email",
) -> str:
    """The fallback page asking for an emailed sign-in code (no
    ``aw-oauth-email.html`` template). ``start_over_url`` is the app's
    root, so an app under a base path keeps the user inside it."""
    import html as html_module

    value = html_module.escape(challenge_id, quote=True)
    start_over = html_module.escape(start_over_url or "/", quote=True)
    form_action = html_module.escape(action or "/oauth/email", quote=True)
    text = html_module.escape(message)
    error_html = (
        f'\n    <p class="error">{html_module.escape(error)}</p>' if error else ""
    )
    return f"""<!DOCTYPE html>
<html>
<head><title>Enter your sign-in code - ActingWeb</title></head>
<body>
    <h1>Enter your sign-in code</h1>
    <p>{text}</p>{error_html}
    <form method="POST" action="{form_action}">
        <input type="hidden" name="code_challenge" value="{value}">
        <input type="text" name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" required>
        <button type="submit">Sign in</button>
    </form>
    <p><a href="{start_over}">No code, or it expired? Start over</a></p>
</body>
</html>
"""


def confirm_page_html(token: str, action: str = "/oauth/email") -> str:
    """The fallback Confirm page for an emailed verification link (no
    ``aw-verify-email.html`` template): a form that POSTs the token to
    ``action`` (under the app's base path)."""
    import html as html_module

    value = html_module.escape(token, quote=True)
    form_action = html_module.escape(action or "/oauth/email", quote=True)
    return f"""<!DOCTYPE html>
<html>
<head><title>Confirm your email address - ActingWeb</title></head>
<body>
    <h1>Confirm your email address</h1>
    <form method="POST" action="{form_action}">
        <input type="hidden" name="verify" value="{value}">
        <button type="submit">Confirm</button>
    </form>
</body>
</html>
"""


class OAuth2EmailHandler(BaseHandler):
    """
    Handler for /oauth/email endpoint.

    This endpoint is reached when OAuth2 callback cannot extract email from
    the provider (e.g., GitHub with private email). It:
    1. GET: Shows email input form (via template_values for app to render)
    2. POST: Processes email input and completes actor creation
    """

    def __init__(
        self,
        webobj: Optional["aw_web_request.AWWebObj"] = None,
        config: Optional["config_class.Config"] = None,
        hooks: Optional["HookRegistry"] = None,
    ) -> None:
        if config is None:
            raise RuntimeError("Config is required for OAuth2EmailHandler")
        if webobj is None:
            from .. import aw_web_request

            webobj = aw_web_request.AWWebObj()
        super().__init__(webobj, config, hooks)

    def _wants_json(self) -> bool:
        """Check if client prefers JSON response."""
        if self.request.headers:
            accept = self.request.headers.get("Accept", "")
            if "application/json" in accept:
                return True
        if self.request.get("format") == "json":
            return True
        return False

    def _set_cors_headers(self) -> None:
        """Set CORS headers for SPA access.

        Reflects the request Origin only when it is in the configured
        ``spa_cors_origins`` allowlist (default ``["*"]``, unchanged
        behaviour) rather than reflecting any origin unconditionally.
        """
        if self.response:
            allowed_origins = getattr(self.config, "spa_cors_origins", ["*"]) or ["*"]
            origin = (
                self.request.headers.get("Origin", "*") if self.request.headers else "*"
            )

            if "*" in allowed_origins or origin in allowed_origins:
                self.response.headers["Access-Control-Allow-Origin"] = origin
            else:
                self.response.headers["Access-Control-Allow-Origin"] = allowed_origins[
                    0
                ]

            self.response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
            self.response.headers["Access-Control-Allow-Headers"] = (
                "Authorization, Content-Type, Accept"
            )
            self.response.headers["Access-Control-Allow-Credentials"] = "true"

    def _session_refused(self, message: str) -> dict[str, Any]:
        """400 for a missing or expired sign-in session. A browser gets the
        error page with a Continue link to the app's root: the address form
        drawn again would carry the dead session, so its only button
        resubmitted it (a loop). A JSON client gets the error body."""
        if self._wants_json():
            return self.error_response(400, message)
        return self._verification_error(
            400,
            "This sign-in has expired or was not started; start again",
            title="Sign-in expired",
        )

    def _form_action(self) -> str:
        """Where the email form's pages post: ``/oauth/email`` under the
        app's base path."""
        return self._start_over_url().rstrip("/") + "/oauth/email"

    def _start_over_url(self) -> str:
        """Where a page's "start over" or Continue link goes: the app's root
        (an app under a base path keeps the user inside it)."""
        return getattr(self.config, "root", "") or "/"

    def _verification_error(
        self, status_code: int, message: str, *, title: str = ""
    ) -> dict[str, Any]:
        """Error result for the verification link, rendered as a result page.

        ``title`` names the page when it is not about verifying an address
        (the sign-in errors); the template's default is "Email verification".

        ``error_response`` only templates 400 and 500, which are not the codes
        this path uses (403 invalid, 404 missing actor, 410 expired) — a
        browser would get the right status and an empty body. The verification
        result template branches on ``status``, so set it here.
        """
        if self._wants_json():
            return self.error_response(status_code, message)

        self.response.set_status(status_code)
        self.response.template_values = {
            "status": "error",
            "message": message,
            "status_code": status_code,
            # A way on from the error (the app's root, which sends a signed-
            # out browser to sign-in), so the page is not a dead end.
            "redirect_url": self._start_over_url(),
        }
        if title:
            self.response.template_values["title"] = title
        return {}

    def _actor_exists_response(self, provider: str) -> dict[str, Any]:
        """409 for a free-text address that already has an actor.

        Raised from two places: the probe before the session is claimed, and
        again if the create-only completion finds that an independent login
        created the actor in between.
        """
        message = (
            "An account already exists for this email address. "
            "Sign in again to use a different address."
        )
        if self._wants_json():
            self._set_cors_headers()
            self.response.set_status(409)
            response_data = {
                "error": True,
                "code": "actor_exists",
                "status_code": 409,
                "message": message,
            }
            self.response.write(json.dumps(response_data))
            self.response.headers["Content-Type"] = "application/json"
            return response_data
        if self.config.ui:
            self.response.set_status(409)
            self.response.template_values = {
                "session_id": "",
                "action": self._form_action(),
                "method": "POST",
                "provider": provider,
                "error": message,
                "status_code": 409,
            }
            return {}
        return self.error_response(409, message)

    def _offer_sign_in_code(self, existing: Any, email: str) -> dict[str, Any] | None:
        """The typed address already has a verified actor: with the
        ``email_sign_in_code_required`` hook registered, email a one-time
        code (the application sends it) and ask this page for it. None when
        the hook is not registered or the actor is not verified, so the
        caller keeps its 409. See :mod:`actingweb.email_sign_in`."""
        from .. import email_sign_in
        from ..oauth2 import is_vouched_actor

        if not self.hooks or not email_sign_in.hook_registered(self.hooks):
            return None
        store = existing.store
        if (
            not existing.id
            or store is None
            or store.email_verified == "false"
            or not is_vouched_actor(existing)
        ):
            return None
        if _deletion_blocks_sign_in(existing.id, self.config):
            return None
        # A browser page is bound to this browser by a cookie: a cross-site
        # form that posts someone else's challenge and code from another
        # browser does not carry it (login CSRF). A JSON client gets no
        # session cookie from the redemption, so it needs no binding.
        # One browser holds one binding: a second offer (another tab, a
        # double submit) reuses the binding the browser already has, so it
        # does not void the code the first page is waiting for. A browser
        # offer another site started never gets here (``post`` refuses it),
        # so no other site can bind its challenge to this browser's binding.
        binding: str | None = None
        if not self._wants_json():
            held = (self.request.cookies or {}).get(email_sign_in.BINDING_COOKIE)
            if held and email_sign_in.is_binding(held):
                binding = held
            else:
                binding = email_sign_in.new_binding()
        try:
            challenge_id, code = email_sign_in.start_challenge(
                self.config, existing.id, email, binding
            )
        except email_sign_in.TooManyChallenges:
            return self.error_response(
                429, "Too many sign-in codes requested; try again later"
            )
        from ..interface.actor_interface import ActorInterface

        registry = getattr(self.config, "service_registry", None)
        try:
            sent = email_sign_in.send_code(
                self.hooks,
                ActorInterface(core_actor=existing, service_registry=registry),
                email,
                code,
            )
        except DbError:
            email_sign_in.cancel_challenge(self.config, existing.id, challenge_id)
            raise
        if not sent:
            # No handler sent the mail: withdraw the challenge rather than ask
            # for a code that is not coming. Its slot stays used (a hook can
            # fail after the mail left).
            email_sign_in.cancel_challenge(self.config, existing.id, challenge_id)
            return self._verification_error(
                503,
                "The sign-in code could not be sent; try again later",
                title="Sign in",
            )
        if binding:
            self.response.set_cookie(
                email_sign_in.BINDING_COOKIE,
                binding,
                max_age=email_sign_in.CODE_TTL,
                path="/",
                secure=True,
                httponly=True,
                samesite="Strict",
            )
        message = f"We sent a sign-in code to {email}. Enter it to continue."
        if self._wants_json():
            self._set_cors_headers()
            response_data: dict[str, Any] = {
                "success": True,
                "status": "code_required",
                "message": message,
                "code_challenge": challenge_id,
                "expires_in": email_sign_in.CODE_TTL,
            }
            self.response.write(json.dumps(response_data))
            self.response.headers["Content-Type"] = "application/json"
            self.response.set_status(200)
            return response_data
        self.response.template_values = {
            "action": self._form_action(),
            "method": "POST",
            "code_challenge": challenge_id,
            "start_over_url": self._start_over_url(),
            "message": message,
            "email": email,
        }
        return {}

    def _redeem_sign_in_code(self, challenge_id: str, code: str) -> dict[str, Any]:
        """``POST /oauth/email`` with ``code_challenge`` and ``code``: a
        correct code signs this page in to the actor (an ActingWeb session,
        as the OAuth callback issues one)."""
        from .. import actor as actor_module
        from .. import email_sign_in

        browser = not self._wants_json()
        binding = None
        if browser:
            binding = (self.request.cookies or {}).get(email_sign_in.BINDING_COOKIE)
        from ..db.creator_rules import normalise_creator
        from ..oauth2_server.token_manager import TokenStoreUnavailable

        loaded: dict[str, Any] = {}

        def may_sign_in(actor_id: str, email: str) -> bool:
            # Before the code is consumed, so a refusal or a store fault here
            # leaves it for a retry: the actor still exists, has no
            # tombstone, and still holds the address the code was sent to
            # (a rename in the code's ten minutes does not carry it along).
            target = actor_module.Actor(
                actor_id=actor_id, config=self.config
            )  # closed: checked
            if not target.id or _deletion_blocks_sign_in(target.id, self.config):
                return False
            if normalise_creator(target.creator) != normalise_creator(email):
                return False
            loaded["actor"] = target
            return True

        actor_id = email_sign_in.redeem(
            self.config,
            challenge_id,
            code,
            binding,
            browser=browser,
            may_sign_in=may_sign_in,
        )
        signed_in = loaded.get("actor")
        if not actor_id or signed_in is None:
            return self._sign_in_code_refused(challenge_id)
        try:
            return self._issue_code_session(actor_id, signed_in)
        except TokenStoreUnavailable as e:
            # The code is spent by now; a 503 (not a 500) tells the page to
            # retry, and the user asks for a new code.
            raise DbError("email sign-in session store", actor_id) from e

    def _issue_code_session(self, actor_id: str, signed_in: Any) -> dict[str, Any]:
        """The ActingWeb session a redeemed code signs in to: JSON tokens, or
        the ``oauth_token`` cookie and a redirect."""
        from ..oauth_session import get_oauth2_session_manager

        identifier = signed_in.creator or ""
        session_manager = get_oauth2_session_manager(self.config)
        access_token = self.config.new_token()
        redirect_url = self._www_path(actor_id)
        if self._wants_json():
            chain_id = session_manager.new_chain_id()
            session_manager.store_access_token(
                access_token, actor_id, identifier, chain_id=chain_id
            )
            refresh_token = session_manager.create_refresh_token(
                actor_id, identifier, chain_id=chain_id
            )
            self._set_cors_headers()
            response_data: dict[str, Any] = {
                "success": True,
                "status": "signed_in",
                "actor_id": actor_id,
                "email": identifier,
                "access_token": access_token,
                "refresh_token": refresh_token,
                "token_type": "Bearer",
                "expires_in": 3600,
                "redirect_url": redirect_url,
            }
            self.response.write(json.dumps(response_data))
            self.response.headers["Content-Type"] = "application/json"
            self.response.set_status(200)
            return response_data
        session_manager.store_access_token(access_token, actor_id, identifier)
        self.response.set_cookie(
            "oauth_token",
            access_token,
            max_age=3600,
            path="/",
            secure=True,
            httponly=True,
            samesite="Lax",
        )
        self.response.set_status(302, "Found")
        self.response.set_redirect(redirect_url)
        return {
            "status": "signed_in",
            "actor_id": actor_id,
            "redirect_url": redirect_url,
        }

    def _sign_in_code_refused(self, challenge_id: str) -> dict[str, Any]:
        """401 for a wrong, expired or spent code. A browser gets the code
        page again with the error (an empty 401 renders as a blank page); a
        JSON client gets the error body."""
        from .. import email_sign_in

        message = "Invalid or expired sign-in code"
        if self._wants_json():
            return self.error_response(401, message)
        if not email_sign_in.is_challenge_id(challenge_id):
            # Not a challenge this app issued: no code page to show again,
            # but a page with the error (an empty 401 renders blank).
            return self._verification_error(401, message, title="Sign in")
        self.response.set_status(401)
        self.response.template_values = {
            "action": self._form_action(),
            "method": "POST",
            "code_challenge": challenge_id,
            "start_over_url": self._start_over_url(),
            "message": "Enter the sign-in code we emailed you.",
            "error": message,
        }
        return {}

    def _verification_confirm_page(self, token: str) -> dict[str, Any]:
        """``GET /oauth/email?verify=<token>``: a page (or JSON) that asks for
        a ``POST`` of the token. Reads and writes nothing."""
        if self._wants_json():
            self._set_cors_headers()
            response_data: dict[str, Any] = {
                "success": True,
                "status": "confirm_required",
                "message": "Confirm the verification with a POST of the token.",
                "confirm": {
                    "method": "POST",
                    "url": "/oauth/email",
                    "params": {"verify": token},
                },
            }
            self.response.write(json.dumps(response_data))
            self.response.headers["Content-Type"] = "application/json"
            self.response.set_status(200)
            return response_data
        self.response.template_values = {
            "status": "confirm",
            "message": "Confirm that this is your email address.",
            "verify_token": token,
            "action": self._form_action(),
        }
        return {}

    def _handle_email_verification(self, token: str) -> dict[str, Any]:
        """
        Handle email verification via POST /oauth/email with ``verify=<token>``
        (the Confirm button of the page the emailed link opens).

        Looks up the actor from the token index, validates the token,
        and marks the email as verified.
        """
        from .. import actor as actor_module
        from ..attribute import Attributes
        from ..constants import (
            ACTINGWEB_SYSTEM_ACTOR,
            EMAIL_VERIFICATION_TOKEN_EXPIRY,
            EMAIL_VERIFY_TOKEN_INDEX_BUCKET,
        )

        if len(token) > _MAX_VERIFY_TOKEN_LENGTH:
            logger.warning("Email verification: over-long token refused")
            return self._verification_error(403, "Invalid or expired verification link")

        # Look up actor_id from token index
        index = Attributes(
            actor_id=ACTINGWEB_SYSTEM_ACTOR,
            bucket=EMAIL_VERIFY_TOKEN_INDEX_BUCKET,
            config=self.config,
        )
        token_entry = index.get_attr(token)
        if not token_entry or not token_entry.get("data"):
            logger.warning("Email verification: invalid or expired token")
            return self._verification_error(403, "Invalid or expired verification link")

        actor_id = token_entry["data"]

        # Load actor
        from ..db.creator_rules import is_parked

        actor = actor_module.Actor(
            actor_id=actor_id, config=self.config
        )  # closed: checked
        if not actor.id:
            logger.error(f"Email verification: actor {actor_id} not found")
            return self._verification_error(404, "Actor not found")
        if is_parked(actor.creator):
            # Closed (4.2): the link is answered as one that is not valid.
            logger.info(f"Email verification: actor {actor_id} is closed")
            return self._verification_error(403, "Invalid or expired verification link")

        # Check if already verified
        if actor.store and actor.store.email_verified == "true":
            logger.info(f"Email already verified for actor {actor_id}")
            if self._wants_json():
                self._set_cors_headers()
                response_data = {
                    "success": True,
                    "status": "already_verified",
                    "message": "Your email address has already been verified.",
                    "email": actor.store.email or actor.creator,
                }
                self.response.write(json.dumps(response_data))
                self.response.headers["Content-Type"] = "application/json"
                self.response.set_status(200)
                return response_data
            self.response.template_values = {
                "status": "already_verified",
                "message": "Your email address has already been verified.",
                "actor_id": actor_id,
                "email": actor.store.email or actor.creator,
            }
            return {}

        if not actor.store:
            return self._verification_error(500, "Internal error")

        # Validate stored token matches
        stored_token = actor.store.email_verification_token or ""
        token_created_at = actor.store.email_verification_created_at or "0"

        if not stored_token or not secret_equals(stored_token, token):
            logger.warning(f"Invalid verification token for actor {actor_id}")
            return self._verification_error(403, "Invalid verification token")

        # Check token expiry
        if int(time.time()) - int(token_created_at) > EMAIL_VERIFICATION_TOKEN_EXPIRY:
            logger.warning(f"Verification token expired for actor {actor_id}")
            return self._verification_error(410, "Verification link has expired")

        # The link proves the address it was sent to, and only that one: a
        # creator changed since (PUT /<id>/trust/trustee) would otherwise be
        # vouched on the strength of a link to another inbox.
        sent_to = (
            actor.store.email_verification_address or actor.store.email or ""
        ).lower()
        if not sent_to or normalise_creator(actor.creator) != sent_to:
            logger.warning(
                f"Email verification of {actor_id}: the creator no longer is "
                "the address the link was sent to"
            )
            return self._verification_error(
                409, "This link was sent to another address; sign in again"
            )

        # The link proves the address, so this is an adoption event: an actor
        # nobody vouched for is cleaned (passphrase, relationships, sessions)
        # before it is marked verified. Otherwise a squatter whose provider
        # profile carries this address keeps a session through the click.
        from ..oauth2 import adopt_actor

        if not adopt_actor(
            actor,
            provider=None,
            config=self.config,
            hooks=self.hooks,
            verified_by_email=True,
        ):
            logger.error(f"Adoption at email verification failed for {actor_id}")
            return self._verification_error(500, "Internal error")

        # Mark email as verified. Confirmed, and before the token goes: a
        # flag that stays "false" keeps the actor unvouched, and without the
        # token the link could not be clicked again.
        if not actor.store.set_confirmed("email_verified", "true"):
            logger.error(f"Email verification of {actor_id}: the flag did not land")
            return self._verification_error(500, "Internal error")
        actor.store.email_verification_token = None
        actor.store.email_verification_created_at = None
        actor.store.email_verification_address = None
        actor.store.email_verified_at = str(int(time.time()))

        # Clean up the token index entry: consumed only now, after the
        # verification landed, so a fault above leaves the link usable.
        from ..single_use import delete_confirmed

        delete_confirmed(
            self.config, ACTINGWEB_SYSTEM_ACTOR, EMAIL_VERIFY_TOKEN_INDEX_BUCKET, token
        )

        logger.info(
            f"Email verified successfully for actor {actor_id}: {actor.creator}"
        )

        # Execute verification success lifecycle hook
        if self.hooks:
            try:
                from ..interface.actor_interface import ActorInterface

                registry = getattr(self.config, "service_registry", None)
                actor_interface = ActorInterface(
                    core_actor=actor, service_registry=registry
                )
                self.hooks.execute_lifecycle_hooks(
                    "email_verified", actor_interface, email=actor.creator
                )
            except Exception as e:  # folds DbError: hook after verify committed
                logger.error(f"Error in email_verified lifecycle hook: {e}")

        if self._wants_json():
            self._set_cors_headers()
            response_data = {
                "success": True,
                "status": "verified",
                "message": "Your email address has been verified successfully!",
                "email": actor.creator,
                "redirect_url": self._www_path(actor_id),
            }
            self.response.write(json.dumps(response_data))
            self.response.headers["Content-Type"] = "application/json"
            self.response.set_status(200)
            return response_data

        # Show success page
        self.response.template_values = {
            "status": "success",
            "message": "Your email address has been verified successfully!",
            "actor_id": actor_id,
            "email": actor.creator,
            "redirect_url": self._www_path(actor_id),
        }
        return {}

    def get(self) -> dict[str, Any]:
        """
        Handle GET request to /oauth/email.

        Two modes:
        1. Email verification: GET /oauth/email?verify=<token>
           Shows the Confirm page; the POST of the token verifies.
        2. Email input form: GET /oauth/email?session=<session_id>
           Shows email input form (JSON for SPAs, template for browsers).
        """
        # Check for verification token first. The emailed link only shows a
        # Confirm page: mail scanners and link previews fetch GET links, and a
        # GET that verified would let them confirm an address nobody read
        # (BG3). The Confirm button POSTs the token.
        verify_token = self.request.get("verify") or ""
        if verify_token:
            return self._verification_confirm_page(verify_token)
        if "verify" in (self.request.params or {}):
            # A link whose token was cut off: say so, rather than showing the
            # address form with an unrelated "Missing session" error.
            return self._verification_error(403, "Invalid or expired verification link")

        session_id = self.request.get("session") or ""

        if not session_id:
            logger.error("No session ID provided to email form")
            return self._session_refused("Missing session parameter")

        # Validate session exists and is not expired
        from ..oauth_session import get_oauth2_session_manager

        session_manager = get_oauth2_session_manager(self.config)
        session = session_manager.get_session(session_id)

        if not session:
            logger.error(f"Invalid or expired session: {session_id[:8]}...")
            return self._session_refused("Invalid or expired session")

        # Extract provider info for display
        provider = session.get("provider", "OAuth provider")
        provider_display = provider.title()
        verified_emails = session.get("verified_emails", [])

        # Check if JSON response is requested (SPA mode)
        if self._wants_json():
            self._set_cors_headers()
            response_data = {
                "action": "email_required",
                "session_id": session_id,
                "form_action": "/oauth/email",
                "form_method": "POST",
                "provider": provider,
                "provider_display": provider_display,
                "message": f"Your {provider_display} account does not have a public email. Please enter your email address to continue.",
                "verified_emails": verified_emails,
                "has_verified_emails": bool(verified_emails),
            }
            self.response.write(json.dumps(response_data))
            self.response.headers["Content-Type"] = "application/json"
            self.response.set_status(200)
            return response_data

        # Set template values for app to render email form (browser mode)
        self.response.template_values = {
            "session_id": session_id,
            "action": self._form_action(),
            "method": "POST",
            "provider": provider,
            "provider_display": provider_display,
            "message": f"Your {provider_display} account does not have a public email. Please enter your email address to continue.",
            "error": None,
            "verified_emails": verified_emails,
            "show_dropdown": bool(verified_emails),
        }

        return {}  # Template will be rendered by app

    def post(self) -> dict[str, Any]:
        """
        Handle POST request to /oauth/email - process email input.

        Expected parameters:
        - session: Session ID from OAuth2 callback
        - email: User's email address

        Completes actor creation and redirects to actor's www page.
        """
        # A browser form that another site started (a sibling subdomain
        # included) is refused before any branch runs: completing the sign-up,
        # redeeming a code or offering one would sign this browser in to an
        # actor of the submitter's choosing (login CSRF), and nothing is
        # claimed, created or mailed for the refused form. A JSON request is
        # answered (another site can add ``format=json``; its tokens go in
        # the body, and the code it may get mailed is never redeemed into a
        # browser session), but no session cookie is set for a cross-site
        # request on any path.
        if not self._wants_json() and self._refuse_cross_site():
            return {}
        # Parse request data
        try:
            # request.body is str | None, so we can directly use it
            body_str = self.request.body or ""

            # Try JSON first
            try:
                params = json.loads(body_str) if body_str else {}
                session_id = params.get("session", "")
                email = params.get("email", "")
                verify_token = params.get("verify", "")
                code_challenge = params.get("code_challenge", "")
                sign_in_code = params.get("code", "")
            except (json.JSONDecodeError, ValueError):
                # Fall back to form parameters
                session_id = self.request.get("session") or ""
                email = self.request.get("email") or ""
                verify_token = self.request.get("verify") or ""
                code_challenge = self.request.get("code_challenge") or ""
                sign_in_code = self.request.get("code") or ""
            if not verify_token and not body_str:
                verify_token = self.request.get("verify") or ""
            if not code_challenge and not body_str:
                code_challenge = self.request.get("code_challenge") or ""
                sign_in_code = self.request.get("code") or ""

        except Exception as e:  # folds DbError: no DB access
            logger.error(f"Failed to parse email form data: {e}")
            return self.error_response(400, "Invalid form data")

        if isinstance(verify_token, str) and verify_token:
            return self._handle_email_verification(verify_token)
        if isinstance(code_challenge, str) and code_challenge:
            return self._redeem_sign_in_code(code_challenge, str(sign_in_code or ""))

        # Validate inputs
        if not session_id:
            logger.error("No session ID in POST")
            return self._session_refused("Missing session parameter")

        if not email or "@" not in email:
            logger.error(f"Invalid email format: {email}")
            # For web forms, set template values with error
            if self.config.ui:
                self.response.set_status(400)
                self.response.template_values = {
                    "session_id": session_id,
                    "action": self._form_action(),
                    "method": "POST",
                    "provider": "OAuth provider",
                    "error": "Please enter a valid email address",
                }
                return {}
            return self.error_response(400, "Invalid email address")

        # Normalize now so the membership check below (and everything
        # downstream) runs against the same form the provider's verified-email
        # list was lowercased to (oauth2.py's _get_github_verified_emails).
        # Otherwise "Probe.Existing@Example.com" against
        # ["probe.existing@example.com"] is wrongly rejected.
        email = email.strip().lower()

        # Get session with verified emails list
        from ..oauth_session import get_oauth2_session_manager

        session_manager = get_oauth2_session_manager(self.config)
        session = session_manager.get_session(session_id)

        if not session:
            return self._session_refused("Invalid or expired session")

        # Check if we have verified emails to validate against
        verified_emails = session.get("verified_emails", [])
        email_requires_verification = False

        if verified_emails:
            # We have verified emails - user MUST choose from this list
            if email not in verified_emails:
                logger.error(f"Email {email} not in verified emails: {verified_emails}")

                # For web forms, show dropdown with verified emails
                if self.config.ui:
                    self.response.set_status(400)
                    self.response.template_values = {
                        "session_id": session_id,
                        "action": self._form_action(),
                        "method": "POST",
                        "provider": session.get("provider", "OAuth provider"),
                        "verified_emails": verified_emails,
                        "error": "Please select one of your verified email addresses",
                        "show_dropdown": True,
                    }
                    return {}

                return self.error_response(
                    403,
                    "Email not verified with OAuth provider. Please select from your verified emails.",
                )

        # Past the retryable validation branches above, this submission
        # consumes the session whether it completes or is refused. Claim it
        # atomically *before* the existence probe below: reading the session
        # and deleting it afterwards lets several concurrent requests carrying
        # the same session id each run their own get_from_creator() probe,
        # turning one provider login into N guesses. Exactly one concurrent
        # caller wins the claim; the rest get the expired-session error.
        claimed_session = session_manager.try_claim_session(session_id)
        if not claimed_session:
            return self._session_refused("Invalid or expired session")

        if not verified_emails:
            # No verified emails from provider - user can enter any email but
            # it needs verification. Before completing, refuse an address that
            # already has an actor: today's code would silently adopt that
            # actor, overwrite its provider tokens and mark it unverified.
            from .. import actor as actor_module

            existing_check = actor_module.Actor(config=self.config)  # closed: internal
            if existing_check.get_from_creator(email):  # closed: checked
                code_answer = self._offer_sign_in_code(existing_check, email)
                if code_answer is not None:
                    return code_answer
                logger.warning(
                    f"Free-text email {email} already has an actor; refusing"
                )
                return self._actor_exists_response(
                    session.get("provider", "OAuth provider")
                )

            logger.info(
                f"No verified emails from OAuth provider - {email} will require verification"
            )
            email_requires_verification = True

        # The session row is already gone (claimed above), so the oauth_success
        # hook below reads its token_data/user_info from the claimed copy.
        session_token_data = claimed_session.get("token_data", {}) or {}
        session_user_info = claimed_session.get("user_info", {}) or {}

        # Complete the claimed session with the provided email. actor_created
        # fires exactly once, inside Actor.create() itself (via the hooks=
        # kwarg threaded through complete_claimed_session ->
        # lookup_or_create_actor_by_email ->
        # lookup_or_create_actor_by_identifier), not here — a handler-level
        # call here would double-fire it for a new actor.
        # create_only on the free-text branch: the probe above ran before the
        # claim, so an independent login could have created this actor in
        # between. Without it, completion would adopt that actor and overwrite
        # its provider tokens — the very thing the 409 exists to prevent.
        actor_instance = session_manager.complete_claimed_session(
            claimed_session,
            email,
            hooks=self.hooks,
            create_only=email_requires_verification,
            # A typed, unverified address vouches for nothing: the marker lets
            # a later proof of the address clean the actor before adopting it.
            auth_method="email_unverified" if email_requires_verification else None,
            # O2c: the provider tokens are written below, once the refusals
            # and oauth_success accepted the submission.
            write_tokens=False,
        )

        if not actor_instance and email_requires_verification:
            # Distinguish "refused because it now exists" from "failed". Only
            # the create-only branch can be refused, and re-probing tells the
            # two apart; anything else falls through to the 500 below.
            from .. import actor as actor_module

            recheck = actor_module.Actor(config=self.config)  # closed: internal
            if recheck.get_from_creator(email):  # closed: checked
                logger.warning(
                    f"Free-text email {email} was created by a concurrent login "
                    f"between the probe and completion; refusing"
                )
                return self._actor_exists_response(
                    claimed_session.get("provider", "OAuth provider")
                )

        if not actor_instance:
            logger.error(f"Failed to complete OAuth session for email {email}")
            # For web forms, set template values with error
            if self.config.ui:
                self.response.set_status(500)
                self.response.template_values = {
                    "session_id": session_id,
                    "action": self._form_action(),
                    "method": "POST",
                    "provider": "OAuth provider",
                    "error": "Failed to create actor. Session may have expired.",
                }
                return {}
            return self.error_response(500, "Failed to create actor")

        # Mark the pending-verification state before firing oauth_success (not
        # after), so a consumer hook reading actor.store sees the state that
        # will be documented, and so a rejected hook never gets past this
        # point having already looked verified.
        if email_requires_verification and actor_instance.store:
            actor_instance.store.email_verified = "false"

        # Execute the oauth_success lifecycle hook — mirrors the OAuth
        # callback's firing site and kwargs (oauth2_callback.py). This path
        # never fired oauth_success before; a consumer hook that creates
        # trust relationships or sends a welcome email on oauth_success never
        # ran for actors created through the email form.
        oauth_valid = True
        if self.hooks:
            try:
                from ..interface.actor_interface import ActorInterface

                registry = getattr(self.config, "service_registry", None)
                actor_interface = ActorInterface(
                    core_actor=actor_instance, service_registry=registry
                )
                result = self.hooks.execute_lifecycle_hooks(
                    "oauth_success",
                    actor_interface,
                    email=email,
                    access_token=session_token_data.get("access_token", ""),
                    token_data=session_token_data,
                    user_info=session_user_info,
                )
                oauth_valid = bool(result) if result is not None else True
            except DbError:
                raise
            except Exception as e:
                logger.error(f"Error in lifecycle hook for oauth_success: {e}")
                oauth_valid = False

        if not oauth_valid:
            logger.warning(f"OAuth success hook rejected authentication for {email}")
            message = "Authentication rejected"
            if self._wants_json():
                self._set_cors_headers()
                self.response.set_status(403)
                response_data = {
                    "error": True,
                    "code": "authentication_rejected",
                    "status_code": 403,
                    "message": message,
                }
                self.response.write(json.dumps(response_data))
                self.response.headers["Content-Type"] = "application/json"
                return response_data
            if self.config.ui:
                self.response.set_status(403)
                self.response.template_values = {
                    "session_id": "",
                    "action": self._form_action(),
                    "method": "POST",
                    "provider": "OAuth provider",
                    "error": message,
                    "status_code": 403,
                }
                return {}
            return self.error_response(403, message)

        # O2c: accepted; now the provider tokens and provider land.
        session_manager.store_session_tokens(actor_instance, claimed_session)

        # If email requires verification, set up verification flow
        if email_requires_verification and actor_instance.store:
            import secrets

            from ..attribute import Attributes
            from ..constants import (
                ACTINGWEB_SYSTEM_ACTOR,
                EMAIL_VERIFICATION_TOKEN_EXPIRY,
                EMAIL_VERIFICATION_TOKEN_LENGTH,
                EMAIL_VERIFY_TOKEN_INDEX_BUCKET,
            )

            # Generate verification token
            verification_token = secrets.token_urlsafe(EMAIL_VERIFICATION_TOKEN_LENGTH)

            # Store verification state on actor (email_verified was already
            # set to "false" above, before oauth_success)
            actor_instance.store.email_verification_token = verification_token
            actor_instance.store.email_verification_address = email.lower()
            actor_instance.store.email_verification_created_at = str(int(time.time()))

            # Store token → actor_id index for reverse lookup
            # This enables the clean /oauth/email?verify=<token> URL
            index = Attributes(
                actor_id=ACTINGWEB_SYSTEM_ACTOR,
                bucket=EMAIL_VERIFY_TOKEN_INDEX_BUCKET,
                config=self.config,
            )
            index.set_attr(
                name=verification_token,
                data=actor_instance.id,
                ttl_seconds=EMAIL_VERIFICATION_TOKEN_EXPIRY,
            )

            logger.info(f"Email verification required for {email}, token generated")

            verification_url = (
                f"{self.config.proto}{self.config.fqdn}"
                f"/oauth/email?verify={verification_token}"
            )

            # Execute hook to send verification email
            if self.hooks:
                try:
                    from ..interface.actor_interface import ActorInterface

                    registry = getattr(self.config, "service_registry", None)
                    actor_interface = ActorInterface(
                        core_actor=actor_instance, service_registry=registry
                    )

                    self.hooks.execute_lifecycle_hooks(
                        "email_verification_required",
                        actor_interface,
                        email=email,
                        verification_url=verification_url,
                        token=verification_token,
                    )
                except Exception as e:  # folds DbError: notification after the verification token was committed
                    logger.error(f"Error in email_verification_required hook: {e}")
                    # Don't fail the OAuth flow - just log the error

        # Set up session cookie with OAuth token (never for a request another
        # site started: a JSON client gets the token in the body)
        if (
            actor_instance.store
            and actor_instance.store.oauth_token
            and not self._cross_site_refused()
        ):
            oauth_token = actor_instance.store.oauth_token
            cookie_max_age = 1209600  # 2 weeks

            self.response.set_cookie(
                "oauth_token",
                str(oauth_token),
                max_age=cookie_max_age,
                path="/",
                secure=True,
                httponly=True,
            )

            logger.debug(f"Set oauth_token cookie for actor {actor_instance.id}")

        redirect_url = self.config.actor_path(actor_instance.id or "", "/www")

        logger.info(
            f"Completed OAuth email flow for {email} -> actor {actor_instance.id}"
        )

        # For SPA clients, return JSON instead of redirecting
        if self._wants_json():
            self._set_cors_headers()
            response_data: dict[str, Any] = {
                "success": True,
                "status": "success",
                "message": "Actor created successfully",
                "actor_id": actor_instance.id,
                "email": email,
                "redirect_url": redirect_url,
                "email_requires_verification": email_requires_verification,
            }
            # Verification token is NOT included in the response.
            # The email_verification_required lifecycle hook fires for both
            # SPA and HTML flows — the app backend hook handler sends the
            # verification email in both cases.
            #
            # Include OAuth token if available
            if actor_instance.store and actor_instance.store.oauth_token:
                response_data["access_token"] = actor_instance.store.oauth_token
                response_data["token_type"] = "Bearer"

            self.response.write(json.dumps(response_data))
            self.response.headers["Content-Type"] = "application/json"
            self.response.set_status(200)
            return response_data

        # For browser clients, redirect to actor's www page
        self.response.set_status(302, "Found")
        self.response.set_redirect(redirect_url)

        return {
            "status": "success",
            "message": "Actor created successfully",
            "actor_id": actor_instance.id,
            "email": email,
            "redirect_url": redirect_url,
            "redirect_performed": True,
        }

    def error_response(self, status_code: int, message: str) -> dict[str, Any]:
        """Create error response with template rendering for user-friendly errors."""
        self.response.set_status(status_code)
        response_data = {
            "error": True,
            "status_code": status_code,
            "message": message,
        }

        if self._wants_json():
            # A JSON client must not receive the rendered HTML template: both
            # integrations render `template_values` (when truthy) before the
            # handler's own body reaches the wire, so setting it here would
            # silently swap the JSON error for an HTML page.
            self._set_cors_headers()
            self.response.write(json.dumps(response_data))
            self.response.headers["Content-Type"] = "application/json"
            return response_data

        # For user-facing errors, try to render template
        if status_code in [400, 500] and hasattr(self.response, "template_values"):
            session_id = self.request.get("session") or ""
            self.response.template_values = {
                "session_id": session_id,
                "action": self._form_action(),
                "method": "POST",
                "provider": "OAuth provider",
                "error": message,
                "status_code": status_code,
            }

        return response_data
