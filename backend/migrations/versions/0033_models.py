"""Saved models. After it was saved, only the state of a model can change."""

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

_TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "models",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("number", sa.Integer, sa.Identity(always=True), nullable=False),
        sa.Column("run_id", sa.Uuid, sa.ForeignKey("model_runs.id"), nullable=False),
        sa.Column("method", sa.Text, nullable=False),
        sa.Column("wish", sa.Text, nullable=False),
        sa.Column("learned_until", _TIME, nullable=False),
        sa.Column("up_share", sa.Float, nullable=False),
        sa.Column("shapes", sa.Text, nullable=False),
        sa.Column("data", sa.Text, nullable=False),
        sa.Column("sha256", sa.Text, nullable=False),
        sa.Column("code_version", sa.Text, nullable=False),
        sa.Column("created_at", _TIME, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("changed_at", _TIME, nullable=True),
        sa.Column("numbers", sa.LargeBinary, nullable=False),
        sa.UniqueConstraint("run_id", name="uq_models_run_id"),
        sa.UniqueConstraint("number", name="uq_models_number"),
    )
    op.execute("GRANT SELECT, INSERT ON models TO quantdesk_app")
    op.execute("GRANT UPDATE (state, reason, changed_at) ON models TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("models")
