#!/usr/bin/env bash
# scripts/make-secrets.sh — generate lab secrets once; never overwrite existing ones
set -euo pipefail
cd "$(dirname "$0")/.."

mkdir -p secrets
chmod 700 secrets

for name in postgres_password api_db_password jwt_secret webhook_secret redis_password; do
  if [ ! -s "secrets/$name" ]; then
    printf '%s' "$(openssl rand -hex 32)" > "secrets/$name"
  fi
  chmod 644 "secrets/$name"
done

# Redis reads its password from a config file, so it never appears in `ps` or `docker inspect`
if [ ! -s secrets/redis_conf ]; then
  printf 'requirepass %s\n' "$(cat secrets/redis_password)" > secrets/redis_conf
fi
chmod 644 secrets/redis_conf

echo "secrets ready: directory 700, files 644"
