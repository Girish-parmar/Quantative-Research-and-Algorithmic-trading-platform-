"""Plans that divide money between instruments and strategies."""

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "portfolio_plans",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("plan", sa.Text, nullable=False),
        sa.Column("request_key", sa.Text, nullable=False),
        sa.Column("asked_by", sa.Uuid, nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("asked_by", "request_key", name="uq_portfolio_plans_asked_by"),
    )
    op.create_index("ix_portfolio_plans_asked_at", "portfolio_plans", ["asked_at"])
    op.execute("GRANT SELECT, INSERT ON portfolio_plans TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("portfolio_plans")
