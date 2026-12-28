"""Which strategy version trades on which account, and the market that was seen when an order was made."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

_TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "deployments",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("request_key", sa.String(100), nullable=False),
        sa.Column("version_id", sa.Uuid, nullable=False),
        sa.Column("account_id", sa.Uuid, nullable=False),
        sa.Column("mode", sa.String(10), nullable=False),
        sa.Column("capital", sa.Numeric, nullable=False),
        sa.Column("parameters", sa.Text, nullable=False),
        sa.Column("stage", sa.String(10), nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("created_by", sa.Uuid, nullable=False),
        sa.Column("created_at", _TIME, nullable=False),
        sa.Column("changed_at", _TIME, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_deployments"),
        sa.UniqueConstraint("request_key", name="uq_deployments_request_key"),
        sa.ForeignKeyConstraint(["version_id"], ["strategy_versions.id"], name="fk_deployments_version_id"),
        sa.ForeignKeyConstraint(["account_id"], ["portfolio_accounts.id"], name="fk_deployments_account_id"),
        sa.CheckConstraint("mode = 'paper'", name="ck_deployments_only_paper"),
        sa.CheckConstraint("capital > 0", name="ck_deployments_capital"),
    )
    op.create_index(
        "uq_deployments_running",
        "deployments",
        ["version_id", "account_id"],
        unique=True,
        postgresql_where=sa.text("stage <> 'stopped'"),
    )
    op.execute("GRANT SELECT, INSERT ON deployments TO quantdesk_app")
    op.execute("GRANT UPDATE (stage, reason, changed_at) ON deployments TO quantdesk_app")
    op.add_column("orders", sa.Column("seen", postgresql.JSONB, nullable=True))


def downgrade() -> None:
    op.drop_column("orders", "seen")
    op.drop_table("deployments")
