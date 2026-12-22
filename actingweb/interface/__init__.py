"""
Modern developer interface for ActingWeb library.

This module provides a clean, fluent API for building ActingWeb applications
with improved developer experience.
"""

from ..attribute_list_store import AttributeListStore
from ..callback_processor import CallbackProcessor, CallbackType, ProcessResult
from ..db.exceptions import (
    DeferredDeletionNotConfigured,
    DeletionDeferred,
    DeletionInProgress,
    DeletionNotBegun,
    DeletionRefused,
)
from ..deletion import (
    DeletionRecord,
    DeletionState,
    DeletionStatus,
    get_deletion_status,
)
from ..peer_capabilities import PeerCapabilities
from ..remote_storage import RemotePeerStore, get_remote_bucket
from ..subscription_config import SubscriptionProcessingConfig
from .actor_interface import ActorInterface
from .app import (
    ActingWebApp,
    AttributeSchemaNotReady,
    EmailAsCreatorNotReady,
    PropertyLookupNotReady,
    PropertySchemaNotReady,
    StoreLayoutNewer,
    StoreNotReady,
    UniqueCreatorNotReady,
)
from .authenticated_views import (
    AuthContext,
    AuthenticatedActorView,
    AuthenticatedPropertyListStore,
    AuthenticatedPropertyStore,
    AuthenticatedSubscriptionManager,
    PermissionError,
)
from .hooks import (
    HookMetadata,
    HookRegistry,
    action_hook,
    app_callback_hook,
    callback_hook,
    get_hook_metadata,
    lifecycle_hook,
    method_hook,
    property_hook,
    subscription_hook,
)
from .property_store import PropertyStore
from .subscription_manager import (
    PeerSubscriptions,
    PeerSyncResult,
    SubscriptionInfo,
    SubscriptionManager,
    SubscriptionSyncResult,
)
from .trust_manager import TrustManager

__all__ = [
    "ActingWebApp",
    "AttributeListStore",
    "AttributeSchemaNotReady",
    "EmailAsCreatorNotReady",
    "StoreLayoutNewer",
    "PropertyLookupNotReady",
    "PropertySchemaNotReady",
    "StoreNotReady",
    "UniqueCreatorNotReady",
    "ActorInterface",
    "DeletionStatus",
    "get_deletion_status",
    "DeletionRecord",
    "DeletionState",
    "DeletionInProgress",
    "DeletionDeferred",
    "DeletionRefused",
    "DeferredDeletionNotConfigured",
    "DeletionNotBegun",
    "PropertyStore",
    "TrustManager",
    "SubscriptionManager",
    "HookRegistry",
    "HookMetadata",
    "get_hook_metadata",
    "property_hook",
    "callback_hook",
    "app_callback_hook",
    "subscription_hook",
    "method_hook",
    "action_hook",
    "lifecycle_hook",
    # Authenticated views
    "AuthContext",
    "AuthenticatedActorView",
    "AuthenticatedPropertyStore",
    "AuthenticatedPropertyListStore",
    "AuthenticatedSubscriptionManager",
    "PermissionError",
    # Subscription processing
    "CallbackProcessor",
    "ProcessResult",
    "CallbackType",
    "RemotePeerStore",
    "get_remote_bucket",
    "PeerCapabilities",
    "SubscriptionProcessingConfig",
    # Sync API types
    "SubscriptionSyncResult",
    "PeerSubscriptions",
    "PeerSyncResult",
    "SubscriptionInfo",
]


def __getattr__(name: str) -> object:
    """``FanOutManager`` and ``FanOutResult`` were removed in 4.0: their
    import raises with the migration pointer instead of a bare error."""
    if name in ("FanOutManager", "FanOutResult"):
        from ..config import FANOUT_REMOVED

        raise ImportError(FANOUT_REMOVED.format(what=f"actingweb.interface.{name}"))
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
