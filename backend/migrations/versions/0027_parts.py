"""Orders that are one part of a larger entry."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("part", JSONB, nullable=True))
    op.create_index("ix_orders_entry_id", "orders", ["entry_id"])


def downgrade() -> None:
    op.drop_index("ix_orders_entry_id", table_name="orders")
    op.drop_column("orders", "part")
