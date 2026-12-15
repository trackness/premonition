"""Test chain clean: recreate the referenced parent table in both directions."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b2"
down_revision: str | Sequence[str] | None = "a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("parent", recreate="always") as batch_op:
        batch_op.add_column(sa.Column("note", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("parent", recreate="always") as batch_op:
        batch_op.drop_column("note")
