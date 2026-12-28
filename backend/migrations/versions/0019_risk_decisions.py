"""Every answer of the risk check. The application may add and read them, never change them."""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "risk_decisions",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("account_id", sa.Uuid, nullable=False),
        sa.Column("intent_id", sa.Uuid, nullable=False),
        sa.Column("trace_id", sa.String(100), nullable=False),
        sa.Column("outcome", sa.String(10), nullable=False),
        sa.Column("units", sa.Integer, nullable=False),
        sa.Column("reduces_risk", sa.Boolean, nullable=False),
        sa.Column("intent", sa.Text, nullable=False),
        sa.Column("results", sa.Text, nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_risk_decisions"),
        sa.CheckConstraint("(outcome = 'refuse') = (units = 0)", name="ck_risk_decisions_units"),
    )
    op.create_index("ix_risk_decisions_account_id", "risk_decisions", ["account_id", "decided_at"])
    op.create_index("ix_risk_decisions_trace_id", "risk_decisions", ["trace_id"])
    op.execute("GRANT SELECT, INSERT ON risk_decisions TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("risk_decisions")
