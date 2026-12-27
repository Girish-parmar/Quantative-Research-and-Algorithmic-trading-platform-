"""Runs in which models learn."""

import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None

_TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "model_runs",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("wish", sa.Text, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("progress", sa.Float, nullable=False),
        sa.Column("problem", sa.Text, nullable=False),
        sa.Column("code_version", sa.Text, nullable=False),
        sa.Column("request_key", sa.Text, nullable=False),
        sa.Column("asked_by", sa.Uuid, nullable=False),
        sa.Column("asked_at", _TIME, nullable=False),
        sa.Column("told_at", _TIME, nullable=True),
        sa.Column("finished_at", _TIME, nullable=True),
        sa.Column("tries", sa.Integer, nullable=False),
        sa.Column("report", sa.Text, nullable=True),
        sa.UniqueConstraint("asked_by", "request_key", name="uq_model_runs_asked_by"),
    )
    op.create_index("ix_model_runs_state_asked_at", "model_runs", ["state", "asked_at"])
    op.execute("GRANT SELECT, INSERT, UPDATE ON model_runs TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("model_runs")
