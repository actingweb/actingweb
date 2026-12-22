"""
Improved Actor interface that wraps the core Actor class.

Provides a clean, intuitive interface for working with ActingWeb actors.
"""

import logging
from typing import TYPE_CHECKING, Any, Optional

from ..actor import Actor as CoreActor
from ..deletion import DeletionRecord, DeletionStatus, get_deletion_status, read_record
from .property_store import PropertyStore
from .subscription_manager import SubscriptionManager
from .trust_manager import TrustManager

if TYPE_CHECKING:
    from ..attribute_list_store import AttributeListStore
    from ..config import Config
    from ..versions import VersionStore
    from .authenticated_views import AuthenticatedActorView
    from .hooks import HookRegistry

logger = logging.getLogger(__name__)


class ActorInterface:
    """
    Clean interface for ActingWeb actors.

    This class wraps the core Actor class and provides a more intuitive
    interface for developers.

    Example usage:

    .. code-block:: python

        # Create new actor
        actor = ActorInterface.create(
            creator="user@example.com",
            config=config,
        )

        # Access properties
        actor.properties.email = "user@example.com"
        actor.properties["settings"] = {"theme": "dark"}

        # Manage trust relationships
        peer = actor.trust.create_relationship(
            peer_url="https://peer.example.com/actor123",
            relationship="friend",
        )

        # Handle subscriptions
        actor.subscriptions.subscribe_to_peer(
            peer_id="peer123",
            target="properties",
        )

        # Notify subscribers
        actor.subscriptions.notify_subscribers(
            target="properties",
            data={"status": "active"},
        )
    """

    def __init__(
        self,
        core_actor: CoreActor,
        service_registry=None,
        hooks: Optional["HookRegistry"] = None,
    ):
        self._core_actor = core_actor
        self._property_store: PropertyStore | None = None
        self._version_store: VersionStore | None = None
        self._property_list_store = None  # Will be initialized on first access
        self._trust_manager: TrustManager | None = None
        self._subscription_manager: SubscriptionManager | None = None

        # Get hooks from parameter, config, or None
        if hooks is not None:
            self._hooks = hooks
        else:
            config = getattr(core_actor, "config", None)
            self._hooks = getattr(config, "_hooks", None) if config else None

        if service_registry is not None:
            self._service_registry = service_registry
        else:
            config = getattr(core_actor, "config", None)
            registry_from_config = (
                getattr(config, "service_registry", None)
                if config is not None
                else None
            )
            self._service_registry = registry_from_config
        self._services = None  # Will be initialized on first access

    @classmethod
    def create(
        cls,
        creator: str,
        config: "Config",
        actor_id: str | None = None,
        passphrase: str | None = None,
        delete_existing: bool = False,
        trustee_root: str | None = None,
        hooks: Any = None,
        service_registry=None,
        *,
        auth_method: str = "app",
        replace_holder: str | None = None,
    ) -> "ActorInterface":
        """
        Create a new actor.

        Args:
            creator: Creator identifier (usually email). A value with
                ``@`` is stored lowercased, and the returned actor's
                ``creator`` is that stored spelling.
            config: ActingWeb Config object
            actor_id: Optional custom actor ID. Must not contain ``$``
                (reserved for the actor's property-list side partition) or
                be longer than 251 characters.
            passphrase: Optional custom passphrase
            delete_existing: Delete the existing actors with the same creator
                first (not atomic)
            trustee_root: Optional trustee root URL to set on the actor
            hooks: Optional hook registry for executing lifecycle hooks
            service_registry: Optional service registry for third-party service access
            auth_method: How the actor came to exist, a trust assertion about
                ``creator``. ``"app"`` (the default) means the application
                vouches for the creator. Pass ``"factory"`` for anything
                created from unauthenticated input: such an actor is replaced
                when a sign-in later proves the address. Written before
                ``actor_created`` fires.
            replace_holder: With ``with_unique_creator()``, the id of the
                actor that holds ``creator`` now. The creator moves to the new
                actor in the same backend step as the create; the caller
                removes the old actor afterwards.

        Returns:
            New ActorInterface instance

        Raises:
            CreatorTaken: with ``with_unique_creator()``, another actor holds
                ``creator`` (the integrations answer it with 409)
            DbError: on a backend fault (503)
            ValueError: ``actor_id`` contains ``$`` or is over 251
                characters; nothing was written
        """
        core_actor = CoreActor(config=config)  # closed: internal

        if service_registry is None:
            service_registry = getattr(config, "service_registry", None)

        if not passphrase:
            passphrase = config.new_token() if config else ""

        success = core_actor.create(
            url=config.root if config else "",
            creator=creator,
            passphrase=passphrase,
            actor_id=actor_id,
            delete=delete_existing,
            trustee_root=trustee_root,
            hooks=hooks,
            auth_method=auth_method,
            replace_holder=replace_holder,
        )

        if not success:
            raise RuntimeError(f"Failed to create actor for creator: {creator}")

        return cls(core_actor, service_registry)

    @classmethod
    def get_by_id(
        cls, actor_id: str, config: "Config", service_registry=None
    ) -> Optional["ActorInterface"]:
        """
        Get an existing actor by ID.

        Args:
            actor_id: Actor ID
            config: ActingWeb Config object
            service_registry: Optional service registry for third-party service access

        Returns:
            ActorInterface instance or None if no actor has this id

        Raises:
            DbError: the store could not be read. A fault is never reported
                as ``None``: ``None`` means the actor does not exist (or its
                row is already gone at the end of a delete).
        """
        core_actor = CoreActor(actor_id=actor_id, config=config)  # closed: internal
        if service_registry is None:
            service_registry = getattr(config, "service_registry", None)
        if core_actor.id:
            return cls(core_actor, service_registry)
        return None

    @classmethod
    def get_deletion_status(cls, actor_id: str, config: "Config") -> DeletionStatus:
        """
        Whether an actor has been deleted — or whether that cannot be determined.

        Prefer this over ``get_by_id(...) is None`` for any guard of the form
        "do not do this work if the actor is gone". Two reasons, both of which
        make the absence check wrong rather than merely weaker:

        - ``get_by_id()`` keeps returning an actor for the whole of
          :meth:`delete`, because the actor row is removed last. The absence
          check fails **open** exactly in the window it exists for.
        - ``get_by_id()`` raises :class:`~actingweb.db.exceptions.DbError`
          on a failed read, so a guard built on it must catch that and decide
          what a fault means. Skipping on a fault is the wrong default for a
          paid-subscription webhook: the customer paid and never got access.

        This call answers with three values instead of two, from a tombstone
        written before the wipe begins. Treat ``UNKNOWN`` as "proceed": the
        worst case is one orphan row an operator sweep can find, whereas
        treating it as "deleted" drops real work.

        Costs one strongly-consistent point read.

        .. code-block:: python

            from actingweb.interface import ActorInterface, DeletionStatus

            status = ActorInterface.get_deletion_status(actor_id, config)
            if status == DeletionStatus.DELETED:
                return  # late provider callback for a deleted account
            # NOT_DELETED and UNKNOWN both proceed

        Args:
            actor_id: Actor ID
            config: ActingWeb Config object

        Returns:
            :class:`~actingweb.deletion.DeletionStatus`. A store fault is
            ``UNKNOWN``, never raised: unlike :meth:`get_by_id` and
            :meth:`get_by_creator`, which raise ``DbError``.

        See Also:
            :mod:`actingweb.deletion` for the full rationale, and the
            ``actor_deleted_complete`` lifecycle hook for cleanup that must run
            after the wipe rather than racing it.
        """
        return get_deletion_status(actor_id, config)

    @classmethod
    def get_deletion_record(cls, actor_id: str, config: "Config") -> DeletionRecord:
        """Where the deletion of ``actor_id`` stands (4.2), decided by the
        account row first: :class:`~actingweb.deletion.DeletionState`
        ``LIVE``, ``PENDING`` (its data is still to be removed),
        ``IN_PROGRESS`` (a finisher holds the claim), ``GONE`` or
        ``UNKNOWN`` (a read faulted; never raised). One strict read of the
        marker and one of the row. For in-process use: it must not be served
        to a caller not authenticated for the account. Unlike
        :meth:`get_deletion_status`, which answers "suppress late writes",
        this tells an account whose data is still to be removed from one
        whose data is gone.
        """
        return read_record(actor_id, config)

    @classmethod
    def get_by_creator(
        cls, creator: str, config: "Config", service_registry=None
    ) -> Optional["ActorInterface"]:
        """
        Get an existing actor by creator.

        Args:
            creator: Creator identifier
            config: ActingWeb Config object
            service_registry: Optional service registry for third-party service access

        Returns:
            ActorInterface instance or None if no actor has this creator

        Raises:
            DbError: the store could not be read; a fault is never reported
                as ``None``.
        """
        core_actor = CoreActor(config=config)  # closed: internal
        if service_registry is None:
            service_registry = getattr(config, "service_registry", None)
        if core_actor.get_from_creator(creator=creator):  # closed: checked
            return cls(core_actor, service_registry)
        return None

    @classmethod
    def get_by_property(
        cls,
        property_name: str,
        property_value: str,
        config: "Config",
        service_registry=None,
    ) -> Optional["ActorInterface"]:
        """
        Get an existing actor by property value.

        Args:
            property_name: Property name to search
            property_value: Property value to match
            config: ActingWeb Config object
            service_registry: Optional service registry for third-party service access

        Returns:
            ActorInterface instance or None if not found
        """
        core_actor = CoreActor(config=config)  # closed: checked
        if service_registry is None:
            service_registry = getattr(config, "service_registry", None)
        core_actor.get_from_property(name=property_name, value=property_value)
        if core_actor.id:
            return cls(core_actor, service_registry)
        return None

    @property
    def id(self) -> str | None:
        """Actor ID."""
        return self._core_actor.id

    @property
    def creator(self) -> str | None:
        """Actor creator."""
        return self._core_actor.creator

    @property
    def passphrase(self) -> str | None:
        """Actor passphrase."""
        return self._core_actor.passphrase

    @property
    def closed(self) -> bool:
        """Whether the account is closed (4.2): its deletion began and it
        refuses every caller. Read from the loaded row, without a store
        read."""
        return self._core_actor.closed

    @property
    def url(self) -> str:
        """Actor URL."""
        if self._core_actor.config and self.id:
            return f"{self._core_actor.config.root}{self.id}"
        return ""

    @property
    def properties(self) -> PropertyStore:
        """Actor properties."""
        if self._property_store is None:
            if (
                not hasattr(self._core_actor, "property")
                or self._core_actor.property is None
            ):
                raise RuntimeError(
                    "Actor properties not available - actor may not be properly initialized"
                )
            self._property_store = PropertyStore(
                self._core_actor.property,
                actor=self._core_actor,
                hooks=self._hooks,
                config=getattr(self._core_actor, "config", None),
            )
        return self._property_store

    @property
    def versions(self) -> "VersionStore":
        """The actor's version history (4.1): explicit snapshots of its
        properties, attributes and list elements. Calls raise
        ``VersioningNotConfigured`` unless ``with_versioning()`` was called;
        see ``docs/guides/version-history.rst``."""
        from ..versions import VersionStore

        if not self.id:
            raise RuntimeError("Actor versions need an actor id")
        # One store per interface: its partition check runs once.
        store = self._version_store
        if store is None or store.actor_id != self.id:
            store = VersionStore(
                self.id,
                getattr(self._core_actor, "config", None),
                property_store=self.properties,
            )
            self._version_store = store
        return store

    @property
    def property_lists(self):
        """Actor property lists for distributed storage with subscription notifications."""
        if self._property_list_store is None:
            # Import here to avoid circular imports
            from ..property import PropertyListStore as CorePropertyListStore
            from .property_store import PropertyListStore

            # Create the core store
            core_store = CorePropertyListStore(
                actor_id=self.id, config=self._core_actor.config
            )
            # Wrap with notification support
            self._property_list_store = PropertyListStore(core_store, self._core_actor)
        return self._property_list_store

    def attribute_lists(self, bucket: str) -> "AttributeListStore":
        """The actor's attribute lists in ``bucket``: the property list
        interface over private storage that never reaches a peer.

        An attribute list registers no subscription diffs (attributes are
        private). Replicas of peers' lists live in the ``remote:{peer_id}``
        buckets; read those through ``RemotePeerStore``. Each call returns a
        fresh store.

        .. code-block:: python

            notes = actor.attribute_lists("app_state").get("notes")
            notes.append({"id": 1, "text": "private"})
        """
        from ..attribute_list_store import AttributeListStore

        return AttributeListStore(
            actor_id=self.id, bucket=bucket, config=self._core_actor.config
        )

    @property
    def trust(self) -> TrustManager:
        """Trust relationship manager."""
        if self._trust_manager is None:
            self._trust_manager = TrustManager(self._core_actor, hooks=self._hooks)
        return self._trust_manager

    @property
    def subscriptions(self) -> SubscriptionManager:
        """Subscription manager."""
        if self._subscription_manager is None:
            self._subscription_manager = SubscriptionManager(
                self._core_actor, hooks=self._hooks
            )
        return self._subscription_manager

    @property
    def services(self):
        """Third-party service client manager."""
        if self._services is None:
            if self._service_registry is None:
                raise RuntimeError(
                    "No service registry available. Configure services using ActingWebApp.add_service() methods."
                )
            # Import fixed after removing init_actingweb
            try:
                from .services.service_registry import ActorServices

                self._services = ActorServices(self, self._service_registry)
            except ImportError as e:
                raise RuntimeError(
                    "ActorServices not available. Service registry functionality requires proper installation."
                ) from e
        return self._services

    @property
    def core_actor(self) -> CoreActor:
        """Access to underlying core actor (for advanced use)."""
        return self._core_actor

    @property
    def config(self):
        """Get the ActingWeb configuration object.

        Returns:
            ActingWeb configuration instance

        Raises:
            RuntimeError: If config is not available
        """
        if not hasattr(self._core_actor, "config") or self._core_actor.config is None:
            raise RuntimeError("Actor config not available")
        return self._core_actor.config

    def delete(self) -> None:
        """Delete this actor and all associated data.

        Note that this does **not** run lifecycle hooks — neither
        ``actor_deleted`` nor ``actor_deleted_complete``. Only the HTTP
        ``DELETE /<actor_id>`` path fires those, and the replacement of an
        unvouched actor at sign-in (``reason="replaced_at_adoption"``), so an
        application deleting an actor programmatically owns its own cleanup. A deletion tombstone *is*
        written either way (see :meth:`get_deletion_status`).
        """
        self._core_actor.delete()

    def modify_creator(self, new_creator: str, *, unvouch: bool = False) -> bool:
        """
        Modify the creator of this actor.

        By default the application vouches for ``new_creator``: the
        ``auth_method`` marker is left as it is. Pass ``unvouch=True`` for an
        address nobody proved (user input): the change then follows
        ``PUT /<id>/trust/trustee``'s rules
        (:meth:`actingweb.actor.Actor.modify_creator_unvouched`), including the
        ``force_email_prop_as_creator`` pin, which refuses (returns False) an
        address other than the stored email.

        Args:
            new_creator: New creator identifier
            unvouch: Unvouch the actor unless the change hands it to nobody new

        Returns:
            True if successful, False otherwise, including for a reserved
            value (``#…``, ``#dup-``; with ``unvouch=True`` also ``system``
            and ``oauth2-system``) and for a closed account (4.2)

        Raises:
            CreatorTaken: with ``with_unique_creator()``, another actor holds
                ``new_creator`` (the integrations answer it with 409)
        """
        from ..db.creator_rules import is_reserved

        if self._core_actor.closed:
            # Its deletion began: the parked creator stays (4.2).
            return False
        if unvouch:
            return self._core_actor.modify_creator_unvouched(new_creator)
        if is_reserved(new_creator):
            # The uniqueness bookkeeping's values; only
            # actingweb-unique-creators writes them, through Actor.modify.
            return False
        return self._rename_vouched(new_creator)

    def _rename_vouched(self, new_creator: str) -> bool:
        """Rename and move a vouched actor's recorded address with it, as one
        atomic backend operation (``DbActor.rename_creator``, 4.0).

        The ``_internal`` bucket and the actor row are read afresh, then one
        operation moves, together: the creator (only if it is still the one
        read), its uniqueness record, the recorded address
        (``vouched_creator``, when the actor has one), a 3.15 pending value
        (removed), and under ``force_email_prop_as_creator`` for a rename to
        an address the stored email; all of it only while ``auth_method``
        holds the value read. No snapshot shows the actor vouched under
        neither address.

        Returns True once renamed. False, with nothing moved, when the row or
        the marker changed since the read, when the bucket could not be read
        (unread, a vouched actor would look unvouched and its vouch would not
        move), and under the pin for a creator that is not an address.
        Raises ``CreatorTaken`` (another actor holds the address) and
        ``DbError`` with nothing moved; after a fault whose outcome is
        unknown the row is read strictly, and a creator that landed answers
        True. An actor that is unvouched, or vouched before 4.0 (no
        recorded address), is renamed as it is.
        """
        from ..attribute import InternalStore
        from ..creator_sync import adopt_rename, after_rename, marker_of, vouch_entries
        from ..db import get_actor, get_attribute
        from ..db.creator_rename import AttrWrite, RenameOutcome
        from ..db.creator_rules import normalise_creator
        from ..db.exceptions import AttributeKeyCollision, CreatorTaken, DbError

        config = self._core_actor.config
        if not self.id or config is None or self._core_actor.store is None:
            return self._core_actor.modify(creator=new_creator)
        # Read afresh: a sign-in since this actor was loaded may have vouched
        # it, and a cached copy would rename it without moving that vouch.
        store = InternalStore(actor_id=self.id, config=config, owner=self._core_actor)
        if not store.loaded:
            logger.error(
                f"Actor {self.id}: its _internal bucket could not be read; "
                "rename refused"
            )
            return False
        self._core_actor.store = store
        target = normalise_creator(new_creator)
        handle = get_actor(config)
        row = handle.get(actor_id=self.id)
        if not row:
            return False
        current = row.get("creator")
        stored_email = store.email
        pinned = (
            config.force_email_prop_as_creator
            and isinstance(stored_email, str)
            and bool(stored_email)
        )
        if pinned and "@" not in target:
            logger.error(
                f"Actor {self.id}: {target} is not an address and the creator is "
                "pinned to the stored email; rename refused"
            )
            return False
        internal: list[AttrWrite] = []
        if config.force_email_prop_as_creator and "@" in target:
            # Also when none was stored: a sign-in seeding a missing email
            # from the creator it loaded must lose to this rename.
            internal.append(AttrWrite("email", target))
        internal.extend(vouch_entries(store, target))
        try:
            outcome = handle.rename_creator(
                self.id,
                expected=current,
                creator=target,
                internal=internal,
                marker=marker_of(store),
            )
        except (CreatorTaken, AttributeKeyCollision):
            raise
        except DbError:
            # Nothing is known: the operation is atomic, so the row and, when
            # it wrote one, the email say.
            again = get_actor(config)
            after = again.get(actor_id=self.id)
            email_write = next((w for w in internal if w.name == "email"), None)
            landed = bool(after) and normalise_creator(after.get("creator")) == target
            if landed and email_write is not None:
                stored = get_attribute(config).get_attr_strict(
                    self.id, "_internal", "email"
                )
                landed = isinstance(stored, dict) and stored.get("data") == (
                    email_write.value
                )
            if landed:
                adopt_rename(self._core_actor, again, target)
                self._core_actor.store = InternalStore(
                    actor_id=self.id, config=config, owner=self._core_actor
                )
                return True
            raise
        if outcome is not RenameOutcome.APPLIED:
            logger.warning(
                f"Actor {self.id}: rename to {target} not applied ({outcome.value})"
            )
            return False
        after_rename(store, handle, internal, target)
        return True

    def is_vouched(self) -> bool:
        """Whether some party vouched for this actor's current creator.

        True when a provider sign-in, the operator
        (``actingweb-mark-actors-vouched``) or the application (``app``)
        vouched for the address the actor's creator is now, and its email
        verification is not pending. A marker being present is not the test:
        ``factory`` and ``email_unverified`` are markers that do not vouch,
        and a creator renamed since the vouch (``Actor.modify(creator=...)``)
        reads unvouched. A marker written before 4.0 recorded the address
        vouches for whatever the creator is. An unvouched actor is cleaned
        or replaced at the next sign-in that proves its address.

        Reads the actor's ``_internal`` bucket afresh (one read).

        Raises:
            DbError: the marker could not be read; a fault never reads as
                unvouched (or vouched).
        """
        from ..attribute import InternalStore
        from ..db.exceptions import DbError
        from ..oauth2 import is_vouched_store

        store = InternalStore(actor_id=self.id, config=self._core_actor.config)
        if not store.loaded:
            raise DbError("vouch marker read", self.id)
        return is_vouched_store(store, self.creator or "")

    def is_valid(self) -> bool:
        """Check if this actor is valid (has ID and exists)."""
        return self.id is not None and len(self.id) > 0

    def is_owner(self) -> bool:
        """Check if current user is the owner of this actor."""
        # This is a placeholder implementation
        # In a real implementation, this would check authentication context
        return True

    def refresh(self) -> bool:
        """Refresh actor data from storage."""
        if self.id is None:
            return False
        actor_data = self._core_actor.get(actor_id=self.id)
        return actor_data is not None and len(actor_data) > 0

    def get_peer_info(self, peer_url: str) -> dict[str, Any]:
        """
        Get information about a peer actor.

        Args:
            peer_url: URL of the peer actor

        Returns:
            Dictionary with peer information
        """
        return self._core_actor.get_peer_info(peer_url)

    def as_peer(
        self, peer_id: str, trust_relationship: dict[str, Any] | None = None
    ) -> "AuthenticatedActorView":
        """Create a view of this actor as seen by a peer.

        All operations on this view will have permission checks enforced
        based on the peer's trust relationship.

        Args:
            peer_id: The peer actor's ID
            trust_relationship: Optional trust relationship data

        Returns:
            AuthenticatedActorView with permission enforcement

        Example:
            peer_view = actor.as_peer("peer123", trust_data)
            peer_view.properties["shared_data"] = value  # Permission checked
        """
        from .authenticated_views import AuthContext, AuthenticatedActorView

        auth_context = AuthContext(
            peer_id=peer_id,
            trust_relationship=trust_relationship,
        )
        return AuthenticatedActorView(self, auth_context, self._hooks)

    def as_client(
        self, client_id: str, trust_relationship: dict[str, Any] | None = None
    ) -> "AuthenticatedActorView":
        """Create a view of this actor as seen by an OAuth2/MCP client.

        All operations on this view will have permission checks enforced
        based on the client's trust relationship.

        Args:
            client_id: The OAuth2/MCP client ID
            trust_relationship: Optional trust relationship data

        Returns:
            AuthenticatedActorView with permission enforcement

        Example:
            client_view = actor.as_client("mcp_client_123", trust_data)
            client_view.properties["user_data"] = value  # Permission checked
        """
        from .authenticated_views import AuthContext, AuthenticatedActorView

        auth_context = AuthContext(
            client_id=client_id,
            trust_relationship=trust_relationship,
        )
        return AuthenticatedActorView(self, auth_context, self._hooks)

    def to_dict(self) -> dict[str, Any]:
        """
        Convert actor to dictionary representation.

        Returns:
            Dictionary with actor data
        """
        return {
            "id": self.id,
            "creator": self.creator,
            "url": self.url,
            "properties": self.properties.to_dict(),
            "trust_relationships": len(self.trust.relationships),
            "subscriptions": len(self.subscriptions.all_subscriptions),
        }

    def __str__(self) -> str:
        """String representation of actor."""
        return f"Actor(id={self.id}, creator={self.creator})"

    def __repr__(self) -> str:
        """Detailed representation of actor."""
        return f"ActorInterface(id={self.id}, creator={self.creator}, url={self.url})"
