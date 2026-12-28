"""Which broker belongs to which account. Only paper accounts are accepted."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "broker_accounts",
        sa.Column("account_id", sa.Uuid, nullable=False),
        sa.Column("broker", sa.String(20), nullable=False),
        sa.Column("mode", sa.String(10), nullable=False),
        sa.Column("connected_by", sa.Uuid, nullable=False),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("capabilities", postgresql.JSONB, nullable=False),
        sa.Column("locked", sa.Boolean, nullable=False),
        sa.PrimaryKeyConstraint("account_id", name="pk_broker_accounts"),
        sa.ForeignKeyConstraint(
            ["account_id"], ["portfolio_accounts.id"], name="fk_broker_accounts_account_id"
        ),
        sa.CheckConstraint("mode = 'paper'", name="ck_broker_accounts_only_paper"),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON broker_accounts TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("broker_accounts")
