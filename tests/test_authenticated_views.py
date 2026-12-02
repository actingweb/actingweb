"""
Unit tests for authenticated views and permission enforcement.
"""

from unittest.mock import MagicMock, Mock, patch

import pytest

from actingweb.interface.authenticated_views import (
    AuthContext,
    AuthenticatedActorView,
    AuthenticatedPropertyListStore,
    AuthenticatedPropertyStore,
    PermissionError,
    _PermissionEnforcingListView,
)
from actingweb.permission_evaluator import PermissionResult
from tests._grant_fakes import StubEvaluator


class TestAuthContext:
    """Test AuthContext class."""

    def test_peer_context(self):
        """Test peer authentication context."""
        ctx = AuthContext(
            peer_id="peer123", trust_relationship={"relationship": "friend"}
        )
        assert ctx.peer_id == "peer123"
        assert ctx.accessor_id == "peer123"
        assert ctx.is_peer is True
        assert ctx.is_client is False

    def test_client_context(self):
        """Test client authentication context."""
        ctx = AuthContext(
            client_id="client123", trust_relationship={"client_name": "MCP"}
        )
        assert ctx.client_id == "client123"
        assert ctx.accessor_id == "client123"
        assert ctx.is_peer is False
        assert ctx.is_client is True

    def test_accessor_id_prefers_peer(self):
        """Test that accessor_id returns peer_id when both are present."""
        ctx = AuthContext(peer_id="peer123", client_id="client123")
        assert ctx.accessor_id == "peer123"


class TestAuthenticatedActorView:
    """Test AuthenticatedActorView creation."""

    def test_as_peer_creates_authenticated_view(self):
        """Test actor.as_peer() creates an authenticated view."""
        mock_actor = Mock()
        mock_actor.id = "actor123"
        mock_actor.creator = "user@example.com"
        mock_actor.url = "https://example.com/actor123"
        mock_actor._core_actor = Mock()
        mock_actor._core_actor.config = None

        from actingweb.interface.actor_interface import ActorInterface

        # Mock the ActorInterface
        with patch.object(ActorInterface, "__init__", return_value=None):
            actor_interface = Mock(spec=ActorInterface)
            actor_interface.id = "actor123"
            actor_interface.creator = "user@example.com"
            actor_interface.url = "https://example.com/actor123"
            actor_interface._core_actor = mock_actor._core_actor
            actor_interface.properties = Mock()
            actor_interface.property_lists = Mock()
            actor_interface.subscriptions = Mock()
            actor_interface.trust = Mock()

            # Create authenticated view
            auth_view = AuthenticatedActorView(
                actor_interface,
                AuthContext(peer_id="peer123"),
                hooks=None,
            )

            assert auth_view.id == "actor123"
            assert auth_view.auth_context.peer_id == "peer123"
            assert auth_view.auth_context.is_peer is True

    def test_as_client_creates_authenticated_view(self):
        """Test actor.as_client() creates an authenticated view."""
        mock_actor = Mock()
        mock_actor.id = "actor123"
        mock_actor.creator = "user@example.com"
        mock_actor.url = "https://example.com/actor123"
        mock_actor._core_actor = Mock()
        mock_actor._core_actor.config = None

        from actingweb.interface.actor_interface import ActorInterface

        with patch.object(ActorInterface, "__init__", return_value=None):
            actor_interface = Mock(spec=ActorInterface)
            actor_interface.id = "actor123"
            actor_interface._core_actor = mock_actor._core_actor
            actor_interface.properties = Mock()
            actor_interface.property_lists = Mock()
            actor_interface.subscriptions = Mock()
            actor_interface.trust = Mock()

            auth_view = AuthenticatedActorView(
                actor_interface,
                AuthContext(client_id="mcp_client_123"),
                hooks=None,
            )

            assert auth_view.id == "actor123"
            assert auth_view.auth_context.client_id == "mcp_client_123"
            assert auth_view.auth_context.is_client is True

    def test_auth_context_accessor_id_returns_peer_or_client(self):
        """Test auth_context.accessor_id returns correct identifier."""
        mock_actor = Mock()
        mock_actor._core_actor = Mock()
        mock_actor._core_actor.config = None

        from actingweb.interface.actor_interface import ActorInterface

        with patch.object(ActorInterface, "__init__", return_value=None):
            actor_interface = Mock(spec=ActorInterface)
            actor_interface._core_actor = mock_actor._core_actor
            actor_interface.properties = Mock()

            # Peer access
            peer_view = AuthenticatedActorView(
                actor_interface,
                AuthContext(peer_id="peer123"),
                hooks=None,
            )
            assert peer_view.auth_context.accessor_id == "peer123"

            # Client access
            client_view = AuthenticatedActorView(
                actor_interface,
                AuthContext(client_id="client123"),
                hooks=None,
            )
            assert client_view.auth_context.accessor_id == "client123"

    def test_auth_context_is_peer_and_is_client_properties(self):
        """Test auth_context.is_peer and is_client properties."""
        mock_actor = Mock()
        mock_actor._core_actor = Mock()
        mock_actor._core_actor.config = None

        from actingweb.interface.actor_interface import ActorInterface

        with patch.object(ActorInterface, "__init__", return_value=None):
            actor_interface = Mock(spec=ActorInterface)
            actor_interface._core_actor = mock_actor._core_actor
            actor_interface.properties = Mock()

            peer_view = AuthenticatedActorView(
                actor_interface,
                AuthContext(peer_id="peer123"),
                hooks=None,
            )
            assert peer_view.auth_context.is_peer is True
            assert peer_view.auth_context.is_client is False

            client_view = AuthenticatedActorView(
                actor_interface,
                AuthContext(client_id="client123"),
                hooks=None,
            )
            assert client_view.auth_context.is_peer is False
            assert client_view.auth_context.is_client is True


class TestAuthenticatedPropertyStore:
    """Test AuthenticatedPropertyStore permission enforcement."""

    def test_authenticated_property_read_checks_permission(self):
        """Test that reading a property checks permission."""
        mock_store = Mock()
        mock_store.__getitem__ = Mock(return_value="value")

        auth_context = AuthContext(peer_id="peer123")
        mock_config = Mock()  # Provide a config so permission checking is enabled

        with patch(
            "actingweb.interface.authenticated_views.get_permission_evaluator"
        ) as mock_get_evaluator:
            mock_evaluator = StubEvaluator()
            mock_evaluator.evaluate_property_access = Mock(
                return_value=PermissionResult.ALLOWED
            )
            mock_get_evaluator.return_value = mock_evaluator

            auth_store = AuthenticatedPropertyStore(
                mock_store, auth_context, "actor123", mock_config
            )
            result = auth_store["test_key"]

            # Verify permission was checked
            mock_evaluator.evaluate_property_access.assert_called_once_with(
                "actor123", "peer123", "test_key", "read"
            )
            assert result == "value"

    def test_authenticated_property_write_checks_permission(self):
        """Test that writing a property checks permission."""
        mock_store = Mock()
        mock_store.__setitem__ = Mock()

        auth_context = AuthContext(peer_id="peer123")
        mock_config = Mock()

        with patch(
            "actingweb.interface.authenticated_views.get_permission_evaluator"
        ) as mock_get_evaluator:
            mock_evaluator = StubEvaluator()
            mock_evaluator.evaluate_property_access = Mock(
                return_value=PermissionResult.ALLOWED
            )
            mock_get_evaluator.return_value = mock_evaluator

            auth_store = AuthenticatedPropertyStore(
                mock_store, auth_context, "actor123", mock_config
            )
            auth_store["test_key"] = "new_value"

            # Verify permission was checked
            mock_evaluator.evaluate_property_access.assert_called_once_with(
                "actor123", "peer123", "test_key", "write"
            )
            mock_store.__setitem__.assert_called_once_with("test_key", "new_value")

    def test_authenticated_property_delete_checks_permission(self):
        """Test that deleting a property checks permission."""
        mock_store = Mock()
        mock_store.__delitem__ = Mock()

        auth_context = AuthContext(peer_id="peer123")
        mock_config = Mock()

        with patch(
            "actingweb.interface.authenticated_views.get_permission_evaluator"
        ) as mock_get_evaluator:
            mock_evaluator = StubEvaluator()
            mock_evaluator.evaluate_property_access = Mock(
                return_value=PermissionResult.ALLOWED
            )
            mock_get_evaluator.return_value = mock_evaluator

            auth_store = AuthenticatedPropertyStore(
                mock_store, auth_context, "actor123", mock_config
            )
            del auth_store["test_key"]

            # Verify permission was checked
            mock_evaluator.evaluate_property_access.assert_called_once_with(
                "actor123", "peer123", "test_key", "delete"
            )
            mock_store.__delitem__.assert_called_once_with("test_key")

    def test_permission_error_raised_when_denied(self):
        """Test that PermissionError is raised when access is denied."""
        mock_store = Mock()

        auth_context = AuthContext(peer_id="peer123")
        mock_config = Mock()

        with patch(
            "actingweb.interface.authenticated_views.get_permission_evaluator"
        ) as mock_get_evaluator:
            mock_evaluator = StubEvaluator()
            mock_evaluator.evaluate_property_access = Mock(
                return_value=PermissionResult.DENIED
            )
            mock_get_evaluator.return_value = mock_evaluator

            auth_store = AuthenticatedPropertyStore(
                mock_store, auth_context, "actor123", mock_config
            )

            with pytest.raises(PermissionError):
                _ = auth_store["test_key"]

    def test_owner_mode_has_no_permission_checks(self):
        """Test that owner mode (no accessor_id) allows all access."""
        mock_store = Mock()
        mock_store.__getitem__ = Mock(return_value="value")
        mock_store.__setitem__ = Mock()

        # No accessor_id = owner mode
        auth_context = AuthContext()

        with patch(
            "actingweb.interface.authenticated_views.get_permission_evaluator"
        ) as mock_get_evaluator:
            mock_evaluator = StubEvaluator()
            mock_get_evaluator.return_value = mock_evaluator

            auth_store = AuthenticatedPropertyStore(
                mock_store, auth_context, "actor123", None
            )

            # Read and write should work without permission checks
            _ = auth_store["test_key"]  # Just verify no error
            auth_store["test_key"] = "new_value"

            # Evaluator should not be called
            mock_evaluator.evaluate_property_access.assert_not_called()

    def test_authenticated_view_filters_iterable_properties(self):
        """Test that __iter__ filters properties to accessible ones."""
        mock_store = Mock()
        mock_store.__iter__ = Mock(
            return_value=iter(["public_key", "private_key", "config"])
        )

        auth_context = AuthContext(peer_id="peer123")
        mock_config = Mock()

        with patch(
            "actingweb.interface.authenticated_views.get_permission_evaluator"
        ) as mock_get_evaluator:
            mock_evaluator = StubEvaluator()

            # Allow public_key and config, deny private_key
            def evaluate_side_effect(actor_id, accessor_id, key, operation):
                if key == "private_key":
                    return PermissionResult.DENIED
                return PermissionResult.ALLOWED

            mock_evaluator.evaluate_property_access = Mock(
                side_effect=evaluate_side_effect
            )
            mock_get_evaluator.return_value = mock_evaluator

            auth_store = AuthenticatedPropertyStore(
                mock_store, auth_context, "actor123", mock_config
            )

            accessible_keys = list(auth_store)

            # Should only include accessible keys
            assert "public_key" in accessible_keys
            assert "config" in accessible_keys
            assert "private_key" not in accessible_keys


@pytest.mark.parametrize("peer_id", ["peer123", None])
def test_the_property_view_has_no_conditional_write(peer_id):
    """4.1 (version history plan): the conditional property writes are on
    the owner's ``actor.properties`` only. The views handed to hooks and
    tools for a peer, or for the owner, have none of the three names, so a
    caller cannot reach the store unchecked through them."""
    real = Mock()
    auth_store = AuthenticatedPropertyStore(
        real, AuthContext(peer_id=peer_id), "actor123", Mock()
    )
    for name in ("replace_if_equal", "set_if_absent", "delete_if_equal"):
        with pytest.raises(AttributeError):
            getattr(auth_store, name)
    real.assert_not_called()
    assert not real.method_calls


def _list_store_evaluator(mock_get_evaluator, permission_by_op):
    """Configure the patched get_permission_evaluator() to resolve
    permission per-operation via `permission_by_op` (a dict or a callable
    op -> PermissionResult)."""
    mock_evaluator = StubEvaluator()
    if callable(permission_by_op):
        resolver = permission_by_op
    else:

        def resolver(actor_id, accessor_id, name, operation):
            return permission_by_op.get(operation, PermissionResult.DENIED)

    mock_evaluator.evaluate_property_access = Mock(side_effect=resolver)
    mock_get_evaluator.return_value = mock_evaluator
    return mock_evaluator


class TestAuthenticatedPropertyListStore:
    """Test AuthenticatedPropertyListStore / _PermissionEnforcingListView
    permission enforcement (Phase 2 of the v2 list read cost release:
    __getattr__ previously checked only `read` and then returned the raw,
    fully-mutable NotifyingListProperty)."""

    def _make_store(self, mock_get_evaluator, permission_by_op):
        mock_list_prop = MagicMock()
        mock_list_prop.to_list = Mock(return_value=["a", "b"])
        mock_store = Mock()
        mock_store.notes = mock_list_prop

        _list_store_evaluator(mock_get_evaluator, permission_by_op)

        auth_context = AuthContext(peer_id="peer123")
        auth_store = AuthenticatedPropertyListStore(
            mock_store, auth_context, "actor123", Mock()
        )
        return auth_store, mock_list_prop

    def test_read_only_context_can_read_but_not_mutate(self):
        with patch(
            "actingweb.interface.authenticated_views.get_permission_evaluator"
        ) as mock_get_evaluator:
            auth_store, mock_list_prop = self._make_store(
                mock_get_evaluator, {"read": PermissionResult.ALLOWED}
            )
            notes = auth_store.notes  # "read" check passes here

            assert notes.to_list() == ["a", "b"]

            with pytest.raises(PermissionError):
                notes.append("x")
            with pytest.raises(PermissionError):
                notes[0] = "y"
            with pytest.raises(PermissionError):
                del notes[0]
            with pytest.raises(PermissionError):
                notes.clear()
            with pytest.raises(PermissionError):
                notes.delete()

        mock_list_prop.append.assert_not_called()
        mock_list_prop.__setitem__.assert_not_called()
        mock_list_prop.__delitem__.assert_not_called()
        mock_list_prop.clear.assert_not_called()
        mock_list_prop.delete.assert_not_called()

    def test_write_permitted_context_succeeds(self):
        with patch(
            "actingweb.interface.authenticated_views.get_permission_evaluator"
        ) as mock_get_evaluator:
            auth_store, mock_list_prop = self._make_store(
                mock_get_evaluator,
                {
                    "read": PermissionResult.ALLOWED,
                    "write": PermissionResult.ALLOWED,
                    "delete": PermissionResult.ALLOWED,
                },
            )
            notes = auth_store.notes

            notes.append("x")
            notes[0] = "y"
            del notes[0]
            notes.clear()
            notes.delete()

        mock_list_prop.append.assert_called_once_with("x")
        mock_list_prop.__setitem__.assert_called_once_with(0, "y")
        mock_list_prop.__delitem__.assert_called_once_with(0)
        mock_list_prop.clear.assert_called_once_with()
        mock_list_prop.delete.assert_called_once_with()

    def test_delete_by_name_deletes_and_returns_true(self):
        with patch(
            "actingweb.interface.authenticated_views.get_permission_evaluator"
        ) as mock_get_evaluator:
            _list_store_evaluator(
                mock_get_evaluator, {"delete": PermissionResult.ALLOWED}
            )
            mock_list_prop = MagicMock()
            mock_store = Mock()
            mock_store.notes = mock_list_prop
            auth_store = AuthenticatedPropertyListStore(
                mock_store, AuthContext(peer_id="peer123"), "actor123", Mock()
            )

            result = auth_store.delete("notes")

        assert result is True
        mock_list_prop.delete.assert_called_once_with()

    def test_delete_by_name_denied(self):
        with patch(
            "actingweb.interface.authenticated_views.get_permission_evaluator"
        ) as mock_get_evaluator:
            _list_store_evaluator(mock_get_evaluator, {})  # everything denied
            mock_store = Mock()
            auth_store = AuthenticatedPropertyListStore(
                mock_store, AuthContext(peer_id="peer123"), "actor123", Mock()
            )

            with pytest.raises(PermissionError):
                auth_store.delete("notes")

    def test_create_method_no_longer_exists(self):
        """`create()` never worked -- it resolved through
        PropertyListStore.__getattr__ to a NotifyingListProperty and called
        it, raising TypeError after the permission check passed. Removed
        rather than fixed: lists are created lazily on first write."""
        assert not hasattr(AuthenticatedPropertyListStore, "create")

    def test_proxy_surface_matches_notifying_list_property(self):
        """A method added to NotifyingListProperty without a matching entry
        on the proxy is unreachable through actor.property_lists.<name>."""
        from actingweb.interface.property_store import NotifyingListProperty

        dunders = {"__len__", "__getitem__", "__iter__", "__setitem__", "__delitem__"}

        def public_surface(cls):
            return {
                name
                for name in vars(cls)
                if not name.startswith("_") or name in dunders
            }

        assert public_surface(_PermissionEnforcingListView) == public_surface(
            NotifyingListProperty
        )


# Every mutator on _PermissionEnforcingListView, with the permission it
# must enforce and a canonical invocation. TestPermissionProxyEnforcement
# below proves each one both denies (without touching storage) and
# delegates when granted -- and its completeness test forces this table to
# stay in sync with the proxy, so a method added to the proxy without a
# classification here fails the suite rather than shipping ungated.
_PROXY_MUTATORS = {
    "__setitem__": ("write", lambda v: v.__setitem__(0, "x")),
    "__delitem__": ("delete", lambda v: v.__delitem__(0)),
    "set_description": ("write", lambda v: v.set_description("d")),
    "set_explanation": ("write", lambda v: v.set_explanation("e")),
    "append": ("write", lambda v: v.append("x")),
    "append_once": ("write", lambda v: v.append_once("x", key="k")),
    "extend": ("write", lambda v: v.extend(["x"])),
    "clear": ("delete", lambda v: v.clear()),
    "delete": ("delete", lambda v: v.delete()),
    "pop": ("write", lambda v: v.pop()),
    "insert": ("write", lambda v: v.insert(0, "x")),
    "remove": ("write", lambda v: v.remove("x")),
    "delete_by_handle": ("write", lambda v: v.delete_by_handle(Mock())),
    "update_by_handle": ("write", lambda v: v.update_by_handle(Mock(), "x")),
    "remove_where": ("delete", lambda v: v.remove_where("k", "v")),
    "update_where": ("write", lambda v: v.update_where("k", "v", "x")),
    "compact": ("write", lambda v: v.compact()),
    "repair_keys": ("write", lambda v: v.repair_keys()),
    "sweep_span_orphans": ("write", lambda v: v.sweep_span_orphans()),
    "migrate_to_v2": ("write", lambda v: v.migrate_to_v2()),
    "refresh_head_fields": ("write", lambda v: v.refresh_head_fields(Mock())),
}

# The proxy methods that deliberately carry no check: `read` was already
# enforced by AuthenticatedPropertyListStore.__getattr__ before the view
# was constructed.
_PROXY_READS = {
    "__len__",
    "__getitem__",
    "__iter__",
    "get_description",
    "get_explanation",
    "get_metadata",
    "to_list",
    "to_indexed_list",
    "prime_from_rows",
    "to_list_from_rows",
    "slice",
    "index",
    "count",
    "find",
    "find_all",
    "items_with_handles",
    "items_with_handles_from_rows",
    "page",
    "item_at",
    "sizes_from_rows",
    "check_item_size",
    "verify",
}


class TestPermissionProxyEnforcement:
    """The surface test above proves name parity; these prove the thing
    Phase 2 actually exists for -- that every mutator on the proxy calls
    _check with the right permission before delegating. A proxy method
    that delegates without checking passes the surface test and fails
    here."""

    def _make_view(self, mock_get_evaluator, permission_by_op):
        mock_list_prop = MagicMock()
        mock_store = Mock()
        mock_store.notes = mock_list_prop
        _list_store_evaluator(mock_get_evaluator, permission_by_op)
        auth_context = AuthContext(peer_id="peer123")
        auth_store = AuthenticatedPropertyListStore(
            mock_store, auth_context, "actor123", Mock()
        )
        return auth_store.notes, mock_list_prop

    def test_every_proxy_method_is_classified(self):
        """Forces the two tables above to track the proxy exactly: a new
        method must be declared a read or a mutator to land."""
        proxy_methods = {
            name
            for name, member in vars(_PermissionEnforcingListView).items()
            if callable(member) and name not in {"__init__", "_check"}
        }
        assert proxy_methods == _PROXY_READS | set(_PROXY_MUTATORS)
        assert not (_PROXY_READS & set(_PROXY_MUTATORS))

    @pytest.mark.parametrize(
        "method,required,invoke",
        [(m, req, inv) for m, (req, inv) in sorted(_PROXY_MUTATORS.items())],
        ids=sorted(_PROXY_MUTATORS),
    )
    def test_mutator_denied_without_its_permission_and_storage_untouched(
        self, method, required, invoke
    ):
        """Grant everything EXCEPT the permission the mutator requires --
        so a mutator gated on the wrong (granted) permission fails this
        test, not just an all-denied one."""
        granted = ({"read", "write", "delete"} - {required}) | {"read"}
        with patch(
            "actingweb.interface.authenticated_views.get_permission_evaluator"
        ) as mock_get_evaluator:
            view, mock_list_prop = self._make_view(
                mock_get_evaluator,
                dict.fromkeys(granted, PermissionResult.ALLOWED),
            )
            with pytest.raises(PermissionError):
                invoke(view)

        getattr(mock_list_prop, method).assert_not_called()

    @pytest.mark.parametrize(
        "method,required,invoke",
        [(m, req, inv) for m, (req, inv) in sorted(_PROXY_MUTATORS.items())],
        ids=sorted(_PROXY_MUTATORS),
    )
    def test_mutator_delegates_exactly_once_when_granted(
        self, method, required, invoke
    ):
        with patch(
            "actingweb.interface.authenticated_views.get_permission_evaluator"
        ) as mock_get_evaluator:
            view, mock_list_prop = self._make_view(
                mock_get_evaluator,
                {
                    "read": PermissionResult.ALLOWED,
                    required: PermissionResult.ALLOWED,
                },
            )
            invoke(view)

        assert getattr(mock_list_prop, method).call_count == 1

    def test_page_needs_read_and_reads_nothing_when_denied(self):
        """Bounded read plan, AC-16: without read the list is refused before
        any storage read; with it, the caller gets the owner's page."""
        with patch(
            "actingweb.interface.authenticated_views.get_permission_evaluator"
        ) as mock_get_evaluator:
            mock_list_prop = MagicMock()
            mock_store = Mock()
            mock_store.notes = mock_list_prop
            _list_store_evaluator(mock_get_evaluator, {})  # read denied
            auth_store = AuthenticatedPropertyListStore(
                mock_store, AuthContext(peer_id="peer123"), "actor123", Mock()
            )
            with pytest.raises(PermissionError):
                auth_store.notes.page(5)
        mock_list_prop.page.assert_not_called()

        with patch(
            "actingweb.interface.authenticated_views.get_permission_evaluator"
        ) as mock_get_evaluator:
            view, mock_list_prop = self._make_view(
                mock_get_evaluator, {"read": PermissionResult.ALLOWED}
            )
            got = view.page(5, before="m1.x", resolve=False)
        assert got is mock_list_prop.page.return_value
        mock_list_prop.page.assert_called_once_with(
            5, before="m1.x", after=None, resolve=False
        )
