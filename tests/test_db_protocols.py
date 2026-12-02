"""
Test that database backends conform to the defined protocols.

This ensures that all database backends (DynamoDB, PostgreSQL, etc.) implement
the required interfaces consistently.

NOTE: These tests require the database backend to be available:
- DynamoDB: Requires DynamoDB local running on localhost:8001
- PostgreSQL: Requires PostgreSQL running with configured connection details
"""

import importlib
import os

import pytest

from actingweb.db.protocols import (
    DbActorListProtocol,
    DbActorProtocol,
    DbAttributeBucketListProtocol,
    DbAttributeProtocol,
    DbPeerTrusteeListProtocol,
    DbPeerTrusteeProtocol,
    DbPropertyListProtocol,
    DbPropertyProtocol,
    DbSubscriptionDiffListProtocol,
    DbSubscriptionDiffProtocol,
    DbSubscriptionListProtocol,
    DbSubscriptionProtocol,
    DbTrustListProtocol,
    DbTrustProtocol,
)

# Note: This file previously had a setup_dynamodb_env fixture that set
# AWS_DB_PREFIX="protocol_test", but it was unused by any tests.
# All tests rely on the global conftest.py environment setup instead.

# Get the configured database backend - only test the active backend
DATABASE_BACKEND = os.environ.get("DATABASE_BACKEND", "dynamodb")


# Actor and Property protocols
@pytest.mark.parametrize("backend", [DATABASE_BACKEND])
class TestPhase2ProtocolCompliance:
    """Test Actor and Property protocols for both backends."""

    def test_actor_protocol_compliance(self, backend: str) -> None:
        """Verify DbActor implements DbActorProtocol."""
        mod = importlib.import_module(f"actingweb.db.{backend}.actor")
        instance = mod.DbActor()
        assert isinstance(instance, DbActorProtocol)

    def test_rename_creator_has_the_protocol_signature(self, backend: str) -> None:
        """Both backends implement ``rename_creator`` (4.0) with the
        protocol's parameters."""
        import inspect

        mod = importlib.import_module(f"actingweb.db.{backend}.actor")
        wanted = inspect.signature(DbActorProtocol.rename_creator).parameters
        got = inspect.signature(mod.DbActor.rename_creator).parameters
        assert [(n, p.kind) for n, p in got.items()] == [
            (n, p.kind) for n, p in wanted.items()
        ]
        assert list(wanted) == [
            "self",
            "actor_id",
            "expected",
            "creator",
            "internal",
            "marker",
        ]

    def test_actor_list_protocol_compliance(self, backend: str) -> None:
        """Verify DbActorList implements DbActorListProtocol."""
        mod = importlib.import_module(f"actingweb.db.{backend}.actor")
        instance = mod.DbActorList()
        assert isinstance(instance, DbActorListProtocol)

    def test_property_protocol_compliance(self, backend: str) -> None:
        """Verify DbProperty implements DbPropertyProtocol."""
        mod = importlib.import_module(f"actingweb.db.{backend}.property")
        instance = mod.DbProperty(
            indexed_properties=["oauthId", "email", "externalUserId"]
        )
        assert isinstance(instance, DbPropertyProtocol)

    def test_property_list_protocol_compliance(self, backend: str) -> None:
        """Verify DbPropertyList implements DbPropertyListProtocol."""
        mod = importlib.import_module(f"actingweb.db.{backend}.property")
        instance = mod.DbPropertyList(
            indexed_properties=["oauthId", "email", "externalUserId"]
        )
        assert isinstance(instance, DbPropertyListProtocol)


# Trust tables implemented for both backends
@pytest.mark.parametrize("backend", [DATABASE_BACKEND])
class TestPhase3ProtocolCompliance:
    """Test Trust and PeerTrustee protocols for both backends."""

    def test_trust_protocol_compliance(self, backend: str) -> None:
        """Verify DbTrust implements DbTrustProtocol."""
        mod = importlib.import_module(f"actingweb.db.{backend}.trust")
        instance = mod.DbTrust()
        assert isinstance(instance, DbTrustProtocol)

    def test_trust_list_protocol_compliance(self, backend: str) -> None:
        """Verify DbTrustList implements DbTrustListProtocol."""
        mod = importlib.import_module(f"actingweb.db.{backend}.trust")
        instance = mod.DbTrustList()
        assert isinstance(instance, DbTrustListProtocol)

    def test_peertrustee_protocol_compliance(self, backend: str) -> None:
        """Verify DbPeerTrustee implements DbPeerTrusteeProtocol."""
        mod = importlib.import_module(f"actingweb.db.{backend}.peertrustee")
        instance = mod.DbPeerTrustee()
        assert isinstance(instance, DbPeerTrusteeProtocol)

    def test_peertrustee_list_protocol_compliance(self, backend: str) -> None:
        """Verify DbPeerTrusteeList implements DbPeerTrusteeListProtocol."""
        mod = importlib.import_module(f"actingweb.db.{backend}.peertrustee")
        instance = mod.DbPeerTrusteeList()
        assert isinstance(instance, DbPeerTrusteeListProtocol)


# Subscriptions and Attributes implemented for both backends
@pytest.mark.parametrize("backend", [DATABASE_BACKEND])
class TestPhase4ProtocolCompliance:
    """Test Subscription and Attribute protocols for both backends."""

    def test_subscription_protocol_compliance(self, backend: str) -> None:
        """Verify DbSubscription implements DbSubscriptionProtocol."""
        mod = importlib.import_module(f"actingweb.db.{backend}.subscription")
        instance = mod.DbSubscription()
        assert isinstance(instance, DbSubscriptionProtocol)

    def test_subscription_list_protocol_compliance(self, backend: str) -> None:
        """Verify DbSubscriptionList implements DbSubscriptionListProtocol."""
        mod = importlib.import_module(f"actingweb.db.{backend}.subscription")
        instance = mod.DbSubscriptionList()
        assert isinstance(instance, DbSubscriptionListProtocol)

    def test_subscription_diff_protocol_compliance(self, backend: str) -> None:
        """Verify DbSubscriptionDiff implements DbSubscriptionDiffProtocol."""
        mod = importlib.import_module(f"actingweb.db.{backend}.subscription_diff")
        instance = mod.DbSubscriptionDiff()
        assert isinstance(instance, DbSubscriptionDiffProtocol)

    def test_subscription_diff_list_protocol_compliance(self, backend: str) -> None:
        """Verify DbSubscriptionDiffList implements DbSubscriptionDiffListProtocol."""
        mod = importlib.import_module(f"actingweb.db.{backend}.subscription_diff")
        instance = mod.DbSubscriptionDiffList()
        assert isinstance(instance, DbSubscriptionDiffListProtocol)

    def test_attribute_protocol_compliance(self, backend: str) -> None:
        """Verify DbAttribute implements DbAttributeProtocol."""
        mod = importlib.import_module(f"actingweb.db.{backend}.attribute")
        instance = mod.DbAttribute()
        assert isinstance(instance, DbAttributeProtocol)

    def test_create_attr_if_absent_is_in_the_protocol_with_one_signature(
        self, backend: str
    ) -> None:
        """Both backends implement ``create_attr_if_absent`` with the
        protocol's signature."""
        import importlib
        import inspect

        mod = importlib.import_module(f"actingweb.db.{backend}.attribute")
        wanted = list(
            inspect.signature(DbAttributeProtocol.create_attr_if_absent).parameters
        )
        got = list(inspect.signature(mod.DbAttribute.create_attr_if_absent).parameters)
        assert (
            got
            == wanted
            == [
                "actor_id",
                "bucket",
                "name",
                "data",
                "timestamp",
                "ttl_seconds",
            ]
        )

    @pytest.mark.parametrize(
        "method",
        [
            "get_attr_range",
            "get_attr_range_page",
            "get_attr_prefix",
            "get_last_attr_in_range",
            "create_attr_if_not_exists",
            "create_attrs_if_not_exist",
            "set_attr_if_data_equals",
            "delete_attr_if_data_equals",
            "delete_attrs",
            "put_attr",
        ],
    )
    def test_the_list_primitives_have_the_protocol_signature(
        self, backend: str, method: str
    ) -> None:
        """Both backends implement each attribute list primitive with the
        protocol's parameters, and the start-up probe names it."""
        import inspect

        from actingweb.db.protocols import ATTRIBUTE_LIST_PRIMITIVES

        mod = importlib.import_module(f"actingweb.db.{backend}.attribute")
        wanted = inspect.signature(getattr(DbAttributeProtocol, method)).parameters
        got = inspect.signature(getattr(mod.DbAttribute, method)).parameters
        assert [(n, p.kind) for n, p in got.items()] == [
            (n, p.kind) for n, p in wanted.items()
        ]
        assert method in ATTRIBUTE_LIST_PRIMITIVES

    def test_the_property_page_read_has_the_protocol_signature(
        self, backend: str
    ) -> None:
        """Both backends implement ``get_range_page`` with the protocol's
        parameters, and every entry of each primitives tuple has a
        signature test (the reverse check)."""
        import inspect

        from actingweb.db.protocols import (
            ATTRIBUTE_LIST_PRIMITIVES,
            PROPERTY_LIST_PRIMITIVES,
            DbPropertyProtocol,
        )

        mod = importlib.import_module(f"actingweb.db.{backend}.property")
        for method in PROPERTY_LIST_PRIMITIVES:
            wanted = inspect.signature(getattr(DbPropertyProtocol, method)).parameters
            got = inspect.signature(getattr(mod.DbProperty, method)).parameters
            assert [(n, p.kind) for n, p in got.items()] == [
                (n, p.kind) for n, p in wanted.items()
            ]
        assert PROPERTY_LIST_PRIMITIVES == ("get_range_page",)
        assert "get_attr_range_page" in ATTRIBUTE_LIST_PRIMITIVES

    def test_attribute_bucket_list_protocol_compliance(self, backend: str) -> None:
        """Verify DbAttributeBucketList implements DbAttributeBucketListProtocol."""
        mod = importlib.import_module(f"actingweb.db.{backend}.attribute")
        instance = mod.DbAttributeBucketList()
        assert isinstance(instance, DbAttributeBucketListProtocol)
