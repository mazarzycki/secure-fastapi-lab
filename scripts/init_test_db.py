"""Create the test databases and roles on a fresh PostgreSQL server (local Compose or CI).

Uses ADMIN_DATABASE_URL (a superuser connection). Safe to run again: it recreates the
`marketplace_test`, `marketplace_migrations` and `saas` databases from scratch each time.
It never touches the app's own database.
"""
import asyncio
import os
from pathlib import Path

import asyncpg

ADMIN_URL = os.environ.get("ADMIN_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/postgres")
RLS_SQL = (Path(__file__).parent.parent / "sql" / "rls.sql").read_text()


async def main() -> None:
    admin = await asyncpg.connect(ADMIN_URL)
    for db in ("marketplace_test", "marketplace_migrations", "saas"):
        await admin.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
    for role, password in (("app_owner", "owner-pw"), ("app_rw", "rw-pw")):   # local lab only
        exists = await admin.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role)
        if not exists:
            await admin.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'")
    await admin.execute("CREATE DATABASE marketplace_test")
    await admin.execute("CREATE DATABASE marketplace_migrations")
    await admin.execute("CREATE DATABASE saas OWNER app_owner")
    await admin.close()

    owner_url = ADMIN_URL.rsplit("/", 1)[0].split("@")[-1]          # host:port
    owner = await asyncpg.connect(f"postgresql://app_owner:owner-pw@{owner_url}/saas")
    await owner.execute(RLS_SQL)                                     # Part 16 schema + policy
    await owner.close()
    print("created marketplace_test, marketplace_migrations and saas (with row-level security)")


asyncio.run(main())
