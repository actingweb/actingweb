"""
SQLAlchemy models for PostgreSQL schema definition.

These models are ONLY used for Alembic migration generation.
The actual database implementation uses raw psycopg3 queries, not SQLAlchemy ORM.

This ensures:
1. Clean migration management via Alembic
2. No ORM overhead in production code
3. Consistent schema across environments
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import declarative_base

from actingweb.db.creator_rules import UNIQUE_INDEX_NAME

Base = declarative_base()


def include_object(
    obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any
) -> bool:
    """Alembic ``include_object`` filter for autogenerate.

    Leaves out the partial unique index ``ux_actors_creator``: it is not in
    the metadata (deployments without ``with_unique_creator()`` must not be
    offered it), and ``actingweb-unique-creators enable`` owns it, so the next
    ``alembic revision --autogenerate`` must not propose dropping it. Only
    that reflected index on ``actors`` is left out; any other drift shows.
    """
    if (
        type_ == "index"
        and reflected
        and name == UNIQUE_INDEX_NAME
        and getattr(getattr(obj, "table", None), "name", None) == "actors"
    ):
        return False
    return True


class Actor(Base):
    """Actor table - stores actor entities."""

    __tablename__ = "actors"

    id = Column(String(255), primary_key=True)
    creator = Column(String(255), nullable=False, index=True)
    passphrase = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class Property(Base):
    """Property table - key-value storage per actor."""

    __tablename__ = "properties"
    __table_args__ = (
        PrimaryKeyConstraint("id", "name"),
        # Names in byte order within an actor's partition, for version
        # history's range reads (revision b8c9d0e1f2a3, built CONCURRENTLY
        # there). check_ready() requires it on every PostgreSQL deployment.
        Index("ix_properties_name_c", "id", text('name COLLATE "C"')),
    )

    id = Column(String(255), nullable=False)  # actor_id
    # TEXT, not VARCHAR(255): v2 list-property item rows are named
    # "list:{name}-#{rank}" where rank can grow up to a ~180-char cap
    # before compact() rebalances -- see migrations/versions/
    # e5f6a7b8c9d0_widen_properties_name_to_text.py.
    name = Column(Text, nullable=False)
    value = Column(Text, nullable=False)


class PropertyLookup(Base):
    """Property lookup table - reverse index for property values → actor_id."""

    __tablename__ = "property_lookup"
    __table_args__ = (
        PrimaryKeyConstraint("property_name", "value"),
        Index("idx_property_lookup_actor_id", "actor_id"),
        ForeignKeyConstraint(
            ["actor_id"],
            ["actors.id"],
            name="fk_property_lookup_actor",
            ondelete="CASCADE",
        ),
    )

    property_name = Column(String(255), nullable=False)
    value = Column(Text, nullable=False)  # No size limit!
    actor_id = Column(String(255), nullable=False)


class PropertyLookupBackfill(Base):
    """Operator assertions about the reverse-lookup table.

    One row per indexed property name (``kind = 'name'``: the lookup table
    was backfilled for that name) and one row for the indexed-name set the
    last passing readiness check saw (``kind = 'configured'``, ``property_name = '*'``,
    the names JSON-encoded in ``value``). Written by
    ``actingweb-property-lookup`` and the startup readiness check.
    """

    __tablename__ = "property_lookup_backfill"
    __table_args__ = (PrimaryKeyConstraint("property_name", "kind"),)

    property_name = Column(String(255), nullable=False)
    kind = Column(String(16), nullable=False, server_default="name")
    # The name set, JSON-encoded, on the single ``configured`` row.
    value = Column(Text)
    completed_at = Column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class Trust(Base):
    """Trust table - trust relationships between actors."""

    __tablename__ = "trusts"
    __table_args__ = (
        PrimaryKeyConstraint("id", "peerid"),
        Index("idx_trusts_secret", "secret"),
    )

    # Composite primary key
    id = Column(String(255), nullable=False)  # actor_id
    peerid = Column(String(255), nullable=False)

    # Core trust fields
    baseuri = Column(Text, nullable=False)
    type = Column(String(255), nullable=False)
    relationship = Column(String(255), nullable=False)
    secret = Column(String(255), nullable=False)
    desc = Column(Text)
    approved = Column(Boolean, nullable=False)
    peer_approved = Column(Boolean, nullable=False)
    verified = Column(Boolean, nullable=False)
    verification_token = Column(String(255))

    # Unified trust fields
    peer_identifier = Column(String(255))
    established_via = Column(String(255))
    created_at = Column(DateTime)
    last_accessed = Column(DateTime)
    last_connected_via = Column(String(255))

    # OAuth2 client metadata
    client_name = Column(String(255))
    client_version = Column(String(255))
    client_platform = Column(String(255))
    oauth_client_id = Column(String(255))

    # Peer capability tracking
    aw_supported = Column(Text)  # Comma-separated option tags
    aw_version = Column(String(50))  # Protocol version (e.g., "1.4")
    capabilities_fetched_at = Column(DateTime)


class PeerTrustee(Base):
    """PeerTrustee table - peers where this actor is trustee."""

    __tablename__ = "peertrustees"
    __table_args__ = (PrimaryKeyConstraint("id", "peerid"),)

    id = Column(String(255), nullable=False)  # actor_id
    peerid = Column(String(255), nullable=False)
    baseuri = Column(Text, nullable=False)
    type = Column(String(255), nullable=False)
    passphrase = Column(Text, nullable=False)


class Subscription(Base):
    """Subscription table - event subscriptions between actors."""

    __tablename__ = "subscriptions"
    __table_args__ = (PrimaryKeyConstraint("id", "peer_sub_id"),)

    id = Column(String(255), nullable=False)  # actor_id
    peer_sub_id = Column(String(255), nullable=False)  # peerid:subid composite
    peerid = Column(String(255), nullable=False)
    subid = Column(String(255), nullable=False)
    granularity = Column(String(255))
    target = Column(String(255))
    subtarget = Column(String(255))
    resource = Column(String(255))
    seqnr = Column(Integer, default=1, nullable=False)
    callback = Column(Boolean, nullable=False)


class SubscriptionDiff(Base):
    """SubscriptionDiff table - subscription change diffs."""

    __tablename__ = "subscription_diffs"
    __table_args__ = (PrimaryKeyConstraint("id", "subid_seqnr"),)

    id = Column(String(255), nullable=False)  # actor_id
    subid_seqnr = Column(String(255), nullable=False)  # subid:seqnr composite
    subid = Column(String(255), nullable=False)
    timestamp = Column(DateTime, default=datetime.utcnow, nullable=False)
    diff = Column(Text, nullable=False)
    seqnr = Column(Integer, default=1, nullable=False)


class Attribute(Base):
    """Attribute table - internal attributes with bucketing and TTL support."""

    __tablename__ = "attributes"
    __table_args__ = (
        PrimaryKeyConstraint("id", "bucket_name"),
        # Index for TTL cleanup queries
        Index(
            "idx_attributes_ttl",
            "ttl_timestamp",
            postgresql_where="ttl_timestamp IS NOT NULL",
        ),
        # Expression index for refresh-token family (chain) revocation:
        # DELETE ... WHERE data->>'chain_id' = ?. Partial — only token rows carry
        # a chain_id — so it stays tiny relative to the table.
        Index(
            "idx_attributes_chain_id",
            text("(data ->> 'chain_id')"),
            postgresql_where=text("(data ->> 'chain_id') IS NOT NULL"),
        ),
        # Attribute list rows, read by byte order within a bucket (revision
        # a7b8c9d0e1f2, built CONCURRENTLY there). Partial: the table also
        # holds tokens and sessions written at a high rate.
        Index(
            "ix_attributes_list_rows",
            "id",
            "bucket",
            text('name COLLATE "C"'),
            postgresql_where=text("starts_with(name, 'list:')"),
        ),
    )

    id = Column(String(255), nullable=False)  # actor_id
    # TEXT since a7b8c9d0e1f2: an attribute list's item row name carries a
    # rank key of up to 180 characters.
    bucket_name = Column(Text, nullable=False)  # bucket:name composite
    bucket = Column(String(255), nullable=False)
    name = Column(Text, nullable=False)
    data = Column(JSONB)
    timestamp = Column(DateTime)
    # TTL timestamp for automatic cleanup (Unix epoch timestamp)
    ttl_timestamp = Column(BigInteger)


class SubscriptionSuspension(Base):
    """Tracks suspended subscription targets for an actor.

    Suspension allows temporarily disabling diff registration for specific
    targets/subtargets during bulk operations (imports, migrations).
    """

    __tablename__ = "subscription_suspensions"

    id = Column(String(255), primary_key=True)  # actor_id
    target = Column(String(255), primary_key=True)
    subtarget = Column(String(255), primary_key=True, default="")
    suspended_at = Column(DateTime, nullable=False)
