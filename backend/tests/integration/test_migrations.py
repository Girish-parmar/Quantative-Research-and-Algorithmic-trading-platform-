from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text

from quantdesk.core.config import DatabaseSettings
from quantdesk.core.database import database_url, metadata

COLUMNS = """
select table_name, column_name, data_type, is_nullable, column_default from information_schema.columns
where table_schema = 'public' and table_name <> 'alembic_version' order by 1, 2
"""
INDEXES = """
select indexname, indexdef from pg_indexes where schemaname = 'public' and tablename <> 'alembic_version'
"""

TRIGGERS = """
select c.relname, t.tgname, pg_get_triggerdef(t.oid) from pg_trigger t join pg_class c on c.oid = t.tgrelid
where not t.tgisinternal
"""


def schema(settings: DatabaseSettings) -> list[tuple[object, ...]]:
    engine = create_engine(database_url(settings, admin=True))
    with engine.connect() as connection:
        rows = [
            tuple(row) for query in (COLUMNS, INDEXES, TRIGGERS) for row in connection.execute(text(query))
        ]
    engine.dispose()
    return sorted(rows, key=str)


def test_every_migration_goes_up_and_down(
    alembic_config: Config, database_settings: DatabaseSettings
) -> None:
    command.downgrade(alembic_config, "base")
    revisions = list(ScriptDirectory.from_config(alembic_config).walk_revisions())[::-1]
    assert revisions
    assert schema(database_settings) == []
    for revision in revisions:
        before = schema(database_settings)
        command.upgrade(alembic_config, revision.revision)
        after = schema(database_settings)
        assert after != before
        command.downgrade(alembic_config, "-1")
        assert schema(database_settings) == before
        command.upgrade(alembic_config, revision.revision)
        assert schema(database_settings) == after


def test_migrations_match_the_code(alembic_config: Config, database_settings: DatabaseSettings) -> None:
    command.upgrade(alembic_config, "head")
    engine = create_engine(database_url(database_settings, admin=True))
    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), metadata) == []
    engine.dispose()
