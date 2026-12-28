"""Backtests: wishes, progress and results."""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None

_TIME = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "backtests",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("version_id", sa.Uuid, sa.ForeignKey("strategy_versions.id"), nullable=False),
        sa.Column("setup", sa.Text, nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("progress", sa.Float, nullable=False),
        sa.Column("problem", sa.Text, nullable=False),
        sa.Column("code_version", sa.Text, nullable=False),
        sa.Column("limits_hash", sa.Text, nullable=False),
        sa.Column("request_key", sa.Text, nullable=False),
        sa.Column("asked_by", sa.Uuid, nullable=False),
        sa.Column("asked_at", _TIME, nullable=False),
        sa.Column("told_at", _TIME, nullable=True),
        sa.Column("finished_at", _TIME, nullable=True),
        sa.Column("tries", sa.Integer, nullable=False),
        sa.Column("result", sa.Text, nullable=True),
        sa.UniqueConstraint("asked_by", "request_key"),
    )
    op.create_index("ix_backtests_version_id", "backtests", ["version_id"])
    op.create_index("ix_backtests_state_asked_at", "backtests", ["state", "asked_at"])
    op.execute("GRANT SELECT, INSERT, UPDATE ON backtests TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("backtests")
