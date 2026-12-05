#!/bin/sh
# Runs inside the `tests` container: docker compose --profile test run --rm tests
# The container sits on db_net and cache_net only, so it reaches PostgreSQL and Redis
# without publishing either to the host. It creates its own databases and uses Redis
# database 15, so it never touches the app's data.
set -eu
pg_password="$(cat /run/secrets/postgres_password)"
redis_password="$(cat /run/secrets/redis_password)"
export ADMIN_DATABASE_URL="postgresql://app:${pg_password}@db:5432/app"
export TEST_DATABASE_URL="postgresql+asyncpg://app:${pg_password}@db:5432/marketplace_test"
export TEST_REDIS_URL="redis://:${redis_password}@redis:6379/15"
export RLS_DATABASE_URL="postgresql+asyncpg://app_rw:rw-pw@db:5432/saas"
python scripts/init_test_db.py
exec pytest -q "$@"
