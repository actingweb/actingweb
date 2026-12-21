"""
MCP Client Registry for dynamic client registration and management.

This module handles registration of MCP clients (like ChatGPT) that need OAuth2
credentials to authenticate with ActingWeb. Client credentials are stored
per-actor but clients are not treated as actors themselves.
"""

import contextvars
import ipaddress
import logging
import re
import secrets
import time
from typing import Any
from urllib.parse import urlparse

from .. import attribute
from .. import config as config_class
from ..client_text import sanitize_client_name
from ..constants import CLIENT_INDEX_BUCKET, MCP_CLIENTS_BUCKET, OAUTH2_SYSTEM_ACTOR
from ..db.exceptions import DbError
from ..secret_compare import secret_equals

logger = logging.getLogger(__name__)

# The (actor id, client id) sweeps of a client's trust rows running in this
# context. The sweep deletes each row through Trust.delete(), which sweeps
# the client's other rows before its own row goes; inside a running sweep it
# must not start another (the rows it would find are the ones being swept).
_SWEEPS: contextvars.ContextVar[frozenset[tuple[str, str]]] = contextvars.ContextVar(
    "oauth2_client_trust_sweeps", default=frozenset()
)

# token_endpoint_auth_method values accepted at registration. "none" is a
# public client; the two secret transports are both accepted for any
# confidential client at the token endpoint.
SUPPORTED_TOKEN_ENDPOINT_AUTH_METHODS = (
    "none",
    "client_secret_post",
    "client_secret_basic",
)


class ClientRegistrationError(Exception):
    """A client could not be registered because its trust row could not be
    created: the actor is missing, the trust was refused, or an unexpected
    error occurred (4.0). Nothing of the client is stored and no
    credentials are returned. ``POST /oauth/register`` answers it with a 500
    ``server_error`` whose text names no client and no actor. Not a
    ``ValueError``: that is a bad request (400 ``invalid_client_metadata``).
    A storage fault raises ``DbError`` instead (503 at the integrations)."""


_WELL_FORMED = "redirect_uris must be well-formed URIs"
_NO_USERINFO = "redirect_uris must not carry a user name or password"
_NOT_A_REDIRECT_SCHEME = "redirect_uris must not use the ws, wss, ftp or file scheme"

# The schemes a browser parses with an authority whatever the slashes
# (WHATWG "special" schemes): for these the host it uses is the one checked.
_SPECIAL_SCHEMES = frozenset({"http", "https", "ws", "wss", "ftp", "file"})
_HOST_LABEL = re.compile(r"[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?")


def _plain_host(netloc: str, host: str) -> bool:
    """A host a browser uses as written (4.0): ASCII labels of letters,
    digits, ``-`` and ``_`` (punycode included), a dotted-quad IPv4 address,
    or a bracketed IPv6 address without a zone. Anything else a browser
    rewrites before it connects (IDNA, percent-decoding, Unicode dots, the
    numeric IPv4 forms), so a confirmation page would name another host."""
    if "[" in netloc:
        if "%" in host:
            return False
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            return False
        return True
    labels = (host[:-1] if host.endswith(".") else host).split(".")
    if not all(_HOST_LABEL.fullmatch(label) for label in labels):
        return False
    last = labels[-1]
    if last.isdigit() or last.startswith("0x"):
        # A browser reads the whole host as an IPv4 address.
        try:
            ipaddress.IPv4Address(".".join(labels))
        except ValueError:
            return False
    return True


def _unsafe_redirect_uri(uri: object) -> str | None:
    """Why a redirect URI may not be used, as a fixed text, or ``None``
    (4.0). The rule is that the host a browser sends the code to is the one
    ``urlparse`` reports, and so the one a confirmation page names:

    - a user name or password is refused (``https://a.example@b`` reads as
      a.example on a confirmation page while the code goes to b);
    - so is a URI that is not absolute (no scheme: ``///a@b/cb`` reaches b,
      resolved against the server's own URL), whitespace or a control
      character (browsers drop tabs and newlines), a backslash, a URI with a
      special scheme (``http``, ``https``, ``ws``, ``wss``, ``ftp``,
      ``file``) without ``://`` right after the scheme or without a host
      (``https:\\\\a@b``, ``http:/a@b``, ``https:///a@b`` all reach b), a
      host a browser rewrites (see :func:`_plain_host`), a port that is not
      a number from 0 to 65535, and a URI ``urlparse`` cannot read (its
      error would echo the URI);
    - ``ws``, ``wss``, ``ftp`` and ``file`` are refused once well-formed:
      no browser takes a code there.

    Other schemes (an application's own, ``urn:``) are not checked beyond
    that; a confirmation page names their scheme, not a host. Checked at
    registration and, for rows an earlier release stored,
    at validation."""
    if not isinstance(uri, str):
        return _WELL_FORMED
    if "\\" in uri or any(c <= " " or c == "\x7f" for c in uri):
        return _WELL_FORMED
    try:
        parsed = urlparse(uri)
        username, password, host = parsed.username, parsed.password, parsed.hostname
        _port = parsed.port
    except ValueError:
        return _WELL_FORMED
    scheme = parsed.scheme.lower()
    if not scheme:
        return _WELL_FORMED
    if scheme in _SPECIAL_SCHEMES and (
        uri[: len(scheme) + 3].lower() != f"{scheme}://"
        or not host
        or not _plain_host(parsed.netloc, host)
    ):
        return _WELL_FORMED
    if scheme not in ("http", "https") and scheme in _SPECIAL_SCHEMES:
        # Never where a browser takes a code (file://localhost has no host
        # for a browser).
        return _NOT_A_REDIRECT_SCHEME
    if username is not None or password is not None:
        return _NO_USERINFO
    return None


def _checked_redirect_uris(value: Any) -> list[str]:
    """A registration's ``redirect_uris`` as stored (4.0): absent or ``null``
    is the empty list; anything but a list (or tuple) of strings is refused,
    and so is a URI :func:`_unsafe_redirect_uri` refuses or one with a
    fragment (RFC 6749 §3.1.2; a bare trailing ``#`` included). The texts
    are fixed: nothing the client sent is echoed back to it."""
    if value is None:
        return []
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(uri, str)
        for uri in value  # pyright: ignore[reportUnknownVariableType]
    ):
        raise ValueError("redirect_uris must be a list of strings")
    uris: list[str] = list(value)  # pyright: ignore[reportUnknownArgumentType]
    for uri in uris:
        refusal = _unsafe_redirect_uri(uri)
        if refusal is not None:
            raise ValueError(refusal)
        if "#" in uri:
            raise ValueError("redirect_uris must not carry a fragment")
    return uris


class MCPClientRegistry:
    """
    Registry for MCP clients with per-actor storage.

    This class manages dynamic client registration (RFC 7591) for MCP clients,
    storing credentials in actor properties rather than treating clients as actors.
    """

    def __init__(self, config: config_class.Config):
        self.config = config
        # Use Attributes system for private storage instead of underscore properties
        self.clients_bucket = (
            MCP_CLIENTS_BUCKET  # Private attribute bucket for client data
        )

    def register_client(
        self, actor_id: str, registration_data: dict[str, Any]
    ) -> dict[str, Any]:
        """
        Register an MCP client for a specific actor and create corresponding trust relationship.

        This integrates OAuth2 client registration with ActingWeb's trust system,
        ensuring that clients are properly authenticated and authorized.

        Args:
            actor_id: The actor this client will be associated with
            registration_data: Client registration request data

        ``token_endpoint_auth_method`` may be ``none`` (a public client: no
        secret is issued, PKCE is required at authorize, and it may refresh
        without a secret), ``client_secret_post`` (the default) or
        ``client_secret_basic``; anything else raises ``ValueError``, which
        the registration endpoint answers as ``invalid_client_metadata``.
        ``client_name`` is sanitised (``actingweb.client_text``).

        The client's trust row is written first, then the client row and the
        index row (4.0). When the trust row cannot be created this raises
        :class:`ClientRegistrationError` with nothing stored; a storage fault
        raises ``DbError``, after removing a trust row already written.

        Returns:
            Client registration response per RFC 7591. ``client_secret`` and
            ``client_secret_expires_at`` (0) are present only for a
            confidential client.
        """
        # Validate required fields. The name is client-supplied and
        # unauthenticated; it names the client's trust row and is rendered by
        # applications, so it is sanitised before it is stored or returned.
        client_name = sanitize_client_name(registration_data.get("client_name"))
        if not client_name:
            raise ValueError("client_name is required")

        # RFC 7591 §2: absent means client_secret_basic in the RFC, but this
        # registry has always defaulted to client_secret_post and both are
        # accepted as the transport for any confidential client. "none" makes
        # a public client: no secret is issued and PKCE is its proof.
        auth_method = (
            registration_data.get("token_endpoint_auth_method") or "client_secret_post"
        )
        if auth_method not in SUPPORTED_TOKEN_ENDPOINT_AUTH_METHODS:
            raise ValueError(
                "token_endpoint_auth_method must be one of "
                + ", ".join(SUPPORTED_TOKEN_ENDPOINT_AUTH_METHODS)
            )
        is_public = auth_method == "none"

        redirect_uris = _checked_redirect_uris(registration_data.get("redirect_uris"))

        # Generate client credentials
        client_id = f"mcp_{secrets.token_hex(16)}"
        client_secret: str | None = None if is_public else secrets.token_urlsafe(32)

        # Prepare client data
        client_data = {
            "client_id": client_id,
            "client_secret": client_secret,
            "client_name": client_name,
            "redirect_uris": redirect_uris,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": auth_method,
            "trust_type": registration_data.get("trust_type", "mcp_client"),
            "created_at": int(time.time()),
            # What an anonymous registration asked for, kept for the owner
            # to see (4.0; its row is always the default client type).
            **(
                {"requested_trust_type": str(registration_data["requested_trust_type"])}
                if registration_data.get("requested_trust_type")
                else {}
            ),
            "actor_id": actor_id,
        }
        # R3: the client-credentials grant mints from this registration; one
        # made before the actor was adopted in place mints nothing.
        from .. import session_generation

        client_data[session_generation.STAMP_FIELD] = session_generation.current(
            actor_id, self.config
        )

        # The client's trust row first (4.0): it takes only the values
        # above, and a registration that cannot create it fails before any
        # client row or index row exists (ClientRegistrationError), so a
        # client that exists always had its trust row created.
        peer_id = self._create_client_trust_relationship(
            actor_id, client_id, client_data
        )

        try:
            logger.debug(
                f"register_client: storing client_id={client_id} for actor_id={actor_id}"
            )
            self._store_client(actor_id, client_id, client_data)
            logger.debug(
                f"register_client: updating global index client_id={client_id} -> actor_id={actor_id}"
            )
            self._update_global_index(client_id, actor_id)
        except Exception:
            # A fault on the client writes: the trust row goes, one targeted
            # delete; a client row already written stays (its retention is
            # the client registry's). The first fault is what is raised.
            self._remove_client_trust_row(actor_id, client_id, peer_id)
            raise

        # Return registration response
        base_url = f"{self.config.proto}{self.config.fqdn}"
        response: dict[str, Any] = {
            "client_id": client_id,
            "client_name": client_name,
            "redirect_uris": client_data["redirect_uris"],
            "grant_types": client_data["grant_types"],
            "response_types": client_data["response_types"],
            "token_endpoint_auth_method": client_data["token_endpoint_auth_method"],
            "trust_type": client_data["trust_type"],
            "created_at": client_data["created_at"],
            "client_id_issued_at": client_data["created_at"],
            "actor_id": client_data["actor_id"],
            # OAuth2 endpoints
            "authorization_endpoint": f"{base_url}/oauth/authorize",
            "token_endpoint": f"{base_url}/oauth/token",
            "issuer": base_url,
        }
        if client_secret is not None:
            # RFC 7591 §3.2.1: REQUIRED when a secret is issued; 0 = never.
            response["client_secret"] = client_secret
            response["client_secret_expires_at"] = 0

        logger.debug(f"Registered MCP client {client_id} for actor {actor_id}")
        return response

    def validate_client(
        self, client_id: str, client_secret: str | None = None
    ) -> dict[str, Any] | None:
        """
        Validate client credentials.

        Args:
            client_id: Client identifier
            client_secret: Client secret (optional for public clients)

        Returns:
            Client data if valid, None otherwise
        """
        client_data = self._load_client(client_id)
        if not client_data:
            return None

        # For confidential clients, validate secret
        if client_secret is not None:
            stored_secret = client_data.get("client_secret")
            if not secret_equals(stored_secret, client_secret):
                logger.warning(f"Invalid client secret for client {client_id}")
                logger.debug(
                    f"Client secret validation failed - Expected length: {len(stored_secret) if stored_secret else 0}, Provided length: {len(client_secret)}"
                )
                logger.debug(
                    f"Client last regenerated: {client_data.get('secret_regenerated_at', 'Never')}"
                )
                return None
            else:
                logger.debug(f"Client secret validation successful for {client_id}")
                if client_data.get("secret_regenerated_at"):
                    logger.debug(
                        f"Using regenerated secret from {client_data.get('secret_regenerated_at')}"
                    )

        return client_data

    def load_client_strict(self, client_id: str) -> dict[str, Any] | None:
        """Load a client record, telling absence from a store fault.

        For the token endpoint, where "no such client" is answered with 401
        ``invalid_client`` and a client may drop its registration on it. The
        other lookups (authorize, the callback filter, the SDK) keep
        :meth:`validate_client`'s fail-as-absent read.

        Returns:
            The client record, or None when the client does not exist.

        Raises:
            TokenStoreUnavailable: the client index or the client row could
                not be read.
        """
        from ..db import get_attribute
        from .token_manager import TokenStoreUnavailable

        db = get_attribute(self.config)
        try:
            index_row = db.get_attr_strict(
                actor_id=OAUTH2_SYSTEM_ACTOR, bucket=CLIENT_INDEX_BUCKET, name=client_id
            )
            actor_id = index_row.get("data") if index_row else None
            if not actor_id:
                return None
            client_row = db.get_attr_strict(
                actor_id=actor_id, bucket=self.clients_bucket, name=client_id
            )
        except Exception as e:
            raise TokenStoreUnavailable(
                f"Could not read client {client_id} from the store"
            ) from e
        client_data = client_row.get("data") if client_row else None
        return client_data if isinstance(client_data, dict) else None

    def validate_redirect_uri(self, client_id: str, redirect_uri: str) -> bool:
        """
        Validate redirect URI for a client.

        Args:
            client_id: Client identifier
            redirect_uri: Redirect URI to validate

        Returns:
            True if URI is valid for this client
        """
        client_data = self._load_client(client_id)
        if not client_data:
            return False

        if not isinstance(redirect_uri, str):
            return False
        registered = client_data.get("redirect_uris", [])
        if isinstance(registered, list):
            matched = redirect_uri in registered
        elif isinstance(registered, str):
            # Stored before 4.0.0 checked the type: equality only, never a
            # substring.
            matched = redirect_uri == registered
        else:
            matched = False
        if not matched:
            return False
        # A row an earlier release stored was not checked as registration
        # checks now (4.0): a URI it would refuse authorises nothing. Stored
        # fragments are left alone.
        refusal = _unsafe_redirect_uri(redirect_uri)
        if refusal is not None:
            logger.warning(
                f"Redirect URI of client {client_id} refused: {refusal} (it was "
                "registered before 4.0 checked it; the client registers again)"
            )
            return False
        return True

    def get_client_actor_id(self, client_id: str) -> str | None:
        """
        Get the actor ID associated with a client.

        Args:
            client_id: Client identifier

        Returns:
            Actor ID or None if client not found
        """
        client_data = self._load_client(client_id)
        return client_data.get("actor_id") if client_data else None

    def list_clients_for_actor(self, actor_id: str) -> list[dict[str, Any]]:
        """
        List all clients registered for an actor.

        Args:
            actor_id: Actor identifier

        Returns:
            List of client data dictionaries
        """
        try:
            # Use the proper ActingWeb pattern with attribute buckets
            bucket = attribute.Attributes(
                actor_id=actor_id, bucket=MCP_CLIENTS_BUCKET, config=self.config
            )

            # Get all client attributes from the bucket (a listing for display)
            bucket_data = bucket.get_bucket(strict=False)
            if not bucket_data:
                return []

            # Extract the actual client data from each attribute
            clients = []
            for attr_data in bucket_data.values():
                if attr_data and "data" in attr_data:
                    clients.append(attr_data["data"])
            return clients

        except Exception as e:  # folds DbError: display listing (strict=False)
            logger.error(f"Error listing clients for actor {actor_id}: {e}")
            return []

    def delete_client(
        self,
        client_id: str,
        actor_id: str | None = None,
        *,
        actor_deleted: bool = False,
    ) -> bool:
        """
        Delete an OAuth2 client and revoke all its tokens.

        ``actor_deleted=True``: the owning actor is being wiped, and its
        bucket (the client row), its tokens and its trusts go with the wipe,
        so only the client's global index row is removed (confirmed).

        This method performs a complete cleanup:
        1. Revokes all access and refresh tokens for the client
        2. Deletes the client from actor's bucket
        3. Deletes the client from global index
        4. Deletes the corresponding trust relationship

        Args:
            client_id: Client identifier to delete
            actor_id: Optional actor ID where tokens are stored. If provided, this
                      takes precedence over the actor_id in client_data. This is
                      important when called from Trust.delete() which has the
                      authoritative actor_id for the trust relationship.

        Returns:
            True if deletion was successful, False otherwise
        """
        if actor_deleted:
            from ..single_use import delete_confirmed

            # Only an index row that names this actor: a client row copied
            # into the deleted actor's bucket must not disable a client
            # registered elsewhere.
            indexed_owner = self.indexed_owner(client_id)
            if indexed_owner and actor_id and indexed_owner != actor_id:
                logger.error(
                    f"Not deleting the index row of OAuth2 client {client_id}: "
                    f"it names actor {indexed_owner}, not the deleted {actor_id}"
                )
                return True
            return delete_confirmed(
                self.config, OAUTH2_SYSTEM_ACTOR, CLIENT_INDEX_BUCKET, client_id
            )
        owner_id = self._disable_client(client_id, actor_id)
        if owner_id is None:
            return False
        # Delete corresponding trust relationship
        self._delete_client_trust_relationship(owner_id, client_id)
        logger.info(
            f"Successfully deleted OAuth2 client {client_id} for actor {owner_id}"
        )
        return True

    def disable_client(self, client_id: str, *, actor_id: str) -> bool:
        """Steps 1-3 of :meth:`delete_client` for its owner ``actor_id``:
        revoke the client's tokens and delete its row and index row, leaving
        the trust rows. ``Trust.delete`` calls it before it deletes the row,
        so a fault leaves the row for the retry. False when ``actor_id`` does
        not own the client or neither row is confirmed gone; a fault raises
        ``DbError``."""
        return self._disable_client(client_id, actor_id, strict=True) is not None

    def _disable_client(
        self, client_id: str, actor_id: str | None, *, strict: bool = False
    ) -> str | None:
        """Revoke, then delete the client's index row and its row. The owner's
        actor id when the client is disabled, None when it is refused or
        either row is not confirmed gone.

        ``strict`` (``Trust.delete``): a token store that cannot list every
        token raises ``DbError`` before any row goes, so the trust row stays
        as the retry handle. Otherwise the client is deleted anyway, which
        stops its refresh tokens; unrevoked access tokens expire within an
        hour."""
        try:
            # First find the client to get metadata (and actor_id if not provided).
            client_data = self._load_client(client_id)

            # Resolve the actor whose bucket holds the client. The caller-provided
            # actor_id takes precedence — it comes from the trust relationship,
            # which is the authoritative source for token/client storage.
            if not actor_id and client_data:
                actor_id = client_data.get("actor_id")
            # Only the owner deletes a client: its index row is global, so a
            # caller that merely holds a connection (a user who authorized
            # another actor's or the system actor's client) would disable it
            # for everyone. Such a caller removes its own connection with
            # delete_client_connection().
            owner = client_data.get("actor_id") if client_data else None
            if owner and actor_id and owner != actor_id:
                logger.error(
                    f"Refusing to delete OAuth2 client {client_id} for actor "
                    f"{actor_id}: it is registered under actor {owner}"
                )
                return None
            if (
                not client_data
                and actor_id
                and not self.client_owned_by(actor_id, client_id)
            ):
                # No index row to say who owns it: only the caller's own
                # client bucket can, and it does not hold this client.
                logger.error(
                    f"Refusing to delete OAuth2 client {client_id} for actor "
                    f"{actor_id}: it is not registered under that actor"
                )
                return None

            # The global client index is only a best-effort lookup optimization
            # (see _search_client_in_actors). Under heavy concurrent access to the
            # shared system-actor index bucket the entry may be transiently
            # unreadable. As long as we know the authoritative actor_id we can —
            # and must — still delete the client from that actor's bucket; bailing
            # out here is what previously orphaned the client (it stayed listable).
            if not actor_id:
                logger.warning(f"Client {client_id} not found for deletion")
                return None
            if not client_data:
                logger.warning(
                    f"Client {client_id} missing from global index; deleting from "
                    f"actor {actor_id}'s bucket using the caller-provided actor_id"
                )

            # Revoke all tokens for this client to terminate access immediately
            from .token_manager import (
                TokenStoreUnavailable,
                get_actingweb_token_manager,
            )

            token_manager = get_actingweb_token_manager(self.config)
            try:
                revoked_count = token_manager.revoke_client_tokens(actor_id, client_id)
                logger.info(f"Revoked {revoked_count} tokens for client {client_id}")
            except TokenStoreUnavailable as e:
                if strict:
                    raise DbError("OAuth2 client token revocation", actor_id) from e
                # Deleting the client below is what stops its refresh tokens
                # (the grants cannot authenticate it any more), so go on; an
                # access token that was not revoked lives out its TTL (1 h).
                logger.error(
                    f"Deleting client {client_id}: could not revoke all of its "
                    f"tokens and authorization codes ({e}); deleting the client "
                    f"anyway, which disables its refresh tokens and codes; "
                    f"unrevoked access tokens expire within an hour"
                )

            # Delete the index row, then the client row, confirming each (a
            # plain delete cannot be trusted to report a fault: DynamoDB
            # swallows it). Both must go: an index row left behind points at
            # nothing, and a client row left behind keeps the client listed.
            # Index first, so a fault leaves the client row, which makes its
            # owner retry the full disable (client_owned_by reads the row).
            from ..single_use import delete_confirmed

            index_gone = delete_confirmed(
                self.config, OAUTH2_SYSTEM_ACTOR, CLIENT_INDEX_BUCKET, client_id
            )
            row_gone = index_gone and delete_confirmed(
                self.config, actor_id, self.clients_bucket, client_id
            )
            if not row_gone:
                logger.error(
                    f"Could not delete OAuth2 client {client_id} for actor "
                    f"{actor_id}: its "
                    f"{'row' if index_gone else 'index row'} is not confirmed gone"
                )
                return None

            return actor_id

        except DbError:
            raise
        except Exception as e:
            logger.error(f"Error deleting client {client_id}: {e}")
            return None

    def indexed_owner(self, client_id: str) -> str | None:
        """The actor the client's global index row names, or None when there
        is no index row. A malformed value is returned as text, so it names
        no actor and is never mistaken for "no index". Raises ``DbError`` on
        a fault."""
        index_row = attribute.Attributes(
            actor_id=OAUTH2_SYSTEM_ACTOR,
            bucket=CLIENT_INDEX_BUCKET,
            config=self.config,
        ).get_attr(name=client_id)
        owner = index_row.get("data") if index_row else None
        return str(owner) if owner else None

    def sweeping(self, actor_id: str, client_id: str) -> bool:
        """Whether a sweep of ``actor_id``'s rows of ``client_id`` is running
        in this context (:meth:`_delete_client_trust_relationship`)."""
        return (actor_id, client_id) in _SWEEPS.get()

    def client_owned_by(self, actor_id: str, client_id: str) -> bool:
        """Whether ``client_id`` is registered under ``actor_id``: its row is
        in that actor's own client bucket. Needs no global index read, so a
        missing index row never turns an owner into a mere connection.
        Raises ``DbError`` on a fault."""
        bucket = attribute.Attributes(
            actor_id=actor_id, bucket=self.clients_bucket, config=self.config
        )
        row = bucket.get_attr(name=client_id)
        data = row.get("data") if row else None
        # The row names its owner; a row in this bucket naming another
        # actor (copied, restored, malformed) is not ownership.
        return isinstance(data, dict) and data.get("actor_id") == actor_id

    def revoke_connection_tokens(self, actor_id: str, client_id: str) -> int:
        """Revoke ``actor_id``'s tokens for ``client_id``, and only those.

        Raises ``DbError`` when a token could not be confirmed revoked, so
        the caller can stop before it removes what a retry would need.
        """
        from .token_manager import TokenStoreUnavailable, get_actingweb_token_manager

        try:
            return get_actingweb_token_manager(self.config).revoke_client_tokens(
                actor_id, client_id
            )
        except TokenStoreUnavailable as e:
            raise DbError("OAuth2 client token revocation", actor_id) from e

    def delete_client_connection(self, actor_id: str, client_id: str) -> None:
        """End one actor's connection to a client: revoke that actor's
        tokens for it, then delete that actor's trust rows of it. The client,
        its index row and every other actor's connection stay. Raises
        ``DbError`` on a fault; a retry finishes what is left."""
        self.revoke_connection_tokens(actor_id, client_id)
        self._delete_client_trust_relationship(actor_id, client_id)

    def _store_client(
        self, actor_id: str, client_id: str, client_data: dict[str, Any]
    ) -> None:
        """Store client data using ActingWeb attributes bucket."""
        try:
            # Use the proper ActingWeb pattern with attribute buckets
            bucket = attribute.Attributes(
                actor_id=actor_id, bucket=MCP_CLIENTS_BUCKET, config=self.config
            )

            # Store client data in the bucket
            logger.debug(
                f"Storing client {client_id} in mcp_clients bucket for actor {actor_id}"
            )
            bucket.set_attr(name=client_id, data=client_data)
            logger.info(f"Stored OAuth2 client {client_id}")

        except Exception as e:
            logger.error(f"Error storing client {client_id} for actor {actor_id}: {e}")
            raise

    def _load_client(self, client_id: str) -> dict[str, Any] | None:
        """Load client data by searching all actors."""
        try:
            # Extract actor ID from client data if we can find it
            # This is a simplified search - in production you might want to index this

            # For now, we'll need to search through actors
            # This is not efficient but works for the implementation
            # In production, you might want to maintain a separate client index

            # Try to find the client by searching through actor properties
            # Since we don't have a direct way to search all actors efficiently,
            # we'll implement a basic search pattern

            # The client_id contains the actor context in our implementation
            # We can optimize this later with proper indexing

            client_data: dict[str, Any] | None = self._search_client_in_actors(
                client_id
            )
            return client_data

        except DbError:
            raise
        except Exception as e:
            logger.error(f"Error loading client {client_id}: {e}")
            return None

    def _search_client_in_actors(self, client_id: str) -> dict[str, Any] | None:
        """
        Search for client across actors.

        This is a basic implementation. In production, you would want to:
        1. Maintain a client ID -> actor ID index
        2. Use database queries for efficient lookup
        3. Cache frequently accessed clients
        """
        # For now, we'll implement a basic search
        # This method would need to be optimized for production use

        # Since we don't have an efficient way to search all actors,
        # we'll implement a property-based approach where we store
        # a global client index as well

        return self._load_from_global_index(client_id)

    def _load_from_global_index(self, client_id: str) -> dict[str, Any] | None:
        """Load client from a global index using attribute buckets."""
        try:
            # Use global attribute bucket for client index
            # This stores client_id -> actor_id mapping
            global_bucket = attribute.Attributes(
                actor_id=OAUTH2_SYSTEM_ACTOR,
                bucket=CLIENT_INDEX_BUCKET,
                config=self.config,
            )

            # Get the actor ID for this client
            actor_id_attr = global_bucket.get_attr(name=client_id)
            if not actor_id_attr or "data" not in actor_id_attr:
                logger.debug(
                    f"_load_from_global_index: client_id={client_id} not found in global index"
                )
                return None

            actor_id = actor_id_attr["data"]
            logger.debug(
                f"_load_from_global_index: client_id={client_id} -> actor_id={actor_id} from global index"
            )
            if not actor_id:
                return None

            # Load the actual client data from the actor's bucket
            client_bucket = attribute.Attributes(
                actor_id=actor_id, bucket=MCP_CLIENTS_BUCKET, config=self.config
            )
            client_attr = client_bucket.get_attr(name=client_id)
            if not client_attr or "data" not in client_attr:
                return None

            client_data: dict[str, Any] = client_attr["data"]
            logger.debug(
                f"_load_from_global_index: loaded client_data for {client_id}, client_data.actor_id={client_data.get('actor_id')}"
            )

            return client_data

        except DbError:
            raise
        except Exception as e:
            logger.error(f"Error loading client from global index: {e}")
            return None

    def _create_client_trust_relationship(
        self, actor_id: str, client_id: str, client_data: dict[str, Any]
    ) -> str:
        """
        Create the trust row of an OAuth2 client being registered, and answer
        its peer id.

        Raises:
            ClientRegistrationError: the actor is missing, the trust was
                refused, or an unexpected error occurred; no row of the
                client remains.
            DbError: a storage fault; a row already written is removed first.
        """
        from .. import actor as actor_module
        from ..interface.trust_manager import TrustManager, oauth_trust_peer_id

        peer_id = oauth_trust_peer_id(
            client_id, source="oauth2_client", client_id=client_id
        )
        try:
            from ..db.creator_rules import is_parked

            core_actor = actor_module.Actor(
                actor_id, config=self.config
            )  # closed: checked
            if not core_actor.actor:
                logger.error(
                    f"Cannot create trust relationship for OAuth2 client {client_id} - actor {actor_id} not found"
                )
                raise ClientRegistrationError("actor not found")
            if is_parked(core_actor.creator):
                # Closed (4.2): no client trust is written for it.
                logger.info(
                    f"No trust for OAuth2 client {client_id}: actor {actor_id} is closed"
                )
                raise ClientRegistrationError("actor not found")

            # The client id is the row's identifier; its peer id is unique
            # per client.
            trust_created = TrustManager(core_actor).create_or_update_oauth_trust(
                email=client_id,
                trust_type=client_data.get("trust_type", "mcp_client"),
                oauth_tokens={
                    "client_id": client_id,
                    "client_secret": client_data["client_secret"],
                    "grant_type": "client_credentials",
                    "created_at": client_data["created_at"],
                },
                established_via="oauth2_client",  # not interactive
                client_id=client_id,
                client_name=client_data.get("client_name"),
            )
            if not trust_created:
                logger.error(
                    f"Failed to create trust relationship for OAuth2 client {client_id}"
                )
                raise ClientRegistrationError("trust refused")
        except ClientRegistrationError:
            raise
        except DbError:
            # The row may be written already (a fault on its token entry,
            # which follows it).
            self._remove_client_trust_row(actor_id, client_id, peer_id)
            raise
        except Exception as e:
            logger.error(
                f"Error creating trust relationship for OAuth2 client {client_id}: {e}"
            )
            self._remove_client_trust_row(actor_id, client_id, peer_id)
            raise ClientRegistrationError("trust creation failed") from e

        logger.info(f"Created trust relationship for OAuth2 client {client_id}")
        return peer_id

    def _remove_client_trust_row(
        self, actor_id: str, client_id: str, peer_id: str
    ) -> None:
        """Remove the trust row a failed registration created, by its peer id
        (no sweep of the actor's rows), and its token entry. Never raises:
        it runs while another failure is raised, which is the one the caller
        sees. A row that could not be removed is logged for the operator."""
        try:
            from ..constants import OAUTH_TOKENS_PREFIX
            from ..db import get_trust

            db = get_trust(self.config)
            if db.get(actor_id=actor_id, peerid=peer_id) and not db.delete():
                raise DbError("OAuth2 client trust delete", actor_id)
            store = attribute.InternalStore(actor_id=actor_id, config=self.config)
            store.set_confirmed(
                f"{OAUTH_TOKENS_PREFIX}{peer_id}", None, raise_on_fault=True
            )
        except Exception as e:  # folds DbError: the caller raises the first fault
            logger.error(
                f"Could not remove trust row {peer_id} of OAuth2 client {client_id} "
                f"on actor {actor_id} after its registration failed; remove it: {e}"
            )
            return
        finally:
            from ..mcp.invalidation import evict_caches_for_actor

            evict_caches_for_actor(actor_id)

    def _delete_client_trust_relationship(
        self, actor_id: str, client_id: str, *, exclude_peer_id: str | None = None
    ) -> None:
        """
        Delete every trust row of ``actor_id`` for an OAuth2 client, except
        ``exclude_peer_id`` (the row ``Trust.delete`` is deleting, which goes
        after this sweep). While it runs, the nested ``Trust.delete`` calls
        skip their own sweep (:meth:`sweeping`). Every row is tried; any
        failure raises ``DbError``.

        Args:
            actor_id: Actor this client belongs to
            client_id: OAuth2 client ID
            exclude_peer_id: A row to leave
        """
        guard = _SWEEPS.set(_SWEEPS.get() | {(actor_id, client_id)})
        try:
            self._sweep_client_trusts(actor_id, client_id, exclude_peer_id)
        finally:
            _SWEEPS.reset(guard)

    def _sweep_client_trusts(
        self, actor_id: str, client_id: str, exclude_peer_id: str | None
    ) -> None:
        try:
            from .. import actor as actor_module
            from ..interface.actor_interface import ActorInterface

            # Load the actor. A closed one's trusts go with its finish.
            core_actor = actor_module.Actor(
                actor_id, config=self.config
            )  # closed: internal
            if not core_actor.actor:
                logger.error(
                    f"Cannot delete trust relationship - actor {actor_id} not found"
                )
                return

            # Create ActorInterface wrapper
            registry = getattr(self.config, "service_registry", None)
            actor_interface = ActorInterface(
                core_actor=core_actor, service_registry=registry
            )

            # Every row of this client: the row the authentication resolver
            # finds, any legacy row beside it (an upgraded actor can hold a
            # tagged and a legacy row under different peer ids), and the
            # real-email legacy rows whose last peer-id segment is the
            # client id. Never a substring match: an unrelated row whose
            # peer id contains this id must survive.
            from .trust_lookup import client_trusts_for_deletion

            trusts = [
                t
                for t in client_trusts_for_deletion(
                    actor_interface.trust.relationships, client_id, actor_id
                )
                if t.peerid != exclude_peer_id
            ]
            if not trusts and exclude_peer_id is not None:
                return
            if not trusts:
                logger.warning(
                    f"No trust relationship found to delete for OAuth2 client {client_id}"
                )
                return
            # Every row is tried before a fault is raised: the client row and
            # its index are already gone, so a retry finds no client to start
            # from (``OAuth2ClientManager.delete_client`` sweeps the actor's
            # leftover rows on that "not found" path).
            first_fault: DbError | None = None
            for trust in trusts:
                peer_id = trust.peerid
                try:
                    if actor_interface.trust.delete_relationship(peer_id):
                        logger.info(
                            f"Deleted trust relationship for OAuth2 client {client_id}: {peer_id}"
                        )
                    elif not any(
                        t.peerid == peer_id for t in actor_interface.trust.relationships
                    ):
                        # Deleting an earlier row of this client cascaded
                        # (``Trust.delete`` deletes the client again), and
                        # this row went with it.
                        logger.info(
                            f"Trust relationship {peer_id} for OAuth2 client {client_id} was already deleted"
                        )
                    else:
                        # Refused, and the row is still there: not a success.
                        logger.error(
                            f"Failed to delete trust relationship {peer_id} for client {client_id}"
                        )
                        if first_fault is None:
                            first_fault = DbError(
                                "OAuth2 client trust delete", actor_id
                            )
                except DbError as e:  # folds DbError: raised after the other rows
                    if first_fault is None:
                        first_fault = e
                    logger.error(
                        f"Database error deleting trust relationship {peer_id} for client {client_id}: {e}"
                    )
                except Exception as e:
                    # Any other failure is a row that may still be live: it
                    # must not end in success either.
                    logger.error(
                        f"Error deleting trust relationship {peer_id} for client {client_id}: {e}"
                    )
                    if first_fault is None:
                        first_fault = DbError("OAuth2 client trust delete", actor_id)
                        first_fault.__cause__ = e
            if first_fault is not None:
                raise first_fault

        except DbError:
            raise
        except Exception as e:
            # The caller (Trust.delete) must not report success while another
            # row of the client may be live.
            logger.error(
                f"Error deleting trust relationship for client {client_id}: {e}"
            )
            raise DbError("OAuth2 client trust delete", actor_id) from e

    def _update_global_index(self, client_id: str, actor_id: str) -> None:
        """Update the global client index using attribute buckets."""
        try:
            # Use global attribute bucket for client index
            # This stores client_id -> actor_id mapping
            global_bucket = attribute.Attributes(
                actor_id=OAUTH2_SYSTEM_ACTOR,
                bucket=CLIENT_INDEX_BUCKET,
                config=self.config,
            )

            # Store the client_id -> actor_id mapping
            global_bucket.set_attr(name=client_id, data=actor_id)
            logger.debug(f"Updated global index: {client_id} -> {actor_id}")

        except Exception as e:
            logger.error(f"Error updating global client index: {e}")
            raise


# Global registry instance
_client_registry: MCPClientRegistry | None = None
# The config the registry was built from; a different one must rebuild it.
_client_registry_config: config_class.Config | None = None


def get_mcp_client_registry(config: config_class.Config) -> MCPClientRegistry:
    """Get or create the global MCP client registry.

    Rebuilds when handed a different ``Config``. Serving one application's
    registry to another crosses database backends: registration writes the
    trust row to the first application's store while resolution reads the
    second's, and the read comes back empty rather than erroring.
    """
    global _client_registry, _client_registry_config
    if _client_registry is None or _client_registry_config is not config:
        _client_registry = MCPClientRegistry(config)
        _client_registry_config = config
    return _client_registry
