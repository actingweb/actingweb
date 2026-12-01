"""
ActingWeb Token Management for MCP clients.

This module manages ActingWeb tokens that are separate from Google OAuth2 tokens.
These tokens are issued to MCP clients and validated by MCP endpoints.
"""

import base64
import hashlib
import logging
import secrets
import time
from collections.abc import Callable
from typing import Any

from .. import config as config_class
from ..constants import (
    ACCESS_TOKEN_INDEX_BUCKET,
    AUTH_CODE_INDEX_BUCKET,
    MCP_PENDING_AUTHORIZATIONS_BUCKET,
    MCP_REVOKED_CHAINS_BUCKET,
    MCP_TOKENS_BUCKET,
    OAUTH2_SYSTEM_ACTOR,
    REFRESH_TOKEN_INDEX_BUCKET,
)
from ..db.exceptions import DbError
from ..secret_compare import secret_digest_equals, secret_equals
from ..single_use import (
    PurgeThrottle,
    StoreFault,
    chain_revoked,
    delete_confirmed,
    mark_chain_revoked,
    revoke_chain_confirmed,
)
from ..single_use import _mask as _mask_token

logger = logging.getLogger(__name__)


class TokenStoreUnavailable(Exception):
    """The MCP token store could not be read or could not confirm a write.

    Raised instead of answering "no such token" or reporting work that did
    not happen, so a caller can fail closed on a store fault rather than
    treat it as an invalid token:

    - token lookups (``validate_access_token``, the refresh and code grants);
    - the single-use consume, when the store cannot confirm it either way;
    - the client lookup at the token endpoint
      (``MCPClientRegistry.load_client_strict``);
    - revocation (``revoke_token``, a theft revocation, and
      ``revoke_client_tokens`` when a bucket is unreadable or a delete is
      unconfirmed).
    """


class ActingWebTokenManager:
    """
    Manages ActingWeb tokens for MCP authentication.

    These tokens are separate from Google OAuth2 tokens and are used specifically
    for MCP client authentication. They are stored per-actor and linked to
    the user's Google OAuth2 identity.
    """

    def __init__(self, config: config_class.Config):
        self.config = config
        # Use Attributes system for private storage instead of underscore properties
        self.tokens_bucket = MCP_TOKENS_BUCKET  # Private attribute bucket for tokens
        self.refresh_tokens_bucket = (
            "mcp_refresh_tokens"  # Private attribute bucket for refresh tokens
        )
        self.auth_codes_bucket = (
            "mcp_auth_codes"  # Private attribute bucket for auth codes
        )
        self.google_tokens_bucket = (
            "mcp_google_tokens"  # Private attribute bucket for Google tokens
        )
        # Chain-revoked markers (single_use.mark_chain_revoked), under the
        # user's actor like the chains themselves.
        self.revoked_chains_bucket = MCP_REVOKED_CHAINS_BUCKET
        # Authorisations paused for the user's confirmation (4.0), on the
        # OAuth2 system actor, keyed by a hash of their token.
        self.pending_authorizations_bucket = MCP_PENDING_AUTHORIZATIONS_BUCKET
        self.token_prefix = "aw_"  # Prefix to distinguish from Google tokens
        self.default_expires_in = 3600  # 1 hour
        self.refresh_token_expires_in = 2592000  # 30 days

    def create_authorization_code(
        self,
        actor_id: str,
        client_id: str,
        provider_token_data: dict[str, Any],
        user_email: str | None = None,
        trust_type: str | None = None,
        code_challenge: str | None = None,
        code_challenge_method: str | None = None,
        redirect_uri: str | None = None,
    ) -> str:
        """
        Create a temporary authorization code for OAuth2 flow.

        Args:
            actor_id: The actor this code is for
            client_id: The MCP client requesting authorization
            provider_token_data: OAuth2 token data from the upstream provider
            user_email: Email of the authenticated user, returned at exchange
            trust_type: Trust type established for the client
            code_challenge: PKCE challenge the code is bound to
            code_challenge_method: ``S256`` or ``plain``. Exchange validates
                against exactly this value; an absent method is not
                defaulted to ``plain`` and fails verification.
            redirect_uri: The redirect URI the code was issued for. When
                given, exchange refuses a different one (RFC 6749 §4.1.3).

        Returns:
            Authorization code to return to MCP client
        """
        # Generate authorization code
        auth_code = f"ac_{secrets.token_urlsafe(32)}"

        # Store provider token data in private attributes
        google_token_key = f"google_token_{auth_code}"
        self._store_google_token_data(actor_id, google_token_key, provider_token_data)

        # Store minimal authorization data (expires in 10 minutes)
        auth_data = {
            "code": auth_code,
            "actor_id": actor_id,
            "client_id": client_id,
            "google_token_key": google_token_key,  # Reference to stored Google data
            "created_at": int(time.time()),
            "expires_at": int(time.time()) + 600,  # 10 minutes
            "used": False,
            "code_challenge": code_challenge,
            "code_challenge_method": code_challenge_method,
        }
        if redirect_uri:
            auth_data["redirect_uri"] = redirect_uri
        if user_email:
            auth_data["user_email"] = user_email
        if trust_type:
            auth_data["trust_type"] = trust_type
        # R3: the generation the code is issued under; an exchange after the
        # actor was adopted in place mints nothing (session_generation).
        from .. import session_generation

        auth_data[session_generation.STAMP_FIELD] = session_generation.current(
            actor_id, self.config
        )

        self._store_auth_code(actor_id, auth_code, auth_data)

        logger.debug(
            f"Created authorization code for client {client_id}, actor {actor_id}"
        )
        return auth_code

    # ------------------------------------------------------------------
    # Pending authorisations (4.0): a sign-in the library could not bind to
    # the browser that showed the form waits for the user's confirmation.
    # ------------------------------------------------------------------

    PENDING_AUTHORIZATION_TTL = 600

    @staticmethod
    def _pending_key(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def store_pending_authorization(self, record: dict[str, Any]) -> str:
        """Store a paused authorisation and return its token (single use,
        ten minutes). ``record`` holds what completing it needs: the client,
        its redirect URI and ``state``, the PKCE challenge, the provider, the
        actor and email, the provider token data, the effective type and the
        client's ``session_generation``. A store fault raises."""
        from .. import attribute

        token = f"pa_{secrets.token_urlsafe(32)}"
        data = dict(record)
        now = int(time.time())
        data.update(
            {
                "created_at": now,
                "expires_at": now + self.PENDING_AUTHORIZATION_TTL,
                "used": False,
            }
        )
        attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=self.pending_authorizations_bucket,
            config=self.config,
        ).set_attr(
            name=self._pending_key(token),
            data=data,
            ttl_seconds=self.PENDING_AUTHORIZATION_TTL,
        )
        return token

    def consume_pending_authorization(self, token: str) -> dict[str, Any] | None:
        """The paused authorisation for ``token``, consumed (once), or None
        when there is none, it was used, or it expired (``expires_at`` is
        checked: a storage TTL hides a row only later). A store that cannot
        answer raises ``TokenStoreUnavailable`` (a 503, not "already used")."""
        from .. import attribute

        if not token or not token.startswith("pa_"):
            return None
        name = self._pending_key(token)
        store = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=self.pending_authorizations_bucket,
            config=self.config,
        )
        try:
            row = store.get_attr(name=name)
        except DbError as e:
            raise TokenStoreUnavailable("pending authorisation unreadable") from e
        record = (row or {}).get("data") if isinstance(row, dict) else None
        if not isinstance(record, dict) or record.get("used"):
            return None
        consumed, _ = self._consume(
            OAUTH2_SYSTEM_ACTOR,
            self.pending_authorizations_bucket,
            name,
            record,
            consumed_ttl=60,
        )
        if not consumed:
            return None
        if int(time.time()) > int(record.get("expires_at") or 0):
            return None
        return record

    def exchange_authorization_code(
        self,
        code: str,
        client_id: str,
        client_secret: str | None = None,
        code_verifier: str | None = None,
        redirect_uri: str | None = None,
    ) -> dict[str, Any] | None:
        """
        Exchange authorization code for ActingWeb access token.

        A code is single-use, atomically: it is consumed with a
        compare-and-swap before PKCE is checked, so of two concurrent
        exchanges exactly one mints tokens, and a wrong verifier burns the
        code. The code row is deleted on success.

        Args:
            code: Authorization code from authorize endpoint
            client_id: MCP client identifier
            client_secret: MCP client secret (authenticated by the caller)
            code_verifier: PKCE code verifier (for public clients using PKCE)
            redirect_uri: The redirect URI of the token request; compared with
                the one the code was issued for when the code records one

        Returns:
            Token response with ActingWeb access token or None if invalid
        """
        # Load and validate authorization code
        auth_data = self._load_auth_code(code)
        if not auth_data:
            logger.warning(f"Invalid authorization code: {_mask_token(code)}")
            return None

        actor_id = auth_data["actor_id"]

        # Check if code has expired
        if int(time.time()) > auth_data["expires_at"]:
            logger.warning(f"Expired authorization code: {_mask_token(code)}")
            # Clean up both auth code and Google token data
            if "google_token_key" in auth_data:
                self._remove_google_token_data(actor_id, auth_data["google_token_key"])
            self._remove_auth_code(code)
            return None

        # Validate client
        if auth_data["client_id"] != client_id:
            logger.warning(f"Client ID mismatch for code {_mask_token(code)}")
            return None

        stored_redirect_uri = auth_data.get("redirect_uri")
        if stored_redirect_uri and stored_redirect_uri != redirect_uri:
            logger.warning(f"redirect_uri mismatch for code {_mask_token(code)}")
            return None

        # Read the provider token before the consume: a store fault here
        # raises TokenStoreUnavailable with the code still unconsumed, so the
        # client's retry works. Absence is judged after the consume, below.
        google_token_data = self._load_google_token_data(
            actor_id, auth_data["google_token_key"]
        )

        # Consume the code before anything else can use it. A code that is
        # already used, or that a concurrent exchange consumed first, is
        # refused; the winner's tokens are left alone.
        consumed, _current = self._consume(
            actor_id, self.auth_codes_bucket, code, auth_data, consumed_ttl=None
        )
        if not consumed:
            logger.warning(f"Authorization code already used: {_mask_token(code)}")
            return None

        # PKCE validation, after the consume: a failed verifier burns the code.
        stored_challenge = auth_data.get("code_challenge")
        stored_method = str(auth_data.get("code_challenge_method"))

        from .oauth2_server import pkce_required, warn_missing_challenge

        if stored_challenge or pkce_required(self.config):
            # PKCE from every client (4.0): a code without a challenge (one
            # created directly by create_authorization_code, or before PKCE
            # was required) is refused. With_mcp(require_pkce=False) keeps
            # the 4.0.0rc1 rule: only a challenge that was sent is checked.
            if not stored_challenge:
                warn_missing_challenge(client_id, "exchange")
            pkce_ok = (
                bool(stored_challenge)
                and bool(code_verifier)
                and self._validate_pkce(
                    code_verifier or "", stored_challenge, stored_method
                )
            )
            if not pkce_ok:
                logger.warning(f"PKCE validation failed for code {_mask_token(code)}")
                if "google_token_key" in auth_data:
                    self._remove_google_token_data(
                        actor_id, auth_data["google_token_key"]
                    )
                self._remove_auth_code(code)
                return None

        if not google_token_data:
            logger.error(
                f"Failed to load Google token data for auth code {_mask_token(code)}"
            )
            self._remove_auth_code(code)
            return None

        # Each authorization starts a new refresh-token chain.
        chain_id = self._new_chain_id()

        # Create ActingWeb access token
        access_token = self._create_access_token(
            actor_id, client_id, google_token_data, chain_id=chain_id
        )

        # Create refresh token
        from .. import session_generation

        stamped = auth_data.get(session_generation.STAMP_FIELD)
        refresh_token = self._create_refresh_token(
            actor_id,
            client_id,
            access_token["token"],
            access_token_id=access_token["token_id"],
            chain_id=chain_id,
            google_token_key=access_token.get("google_token_key"),
            session_generation=stamped,
        )
        if not self._generation_still_matches(
            actor_id, stamped, access_token, refresh_token
        ):
            self._remove_google_token_data(actor_id, auth_data["google_token_key"])
            self._remove_auth_code(code)
            return None

        # A disconnect that swept this code after the consume (rc2): its
        # token pass may have run before these tokens existed, so they are
        # removed here and the grant fails. A read fault fails closed.
        try:
            still_there = self._consumed_code_still_there(actor_id, code)
        except TokenStoreUnavailable:
            self._remove_minted(actor_id, access_token, refresh_token)
            raise
        if not still_there:
            logger.warning(
                f"Authorization code {_mask_token(code)} was swept by a "
                "disconnect during its exchange; the tokens are revoked"
            )
            self._remove_minted(actor_id, access_token, refresh_token)
            self._remove_google_token_data(actor_id, auth_data["google_token_key"])
            self._remove_auth_code(code)
            return None

        # Clean up authorization code and Google token data
        self._remove_google_token_data(actor_id, auth_data["google_token_key"])
        self._remove_auth_code(code)

        # Return token response
        # Prepare extra context for trust creation at token issuance
        user_email = auth_data.get("user_email")
        trust_type = auth_data.get("trust_type", "mcp_client")

        return {
            "access_token": access_token["token"],
            "token_type": "Bearer",
            "expires_in": access_token["expires_in"],
            "refresh_token": refresh_token["token"],
            "scope": "mcp",  # MCP scope
            "actor_id": actor_id,
            "email": user_email,
            "trust_type": trust_type,
        }

    def validate_access_token(
        self, token: str
    ) -> tuple[str, str, dict[str, Any]] | None:
        """
        Validate ActingWeb access token.

        Args:
            token: ActingWeb access token

        Returns:
            Tuple of (actor_id, client_id, token_data) or None if invalid

        Raises:
            TokenStoreUnavailable: the token store could not be read. This is
                not an invalid token; callers should fail closed (the MCP
                endpoint answers 503).
        """
        if not token.startswith(self.token_prefix):
            return None

        token_data = self._load_access_token(token)
        if not token_data:
            return None

        # Check if token has expired
        if int(time.time()) > token_data["expires_at"]:
            logger.debug(f"Access token expired: {_mask_token(token)}")
            # With the owner known the index row goes first and the actor
            # row's delete is confirmed, as on every other removal path.
            self._remove_access_token(
                token,
                actor_id=token_data.get("actor_id"),
                google_token_key=token_data.get("google_token_key"),
            )
            return None

        return token_data["actor_id"], token_data["client_id"], token_data

    def refresh_access_token(
        self, refresh_token: str, client_id: str, client_secret: str | None = None
    ) -> dict[str, Any] | None:
        """
        Rotate a refresh token: issue a new access token and a new refresh
        token, and consume the presented one.

        Refresh tokens are single-use (RFC 9700 §4.14.2). The presented token
        is consumed with a compare-and-swap; the access token it was issued
        with is deleted and popped from this process's MCP token cache. A
        consumed token presented again is judged by how long ago it was used:

        - within the grace period (``Config.refresh_token_grace_period``,
          set with ``ActingWebApp.with_refresh_token_grace()``; default
          60 s; 0 means no grace, so even a same-second reuse is theft): a
          concurrent request, or a client that lost the previous response;
          it rotates again in the same chain and nothing is revoked;
        - within ``MCP_REFRESH_TOKEN_REUSE_WINDOW`` (2 days): potential theft;
          every token in the chain is revoked and the grant fails;
        - beyond the window: expired, not theft; the row is removed and
          nothing is revoked (storage TTLs lag, so the row can outlive it).

        The grace period is also the recovery contract when minting fails
        after the consume (a storage fault): the grant errors, the client
        still holds a consumed token, and a retry within the grace period
        rotates; a retry after it reads as theft.

        A revocation of the chain that sweeps between the consume and the
        mints (a logout racing the refresh) leaves a marker the rotation
        reads after minting: it deletes the new pair and returns None, so
        the chain stays revoked.

        Every rotation stamps a fresh 30-day expiry on the new refresh token,
        so the lifetime is sliding: 30 days of inactivity ends a chain.

        Args:
            refresh_token: Refresh token
            client_id: MCP client identifier (must match the token's)
            client_secret: Client secret (authenticated by the caller)

        Returns:
            New token response, including the new ``refresh_token``, or None
            if the token is invalid, expired, reused or not the client's.

        Raises:
            TokenStoreUnavailable: the token could not be read, the consume
                could not be confirmed either way, a theft revocation could
                not be completed, or the chain-revoked marker could not be
                read after minting (what was minted is deleted). The token is
                left for a retry.
        """
        from ..constants import INDEX_TTL_BUFFER, MCP_REFRESH_TOKEN_REUSE_WINDOW
        from ..single_use import classify_reuse, refresh_token_grace

        refresh_data = self._load_refresh_token(refresh_token)
        if not refresh_data:
            logger.warning("Invalid refresh token")
            return None

        # Check if refresh token has expired
        if int(time.time()) > refresh_data["expires_at"]:
            logger.warning("Refresh token expired")
            self._remove_refresh_token(refresh_token)
            return None

        # Validate client
        if refresh_data["client_id"] != client_id:
            logger.warning("Client ID mismatch for refresh token")
            return None

        actor_id = refresh_data["actor_id"]
        # A legacy (pre-3.15) record has no chain; the one its rotation starts
        # is stamped on the consumed row too, so a replay of it is judged
        # against that chain like any other.
        chain_id = refresh_data.get("chain_id") or self._new_chain_id()
        consumed, current = self._consume(
            actor_id,
            self.refresh_tokens_bucket,
            refresh_token,
            refresh_data,
            consumed_ttl=MCP_REFRESH_TOKEN_REUSE_WINDOW,
            stamp=None if refresh_data.get("chain_id") else {"chain_id": chain_id},
        )

        if consumed:
            # The global index row only needs to outlive the consumed row.
            try:
                from .. import attribute

                attribute.Attributes(
                    actor_id=OAUTH2_SYSTEM_ACTOR,
                    bucket=REFRESH_TOKEN_INDEX_BUCKET,
                    config=self.config,
                ).set_attr(
                    name=refresh_token,
                    data=actor_id,
                    ttl_seconds=MCP_REFRESH_TOKEN_REUSE_WINDOW + INDEX_TTL_BUFFER,
                )
            except Exception as e:  # folds DbError: TTL trim after the consume
                logger.debug(f"Could not shorten refresh index TTL: {e}")

            # Revoke the access token this refresh token was issued with.
            old_access_token = refresh_data.get("access_token")
            if old_access_token:
                try:
                    from ..mcp.invalidation import evict_caches_for_token

                    self._remove_access_token(
                        old_access_token,
                        actor_id=actor_id,
                        google_token_key=refresh_data.get("google_token_key"),
                    )
                    evict_caches_for_token(old_access_token, actor_wide=False)
                except Exception as e:  # folds DbError: after the refresh token was consumed; a raise makes the retry a replay
                    logger.warning(
                        f"Could not revoke the previous access token for actor "
                        f"{actor_id} on refresh: {e}"
                    )
            else:
                logger.debug(
                    "Legacy refresh token without an access-token reference; "
                    "rotating into a new chain"
                )
        else:
            if not current:
                logger.warning("Refresh token vanished during rotation")
                return None
            used_at = current.get("used_at")
            if not used_at:
                # A used row always carries used_at; one without it is
                # malformed. Refuse it, but never delete on that basis.
                logger.warning(
                    f"Consumed refresh token {_mask_token(refresh_token)} has no "
                    f"used_at; refusing it"
                )
                return None
            age = int(time.time()) - int(used_at)
            verdict = classify_reuse(
                age, refresh_token_grace(self.config), MCP_REFRESH_TOKEN_REUSE_WINDOW
            )
            if verdict == "grace":
                # Rotate in the chain the winner recorded (a legacy record's
                # new chain lives only on the consumed row).
                chain_id = current.get("chain_id") or chain_id
                logger.debug(
                    f"Refresh token reused {age}s after rotation for actor "
                    f"{actor_id} (within grace) - rotating again in the same chain"
                )
                # Fall through to a full rotation below.
            elif verdict == "theft":
                chain_id = current.get("chain_id")
                if chain_id:
                    revoked = self._revoke_chain(
                        actor_id,
                        chain_id,
                        anchor=(self.refresh_tokens_bucket, refresh_token),
                    )
                else:
                    self._remove_refresh_token(refresh_token)
                    revoked = 1
                logger.warning(
                    f"Refresh token {_mask_token(refresh_token)} reused {age}s "
                    f"after rotation for actor {actor_id} - potential theft, "
                    f"revoked {revoked} token(s) in its chain"
                )
                return None
            else:
                logger.debug(
                    f"Refresh token reused {age}s after rotation for actor "
                    f"{actor_id} - past the reuse window, treating as expired"
                )
                self._remove_refresh_token(refresh_token)
                return None

        # Create new access token without Google token data (refresh flow)
        from .. import session_generation

        stamped = refresh_data.get(session_generation.STAMP_FIELD)
        access_token = self._create_access_token_from_refresh(
            actor_id, client_id, chain_id=chain_id
        )
        new_refresh = self._create_refresh_token(
            actor_id,
            client_id,
            access_token["token"],
            access_token_id=access_token["token_id"],
            chain_id=chain_id,
            google_token_key=None,
            session_generation=stamped,
        )
        # A revocation of this chain that swept after the consume above left
        # a marker: delete the pair just minted and fail as a revoked token.
        try:
            revoked_meanwhile = chain_revoked(
                self.config, actor_id, self.revoked_chains_bucket, chain_id
            )
        except StoreFault as e:
            self._remove_minted(actor_id, access_token, new_refresh)
            raise TokenStoreUnavailable("chain-revoked marker read") from e
        if revoked_meanwhile:
            self._remove_minted(actor_id, access_token, new_refresh)
            logger.info(
                f"Refresh for actor {actor_id} raced a revocation of its chain; "
                f"deleted the tokens it minted"
            )
            return None
        if not self._generation_still_matches(
            actor_id, stamped, access_token, new_refresh
        ):
            return None

        return {
            "access_token": access_token["token"],
            "token_type": "Bearer",
            "expires_in": access_token["expires_in"],
            "refresh_token": new_refresh["token"],
            "scope": "mcp",
        }

    def revoke_token(self, token: str, token_type_hint: str | None = None) -> bool:
        """
        Revoke an access or refresh token, and the rest of its chain.

        A token that belongs to a refresh-token chain (every token issued
        since 3.15) revokes every access and refresh token in that chain,
        consumed ones included (RFC 7009 §2.1: revoking a refresh token
        invalidates the tokens of the same grant). Without that, a consumed
        refresh token could still rotate inside the grace period after its
        successor was revoked. A pre-chain (pre-3.15) access token revokes
        only itself: its refresh token links to it by ``access_token_id``
        alone, which nothing indexes, and it gains a chain on its first
        rotation. A pre-chain refresh token revokes itself. Cache eviction is
        per-process (see ``mcp/invalidation.py``).

        On a fault nothing is reported as revoked; what is left behind
        depends on where the fault hit:

        - the chain could not be revoked: the presented token is kept whole,
          as the handle to the rest of its chain, and stays valid until it is
          presented again, which retries the whole revocation;
        - a single row's delete could not be confirmed: its index row is
          already gone, so the token is dead on every worker; the leftover
          actor row is cleanup, and presenting the token again only confirms
          ("unknown", answered as revoked).

        Either way :class:`TokenStoreUnavailable` is raised and this
        process's cache forgets the token.

        Args:
            token: Token to revoke
            token_type_hint: "access_token" or "refresh_token"

        Raises:
            TokenStoreUnavailable: the token could not be looked up, its
                chain could not be revoked, or a delete could not be
                confirmed (see above for what each leaves behind).

        Returns:
            True if token was revoked successfully
        """
        # Imported lazily, like the other callers in trust.py,
        # trust_permissions.py and oauth_session.py: MCP is an optional
        # higher layer and these are the modules it sits above.
        from ..mcp.invalidation import evict_caches_for_actor, evict_caches_for_token

        if token.startswith(self.token_prefix):
            # Access token
            token_data = self._load_access_token(token)
            if token_data:
                actor_id = token_data.get("actor_id")
                chain_id = token_data.get("chain_id")
                if actor_id and chain_id:
                    try:
                        self._revoke_chain(
                            actor_id, chain_id, anchor=(self.tokens_bucket, token)
                        )
                    except TokenStoreUnavailable:
                        # Keep the row: it is the anchor the next
                        # presentation retries the revocation from.
                        evict_caches_for_token(token)
                        raise
                if actor_id:
                    # With the owner known the delete skips the index read and
                    # is confirmed; after a chain revocation it only cleans up
                    # what the snapshot could not name.
                    gone = self._remove_access_token(
                        token,
                        actor_id=actor_id,
                        google_token_key=token_data.get("google_token_key"),
                    )
                else:
                    gone = self._remove_access_token(token)
                evict_caches_for_token(token)
                if not gone:
                    raise TokenStoreUnavailable(
                        f"Could not confirm revocation of access token "
                        f"{_mask_token(token)}"
                    )
                return True
        else:
            # Might be refresh token
            refresh_data = self._load_refresh_token(token)
            if refresh_data:
                actor_id = refresh_data.get("actor_id")
                chain_id = refresh_data.get("chain_id")
                access_token = refresh_data.get("access_token")
                if actor_id and chain_id:
                    try:
                        self._revoke_chain(
                            actor_id,
                            chain_id,
                            anchor=(self.refresh_tokens_bucket, token),
                        )
                    except TokenStoreUnavailable:
                        # Keep the row for the retry; forget what this
                        # process cached.
                        if access_token:
                            evict_caches_for_token(access_token)
                        evict_caches_for_actor(actor_id)
                        raise
                # Both the linked access token and the presented token are
                # removed whatever the other's outcome: each delete drops the
                # index row first, so both are dead even when a row's delete
                # is unconfirmed.
                access_gone = True
                if access_token and actor_id:
                    access_gone = self._remove_access_token(
                        access_token,
                        actor_id=actor_id,
                        google_token_key=refresh_data.get("google_token_key"),
                    )
                    evict_caches_for_token(access_token)
                if actor_id:
                    gone = self._remove_refresh_token_row(actor_id, token)
                else:
                    self._remove_refresh_token(token)
                    gone = True
                # The actor's cached identity should not outlive its
                # revocation.
                if actor_id:
                    evict_caches_for_actor(actor_id)
                if not access_gone or not gone:
                    raise TokenStoreUnavailable(
                        f"Could not confirm revocation of refresh token "
                        f"{_mask_token(token)}"
                    )
                return True

        return False

    @staticmethod
    def _new_chain_id() -> str:
        """A fresh refresh-token chain (family) identifier."""
        return secrets.token_urlsafe(16)

    def _consume(
        self,
        actor_id: str,
        bucket: str,
        name: str,
        record: dict[str, Any],
        *,
        consumed_ttl: int | None,
        stamp: dict[str, Any] | None = None,
    ) -> tuple[bool, dict[str, Any] | None]:
        """Atomically mark a single-use record (code or refresh token) used.

        See :func:`actingweb.single_use.consume_once`, shared with the SPA
        session store.

        Raises:
            TokenStoreUnavailable: the store could not confirm the consume
                either way; the record is untouched and the client may retry.
        """
        from ..single_use import consume_once

        try:
            return consume_once(
                self.config,
                actor_id,
                bucket,
                name,
                record,
                consumed_ttl=consumed_ttl,
                stamp=stamp,
            )
        except StoreFault as e:
            raise TokenStoreUnavailable(
                f"Could not consume a record in {bucket} for actor {actor_id}"
            ) from e

    def _snapshot_bucket(self, actor_id: str, bucket: str) -> dict[str, Any] | None:
        """All rows of one of the actor's token buckets (one query).

        Returns None when the backend could not be read, in either fault
        shape: PostgreSQL's backend answers None, which ``Attributes``
        reports as an empty bucket (only ``Attributes.loaded`` tells it from
        a real one); DynamoDB's raises when a page of the Query is throttled.
        """
        from .. import attribute

        store = attribute.Attributes(
            actor_id=actor_id, bucket=bucket, config=self.config
        )
        try:
            rows = store.get_bucket()
        except DbError as e:  # folds DbError: caller treats None as unreadable
            logger.warning(f"Could not read bucket {bucket} for actor {actor_id}: {e}")
            return None
        if not store.loaded:
            logger.warning(f"Could not read bucket {bucket} for actor {actor_id}")
            return None
        return dict(rows or {})

    def _revoke_chain(
        self,
        actor_id: str,
        chain_id: str,
        *,
        anchor: tuple[str, str] | None = None,
    ) -> int:
        """Revoke every access and refresh token in one refresh-token chain.

        The actor's two token buckets are read once to find the chain's token
        names (for the global index rows and the provider-token rows), then
        the rows are deleted with the backend's ``delete_by_chain``.

        ``anchor`` is the ``(bucket, name)`` of the row the caller just loaded
        (the replayed or revoked token). It is deleted last, so a DynamoDB
        fault part-way through its row-by-row delete leaves it in place and
        the next presentation of it retries the revocation. And it tells the
        two reasons a delete can remove nothing apart: when the anchor is gone
        too, a concurrent revocation of the same chain already did the work
        and this is not a fault; when it is still there, the delete failed
        (a delete that silently did nothing) and
        :class:`TokenStoreUnavailable` is raised rather than
        report a revocation that did not happen. Without an anchor, 0 is
        always a fault. A snapshot that could not be read only skips the
        index and provider-row cleanup.

        Before the first read a chain-revoked marker is written
        (``mcp_revoked_chains``, 300 s TTL); a rotation of the chain whose
        consume preceded the sweep reads it after minting and deletes what
        it minted. A marker that cannot be written raises
        :class:`TokenStoreUnavailable` and nothing is swept.

        This process's cached tokens and wrapper for the actor are evicted
        whatever the outcome, fault included. Eviction is **per-process**:
        another worker or container keeps serving a deleted access token from
        its own MCP cache for up to its cache TTL (300 s). See
        ``thoughts/todo/mcp-cache-lifecycle-and-revocation.md``.

        Returns:
            Number of token rows deleted from the actor's buckets.
        """
        from .. import attribute
        from ..mcp.invalidation import evict_caches_for_actor

        try:
            # Before the sweep's first read: a rotation of this chain whose
            # consume already landed mints after the sweep, and reads this
            # marker to delete what it minted. No marker, no sweep.
            try:
                mark_chain_revoked(
                    self.config, actor_id, self.revoked_chains_bucket, chain_id
                )
            except StoreFault as e:
                logger.error(f"Revoking token chain for actor {actor_id} failed: {e}")
                raise TokenStoreUnavailable(
                    f"Could not revoke token chain for actor {actor_id}"
                ) from e
            # A bucket that cannot be read (either backend's fault shape)
            # yields no names: the chain's actor rows are still deleted below,
            # and the index rows it could not enumerate are cleaned by the
            # lookups that find them stale, or expire.
            access_names: list[str] = []
            provider_keys: list[str] = []
            access_rows = self._snapshot_bucket(actor_id, self.tokens_bucket) or {}
            for name, attr in access_rows.items():
                data = (attr or {}).get("data")
                if isinstance(data, dict) and data.get("chain_id") == chain_id:
                    access_names.append(name)
                    if data.get("google_token_key"):
                        provider_keys.append(data["google_token_key"])
            refresh_names: list[str] = []
            refresh_rows = (
                self._snapshot_bucket(actor_id, self.refresh_tokens_bucket) or {}
            )
            for name, attr in refresh_rows.items():
                data = (attr or {}).get("data")
                if isinstance(data, dict) and data.get("chain_id") == chain_id:
                    refresh_names.append(name)

            try:
                revoked = revoke_chain_confirmed(
                    self.config,
                    actor_id,
                    [self.tokens_bucket, self.refresh_tokens_bucket],
                    chain_id,
                    anchor=anchor,
                )
            except StoreFault as e:
                logger.error(f"Revoking token chain for actor {actor_id} failed: {e}")
                raise TokenStoreUnavailable(
                    f"Could not revoke token chain for actor {actor_id}"
                ) from e
            if not revoked:
                if anchor:
                    # The helper found the anchor gone: a concurrent
                    # revocation of the same chain already did the work.
                    logger.info(f"Token chain for actor {actor_id} was already revoked")
                    return 0
                # Without an anchor a zero cannot be told from a failed delete.
                logger.error(
                    f"Revoking token chain for actor {actor_id} deleted nothing; "
                    f"treating it as a store fault"
                )
                raise TokenStoreUnavailable(
                    f"Token chain revocation for actor {actor_id} deleted nothing"
                )

            access_index = attribute.Attributes(
                actor_id=OAUTH2_SYSTEM_ACTOR,
                bucket=ACCESS_TOKEN_INDEX_BUCKET,
                config=self.config,
            )
            for name in access_names:
                access_index.delete_attr(name=name)
            refresh_index = attribute.Attributes(
                actor_id=OAUTH2_SYSTEM_ACTOR,
                bucket=REFRESH_TOKEN_INDEX_BUCKET,
                config=self.config,
            )
            for name in refresh_names:
                refresh_index.delete_attr(name=name)
            for key in provider_keys:
                self._remove_google_token_data(actor_id, key)
            return revoked
        finally:
            # Pops every cached token of the actor too.
            evict_caches_for_actor(actor_id)

    def _create_access_token(
        self,
        actor_id: str,
        client_id: str,
        provider_token_data: dict[str, Any],
        chain_id: str | None = None,
    ) -> dict[str, Any]:
        """Create an ActingWeb access token."""
        token_id = secrets.token_hex(16)
        token = f"{self.token_prefix}{secrets.token_urlsafe(32)}"

        # Store provider token data in private attributes
        google_token_key = f"google_token_access_{token_id}"
        self._store_google_token_data(actor_id, google_token_key, provider_token_data)

        token_data = {
            "token_id": token_id,
            "token": token,
            "actor_id": actor_id,
            "client_id": client_id,
            "created_at": int(time.time()),
            "expires_at": int(time.time()) + self.default_expires_in,
            "expires_in": self.default_expires_in,
            "scope": "mcp",
            "google_token_key": google_token_key,  # Reference to stored Google data
        }
        if chain_id:
            token_data["chain_id"] = chain_id

        self._store_access_token(actor_id, token, token_data)
        return token_data

    def _create_access_token_from_refresh(
        self, actor_id: str, client_id: str, chain_id: str | None = None
    ) -> dict[str, Any]:
        """Create an ActingWeb access token from refresh token (no Google token data needed)."""
        token_id = secrets.token_hex(16)
        token = f"{self.token_prefix}{secrets.token_urlsafe(32)}"

        token_data = {
            "token_id": token_id,
            "token": token,
            "actor_id": actor_id,
            "client_id": client_id,
            "created_at": int(time.time()),
            "expires_at": int(time.time()) + self.default_expires_in,
            "expires_in": self.default_expires_in,
            "scope": "mcp",
            # No Google token data needed for refresh flow
        }
        if chain_id:
            token_data["chain_id"] = chain_id

        self._store_access_token(actor_id, token, token_data)
        return token_data

    def _create_refresh_token(
        self,
        actor_id: str,
        client_id: str,
        access_token: str,
        *,
        access_token_id: str | None = None,
        chain_id: str | None = None,
        google_token_key: str | None = None,
        session_generation: Any = None,
    ) -> dict[str, Any]:
        """Create an ActingWeb refresh token.

        The record carries the access token **string** it was issued with,
        so rotation and revocation delete that token directly, and the
        provider-token row the access token owns (``google_token_key``,
        ``None`` for refresh-minted tokens).
        """
        token = f"rt_{secrets.token_urlsafe(32)}"

        refresh_data: dict[str, Any] = {
            "token": token,
            "actor_id": actor_id,
            "client_id": client_id,
            "access_token": access_token,
            # Written for one release so a pre-3.15 process in a rolling
            # deploy still finds the field; this version never reads it.
            "access_token_id": access_token_id,
            "chain_id": chain_id or self._new_chain_id(),
            "google_token_key": google_token_key,
            "used": False,
            "created_at": int(time.time()),
            "expires_at": int(time.time()) + self.refresh_token_expires_in,
        }
        if session_generation is not None:
            # R3: the chain keeps the generation its first credential was
            # issued under.
            refresh_data["session_generation"] = session_generation

        self._store_refresh_token(actor_id, token, refresh_data)
        return refresh_data

    def _generation_still_matches(
        self,
        actor_id: str,
        stamped: Any,
        access_token: dict[str, Any],
        refresh_token: dict[str, Any] | None,
    ) -> bool:
        """R3, after a grant wrote its tokens: whether the credential it
        minted from was issued under the actor's current session generation.
        On a mismatch the tokens just written are revoked and the grant
        fails (``invalid_grant``); when the generation cannot be read they are
        revoked and ``TokenStoreUnavailable`` is raised (503)."""
        from .. import session_generation

        removals = self._minted_removals(actor_id, access_token, refresh_token)
        try:
            return session_generation.guard(actor_id, self.config, stamped, removals)
        except DbError as e:
            raise TokenStoreUnavailable("session generation read") from e

    def _minted_removals(
        self,
        actor_id: str,
        access_token: dict[str, Any],
        refresh_token: dict[str, Any] | None,
    ) -> list[Callable[[], None]]:
        """Point removals of the tokens a grant just wrote (rows and their
        index entries); never a chain sweep."""

        def revoke_access() -> None:
            self._remove_access_token(
                access_token["token"],
                actor_id=actor_id,
                google_token_key=access_token.get("google_token_key"),
            )

        removals: list[Callable[[], None]] = [revoke_access]
        if refresh_token is not None:
            refresh_value = refresh_token["token"]
            removals.append(lambda: self._remove_refresh_token(refresh_value))
        return removals

    def _remove_minted(
        self,
        actor_id: str,
        access_token: dict[str, Any],
        refresh_token: dict[str, Any] | None,
    ) -> None:
        """Run :meth:`_minted_removals`, each on its own; a failure is logged
        (the row is undelivered and its storage TTL reaps it)."""
        for removal in self._minted_removals(actor_id, access_token, refresh_token):
            try:
                removal()
            except Exception as e:  # folds DbError: undelivered row, TTL-reaped
                logger.error(
                    f"Could not delete a token minted for actor {actor_id} by a "
                    f"refused grant: {e}"
                )

    def _store_auth_code(
        self, actor_id: str, code: str, auth_data: dict[str, Any]
    ) -> None:
        """Store authorization code in private attributes."""
        try:
            from .. import attribute
            from ..constants import INDEX_TTL_BUFFER, MCP_AUTH_CODE_TTL

            # Store auth code in private attributes bucket
            auth_bucket = attribute.Attributes(
                actor_id=actor_id, bucket=self.auth_codes_bucket, config=self.config
            )
            # Auth codes expire in 10 minutes
            auth_bucket.set_attr(
                name=code, data=auth_data, ttl_seconds=MCP_AUTH_CODE_TTL
            )

            # Also store in global index for efficient lookup
            index_bucket = attribute.Attributes(
                actor_id=OAUTH2_SYSTEM_ACTOR,
                bucket=AUTH_CODE_INDEX_BUCKET,
                config=self.config,
            )
            # Index entry gets slightly longer TTL
            index_bucket.set_attr(
                name=code,
                data=actor_id,
                ttl_seconds=MCP_AUTH_CODE_TTL + INDEX_TTL_BUFFER,
            )

            logger.info(f"Stored auth code for actor {actor_id}")

        except Exception as e:
            logger.error(f"Error storing auth code for actor {actor_id}: {e}")
            import traceback

            logger.error(f"Full traceback: {traceback.format_exc()}")
            raise

    def _load_auth_code(self, code: str) -> dict[str, Any] | None:
        """Load authorization code data."""
        # Search through actors for the code
        # This is a simplified implementation - in production you'd want indexing
        return self._search_auth_code_in_actors(code)

    def _search_auth_code_in_actors(self, code: str) -> dict[str, Any] | None:
        """Search for auth code across actors.

        Raises:
            TokenStoreUnavailable: the store could not be read. A fault must
                not read as "no such code": the exchange answers a retryable
                error and the code stays exchangeable, and the expired-token
                sweep must not delete a live code's rows.
        """
        return self._search_indexed_token(
            code, AUTH_CODE_INDEX_BUCKET, self.auth_codes_bucket, "Auth code"
        )

    def _remove_auth_code(self, code: str) -> None:
        """Remove authorization code."""
        try:
            # First find which actor has this code
            from .. import attribute

            index_bucket = attribute.Attributes(
                actor_id=OAUTH2_SYSTEM_ACTOR,
                bucket=AUTH_CODE_INDEX_BUCKET,
                config=self.config,
            )

            found_actor_data = index_bucket.get_attr(name=code)
            if found_actor_data and "data" in found_actor_data:
                found_actor_id = found_actor_data["data"]
                # Remove from private attributes
                auth_bucket = attribute.Attributes(
                    actor_id=found_actor_id,
                    bucket=self.auth_codes_bucket,
                    config=self.config,
                )
                auth_bucket.delete_attr(name=code)
                logger.debug(
                    f"Removed auth code {_mask_token(code)} from actor {found_actor_id}"
                )

            # Remove from global index
            index_bucket.delete_attr(name=code)
            logger.debug(f"Removed auth code {_mask_token(code)} from global index")

        except Exception as e:  # folds DbError: cleanup; TTL reaps the code
            logger.error(f"Error removing auth code {_mask_token(code)}: {e}")

    def _remove_auth_code_confirmed(
        self, actor_id: str, code: str, auth_data: dict[str, Any]
    ) -> bool:
        """Remove one of ``actor_id``'s authorization codes, confirmed: its
        provider-token row and its index row, then the code row itself, last,
        so that a removal stopped half-way leaves the code row for the
        retry's snapshot to find. True only when all three are gone (rc2;
        the disconnect sweep). Unlike :meth:`_remove_auth_code`, a fault is
        reported, never swallowed."""
        provider_key = auth_data.get("google_token_key")
        if provider_key and not delete_confirmed(
            self.config, actor_id, self.google_tokens_bucket, provider_key
        ):
            return False
        if not delete_confirmed(
            self.config, OAUTH2_SYSTEM_ACTOR, AUTH_CODE_INDEX_BUCKET, code
        ):
            return False
        return delete_confirmed(self.config, actor_id, self.auth_codes_bucket, code)

    def _consumed_code_still_there(self, actor_id: str, code: str) -> bool:
        """After an exchange minted its tokens: whether its consumed code row
        is still stored (rc2). A disconnect's sweep removes it; then the
        tokens just minted must not be answered. Raises
        :class:`TokenStoreUnavailable` when the row cannot be read."""
        from ..db import get_attribute

        try:
            row = get_attribute(self.config).get_attr_strict(
                actor_id=actor_id, bucket=self.auth_codes_bucket, name=code
            )
        except Exception as e:  # folds DbError: fail closed, the caller revokes
            raise TokenStoreUnavailable("authorization code re-read") from e
        return row is not None

    def _store_google_token_data(
        self, actor_id: str, token_key: str, google_token_data: dict[str, Any]
    ) -> None:
        """Store Google OAuth2 token data in private attributes."""
        try:
            from .. import attribute
            from ..constants import MCP_ACCESS_TOKEN_TTL

            # Store Google token data in private attributes bucket
            google_bucket = attribute.Attributes(
                actor_id=actor_id, bucket=self.google_tokens_bucket, config=self.config
            )
            # Google token data is tied to access token lifetime
            google_bucket.set_attr(
                name=token_key, data=google_token_data, ttl_seconds=MCP_ACCESS_TOKEN_TTL
            )
            logger.debug(
                f"Stored Google token data for actor {actor_id} with key {_mask_token(token_key)}"
            )

        except Exception as e:
            logger.error(f"Error storing Google token data for actor {actor_id}: {e}")
            raise

    def _load_google_token_data(
        self, actor_id: str, token_key: str
    ) -> dict[str, Any] | None:
        """Load Google OAuth2 token data from private attributes.

        Raises:
            TokenStoreUnavailable: the row could not be read; absence and a
                fault are not the same answer.
        """
        token_data = self._strict_read(actor_id, self.google_tokens_bucket, token_key)
        if token_data is None:
            logger.warning(
                f"Google token data not found for key {_mask_token(token_key)}"
            )
            return None
        return token_data if isinstance(token_data, dict) else None

    def _remove_google_token_data(self, actor_id: str, token_key: str) -> None:
        """Remove Google OAuth2 token data from private attributes."""
        try:
            from .. import attribute

            # Remove Google token data from private attributes bucket
            google_bucket = attribute.Attributes(
                actor_id=actor_id, bucket=self.google_tokens_bucket, config=self.config
            )
            google_bucket.delete_attr(name=token_key)
            logger.debug(
                f"Removed Google token data for actor {actor_id} with key {_mask_token(token_key)}"
            )
        except Exception as e:  # folds DbError: cleanup of a TTL'd provider-token row
            logger.error(
                f"Error removing Google token data for actor {actor_id}, key {_mask_token(token_key)}: {e}"
            )

    def _store_access_token(
        self, actor_id: str, token: str, token_data: dict[str, Any]
    ) -> None:
        """Store access token in private attributes."""
        try:
            from .. import attribute
            from ..constants import INDEX_TTL_BUFFER, MCP_ACCESS_TOKEN_TTL

            # Store access token in private attributes bucket
            tokens_bucket = attribute.Attributes(
                actor_id=actor_id, bucket=self.tokens_bucket, config=self.config
            )
            # Access tokens expire in 1 hour
            tokens_bucket.set_attr(
                name=token, data=token_data, ttl_seconds=MCP_ACCESS_TOKEN_TTL
            )

            # Also store in global index for efficient lookup
            index_bucket = attribute.Attributes(
                actor_id=OAUTH2_SYSTEM_ACTOR,
                bucket=ACCESS_TOKEN_INDEX_BUCKET,
                config=self.config,
            )
            # Index entry gets slightly longer TTL
            index_bucket.set_attr(
                name=token,
                data=actor_id,
                ttl_seconds=MCP_ACCESS_TOKEN_TTL + INDEX_TTL_BUFFER,
            )

            logger.info(f"Stored access token for actor {actor_id}")

        except Exception as e:
            logger.error(f"Error storing access token for actor {actor_id}: {e}")
            raise

    def _load_access_token(self, token: str) -> dict[str, Any] | None:
        """Load access token data."""
        # Search through actors for the token
        return self._search_token_in_actors(token)

    def _strict_read(self, actor_id: str, bucket: str, name: str) -> Any:
        """Point-read one row, telling absence from a backend fault.

        Returns the stored ``data``, or None when the row is absent or
        expired. Raises :class:`TokenStoreUnavailable` when the backend
        could not be read: ``Attributes.get_attr`` would answer None for
        that too, which reads as "no such token".
        """
        from ..db import get_attribute

        try:
            row = get_attribute(self.config).get_attr_strict(
                actor_id=actor_id, bucket=bucket, name=name
            )
        except Exception as e:
            raise TokenStoreUnavailable(
                f"Could not read {bucket} for actor {actor_id}"
            ) from e
        if not row or "data" not in row:
            return None
        return row["data"]

    def _search_indexed_token(
        self, token: str, index_bucket_name: str, bucket: str, kind: str
    ) -> dict[str, Any] | None:
        """Resolve a token through its global index to the actor's row.

        None means the token does not exist (absent, stale index row,
        malformed). A store fault raises :class:`TokenStoreUnavailable`.
        """
        found_actor_id = self._strict_read(
            OAUTH2_SYSTEM_ACTOR, index_bucket_name, token
        )
        if not found_actor_id:
            logger.debug(f"{kind} {_mask_token(token)} not found in global index")
            return None

        token_data = self._strict_read(str(found_actor_id), bucket, token)
        if token_data is None:
            logger.warning(
                f"{kind} {_mask_token(token)} found in index but not in actor "
                f"{found_actor_id}"
            )
            # Clean up the stale index entry
            try:
                from .. import attribute

                attribute.Attributes(
                    actor_id=OAUTH2_SYSTEM_ACTOR,
                    bucket=index_bucket_name,
                    config=self.config,
                ).delete_attr(name=token)
            except Exception as e:  # folds DbError: stale index cleanup; the read already answered absent
                logger.debug(f"Could not remove stale index row: {e}")
            return None

        if not isinstance(token_data, dict):
            logger.warning(
                f"Invalid {kind.lower()} data format for {_mask_token(token)}"
            )
            return None
        logger.debug(
            f"Found {kind.lower()} {_mask_token(token)} in actor {found_actor_id}"
        )
        return token_data

    def _search_token_in_actors(self, token: str) -> dict[str, Any] | None:
        """Search for an access token across actors.

        Raises:
            TokenStoreUnavailable: the token store could not be read.
        """
        return self._search_indexed_token(
            token, ACCESS_TOKEN_INDEX_BUCKET, self.tokens_bucket, "Access token"
        )

    def _search_refresh_token_in_actors(self, token: str) -> dict[str, Any] | None:
        """Search for a refresh token across actors.

        Raises:
            TokenStoreUnavailable: the token store could not be read.
        """
        return self._search_indexed_token(
            token,
            REFRESH_TOKEN_INDEX_BUCKET,
            self.refresh_tokens_bucket,
            "Refresh token",
        )

    def _remove_access_token(
        self,
        token: str,
        *,
        actor_id: str | None = None,
        google_token_key: str | None = None,
    ) -> bool:
        """Remove access token.

        With ``actor_id`` the owner is known (rotation, revocation from a
        refresh record): the row, its index row and, when
        ``google_token_key`` is given, its provider-token row are deleted
        directly without re-loading the token, and the actor row's delete is
        confirmed (:func:`actingweb.single_use.delete_confirmed`). Without it,
        the token is looked up through the global index first.

        The index row goes first, unconditionally: every lookup resolves a
        token through it, so once it is gone the token is unusable on every
        worker, whatever happens to the rows below. The actor row's delete
        is then confirmed; when it is not, the token is already dead and the
        leftover row is cleanup (reaped by TTL or the PostgreSQL purge), but
        the caller is told so it can report the fault.

        Returns:
            With ``actor_id``: whether the actor row is confirmed gone (an
            unconfirmed delete is logged at ERROR). Without it: False only
            when the removal raised.
        """
        if actor_id:
            from .. import attribute
            from ..single_use import delete_confirmed

            attribute.Attributes(
                actor_id=OAUTH2_SYSTEM_ACTOR,
                bucket=ACCESS_TOKEN_INDEX_BUCKET,
                config=self.config,
            ).delete_attr(name=token)
            if google_token_key:
                self._remove_google_token_data(actor_id, google_token_key)
            gone = delete_confirmed(self.config, actor_id, self.tokens_bucket, token)
            if not gone:
                logger.error(
                    f"Could not confirm removal of access token "
                    f"{_mask_token(token)} for actor {actor_id}; its index row is "
                    f"gone, so it no longer validates"
                )
                return False
            logger.debug(
                f"Removed access token {_mask_token(token)} from actor {actor_id}"
            )
            return True
        try:
            from .. import attribute
            from ..single_use import delete_confirmed

            # One read of the index names the owner. The index row then goes
            # first, as in the branch above, so the token is unusable
            # everywhere whatever happens to the rows below.
            found_actor_id = self._strict_read(
                OAUTH2_SYSTEM_ACTOR, ACCESS_TOKEN_INDEX_BUCKET, token
            )
            token_data = (
                self._strict_read(str(found_actor_id), self.tokens_bucket, token)
                if found_actor_id
                else None
            )
            attribute.Attributes(
                actor_id=OAUTH2_SYSTEM_ACTOR,
                bucket=ACCESS_TOKEN_INDEX_BUCKET,
                config=self.config,
            ).delete_attr(name=token)
            logger.debug(f"Removed access token {_mask_token(token)} from global index")
            if not found_actor_id:
                return True

            # An access row that is already past its storage TTL reads as
            # None here, so its provider-token row cannot be named. That row
            # was written first with the same TTL (``_store_google_token_data``,
            # ``MCP_ACCESS_TOKEN_TTL``), so it is past its own TTL too and the
            # native TTL (DynamoDB) or ``cleanup_expired_tokens``'
            # ``delete_expired`` (PostgreSQL) reaps it.
            if isinstance(token_data, dict) and token_data.get("google_token_key"):
                self._remove_google_token_data(
                    str(found_actor_id), token_data["google_token_key"]
                )
            gone = delete_confirmed(
                self.config, str(found_actor_id), self.tokens_bucket, token
            )
            if not gone:
                logger.error(
                    f"Could not confirm removal of access token "
                    f"{_mask_token(token)} for actor {found_actor_id}; its index "
                    f"row is gone, so it no longer validates"
                )
                return False
            logger.debug(
                f"Removed access token {_mask_token(token)} from actor {found_actor_id}"
            )
            return True

        except Exception as e:  # folds DbError: False is reported as TokenStoreUnavailable by revoke_token
            logger.error(f"Error removing access token {_mask_token(token)}: {e}")
            return False

    def _store_refresh_token(
        self, actor_id: str, token: str, refresh_data: dict[str, Any]
    ) -> None:
        """Store refresh token in private attributes."""
        try:
            from .. import attribute
            from ..constants import INDEX_TTL_BUFFER, MCP_REFRESH_TOKEN_TTL

            # Store refresh token in private attributes bucket
            refresh_bucket = attribute.Attributes(
                actor_id=actor_id, bucket=self.refresh_tokens_bucket, config=self.config
            )
            # Refresh tokens expire in 30 days
            refresh_bucket.set_attr(
                name=token, data=refresh_data, ttl_seconds=MCP_REFRESH_TOKEN_TTL
            )

            # Also store in global index for efficient lookup
            index_bucket = attribute.Attributes(
                actor_id=OAUTH2_SYSTEM_ACTOR,
                bucket=REFRESH_TOKEN_INDEX_BUCKET,
                config=self.config,
            )
            # Index entry gets slightly longer TTL
            index_bucket.set_attr(
                name=token,
                data=actor_id,
                ttl_seconds=MCP_REFRESH_TOKEN_TTL + INDEX_TTL_BUFFER,
            )

            logger.info(f"Stored refresh token for actor {actor_id}")

        except Exception as e:
            logger.error(f"Error storing refresh token for actor {actor_id}: {e}")
            raise

    def _load_refresh_token(self, token: str) -> dict[str, Any] | None:
        """Load refresh token data."""
        # Search through actors for the token
        return self._search_refresh_token_in_actors(token)

    def _remove_refresh_token_row(self, actor_id: str, token: str) -> bool:
        """Remove a refresh token whose owner is known, confirming the delete.

        The index row goes first, unconditionally, so the token cannot be
        presented again anywhere (see :meth:`_remove_access_token`). Returns
        whether the actor row is confirmed gone; when not, the leftover row
        is cleanup and the caller reports the fault.
        """
        from .. import attribute
        from ..single_use import delete_confirmed

        attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=REFRESH_TOKEN_INDEX_BUCKET,
            config=self.config,
        ).delete_attr(name=token)
        gone = delete_confirmed(
            self.config, actor_id, self.refresh_tokens_bucket, token
        )
        if not gone:
            logger.error(
                f"Could not confirm removal of refresh token "
                f"{_mask_token(token)} for actor {actor_id}; its index row is "
                f"gone, so it no longer rotates"
            )
        return gone

    def _remove_refresh_token(self, token: str) -> None:
        """Remove refresh token."""
        try:
            # First find which actor has this token
            from .. import attribute

            index_bucket = attribute.Attributes(
                actor_id=OAUTH2_SYSTEM_ACTOR,
                bucket=REFRESH_TOKEN_INDEX_BUCKET,
                config=self.config,
            )

            found_actor_data = index_bucket.get_attr(name=token)
            if found_actor_data and "data" in found_actor_data:
                found_actor_id = found_actor_data["data"]
                # Remove from private attributes
                refresh_bucket = attribute.Attributes(
                    actor_id=found_actor_id,
                    bucket=self.refresh_tokens_bucket,
                    config=self.config,
                )
                refresh_bucket.delete_attr(name=token)
                logger.debug(
                    f"Removed refresh token {_mask_token(token)} from actor {found_actor_id}"
                )

            # Remove from global index
            index_bucket.delete_attr(name=token)
            logger.debug(
                f"Removed refresh token {_mask_token(token)} from global index"
            )

        except DbError:
            raise
        except Exception as e:
            logger.error(f"Error removing refresh token {_mask_token(token)}: {e}")

    def _validate_pkce(
        self, code_verifier: str, code_challenge: str, code_challenge_method: str
    ) -> bool:
        """
        Validate PKCE code_verifier against stored code_challenge.

        Args:
            code_verifier: The code verifier provided in token request
            code_challenge: The code challenge stored from authorization request
            code_challenge_method: The method used for the challenge (plain or S256)

        Returns:
            True if valid, False otherwise
        """
        try:
            # Basic format validation
            if not code_verifier or len(code_verifier) < 43 or len(code_verifier) > 128:
                logger.warning(
                    f"Invalid PKCE code_verifier length: {len(code_verifier) if code_verifier else 0}"
                )
                return False

            if not code_challenge or len(code_challenge) < 43:
                logger.warning(
                    f"Invalid PKCE code_challenge length: {len(code_challenge) if code_challenge else 0}"
                )
                return False

            # Validate based on method
            if code_challenge_method == "plain":
                return secret_equals(code_verifier, code_challenge)
            elif code_challenge_method == "S256":
                # Create SHA256 hash of code_verifier and base64url encode it
                digest = hashlib.sha256(code_verifier.encode("utf-8")).digest()
                expected_challenge = (
                    base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
                )
                return secret_digest_equals(expected_challenge, code_challenge)
            else:
                logger.warning(
                    f"Unsupported PKCE challenge method: {code_challenge_method}"
                )
                return False
        except Exception as e:  # folds DbError: no DB access
            logger.error(f"Error validating PKCE: {e}")
            return False

    def create_access_token(
        self,
        actor_id: str,
        client_id: str,
        scope: str = "mcp",
        trust_type: str = "mcp_client",
        grant_type: str = "client_credentials",
        *,
        client_generation: Any = None,
    ) -> dict[str, Any] | None:
        """
        Create an access token for client credentials flow.

        ``client_generation``: the session generation the client registration
        was stamped with (R3); a client registered before the actor was
        adopted in place mints nothing.

        Args:
            actor_id: The actor this token is for
            client_id: The client requesting the token
            scope: The requested scope
            trust_type: The trust relationship type
            grant_type: The grant type (client_credentials)

        Returns:
            Token response dictionary or None if failed
        """
        try:
            token_id = secrets.token_hex(16)
            token = f"{self.token_prefix}{secrets.token_urlsafe(32)}"
            current_time = int(time.time())

            token_data = {
                "token_id": token_id,
                "token": token,
                "actor_id": actor_id,
                "client_id": client_id,
                "scope": scope,
                "trust_type": trust_type,
                "grant_type": grant_type,
                "created_at": current_time,
                "expires_at": current_time + self.default_expires_in,
            }

            # Store token in actor's private attributes
            self._store_access_token(actor_id, token, token_data)
            if not self._generation_still_matches(
                actor_id, client_generation, token_data, None
            ):
                return None

            # Return standard OAuth2 token response
            response = {
                "access_token": token,
                "token_type": "Bearer",
                "expires_in": self.default_expires_in,
                "scope": scope,
            }

            logger.info(
                f"Created access token for client credentials flow: {client_id} -> {actor_id}"
            )
            return response

        except (DbError, TokenStoreUnavailable):
            raise
        except Exception as e:
            logger.error(f"Error creating access token for client credentials: {e}")
            return None

    def revoke_client_tokens(self, actor_id: str, client_id: str) -> int:
        """
        Revoke all tokens (access and refresh) associated with a specific client,
        and remove its unexchanged authorization codes (4.0.0rc2).

        This ensures that when a client is deleted, all its tokens are immediately
        invalidated and cannot be used for further access, and no code issued
        before the disconnect can be exchanged after it.

        Args:
            actor_id: The actor the client belongs to
            client_id: The client identifier whose tokens should be revoked

        Returns:
            Number of tokens confirmed revoked (access + refresh tokens)

        Raises:
            TokenStoreUnavailable: one of the two token buckets or the
                authorization-code bucket could not be read, or a delete
                (of a token, or of a code's provider-token, index or code
                row) could not be confirmed, so some of the client's tokens
                or codes may be left. Whatever could be revoked is revoked
                first.
        """
        return self._revoke_matching_tokens(actor_id, client_id)

    def revoke_actor_tokens(self, actor_id: str) -> int:
        """Revoke every MCP access and refresh token and every authorization
        code of an actor, whatever client.

        Same removal helpers as :meth:`revoke_client_tokens` without the client
        filter, so the system actor's index rows and the provider-token rows go
        with the tokens. Used when an unvouched actor is adopted.

        Returns:
            Number of tokens confirmed revoked.

        Raises:
            TokenStoreUnavailable: as :meth:`revoke_client_tokens`.
        """
        return self._revoke_matching_tokens(actor_id, None)

    def _revoke_matching_tokens(self, actor_id: str, client_id: str | None) -> int:
        """Revoke an actor's access and refresh tokens and remove its
        authorization codes; one client's, or all.

        Raises :class:`TokenStoreUnavailable` as :meth:`revoke_client_tokens`
        documents. Whatever could be revoked is revoked first.
        """
        scope = f"for client {client_id}" if client_id else "for the actor"
        revoked_count = 0
        unreadable: list[str] = []
        unconfirmed = 0

        from ..mcp.invalidation import evict_caches_for_actor, evict_caches_for_token

        def remove_access(name: str, data: dict[str, Any]) -> bool:
            try:
                return self._remove_access_token(
                    name,
                    actor_id=actor_id,
                    google_token_key=data.get("google_token_key"),
                )
            finally:
                # Evict whatever the delete did, raise included: a token of a
                # deleted client must not keep authenticating from this
                # process's cache (per process; see revoke_token). Only the
                # token's entry here; the actor's other entries go once,
                # below.
                evict_caches_for_token(name, actor_wide=False)

        def remove_refresh(name: str, _data: dict[str, Any]) -> bool:
            return self._remove_refresh_token_row(actor_id, name)

        # A refresh whose consume landed before this sweep mints after it.
        # Each chain the sweep reaches is marked revoked before its first
        # token goes, so that rotation reads the marker and deletes what it
        # minted (as _revoke_chain does). A chain whose marker cannot be
        # written keeps its tokens, counted unconfirmed, for the retry.
        marked: set[str] = set()
        unmarkable: set[str] = set()

        def chain_marked(token_data: dict[str, Any]) -> bool:
            chain_id = token_data.get("chain_id")
            if not chain_id or chain_id in marked:
                return True
            if chain_id in unmarkable:
                return False
            try:
                mark_chain_revoked(
                    self.config, actor_id, self.revoked_chains_bucket, chain_id
                )
            except StoreFault as e:
                logger.error(
                    f"Could not mark a token chain revoked for actor {actor_id} "
                    f"{scope}: {e}"
                )
                unmarkable.add(chain_id)
                return False
            marked.add(chain_id)
            return True

        # The client's authorization codes go first, before the token
        # snapshots (rc2): an exchange that consumed its code before this
        # point either wrote its tokens before the snapshots below (which
        # revoke them) or finds its code gone when it checks after minting
        # (exchange_authorization_code). Removed and confirmed row by row:
        # an unconfirmed code fails the call, so the trust row stays for the
        # retry, as for a token.
        swept_codes = 0
        unconfirmed_codes = 0
        codes = self._snapshot_bucket(actor_id, self.auth_codes_bucket)
        if codes is None:
            unreadable.append(self.auth_codes_bucket)
        else:
            for code_name, code_attr in codes.items():
                code_data = (code_attr or {}).get("data")
                if not isinstance(code_data, dict):
                    continue
                if client_id is not None and code_data.get("client_id") != client_id:
                    continue
                if self._remove_auth_code_confirmed(actor_id, code_name, code_data):
                    swept_codes += 1
                else:
                    logger.error(
                        f"Could not confirm the removal of authorization code "
                        f"{_mask_token(code_name)} {scope}"
                    )
                    unconfirmed_codes += 1
            if swept_codes:
                logger.info(
                    f"Removed {swept_codes} authorization code(s) {scope} in "
                    f"actor {actor_id}"
                )

        # First pass: mark every chain the client has rows in, before the
        # snapshot the deletes below act on (a used refresh row is kept for
        # the reuse window, so a rotation in flight shows its chain here).
        # A rotation that read no marker minted before it was written, so
        # the second snapshot sees what it minted.
        fence_unread: list[str] = []
        for bucket in (self.tokens_bucket, self.refresh_tokens_bucket):
            first = self._snapshot_bucket(actor_id, bucket)
            if first is None:
                # The fence is weaker for this bucket: chains are marked one
                # token at a time below. Counted, so the call still raises.
                fence_unread.append(bucket)
                continue
            for token_attr in first.values():
                token_data = (token_attr or {}).get("data")
                if isinstance(token_data, dict) and (
                    client_id is None or token_data.get("client_id") == client_id
                ):
                    chain_marked(token_data)

        for bucket, kind, remove in (
            (self.tokens_bucket, "access", remove_access),
            (self.refresh_tokens_bucket, "refresh", remove_refresh),
        ):
            rows = self._snapshot_bucket(actor_id, bucket)
            if rows is None:
                unreadable.append(bucket)
                continue
            for token_name, token_attr in rows.items():
                token_data = (token_attr or {}).get("data")
                if not isinstance(token_data, dict):
                    continue
                if client_id is not None and token_data.get("client_id") != client_id:
                    continue
                if not chain_marked(token_data):
                    unconfirmed += 1
                    continue
                # One token's failure is counted, never allowed to stop the
                # rest or to be swallowed.
                try:
                    removed = remove(token_name, token_data)
                except Exception as e:  # folds DbError: counted unconfirmed; TokenStoreUnavailable is raised after the rest
                    logger.error(
                        f"Error revoking {kind} token {_mask_token(token_name)} "
                        f"{scope}: {e}"
                    )
                    removed = False
                if not removed:
                    unconfirmed += 1
                    continue
                revoked_count += 1
                logger.debug(f"Revoked {kind} token {_mask_token(token_name)} {scope}")

        # Once per client, not once per token: it drops the actor's token and
        # trust entries, and its generation bump refuses any fill in flight.
        evict_caches_for_actor(actor_id)

        if revoked_count > 0:
            logger.info(f"Revoked {revoked_count} tokens {scope} in actor {actor_id}")
        else:
            logger.debug(f"No tokens found to revoke {scope}")

        unreadable.extend(b for b in fence_unread if b not in unreadable)
        if unreadable or unconfirmed or unconfirmed_codes:
            problems = [f"could not read {bucket}" for bucket in unreadable]
            if unconfirmed:
                problems.append(f"could not confirm {unconfirmed} delete(s)")
            if unconfirmed_codes:
                problems.append(
                    f"could not confirm the removal of {unconfirmed_codes} "
                    "authorization code(s)"
                )
            raise TokenStoreUnavailable(
                f"{'; '.join(problems)} for actor {actor_id}; "
                f"revoked {revoked_count} token(s) {scope}"
            )
        return revoked_count

    def _sweep_index(
        self,
        index_bucket: str,
        actor_bucket: str,
        counter: str,
        is_dead: Callable[[dict[str, Any]], bool],
        remove: Callable[[str, str, dict[str, Any]], bool],
        cleaned: dict[str, int],
    ) -> None:
        """Sweep one global index and the actor rows it points at.

        Every row is classified with a strict read, so a store fault can never
        pass for "the row is gone": a fault skips the row (counted under
        ``skipped``) and the sweep continues, and an index that cannot be read
        is skipped as a whole. A row that reads as absent has its actor row
        removed by name and then its index row: the strict read cannot tell
        "absent" from "past its storage TTL but not yet reaped", and the actor
        row of the latter would otherwise outlive its index row for good. That
        is safe because an actor row's TTL is never longer than its index
        row's (the index gets ``INDEX_TTL_BUFFER`` on top, and a consume only
        shortens the actor row), so a strict read that returns nothing never
        hides a live row.

        An access row already past its storage TTL reads as absent, so its
        provider-token row cannot be named here; that row shares the access
        row's TTL and is reaped with it (see ``_remove_access_token``).

        The actor row goes first and every delete is confirmed
        (``delete_confirmed``), the index row only after the actor row is
        confirmed gone. These rows are already dead, so nothing depends on
        the index-first order that revocation needs; what matters here is
        that a delete the store did not perform leaves the index row in
        place, is counted under ``skipped`` (never as removed), and is
        retried by the next run. A row whose payload is present but not a
        mapping is left alone and counted as skipped.
        """
        from .. import attribute
        from ..single_use import delete_confirmed

        index = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR, bucket=index_bucket, config=self.config
        )
        try:
            rows = index.get_bucket()
        except DbError as e:  # folds DbError: index counted skipped, retried
            logger.warning(f"Could not read index {index_bucket}: {e}")
            cleaned["skipped"] += 1
            return
        if not index.loaded:
            logger.warning(f"Could not read index {index_bucket}; skipping it")
            cleaned["skipped"] += 1
            return

        faults = 0

        def index_gone(name: str) -> bool:
            return delete_confirmed(
                self.config, OAUTH2_SYSTEM_ACTOR, index_bucket, name
            )

        for name, index_attr in list((rows or {}).items()):
            actor_id = (index_attr or {}).get("data")
            try:
                if not actor_id:
                    # Orphaned index entry
                    settled = index_gone(name)
                    counted = "index_entries"
                else:
                    data = self._strict_read(str(actor_id), actor_bucket, name)
                    if isinstance(data, dict):
                        if not is_dead(data):
                            continue
                        settled = remove(name, str(actor_id), data) and index_gone(name)
                        counted = counter
                    elif data is None:
                        # Absent or past its storage TTL: actor row by name,
                        # then the index row.
                        settled = delete_confirmed(
                            self.config, str(actor_id), actor_bucket, name
                        ) and index_gone(name)
                        counted = "index_entries"
                    else:
                        # Present but not a mapping: not ours to delete.
                        settled = False
                        counted = counter
                if settled:
                    cleaned[counted] += 1
                else:
                    faults += 1
                    cleaned["skipped"] += 1
            except Exception as e:  # folds DbError: counted skipped, retried next run
                faults += 1
                cleaned["skipped"] += 1
                logger.debug(
                    f"Sweep skipped {_mask_token(name)} in {index_bucket}: {e}"
                )
        if faults:
            logger.warning(
                f"Sweep of {index_bucket} skipped {faults} row(s) it could not "
                f"read or delete; the next run retries them"
            )

    def cleanup_expired_tokens(self) -> dict[str, int]:
        """
        Clean up expired MCP tokens and associated data.

        .. warning::
            **SCHEDULED LAMBDA ONLY** - Do NOT call from request handlers.

        This method iterates through all token indexes and removes expired
        entries. It should only be invoked by a scheduled cleanup Lambda
        triggered via EventBridge/CloudWatch Events.

        Calling this from the request path will:
        - Add significant latency to requests
        - Impact Lambda cold start time
        - Cause unpredictable performance

        Returns:
            Dictionary with counts of cleaned items by type:
            - access_tokens: Number of expired access tokens removed
            - refresh_tokens: Number of expired refresh tokens removed
            - auth_codes: Number of expired auth codes removed
            - index_entries: Number of orphaned index entries removed (an
              index row whose token is gone or past its storage TTL, together
              with any actor row still left for it)
            - skipped: Number of rows or indexes that could not be read or
              deleted (a store fault); they are left alone and the next run
              retries them, so a transient fault never deletes a live row
            - provider_tokens: Number of TTL-expired provider-token rows
              removed (always 0 on DynamoDB, where native TTL removes them)

        A consumed refresh token counts as expired once it is past
        ``MCP_REFRESH_TOKEN_REUSE_WINDOW``.
        """
        from ..constants import MCP_REFRESH_TOKEN_REUSE_WINDOW
        from ..db import get_attribute
        from ..single_use import delete_confirmed

        current_time = int(time.time())
        cleaned: dict[str, int] = {
            "access_tokens": 0,
            "refresh_tokens": 0,
            "auth_codes": 0,
            "index_entries": 0,
            "skipped": 0,
        }

        def refresh_is_dead(data: dict[str, Any]) -> bool:
            # Expired, or consumed and past the reuse window: a used refresh
            # token only exists for reuse detection.
            return current_time > data.get("expires_at", 0) or bool(
                data.get("used")
                and int(data.get("used_at") or 0) + MCP_REFRESH_TOKEN_REUSE_WINDOW
                < current_time
            )

        def access_remove(name: str, actor_id: str, data: dict[str, Any]) -> bool:
            key = data.get("google_token_key")
            if key:
                self._remove_google_token_data(actor_id, key)
            return delete_confirmed(self.config, actor_id, self.tokens_bucket, name)

        def refresh_remove(name: str, actor_id: str, _data: dict[str, Any]) -> bool:
            return delete_confirmed(
                self.config, actor_id, self.refresh_tokens_bucket, name
            )

        def code_remove(name: str, actor_id: str, _data: dict[str, Any]) -> bool:
            return delete_confirmed(self.config, actor_id, self.auth_codes_bucket, name)

        for index_bucket, actor_bucket, counter, is_dead, remove in (
            (
                ACCESS_TOKEN_INDEX_BUCKET,
                self.tokens_bucket,
                "access_tokens",
                lambda d: current_time > d.get("expires_at", 0),
                access_remove,
            ),
            (
                REFRESH_TOKEN_INDEX_BUCKET,
                self.refresh_tokens_bucket,
                "refresh_tokens",
                refresh_is_dead,
                refresh_remove,
            ),
            (
                AUTH_CODE_INDEX_BUCKET,
                self.auth_codes_bucket,
                "auth_codes",
                lambda d: current_time > d.get("expires_at", 0),
                code_remove,
            ),
        ):
            self._sweep_index(
                index_bucket, actor_bucket, counter, is_dead, remove, cleaned
            )

        # Provider-token rows have no index to walk; they are swept by their
        # storage TTL (a no-op on DynamoDB, where native TTL removes them).
        try:
            cleaned["provider_tokens"] = get_attribute(self.config).delete_expired(
                buckets=[self.google_tokens_bucket]
            )
        except Exception as e:  # folds DbError: sweep, retried next run
            logger.warning(f"Provider-token sweep failed: {e}")
            cleaned["provider_tokens"] = 0

        total = sum(cleaned.values())
        if total > 0:
            logger.info(f"Cleanup complete: {cleaned}")

        return cleaned

    def purge_expired_tokens(self) -> int:
        """Delete TTL-expired rows from every MCP token bucket.

        Covers the actor buckets (access tokens, refresh tokens, provider
        tokens, auth codes, chain-revoked markers) and the three global
        indexes. One set-based delete
        on PostgreSQL; on DynamoDB it returns 0 and native TTL on the
        attributes table does the work.

        Returns:
            Number of rows deleted.
        """
        from ..db import get_attribute

        try:
            return get_attribute(self.config).delete_expired(
                buckets=[
                    self.tokens_bucket,
                    self.refresh_tokens_bucket,
                    self.google_tokens_bucket,
                    self.auth_codes_bucket,
                    self.revoked_chains_bucket,
                    ACCESS_TOKEN_INDEX_BUCKET,
                    REFRESH_TOKEN_INDEX_BUCKET,
                    AUTH_CODE_INDEX_BUCKET,
                    self.pending_authorizations_bucket,
                ]
            )
        except Exception as e:  # folds DbError: purge, retried next interval
            logger.warning(f"MCP token purge failed: {e}")
            return 0

    def maybe_purge_expired_tokens(self) -> int:
        """Run :meth:`purge_expired_tokens` at most once per
        ``MCP_TOKEN_PURGE_INTERVAL`` per process.

        Called from the token endpoint, so consumed and expired token rows
        are reaped on PostgreSQL without a scheduled job. Lock-free: two
        threads racing past the throttle both run an idempotent delete.

        Returns:
            Number of rows deleted (0 when throttled or on DynamoDB).
        """
        from ..constants import MCP_TOKEN_PURGE_INTERVAL

        if not _mcp_purge_throttle.claim(MCP_TOKEN_PURGE_INTERVAL):
            return 0
        return self.purge_expired_tokens()


# When this process last ran the opportunistic MCP token purge.
_mcp_purge_throttle = PurgeThrottle()

# Global token manager
_token_manager: ActingWebTokenManager | None = None
# The config the manager was built from; a different one must rebuild it.
_token_manager_config: config_class.Config | None = None


def get_actingweb_token_manager(config: config_class.Config) -> ActingWebTokenManager:
    """Get or create the global ActingWeb token manager.

    Rebuilds when handed a different ``Config`` so one application's tokens
    are never read from or written to another application's store.
    """
    global _token_manager, _token_manager_config
    if _token_manager is None or _token_manager_config is not config:
        _token_manager = ActingWebTokenManager(config)
        _token_manager_config = config
    return _token_manager
