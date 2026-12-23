import asyncio
import logging
import re
from dataclasses import dataclass
from importlib.resources import files

import asyncpg

from tomato_common.settings import get_settings

logger = logging.getLogger("migrate")

MIGRATION_FILE_NAME = re.compile(r"(\d{4})_(\w+)\.sql")
# Any fixed number: holding this lock stops two migrators from running at once.
MIGRATION_LOCK_ID = 7_281_100


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    sql: str


def read_migration_files() -> list[Migration]:
    migrations = []
    for file in (files("tomato_common") / "migrations").iterdir():
        if not file.name.endswith(".sql"):
            continue
        name_parts = MIGRATION_FILE_NAME.fullmatch(file.name)
        if name_parts is None:
            raise ValueError(f"Bad migration file name: {file.name}")
        migrations.append(Migration(int(name_parts[1]), name_parts[2], file.read_text(encoding="utf-8")))
    migrations.sort(key=lambda migration: migration.version)
    if len({migration.version for migration in migrations}) != len(migrations):
        raise ValueError("Two migration files share a version number")
    return migrations


async def apply_pending_migrations(connection: asyncpg.Connection, migrations: list[Migration]) -> list[Migration]:
    await connection.execute("SELECT pg_advisory_lock($1)", MIGRATION_LOCK_ID)
    try:
        # Its own schema: the app login gets rights only in "public", so it can't touch this history.
        await connection.execute(
            """
            CREATE SCHEMA IF NOT EXISTS migrations;
            CREATE TABLE IF NOT EXISTS migrations.applied (
                version    integer PRIMARY KEY,
                name       text NOT NULL,
                applied_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        applied_versions = {row["version"] for row in await connection.fetch("SELECT version FROM migrations.applied")}
        pending_migrations = [migration for migration in migrations if migration.version not in applied_versions]
        for migration in pending_migrations:
            async with connection.transaction():
                await connection.execute(migration.sql)
                await connection.execute(
                    "INSERT INTO migrations.applied (version, name) VALUES ($1, $2)",
                    migration.version,
                    migration.name,
                )
            logger.info("applied %04d_%s", migration.version, migration.name)
        return pending_migrations
    finally:
        await connection.execute("SELECT pg_advisory_unlock($1)", MIGRATION_LOCK_ID)


async def migrate_database() -> None:
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    settings = get_settings()
    connection = await asyncpg.connect(**settings.postgres_connect_args())
    try:
        # Migrations that grant rights to the app login read its name from here.
        await connection.execute("SELECT set_config('tomato.app_db_user', $1, false)", settings.app_db_user)
        newly_applied = await apply_pending_migrations(connection, read_migration_files())
        logger.info("%d applied, database is up to date", len(newly_applied))
    finally:
        await connection.close()


if __name__ == "__main__":
    asyncio.run(migrate_database())
