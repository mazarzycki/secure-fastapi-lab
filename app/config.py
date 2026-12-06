"""Settings from the environment, with Docker-style *_FILE secrets.

JWT_SECRET_FILE=/run/secrets/jwt_secret sets jwt_secret from that file, the same
convention the PostgreSQL image uses for POSTGRES_PASSWORD_FILE. The secret then never
sits in the environment, where `docker inspect` and every child process can read it.
"""
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import SecretStr, field_validator
from pydantic.fields import FieldInfo
from pydantic_settings import (BaseSettings, PydanticBaseSettingsSource,
                               SettingsConfigDict)
from sqlalchemy.engine import URL


class FileSecretsSource(PydanticBaseSettingsSource):
    """FIELD_FILE=<path> -> FIELD = the file's contents, trailing newline stripped."""

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        path = os.environ.get(f"{field_name.upper()}_FILE")
        if not path:
            return None, field_name, False
        if field_name.upper() in os.environ:
            # Same rule as the PostgreSQL image: two sources for one secret is a mistake
            raise ValueError(f"both {field_name.upper()} and {field_name.upper()}_FILE are set")
        # `echo secret > file` adds a newline that would silently become part of the secret
        return Path(path).read_text().rstrip("\r\n"), field_name, False

    def __call__(self) -> dict[str, Any]:
        values = {}
        for name, field in self.settings_cls.model_fields.items():
            value, key, _ = self.get_field_value(field, name)
            if value is not None:
                values[key] = value
        return values


class DatabaseSettings(BaseSettings):
    """Only what a database connection needs. The migration container uses this alone,
    so it is never given the JWT or webhook secrets."""
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Either one URL (local runs, tests) or the parts (Compose, with a password file)
    database_url: str | None = None
    database_host: str | None = None
    database_port: int = 5432
    database_name: str = "app"
    database_user: str = "app"
    database_password: SecretStr | None = None

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, env_settings,
                                   dotenv_settings, file_secret_settings):
        return (init_settings, FileSecretsSource(settings_cls), env_settings,
                dotenv_settings, file_secret_settings)

    def sqlalchemy_url(self) -> str | URL:
        if self.database_url:
            return self.database_url
        if self.database_host:
            # URL.create quotes the password and hides it in repr() and logs
            return URL.create(
                "postgresql+asyncpg", username=self.database_user,
                password=self.database_password.get_secret_value() if self.database_password else None,
                host=self.database_host, port=self.database_port, database=self.database_name)
        return "sqlite+aiosqlite:///./dev.db"


class Settings(DatabaseSettings):
    env: str = "dev"                     # dev | test | prod

    redis_url: str | None = None
    redis_host: str | None = None
    redis_port: int = 6379
    redis_password: SecretStr | None = None

    jwt_secret: SecretStr                # required: no default on purpose
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "marketplace-api"
    jwt_audience: str = "marketplace-clients"
    access_token_minutes: int = 15
    refresh_token_days: int = 14

    cors_origins: list[str] = []         # exact origins, never "*" with credentials
    webhook_secret: SecretStr            # required: shared with the payment provider

    # "local": this API issues its own tokens (Part 3, the teaching path).
    # "oidc":  an identity provider such as Keycloak or Entra ID issues them (Part 3.10, Part 12).
    auth_mode: Literal["local", "oidc"] = "local"
    oidc_issuer: str = ""                # exactly the "issuer" from the discovery document
    oidc_audience: str = ""              # your API's identifier at the IdP
    oidc_jwks_uri: str = ""              # the "jwks_uri" from the discovery document
    oidc_algorithms: list[str] = ["RS256"]

    # Networking-lab endpoints (app/routers/lab.py)
    rate_limit: int = 5
    rate_window_seconds: int = 60
    slow_max_seconds: float = 30
    enable_debug_routes: bool = False

    @field_validator("jwt_secret")
    @classmethod
    def secret_is_long_enough(cls, v: SecretStr) -> SecretStr:
        if len(v.get_secret_value()) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters")
        return v

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"

    def redis_connection_kwargs(self) -> dict[str, Any]:
        if self.redis_url:
            return {"url": self.redis_url}
        return {"host": self.redis_host or "localhost", "port": self.redis_port,
                "password": self.redis_password.get_secret_value() if self.redis_password else None}


@lru_cache
def get_settings() -> Settings:
    return Settings()
