"""Index properties by name in byte order (version history and list pages, 4.1).

Version history (thoughts/plans/2026-11-26-version-history-and-restore.md)
keeps an actor's versions in the hidden partition ``{actor_id}$ver`` of the
``properties`` table and reads them by name range and by the greatest name
in a range. The primary key ``(id, name)`` orders ``name`` by the database
collation, which is not byte order, so those reads walked the actor's whole
partition. ``ix_properties_name_c`` on ``(id, name COLLATE "C")`` serves
them, and the paged list reads of 4.1. ``check_ready()`` requires it on
every PostgreSQL deployment, with versioning on or off.

On a table that holds rows it is built CONCURRENTLY, outside the migration's
transaction, with ``statement_timeout`` and ``lock_timeout`` set to 0 for
that session: a concurrent build waits for every transaction older than it
in the database to finish, and a role or database default (common on
managed PostgreSQL) would otherwise cancel it on every run. A failed build
leaves an INVALID index, which ``check_ready()`` refuses and a second
``alembic upgrade head`` rebuilds (the DROP INDEX IF EXISTS first). An empty
table is indexed inside the migration's transaction instead.

Revision ID: b8c9d0e1f2a3
Revises: a7b8c9d0e1f2
Create Date: 2026-12-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b8c9d0e1f2a3"
down_revision: str | Sequence[str] | None = "a7b8c9d0e1f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX_NAME = "ix_properties_name_c"
INDEX_DEFINITION = 'ON properties (id, name COLLATE "C")'


def upgrade() -> None:
    """(Re)build the byte-order name index."""
    populated = op.get_context().as_sql or (
        op.get_bind()
        .execute(sa.text("SELECT EXISTS (SELECT 1 FROM properties)"))
        .scalar()
    )
    if not populated:
        op.execute(f"DROP INDEX IF EXISTS {INDEX_NAME}")
        op.execute(f"CREATE INDEX {INDEX_NAME} {INDEX_DEFINITION}")
        return
    with op.get_context().autocommit_block():
        # Session settings: the build may wait long for older transactions.
        op.execute("SET statement_timeout = 0")
        op.execute("SET lock_timeout = 0")
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX_NAME}")
        op.execute(f"CREATE INDEX CONCURRENTLY {INDEX_NAME} {INDEX_DEFINITION}")
        # Back to the session's defaults for whatever runs next on it (a
        # later revision, or the operator's psql session for --sql).
        op.execute("RESET statement_timeout")
        op.execute("RESET lock_timeout")


def downgrade() -> None:
    """Drop the index. A 4.1 deployment on PostgreSQL then refuses to start
    (``PropertySchemaNotReady``) until ``alembic upgrade head``."""
    op.execute(f"DROP INDEX IF EXISTS {INDEX_NAME}")
