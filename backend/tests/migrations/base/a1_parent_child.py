"""Test chain base: a parent table that a child references, with one row each."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "parent",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String()),
    )
    op.create_table(
        "child",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "parent_id",
            sa.Integer(),
            sa.ForeignKey("parent.id", ondelete="CASCADE"),
            nullable=False,
        ),
    )
    op.execute("INSERT INTO parent (id, name) VALUES (1, 'parent')")
    op.execute("INSERT INTO child (id, parent_id) VALUES (1, 1)")


def downgrade() -> None:
    op.drop_table("child")
    op.drop_table("parent")
