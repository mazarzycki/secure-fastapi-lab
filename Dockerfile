# syntax=docker/dockerfile:1
# Three stages: `build` installs the locked dependencies, `test` runs the suite inside
# Compose (`make test`), and the last stage, `runtime`, is the API image.

FROM python:3.13-slim AS build
WORKDIR /app
COPY requirements.lock .
# --require-hashes: refuse any package whose hash doesn't match the lock file
RUN pip install --no-cache-dir --require-hashes -r requirements.lock --target /deps


FROM python:3.13-slim AS test
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/venv UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 PATH=/venv/bin:$PATH
WORKDIR /lab
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project
COPY . .
RUN useradd --uid 10001 tester && chown -R tester /lab
USER 10001
CMD ["sh", "scripts/compose-test.sh"]


FROM python:3.13-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/deps PATH=/deps/bin:$PATH
# The API never installs packages at runtime, so the image ships no installer: pip,
# setuptools and the ensurepip wheels are attack surface and scanner findings, nothing more.
RUN python -m pip uninstall --yes pip setuptools wheel \
    && rm -rf /usr/local/lib/python3.13/ensurepip \
    && useradd --create-home --uid 10001 app
WORKDIR /app
COPY --from=build /deps /deps
COPY --chown=app:app app ./app
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app migrations ./migrations
USER 10001
EXPOSE 8000
# Uvicorn reads FORWARDED_ALLOW_IPS from the environment: only that proxy's
# X-Forwarded-For becomes request.client.host. The default trusts nobody but 127.0.0.1.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
