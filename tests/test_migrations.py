"""The Alembic migrations build exactly the schema the models describe.

Fails when someone changes a model and forgets `alembic revision --autogenerate`.
Runs on PostgreSQL only, in its own database (created by scripts/init_test_db.py).
"""
import os
import subprocess
import sys

from sqlalchemy.engine import make_url

from tests.conftest import needs_postgres


def alembic(*args: str, url: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "DATABASE_URL": url}
    return subprocess.run([sys.executable, "-m", "alembic", *args], env=env,
                          capture_output=True, text=True, timeout=120)


@needs_postgres
def test_migrations_match_the_models_and_reverse_cleanly():
    url = make_url(os.environ["DATABASE_URL"]).set(database="marketplace_migrations")
    url = url.render_as_string(hide_password=False)
    for step in (["upgrade", "head"], ["check"], ["downgrade", "base"], ["upgrade", "head"]):
        result = alembic(*step, url=url)
        assert result.returncode == 0, f"alembic {' '.join(step)}:\n{result.stdout}{result.stderr}"
