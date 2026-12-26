"""Profiles."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_profiles",
        sa.Column("user_id", sa.Uuid, nullable=False),
        sa.Column("display_name", sa.String(50), nullable=False),
        sa.PrimaryKeyConstraint("user_id", name="pk_user_profiles"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_user_profiles_user_id"),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON user_profiles TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("user_profiles")
