"""Parameter sets. The application can add and read them, but not change them."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "parameter_sets",
        sa.Column("id", sa.Uuid, nullable=False),
        sa.Column("strategy_version_id", sa.Uuid, nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("definitions", sa.Text, nullable=False),
        sa.Column("chosen", sa.Text, nullable=False),
        sa.Column("created_by", sa.Uuid, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_parameter_sets"),
        sa.UniqueConstraint(
            "strategy_version_id", "name", "version", name="uq_parameter_sets_strategy_version_id"
        ),
    )
    op.execute("GRANT SELECT, INSERT ON parameter_sets TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("parameter_sets")
