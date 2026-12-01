"""Index properties by name in byte order (version history, 4.1).

Version history (thoughts/plans/2026-11-26-version-history-and-restore.md)
keeps an actor's versions in the hidden partition ``{actor_id}$ver`` of the
``properties`` table and reads them by name range and by the greatest name
in a range. The primary key ``(id, name)`` orders ``name`` by the database
collation, which is not byte order, so those reads walked the actor's whole
partition. ``ix_properties_name_c`` on ``(id, name COLLATE "C")`` serves
them. ``check_ready()`` requires it only with versioning on, so a deployment
that does not opt in starts without it.

Every deployment that runs ``alembic upgrade head`` builds it. On a table
that holds rows it is built CONCURRENTLY, outside the migration's
transaction, with no lock timeout: a concurrent build waits for every
transaction older than it in the database to finish. A failed build leaves
an INVALID index, which ``check_ready()`` refuses with versioning on and a
second ``alembic upgrade head`` rebuilds (the DROP INDEX IF EXISTS first).
An empty table is indexed inside the migration's transaction instead.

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
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX_NAME}")
        op.execute(f"CREATE INDEX CONCURRENTLY {INDEX_NAME} {INDEX_DEFINITION}")


def downgrade() -> None:
    """Drop the index. A 4.1 deployment with versioning on then refuses to
    start (``VersioningNotReady``) until ``alembic upgrade head``."""
    op.execute(f"DROP INDEX IF EXISTS {INDEX_NAME}")
