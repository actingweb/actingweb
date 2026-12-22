"""
OAuth2 session management for postponed actor creation and SPA token management.

This module provides temporary storage for OAuth2 tokens when email cannot be extracted
from the OAuth provider, allowing apps to prompt users for email before creating actors.

It also provides token management for SPAs including:
- Access token storage and validation
- Refresh token storage with rotation support
- Token revocation

Sessions are stored in the database using ActingWeb's attribute bucket system for
persistence across multiple containers in distributed deployments.
"""

import logging
import secrets
import time
from typing import TYPE_CHECKING, Any, Optional

from .constants import (
    SPA_ACCESS_TOKENS_BUCKET,
    SPA_REFRESH_TOKENS_BUCKET,
    SPA_REVOKED_CHAINS_BUCKET,
)
from .db.exceptions import DbError
from .single_use import PurgeThrottle

if TYPE_CHECKING:
    from . import actor as actor_module
    from . import config as config_class
    from .interface.hooks import HookRegistry

logger = logging.getLogger(__name__)

#: Default of ``create_refresh_token(session_generation=)``: read the
#: actor's current generation.
_CURRENT_GENERATION: Any = object()

# Session TTL - 10 minutes
_SESSION_TTL = 600

# Bucket names for token storage
_ACCESS_TOKEN_BUCKET = SPA_ACCESS_TOKENS_BUCKET
_REFRESH_TOKEN_BUCKET = SPA_REFRESH_TOKENS_BUCKET
# One marker row per chain whose revocation has started (single_use.
# mark_chain_revoked); a refresh in flight reads it after it minted.
_CHAIN_REVOKED_BUCKET = SPA_REVOKED_CHAINS_BUCKET

# Process-local throttle for the opportunistic expired-token purge. A fresh
# process (e.g. a serverless cold start) starts at 0.0 and purges on its first
# eligible call — the desired self-healing behaviour. The throttle is per
# process, so an N-worker deployment runs the purge up to N times per interval
# (not once globally); the DELETE is cheap and idempotent, so this is fine —
# operators just see up to N purge log lines per interval. See
# OAuth2SessionManager.maybe_purge_expired_tokens().
_purge_throttle = PurgeThrottle()


class OAuth2SessionManager:
    """
    Manage temporary OAuth2 sessions when email is not available from provider.

    This allows the application to:
    1. Store OAuth tokens temporarily when email extraction fails
    2. Redirect user to email input form
    3. Complete actor creation once email is provided
    """

    def __init__(self, config: "config_class.Config"):
        self.config = config

    def store_session(
        self,
        token_data: dict[str, Any],
        user_info: dict[str, Any],
        state: str = "",
        provider: str = "google",
        verified_emails: list[str] | None = None,
        pkce_verifier: str | None = None,
    ) -> str:
        """
        Store OAuth2 session data temporarily in database.

        Args:
            token_data: Token response from OAuth provider
            user_info: User information from OAuth provider
            state: OAuth state parameter
            provider: OAuth provider name (google, github, etc)
            verified_emails: List of verified emails from provider (if available)
            pkce_verifier: PKCE code verifier for server-managed PKCE (SPA flows)

        Returns:
            Session ID for retrieving the data later
        """
        from . import attribute
        from .constants import OAUTH2_SYSTEM_ACTOR, OAUTH_SESSION_BUCKET

        session_id = secrets.token_urlsafe(32)

        session_data = {
            "token_data": token_data,
            "user_info": user_info,
            "state": state,
            "provider": provider,
            "created_at": int(time.time()),
        }

        # Store verified emails if provided
        if verified_emails:
            session_data["verified_emails"] = verified_emails
            logger.info(f"Stored {len(verified_emails)} verified emails in session")

        # Store PKCE verifier if provided (for SPA server-managed PKCE)
        if pkce_verifier:
            session_data["pkce_verifier"] = pkce_verifier
            logger.info("Stored PKCE verifier in session")

        # Store in attribute bucket for persistence across containers
        from .constants import OAUTH_SESSION_TTL

        bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=OAUTH_SESSION_BUCKET,
            config=self.config,
        )
        bucket.set_attr(
            name=session_id, data=session_data, ttl_seconds=OAUTH_SESSION_TTL
        )

        logger.debug(
            f"Stored OAuth session {session_id[:8]}... for provider {provider}"
        )
        return session_id

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        """
        Retrieve OAuth2 session data from database.

        Args:
            session_id: Session ID returned by store_session()

        Returns:
            Session data or None if not found or expired
        """
        from . import attribute
        from .constants import OAUTH2_SYSTEM_ACTOR, OAUTH_SESSION_BUCKET

        if not session_id:
            return None

        # Retrieve from attribute bucket
        bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=OAUTH_SESSION_BUCKET,
            config=self.config,
        )
        session_attr = bucket.get_attr(name=session_id)

        if not session_attr or "data" not in session_attr:
            logger.debug(f"OAuth session {session_id[:8]}... not found")
            return None

        session = session_attr["data"]

        # Check if session has expired
        created_at = session.get("created_at", 0)
        if int(time.time()) - created_at > _SESSION_TTL:
            logger.debug(f"OAuth session {session_id[:8]}... expired")
            bucket.delete_attr(name=session_id)
            return None

        from typing import cast

        return cast(dict[str, Any], session)

    def delete_session(self, session_id: str) -> None:
        """
        Delete an OAuth2 session row outright, unconditionally.

        For abandoning a session whose outcome nobody is racing for. To
        *consume* a session — where exactly one of several concurrent callers
        must be allowed to act on it — use :meth:`try_claim_session` instead;
        an unconditional delete cannot tell the winner from the losers.
        """
        from . import attribute
        from .constants import OAUTH2_SYSTEM_ACTOR, OAUTH_SESSION_BUCKET

        bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=OAUTH_SESSION_BUCKET,
            config=self.config,
        )
        bucket.delete_attr(name=session_id)

    def try_claim_session(self, session_id: str) -> dict[str, Any] | None:
        """
        Atomically claim a pending session: read it, then delete it under a
        condition so exactly one concurrent caller wins.

        ``get_session`` followed by a plain ``delete_session`` is not enough:
        several concurrent ``POST /oauth/email`` requests carrying the same
        session id all read the row before any of them deletes it, so each
        gets to run its own ``get_from_creator`` probe and one provider login
        becomes N guesses. ``delete_attr_conditional`` is the race-free
        counterpart already used for single-use consume semantics elsewhere
        in the library — DynamoDB puts an ``attribute_exists`` condition on
        the ``DeleteItem``, PostgreSQL reads ``rowcount`` from the ``DELETE``
        — so exactly one caller sees ``True``.

        Returns:
            The session dict if this call claimed it; ``None`` if the session
            does not exist, has expired, or another caller claimed it first.
        """
        from . import attribute
        from .constants import OAUTH2_SYSTEM_ACTOR, OAUTH_SESSION_BUCKET

        session = self.get_session(session_id)
        if not session:
            return None

        bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=OAUTH_SESSION_BUCKET,
            config=self.config,
        )
        if not bucket.delete_attr_conditional(name=session_id):
            logger.warning(
                f"Session {session_id[:8]}... was claimed by a concurrent request"
            )
            return None

        return session

    def retrieve_spa_session(self, session_id: str) -> dict[str, Any] | None:
        """
        Retrieve an SPA success session (one that carries ``actor_id`` in its
        ``token_data``) for one-time-ish delivery to the SPA frontend.

        A pending email-entry session never carries ``actor_id`` in
        ``token_data`` (it stores the raw provider token response) and is
        never returned here. A success session is returned once freely; a
        second retrieval within ``OAUTH_SESSION_RETRIEVE_GRACE`` seconds of
        the first is still honoured (covers a duplicate fetch, e.g. a
        React StrictMode double-effect in development), but a retrieval
        after the grace window has elapsed deletes the row and returns
        ``None``.
        """
        from . import attribute
        from .constants import (
            OAUTH2_SYSTEM_ACTOR,
            OAUTH_SESSION_BUCKET,
            OAUTH_SESSION_RETRIEVE_GRACE,
            OAUTH_SESSION_TTL,
        )

        session = self.get_session(session_id)
        if not session:
            return None

        token_data = session.get("token_data")
        if not isinstance(token_data, dict) or not token_data.get("actor_id"):
            return None

        bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=OAUTH_SESSION_BUCKET,
            config=self.config,
        )

        retrieved_at = session.get("retrieved_at")
        if retrieved_at is not None:
            if int(time.time()) - int(retrieved_at) > OAUTH_SESSION_RETRIEVE_GRACE:
                bucket.delete_attr(name=session_id)
                return None
            return session

        session["retrieved_at"] = int(time.time())
        bucket.set_attr(name=session_id, data=session, ttl_seconds=OAUTH_SESSION_TTL)
        return session

    def complete_session(
        self,
        session_id: str,
        email: str,
        *,
        hooks: "HookRegistry | None" = None,
    ) -> Optional["actor_module.Actor"]:
        """
        Complete OAuth flow with provided email and create actor.

        Args:
            session_id: Session ID from store_session()
            email: User's email address
            hooks: Lifecycle hooks forwarded to actor creation. When
                omitted, falls back to ``config._hooks``.

        Returns:
            Created or existing actor, or None if failed
        """
        # Validate before claiming so a malformed submission does not burn
        # the session (the claim is single-use and irreversible).
        if not email or "@" not in email:
            logger.error(f"Invalid email format: {email}")
            return None

        session = self.try_claim_session(session_id)
        if not session:
            logger.error(
                f"Cannot complete session {session_id[:8]}... - session not found, "
                "expired, or already claimed"
            )
            return None

        return self.complete_claimed_session(session, email, hooks=hooks)

    def store_session_tokens(
        self, actor_instance: "actor_module.Actor", session: dict[str, Any]
    ) -> None:
        """Write a claimed session's provider tokens and provider onto the
        actor. The ``oauth_provider`` write is bookkeeping: a fault there is
        logged and folded (K4), the token writes raise."""
        token_data = session.get("token_data", {}) or {}
        provider = session.get("provider", "google")
        access_token = token_data.get("access_token", "")
        refresh_token = token_data.get("refresh_token")
        expires_in = token_data.get("expires_in", 3600)
        if not actor_instance.store:
            return
        actor_instance.store.oauth_token = access_token
        actor_instance.store.oauth_token_expiry = (
            str(int(time.time()) + expires_in) if expires_in else None
        )
        if refresh_token:
            actor_instance.store.oauth_refresh_token = refresh_token
        actor_instance.store.oauth_token_timestamp = str(int(time.time()))
        try:
            actor_instance.store.oauth_provider = provider
        except DbError as e:  # folds DbError: provider bookkeeping write (K4)
            logger.error(
                f"Sign-in to {actor_instance.id}: recording the provider faulted: {e}"
            )

    def complete_claimed_session(
        self,
        session: dict[str, Any],
        email: str,
        *,
        hooks: "HookRegistry | None" = None,
        create_only: bool = False,
        auth_method: str | None = None,
        write_tokens: bool = True,
    ) -> Optional["actor_module.Actor"]:
        """
        Complete an already-claimed OAuth session.

        ``write_tokens=False`` leaves the provider tokens and ``oauth_provider``
        unwritten, for a caller that still has to decide (the email form runs
        its refusals and ``oauth_success`` first, then
        :meth:`store_session_tokens`).

        The session row is gone by the time this runs (``try_claim_session``
        consumed it), so callers that need to refuse the submission — the
        free-text branch of ``POST /oauth/email`` rejecting an address that
        already has an actor — can claim first, decide, and never call this.

        Args:
            session: The session dict returned by ``try_claim_session()``
            email: User's email address
            hooks: Lifecycle hooks forwarded to actor creation. When
                omitted, falls back to ``config._hooks``.
            create_only: Refuse to adopt an actor that already has this
                email as its creator, returning None instead. The free-text
                email branch passes this: it probed for an existing actor
                before claiming the session, and an independent login can
                create one in between.

        Returns:
            Created or existing actor, or None if failed or refused
        """
        try:
            # Extract session data
            provider = session.get("provider", "google")

            # Validate email format
            if not email or "@" not in email:
                logger.error(f"Invalid email format: {email}")
                return None

            # Normalize email
            email = email.strip().lower()

            # Look up or create actor by email
            from .oauth2 import create_oauth2_authenticator

            authenticator = create_oauth2_authenticator(self.config, provider)
            # Passed only when set so authenticators that predate the keyword
            # (and tests asserting the call) see the call they always saw.
            extra: dict[str, Any] = {"auth_method": auth_method} if auth_method else {}
            if not create_only:
                # A sign-in completion: a vouched actor whose deletion
                # stalled is finished and recreated (adopt_actor).
                extra["finish_stalled_deletion"] = True
            actor_instance = authenticator.lookup_or_create_actor_by_email(
                email, hooks=hooks, create_only=create_only, **extra
            )

            if not actor_instance:
                logger.error(f"Failed to create actor for email {email}")
                return None

            if write_tokens:
                self.store_session_tokens(actor_instance, session)

            # The session row was already consumed by try_claim_session().

            logger.info(
                f"Completed OAuth session for {email} -> actor {actor_instance.id}"
            )

            return actor_instance

        except DbError:
            raise
        except Exception as e:
            logger.error(f"Error completing OAuth session: {e}")
            return None

    def clear_expired_sessions(self) -> int:
        """
        Clear expired sessions from database storage.

        Returns:
            Number of sessions cleared
        """
        from . import attribute
        from .constants import OAUTH2_SYSTEM_ACTOR, OAUTH_SESSION_BUCKET

        current_time = int(time.time())
        expired = []

        # Get all sessions from the bucket
        bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=OAUTH_SESSION_BUCKET,
            config=self.config,
        )
        bucket_data = bucket.get_bucket()

        if not bucket_data:
            return 0

        # Find expired sessions
        for session_id, session_attr in bucket_data.items():
            if session_attr and "data" in session_attr:
                session = session_attr["data"]
                created_at = session.get("created_at", 0)
                if current_time - created_at > _SESSION_TTL:
                    expired.append(session_id)

        # Delete expired sessions
        for session_id in expired:
            bucket.delete_attr(name=session_id)

        if expired:
            logger.debug(f"Cleared {len(expired)} expired OAuth sessions")

        return len(expired)

    # ========================================================================
    # SPA Token Management Methods
    # ========================================================================

    @staticmethod
    def new_chain_id() -> str:
        """A fresh refresh-token chain identifier.

        A login mints its access and refresh tokens with one chain id, so
        either token can end the whole chain.
        """
        return secrets.token_urlsafe(16)

    def store_access_token(
        self,
        token: str,
        actor_id: str,
        identifier: str,
        ttl: int | None = None,
        chain_id: str | None = None,
    ) -> None:
        """
        Store an access token for SPA use.

        Args:
            token: The access token
            actor_id: Associated actor ID
            identifier: User identifier (email or provider ID)
            ttl: Time to live in seconds (default: 1 hour)
            chain_id: Refresh-token family this access token was minted from.
                Set at login (from :meth:`new_chain_id`, shared with the
                refresh token minted alongside) and at rotation. When the
                family is revoked, by logout, ``/oauth/revoke`` or reuse
                detection, access tokens carrying the same ``chain_id`` are
                revoked with it, so a stolen access token cannot outlive the
                revocation by up to its full TTL, and the access token is a
                handle for ending its own chain. None only for tokens with no
                refresh token behind them (the www cookie login), which simply
                self-expire and revoke only themselves.

        Raises:
            TokenStoreUnavailable: the token could not be stored. Never hand
                out a token that validates nowhere.
        """
        from . import attribute
        from .constants import OAUTH2_SYSTEM_ACTOR, SPA_ACCESS_TOKEN_TTL

        effective_ttl = ttl or SPA_ACCESS_TOKEN_TTL

        token_data = {
            "actor_id": actor_id,
            "identifier": identifier,
            "created_at": int(time.time()),
            "expires_at": int(time.time()) + effective_ttl,
            "chain_id": chain_id,
        }

        bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=_ACCESS_TOKEN_BUCKET,
            config=self.config,
        )
        if not bucket.set_attr(name=token, data=token_data, ttl_seconds=effective_ttl):
            from .oauth2_server.token_manager import TokenStoreUnavailable

            raise TokenStoreUnavailable(
                f"Could not store an access token for actor {actor_id}"
            )

        logger.info(f"Stored access token for actor {actor_id}")

    def validate_access_token(self, token: str) -> dict[str, Any] | None:
        """
        Validate an access token and return associated data.

        Args:
            token: The access token to validate

        Returns:
            Token data dict or None if invalid/expired
        """
        from . import attribute
        from .constants import OAUTH2_SYSTEM_ACTOR

        if not token:
            return None

        bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=_ACCESS_TOKEN_BUCKET,
            config=self.config,
        )
        token_attr = bucket.get_attr(name=token)

        if not token_attr or "data" not in token_attr:
            return None

        token_data = token_attr["data"]
        expires_at = token_data.get("expires_at", 0)

        if int(time.time()) > expires_at:
            # Token expired, clean it up
            bucket.delete_attr(name=token)
            return None

        from typing import cast

        return cast(dict[str, Any], token_data)

    def revoke_access_token(self, token: str) -> bool:
        """
        Revoke an access token.

        Single-row and fault-blind: it deletes only this row, never the
        refresh-token chain the token belongs to, and reports success for a
        delete the store never performed. Kept for compatibility; library
        paths use :meth:`revoke_session`.

        Args:
            token: The access token to revoke

        Returns:
            True if token was found and revoked
        """
        from . import attribute
        from .constants import OAUTH2_SYSTEM_ACTOR

        if not token:
            return False

        bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=_ACCESS_TOKEN_BUCKET,
            config=self.config,
        )

        try:
            # Read before deleting: eviction is actor-keyed and the token row is
            # the only thing that knows which actor this is. One extra read on a
            # path that runs at most once per revocation.
            token_attr = bucket.get_attr(name=token)
            bucket.delete_attr(name=token)
            logger.debug("Revoked access token")
        except DbError:
            raise
        except Exception as e:
            logger.warning(f"Error revoking access token: {e}")
            return False

        # Outside the try, deliberately. The row is gone by this point, so a
        # failure here would report a revocation that did not happen. Eviction
        # already swallows its own errors; keeping it out of the try means that
        # contract is belt and braces rather than load-bearing.
        self._evict_mcp_caches_for_token_owner(token_attr)
        return True

    def create_refresh_token(
        self,
        actor_id: str,
        identifier: str | None = None,
        ttl: int | None = None,
        chain_id: str | None = None,
        session_generation: Any = _CURRENT_GENERATION,
    ) -> str:
        """
        Create a new refresh token for an actor.

        Args:
            actor_id: The actor ID
            identifier: User identifier (email or provider ID)
            ttl: Time to live in seconds (default: 2 weeks)
            chain_id: Refresh-token lineage/family identifier. When a token is
                created by rotating an existing one, pass the parent token's
                ``chain_id`` so the whole family can be revoked together if reuse
                is later detected (RFC 6819 token-family revocation). When None
                (initial login), a fresh chain is started so each device/session
                gets its own independent lineage and a theft response on one
                device never logs out the others.
            session_generation: The session generation the token is stamped
                with (R3, :mod:`actingweb.session_generation`). By default the
                actor's current one (a login); a rotation passes the consumed
                token's stamp, so the chain keeps the generation it began
                under.

        Returns:
            The new refresh token

        Raises:
            TokenStoreUnavailable: the token could not be stored.
        """
        from . import attribute
        from .constants import OAUTH2_SYSTEM_ACTOR, SPA_REFRESH_TOKEN_TTL

        effective_ttl = ttl or SPA_REFRESH_TOKEN_TTL
        refresh_token = secrets.token_urlsafe(48)

        token_data = {
            "actor_id": actor_id,
            "identifier": identifier or "",
            "created_at": int(time.time()),
            "expires_at": int(time.time()) + effective_ttl,
            "used": False,
            "chain_id": chain_id or self.new_chain_id(),
        }
        from . import session_generation as generation_module

        if session_generation is _CURRENT_GENERATION:
            try:
                session_generation = generation_module.current(actor_id, self.config)
            except DbError as e:
                from .oauth2_server.token_manager import TokenStoreUnavailable

                raise TokenStoreUnavailable(
                    f"Could not read the session generation of actor {actor_id}"
                ) from e
        if session_generation is not None:
            token_data[generation_module.STAMP_FIELD] = session_generation

        bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=_REFRESH_TOKEN_BUCKET,
            config=self.config,
        )
        if not bucket.set_attr(
            name=refresh_token, data=token_data, ttl_seconds=effective_ttl
        ):
            # Never hand out a token that was not stored: its first refresh
            # would be answered 401, which a client treats as final.
            from .oauth2_server.token_manager import TokenStoreUnavailable

            raise TokenStoreUnavailable(
                f"Could not store a refresh token for actor {actor_id}"
            )

        logger.debug(f"Created refresh token for actor {actor_id}")
        return refresh_token

    def validate_refresh_token(self, token: str) -> dict[str, Any] | None:
        """
        Validate a refresh token and return associated data.

        Args:
            token: The refresh token to validate

        Returns:
            Token data dict or None if invalid/expired
        """
        from . import attribute
        from .constants import OAUTH2_SYSTEM_ACTOR

        if not token:
            return None

        bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=_REFRESH_TOKEN_BUCKET,
            config=self.config,
        )
        token_attr = bucket.get_attr(name=token)

        if not token_attr or "data" not in token_attr:
            return None

        token_data = token_attr["data"]
        expires_at = token_data.get("expires_at", 0)

        if int(time.time()) > expires_at:
            # Token expired, clean it up
            bucket.delete_attr(name=token)
            return None

        from typing import cast

        return cast(dict[str, Any], token_data)

    def mark_refresh_token_used(self, token: str) -> bool:
        """
        Mark a refresh token as used (for rotation).

        This is part of refresh token rotation - each refresh token
        can only be used once. If a used token is presented again,
        it indicates potential token theft.

        Args:
            token: The refresh token to mark as used

        Returns:
            True if token was found and marked
        """
        from . import attribute
        from .constants import OAUTH2_SYSTEM_ACTOR

        if not token:
            return False

        bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=_REFRESH_TOKEN_BUCKET,
            config=self.config,
        )
        token_attr = bucket.get_attr(name=token)

        if not token_attr or "data" not in token_attr:
            return False

        token_data = token_attr["data"]
        token_data["used"] = True
        token_data["used_at"] = int(time.time())

        bucket.set_attr(name=token, data=token_data)
        logger.debug("Marked refresh token as used")
        return True

    def try_mark_refresh_token_used(
        self, token: str
    ) -> tuple[bool, dict[str, Any] | None]:
        """
        Atomically check if refresh token is unused and mark it as used.

        This provides race-free token rotation using atomic compare-and-swap.
        Only the first concurrent request will succeed in marking the token.

        Args:
            token: The refresh token to mark as used

        Returns:
            A ``(success, token_data)`` tuple:

            - (True, token_data) if token was unused and successfully marked
            - (False, token_data) if token was already used (includes used_at timestamp)
            - (False, None) if token doesn't exist or is expired

        Raises:
            TokenStoreUnavailable: the token could not be read, or the consume
                could not be confirmed either way. The token is untouched, so
                the caller answers "retry" (503), never "invalid".
        """
        from . import attribute
        from .constants import OAUTH2_SYSTEM_ACTOR
        from .db import get_attribute
        from .oauth2_server.token_manager import TokenStoreUnavailable

        if not token:
            return (False, None)

        bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=_REFRESH_TOKEN_BUCKET,
            config=self.config,
        )
        # A strict read: the plain one answers None on a store fault, which
        # would read as "invalid or expired" and sign the client out.
        try:
            token_attr = get_attribute(self.config).get_attr_strict(
                actor_id=OAUTH2_SYSTEM_ACTOR, bucket=_REFRESH_TOKEN_BUCKET, name=token
            )
        except Exception as e:
            raise TokenStoreUnavailable(
                f"Could not read {_REFRESH_TOKEN_BUCKET}"
            ) from e

        if not token_attr or "data" not in token_attr:
            return (False, None)

        token_data = token_attr["data"]

        # Expiry before "used", as the MCP store checks: a used row past its
        # own expiry reads as expired and never reaches the reuse ladder,
        # where a reuse would be answered as theft and revoke the chain.
        expires_at = token_data.get("expires_at", 0)
        if int(time.time()) > expires_at:
            # Token expired, clean it up
            bucket.delete_attr(name=token)
            return (False, None)

        if token_data.get("used"):
            return (False, token_data)

        # Atomic compare-and-swap, shared with the MCP token manager. The
        # swap also sets the consumed row's TTL to the reuse window so it is
        # purged promptly instead of lingering for the full refresh TTL.
        from .constants import SPA_REFRESH_TOKEN_REUSE_WINDOW
        from .single_use import StoreFault, consume_once

        try:
            consumed, current = consume_once(
                self.config,
                OAUTH2_SYSTEM_ACTOR,
                _REFRESH_TOKEN_BUCKET,
                token,
                token_data,
                consumed_ttl=SPA_REFRESH_TOKEN_REUSE_WINDOW,
            )
        except StoreFault as e:
            # The token is untouched; the caller answers "retry".
            logger.error(f"Could not consume refresh token: {e}")
            raise TokenStoreUnavailable(str(e)) from e
        if consumed:
            logger.debug("Atomically marked refresh token as used")
        return (consumed, current)

    def revoke_refresh_token(self, token: str) -> bool:
        """
        Revoke a refresh token.

        Single-row and fault-blind, like :meth:`revoke_access_token`: the rest
        of the chain stays, and a used token's row (the reuse tripwire) is
        removed. Kept for compatibility; library paths use
        :meth:`revoke_session`.

        Args:
            token: The refresh token to revoke

        Returns:
            True if token was found and revoked
        """
        from . import attribute
        from .constants import OAUTH2_SYSTEM_ACTOR

        if not token:
            return False

        bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=_REFRESH_TOKEN_BUCKET,
            config=self.config,
        )

        try:
            token_attr = bucket.get_attr(name=token)
            bucket.delete_attr(name=token)
            logger.debug("Revoked refresh token")
        except DbError:
            raise
        except Exception as e:
            logger.warning(f"Error revoking refresh token: {e}")
            return False

        # Outside the try — see revoke_access_token().
        self._evict_mcp_caches_for_token_owner(token_attr)
        return True

    @staticmethod
    def _evict_mcp_caches_for_token_owner(token_attr: dict[str, Any] | None) -> None:
        """Evict MCP caches for whichever actor owned a just-revoked token.

        The SPA token row is the only place the actor id is recorded, so this
        takes the attribute read before the delete. A row with no ``actor_id``
        (already gone, or malformed) simply evicts nothing — the revocation
        itself has already succeeded and must not be failed for this.
        """
        if not token_attr or "data" not in token_attr:
            return
        data = token_attr["data"]
        actor_id = data.get("actor_id") if isinstance(data, dict) else None
        if not actor_id:
            return
        from .mcp.invalidation import evict_caches_for_actor

        evict_caches_for_actor(actor_id)

    def revoke_all_tokens(self, actor_id: str, *, strict: bool = False) -> int:
        """
        Revoke all tokens for an actor (security measure).

        :meth:`revoke_all_tokens_for_actors` with one actor.

        This should be called when potential token theft is detected
        (e.g., refresh token reuse).

        Args:
            actor_id: The actor ID to revoke tokens for
            strict: Raise ``TokenStoreUnavailable`` when a token bucket could
                not be read or a delete was not confirmed, instead of revoking
                what it could. The adoption of an unvouched actor passes it:
                a fault there must fail the sign-in, not leave a squatter's
                session alive.

        Returns:
            Number of tokens revoked
        """
        return self.revoke_all_tokens_for_actors([actor_id], strict=strict)

    def revoke_all_tokens_for_actors(
        self, actor_ids: list[str], *, strict: bool = False
    ) -> int:
        """Revoke every token of several actors in one pass over the token
        buckets, which hold every user's tokens. ``strict`` as
        :meth:`revoke_all_tokens`."""
        from . import attribute
        from .constants import OAUTH2_SYSTEM_ACTOR

        wanted = {a for a in actor_ids if a}
        actor_id = ", ".join(sorted(wanted))
        revoked = 0
        failures: list[str] = []

        def delete(bucket: "attribute.Attributes", name: str, token: str) -> bool:
            if strict:
                # DynamoDB's delete_attr answers True on a fault; confirm it.
                from .single_use import delete_confirmed

                return delete_confirmed(self.config, OAUTH2_SYSTEM_ACTOR, name, token)
            return bucket.delete_attr(name=token)

        # Revoke access tokens
        access_bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=_ACCESS_TOKEN_BUCKET,
            config=self.config,
        )
        access_tokens = access_bucket.get_bucket(strict=False)
        if not access_bucket.loaded:
            failures.append(f"{_ACCESS_TOKEN_BUCKET} unreadable")
        if access_tokens:
            # Snapshot with list() — delete_attr mutates the bucket dict we're
            # iterating (it would raise "dictionary changed size during
            # iteration"). Mirrors cleanup_expired_tokens().
            for token, token_attr in list(access_tokens.items()):
                if token_attr and "data" in token_attr:
                    if token_attr["data"].get("actor_id") in wanted:
                        if not delete(access_bucket, _ACCESS_TOKEN_BUCKET, token):
                            failures.append(f"{_ACCESS_TOKEN_BUCKET} delete")
                        revoked += 1

        # Revoke refresh tokens
        refresh_bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=_REFRESH_TOKEN_BUCKET,
            config=self.config,
        )
        refresh_tokens = refresh_bucket.get_bucket(strict=False)
        if not refresh_bucket.loaded:
            failures.append(f"{_REFRESH_TOKEN_BUCKET} unreadable")
        if refresh_tokens:
            # Same snapshot needed as the access-token loop above.
            for token, token_attr in list(refresh_tokens.items()):
                if token_attr and "data" in token_attr:
                    if token_attr["data"].get("actor_id") in wanted:
                        if not delete(refresh_bucket, _REFRESH_TOKEN_BUCKET, token):
                            failures.append(f"{_REFRESH_TOKEN_BUCKET} delete")
                        revoked += 1

        if revoked:
            logger.warning(f"Revoked {revoked} tokens for actor {actor_id}")

        # Revoke-all is the theft response; it has to take effect now, not when
        # the MCP caches' five-minute TTL expires. Evicted unconditionally: this
        # runs when theft is *suspected*, and the individual tokens have already
        # been deleted from storage above, so an empty result here does not mean
        # there was nothing cached.
        from .mcp.invalidation import evict_caches_for_actor

        for one in wanted:
            evict_caches_for_actor(one)

        if strict and failures:
            from .oauth2_server.token_manager import TokenStoreUnavailable

            raise TokenStoreUnavailable(
                f"Could not revoke every SPA token of actor {actor_id}: "
                f"{', '.join(failures)}"
            )
        return revoked

    def revoke_token_chain(
        self,
        actor_id: str,
        chain_id: str,
        *,
        anchor: tuple[str, str] | None = None,
    ) -> int:
        """
        Revoke a single refresh-token family/lineage.

        Used by the theft response on reuse detection, and by logout and
        ``/oauth/revoke`` through :meth:`revoke_session`. Unlike
        :meth:`revoke_all_tokens`, this scopes the revocation to the affected
        lineage only: every refresh token sharing ``chain_id`` is deleted (the
        legitimate holder and the attacker both rotate from the same family, so
        both lose the chain and must re-authenticate), while the actor's *other*
        devices/sessions, which have their own ``chain_id``, keep working.

        Access tokens minted from this chain are revoked too: login and
        rotation both tag them with the chain id, so a stolen access token
        cannot keep working for up to its full TTL. Only an access token with
        no ``chain_id`` (the www cookie login, and tokens issued before 3.15.1)
        is left to self-expire.

        ``anchor`` is the ``(bucket, name)`` of the row the caller loaded (the
        presented token). It is deleted last, so a DynamoDB fault part-way
        through the row-by-row delete leaves it in place and the next
        presentation retries. It also tells a fault from a concurrent
        revocation when nothing was deleted: anchor gone means someone else
        already did the work; anchor present or unreadable means the delete
        failed, and :class:`TokenStoreUnavailable` is raised instead of
        reporting a revocation that did not happen. Without an anchor a zero
        cannot be told apart and is returned as 0 (callers decide).

        This process's MCP caches for the actor are evicted whatever the
        outcome, fault included.

        Before the sweep a chain-revoked marker is written (``spa_revoked_
        chains``, 300 s TTL). A refresh of the chain whose consume landed
        before the sweep reads it after minting and deletes the pair it
        minted, so a chain revoked during a rotation stays revoked. A marker
        that cannot be written raises ``TokenStoreUnavailable`` and nothing
        is swept.

        **Cost.** The delete is scoped by ``chain_id`` under the shared
        ``OAUTH2_SYSTEM_ACTOR`` partition. PostgreSQL uses the
        ``idx_attributes_chain_id`` expression index (O(chain)). DynamoDB scans
        the two SPA token buckets once per call: routine now, on every logout
        and revoke. That is acceptable while the two buckets together stay
        under about 1 MB (about 3,000 rows, one page each); a WARNING is
        logged when either bucket passes ``CHAIN_SCAN_WARN_ROWS``. Beyond that
        a GSI on a promoted ``chain_id`` is due.

        Args:
            actor_id: The logical (user) actor the chain belongs to. Used for
                the log line and cache eviction; the delete is scoped by
                ``chain_id`` under the token partition, not by this actor.
            chain_id: The refresh-token family identifier to revoke
            anchor: ``(bucket, name)`` of the presented row, deleted last

        Returns:
            Number of tokens revoked (refresh + access); 0 when a concurrent
            revocation already finished the work.

        Raises:
            TokenStoreUnavailable: the revocation could not be confirmed.
        """
        from .constants import OAUTH2_SYSTEM_ACTOR
        from .mcp.invalidation import evict_caches_for_actor
        from .oauth2_server.token_manager import TokenStoreUnavailable
        from .single_use import StoreFault, mark_chain_revoked, revoke_chain_confirmed

        if not chain_id:
            return 0

        try:
            # Before the sweep reads anything: a refresh of this chain whose
            # consume already landed mints after the sweep, and this marker
            # is what makes it delete what it minted. No marker, no sweep.
            mark_chain_revoked(
                self.config, OAUTH2_SYSTEM_ACTOR, _CHAIN_REVOKED_BUCKET, chain_id
            )
            revoked = revoke_chain_confirmed(
                self.config,
                OAUTH2_SYSTEM_ACTOR,
                [_REFRESH_TOKEN_BUCKET, _ACCESS_TOKEN_BUCKET],
                chain_id,
                anchor=anchor,
            )
        except StoreFault as e:
            logger.error(
                f"Revoking token chain {chain_id[:8]}... for actor {actor_id} "
                f"failed: {e}"
            )
            raise TokenStoreUnavailable(
                f"Could not revoke token chain for actor {actor_id}"
            ) from e
        finally:
            # The theft response has to take effect now, not when the MCP
            # caches' five-minute TTL expires; eviction is unconditional, a
            # fault included.
            evict_caches_for_actor(actor_id)

        if revoked:
            logger.info(
                f"Revoked {revoked} token(s) in chain {chain_id[:8]}... "
                f"for actor {actor_id}"
            )
        elif anchor:
            logger.info(
                f"Token chain {chain_id[:8]}... for actor {actor_id} was "
                f"already revoked"
            )
        return revoked

    def revoke_session(
        self, token: str, *, token_type_hint: str = "access_token"
    ) -> dict[str, Any] | None:
        """
        End the session a presented token belongs to.

        The one entry point for logout and ``/oauth/revoke``. The row is read
        strictly in the bucket ``token_type_hint`` names and, on a miss, in the
        other one (RFC 7009 §2.1: a server unable to locate the token by its
        hint extends the search across its token types; an unrecognised hint
        means access token first). A token whose row has a ``chain_id`` ends
        the whole chain through :meth:`revoke_token_chain`, anchored on the
        presented row; a chain-less token (the www cookie login, or one issued
        before 3.15.1) revokes only itself.

        Args:
            token: The presented access or refresh token
            token_type_hint: ``"access_token"`` or ``"refresh_token"``

        Returns:
            The revoked row's data (``actor_id``, ``identifier``,
            ``chain_id``, ...) so the caller can clear the actor's provider
            token *after* a confirmed revoke without a second read; None when
            the token is unknown or expired. An empty dict when the row's
            payload was not a mapping: the row is removed, but it names no
            owner.

        Raises:
            TokenStoreUnavailable: a read faulted, or the revocation could not
                be confirmed. The presented token is still there to retry with.
        """
        from .constants import OAUTH2_SYSTEM_ACTOR
        from .db import get_attribute
        from .mcp.invalidation import evict_caches_for_actor
        from .oauth2_server.token_manager import TokenStoreUnavailable
        from .single_use import delete_confirmed

        if not token:
            return None

        buckets = (
            [_REFRESH_TOKEN_BUCKET, _ACCESS_TOKEN_BUCKET]
            if token_type_hint == "refresh_token"
            else [_ACCESS_TOKEN_BUCKET, _REFRESH_TOKEN_BUCKET]
        )
        db = get_attribute(self.config)
        found_bucket: str | None = None
        data: dict[str, Any] | None = None
        removed_malformed = False
        for bucket in buckets:
            try:
                row = db.get_attr_strict(
                    actor_id=OAUTH2_SYSTEM_ACTOR, bucket=bucket, name=token
                )
            except Exception as e:
                raise TokenStoreUnavailable(f"Could not read {bucket}") from e
            if row and isinstance(row.get("data"), dict):
                found_bucket, data = bucket, row["data"]
                break
            if row and "data" in row:
                # A row is there but its payload is not a mapping: it has no
                # chain to end and no owner to name, but it must not be left
                # standing while the caller is told the token is unknown.
                if not delete_confirmed(
                    self.config, OAUTH2_SYSTEM_ACTOR, bucket, token
                ):
                    raise TokenStoreUnavailable(
                        f"Could not confirm the removal of a malformed row in {bucket}"
                    )
                logger.warning(f"Removed a malformed token row from {bucket}")
                removed_malformed = True
        if found_bucket is None or data is None:
            # Nothing with a chain or an owner was found; a malformed row that
            # was removed still answers as removed, not as "unknown".
            return {} if removed_malformed else None

        actor_id = str(data.get("actor_id") or "")
        chain_id = data.get("chain_id")
        if chain_id:
            self.revoke_token_chain(
                actor_id, str(chain_id), anchor=(found_bucket, token)
            )
            return data

        try:
            if not delete_confirmed(
                self.config, OAUTH2_SYSTEM_ACTOR, found_bucket, token
            ):
                raise TokenStoreUnavailable(
                    f"Could not confirm the revocation of a token in {found_bucket}"
                )
        finally:
            if actor_id:
                evict_caches_for_actor(actor_id)
        return data

    def cleanup_expired_tokens(self) -> int:
        """
        Clean up expired access and refresh tokens.

        Returns:
            Number of tokens cleaned up
        """
        from . import attribute
        from .constants import OAUTH2_SYSTEM_ACTOR

        current_time = int(time.time())
        cleaned = 0

        # Clean access tokens
        access_bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=_ACCESS_TOKEN_BUCKET,
            config=self.config,
        )
        access_tokens = access_bucket.get_bucket()
        if access_tokens:
            for token, token_attr in list(access_tokens.items()):
                if token_attr and "data" in token_attr:
                    if current_time > token_attr["data"].get("expires_at", 0):
                        access_bucket.delete_attr(name=token)
                        cleaned += 1

        # Clean refresh tokens
        refresh_bucket = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=_REFRESH_TOKEN_BUCKET,
            config=self.config,
        )
        refresh_tokens = refresh_bucket.get_bucket()
        if refresh_tokens:
            for token, token_attr in list(refresh_tokens.items()):
                if token_attr and "data" in token_attr:
                    if current_time > token_attr["data"].get("expires_at", 0):
                        refresh_bucket.delete_attr(name=token)
                        cleaned += 1

        if cleaned:
            logger.debug(f"Cleaned up {cleaned} expired tokens")

        return cleaned

    def purge_expired_tokens(self) -> int:
        """
        Efficiently delete TTL-expired SPA access and refresh tokens.

        Unlike :meth:`cleanup_expired_tokens` — which loads both token buckets in
        full and deletes item by item — this issues a single set-based delete per
        backend, scoped to the two SPA token buckets and driven by the stored
        ``ttl_timestamp``:

        - **PostgreSQL**: one indexed ``DELETE`` using the ``idx_attributes_ttl``
          partial index. O(expired rows), not O(all tokens).
        - **DynamoDB**: relies on the table's native TTL on ``ttl_timestamp``
          (which must be enabled on the attributes table); returns 0 here rather
          than running a full-table Scan.

        This runs automatically — :meth:`maybe_purge_expired_tokens` calls it
        opportunistically from the token endpoint (throttled per process), so no
        external scheduler is required. It is also safe to invoke directly from a
        scheduled job (cron / Lambda) if a deterministic cadence is preferred.
        Combined with the shortened reuse-window TTL applied when a refresh token
        is rotated, this keeps the shared token bucket bounded.

        Returns:
            Number of token rows deleted (0 on DynamoDB, where native TTL applies)
        """
        from .db import get_attribute

        db = get_attribute(self.config)
        try:
            return db.delete_expired(
                buckets=[
                    _ACCESS_TOKEN_BUCKET,
                    _REFRESH_TOKEN_BUCKET,
                    _CHAIN_REVOKED_BUCKET,
                ]
            )
        except Exception as e:  # folds DbError: purge, retried next interval
            logger.warning(f"purge_expired_tokens failed: {e}")
            return 0

    def maybe_purge_expired_tokens(self) -> int:
        """
        Run :meth:`purge_expired_tokens` at most once per
        ``SPA_TOKEN_PURGE_INTERVAL`` per process.

        This is what makes expired-token cleanup self-contained: the token
        endpoint calls it on every request as a heartbeat, and a process-local
        throttle keeps the actual (cheap, indexed) delete to roughly once per
        interval per worker. The library therefore bounds token-table growth on
        its own — applications are not required to schedule a cron/Lambda.

        Concurrency is intentionally lock-free: if two threads in the same
        process race past the throttle, both run the delete, which is idempotent
        and cheap (it only removes already-expired rows). On DynamoDB the
        underlying purge is a no-op (native TTL handles expiry).

        Returns:
            Number of rows deleted (0 when throttled or on DynamoDB).
        """
        from .constants import SPA_TOKEN_PURGE_INTERVAL

        # Claims the slot before doing the work so concurrent callers in this
        # process skip rather than pile on.
        if not _purge_throttle.claim(SPA_TOKEN_PURGE_INTERVAL):
            return 0
        return self.purge_expired_tokens()


def get_oauth2_session_manager(config: "config_class.Config") -> OAuth2SessionManager:
    """
    Factory function to get OAuth2SessionManager instance.

    Args:
        config: ActingWeb configuration

    Returns:
        OAuth2SessionManager instance
    """
    return OAuth2SessionManager(config)
