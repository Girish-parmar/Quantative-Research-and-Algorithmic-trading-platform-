"""The application's limited database user, and settings with history.

Every table must grant its rights here on purpose. Without a grant the application cannot use it.
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE ROLE quantdesk_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE")
    op.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    op.execute("GRANT USAGE ON SCHEMA public TO quantdesk_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON outbox, processed_events TO quantdesk_app")
    op.create_table(
        "settings",
        sa.Column("owner", sa.String(36), nullable=False),
        sa.Column("key", sa.String(100), nullable=False),
        sa.Column("value", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("owner", "key", name="pk_settings"),
    )
    op.create_table(
        "setting_changes",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), nullable=False),
        sa.Column("owner", sa.String(36), nullable=False),
        sa.Column("key", sa.String(100), nullable=False),
        sa.Column("changed_by", sa.Uuid, nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("old_value", sa.Text, nullable=False),
        sa.Column("new_value", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_setting_changes"),
    )
    op.create_index("ix_setting_changes_owner", "setting_changes", ["owner", "key", "id"])
    op.execute("GRANT SELECT, INSERT, UPDATE ON settings TO quantdesk_app")
    op.execute("GRANT SELECT, INSERT ON setting_changes TO quantdesk_app")


def downgrade() -> None:
    op.drop_table("setting_changes")
    op.drop_table("settings")
    op.execute("GRANT CREATE ON SCHEMA public TO PUBLIC")
    op.execute("DROP OWNED BY quantdesk_app")
    op.execute("DROP ROLE quantdesk_app")
