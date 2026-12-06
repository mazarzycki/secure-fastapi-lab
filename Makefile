# Everyday commands. `make up` is the README's three-command quick start without the
# certificates step; the stack's one-off `migrate` container applies the migrations.
.PHONY: setup up migrate test test-fast lint run down

setup:  ## install locked dependencies, generate secrets, start the stack (migrations included)
	uv sync --frozen
	./scripts/make-secrets.sh
	docker compose up -d --build --wait

up:  ## start the stack (Nginx on http://127.0.0.1:8080)
	./scripts/make-secrets.sh
	docker compose up -d --build --wait

migrate:  ## apply new migrations to a running stack (`up` already does it at start)
	docker compose run --rm api alembic upgrade head

test:  ## the full suite against the stack's PostgreSQL and Redis, from inside the internal networks
	docker compose --profile test run --rm --build tests

test-fast:  ## no Docker needed: SQLite + fakeredis; PostgreSQL-only tests are skipped
	env -u TEST_DATABASE_URL -u TEST_REDIS_URL -u RLS_DATABASE_URL uv run pytest -q

lint:  ## security linters and dependency audit
	uv run ruff check --select S app
	uv run bandit -q -r app
	uv run pip-audit

run:  ## the API alone on http://127.0.0.1:8000, without Docker (copy .env.example to .env first)
	uv run uvicorn app.main:app --reload

down:  ## stop the stack; data stays in the pgdata volume
	docker compose down
