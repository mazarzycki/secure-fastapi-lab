"""Settings from *_FILE secrets, as Compose mounts them under /run/secrets."""
import pytest
from pydantic import ValidationError

from app.config import DatabaseSettings, Settings

SECRET = "a" * 40


@pytest.fixture
def clean_env(monkeypatch):
    for name in ("JWT_SECRET", "WEBHOOK_SECRET", "DATABASE_URL", "REDIS_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("WEBHOOK_SECRET", "whsec_test")
    return monkeypatch


def test_file_secret_is_read_and_trailing_newline_stripped(clean_env, tmp_path):
    secret = tmp_path / "jwt_secret"
    secret.write_text(SECRET + "\n")                       # what `echo` would write
    clean_env.setenv("JWT_SECRET_FILE", str(secret))
    assert Settings(_env_file=None).jwt_secret.get_secret_value() == SECRET


def test_value_and_file_together_is_an_error(clean_env, tmp_path):
    secret = tmp_path / "jwt_secret"
    secret.write_text(SECRET)
    clean_env.setenv("JWT_SECRET_FILE", str(secret))
    clean_env.setenv("JWT_SECRET", SECRET)
    with pytest.raises((ValueError, ValidationError)):
        Settings(_env_file=None)


def test_database_url_built_from_parts_hides_the_password(clean_env, tmp_path):
    password = tmp_path / "postgres_password"
    password.write_text("p@ss/word:with#chars")
    clean_env.delenv("WEBHOOK_SECRET")       # the migration container gets no app secrets
    clean_env.setenv("DATABASE_HOST", "db")
    clean_env.setenv("DATABASE_PASSWORD_FILE", str(password))
    url = DatabaseSettings(_env_file=None).sqlalchemy_url()
    assert url.host == "db" and url.database == "app" and url.username == "app"
    assert url.password == "p@ss/word:with#chars"            # quoted correctly, not mangled
    assert "p@ss" not in repr(url) and "p@ss" not in str(url)  # hidden when logged


def test_redis_from_parts(clean_env, tmp_path):
    password = tmp_path / "redis_password"
    password.write_text("r3dis\n")
    clean_env.setenv("JWT_SECRET", SECRET)
    clean_env.setenv("REDIS_HOST", "redis")
    clean_env.setenv("REDIS_PASSWORD_FILE", str(password))
    assert Settings(_env_file=None).redis_connection_kwargs() == {
        "host": "redis", "port": 6379, "password": "r3dis"}
