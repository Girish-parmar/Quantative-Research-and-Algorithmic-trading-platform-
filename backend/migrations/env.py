"""Runs database changes as the owner, then gives the application's limited user its password.

Tests pass their own database; otherwise the application settings are used.
"""

import os
from typing import Any

from alembic import context
from psycopg import sql
from sqlalchemy import create_engine, text

import quantdesk.apps.wiring  # noqa: F401 - loads every table definition
from quantdesk.core.config import DatabaseSettings, settings_from_environment
from quantdesk.core.database import database_url, metadata


def set_application_password(driver: Any, settings: DatabaseSettings) -> None:
    """Only a hash of the password is sent, so it cannot appear in the database log."""
    name = settings.user.encode()
    hashed = driver.pgconn.encrypt_password(settings.password.get_secret_value().encode(), name)
    command = sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}")
    driver.execute(command.format(sql.Identifier(settings.user), sql.Literal(hashed.decode())))


database = context.config.attributes.get("database") or settings_from_environment(os.environ).database
engine = create_engine(database_url(database, admin=True), hide_parameters=True)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=metadata)
    with context.begin_transaction():
        context.run_migrations()
    if connection.scalar(text("select 1 from pg_roles where rolname = :name"), {"name": database.user}):
        set_application_password(connection.connection.driver_connection, database)
        connection.commit()
engine.dispose()
