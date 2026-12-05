import json
import logging

from httpx import ASGITransport, AsyncClient

from app.logging_config import JsonFormatter, redact
from app.main import create_app


def test_redaction_and_single_line_logs():
    record = logging.LogRecord("audit", logging.INFO, __file__, 1,
                               "login failed\nFAKE ENTRY level=CRITICAL", None, None)
    record.event = {"action": "login", "outcome": "failure",
                    "headers": {"Authorization": "Bearer eyJ...", "User-Agent": "curl"},
                    "password": "hunter2hunter2hunter2"}
    line = JsonFormatter().format(record)
    assert "\n" not in line                                   # log injection neutralized
    data = json.loads(line)
    assert data["password"] == "[REDACTED]"
    assert data["headers"]["Authorization"] == "[REDACTED]"
    assert data["headers"]["User-Agent"] == "curl"
    assert redact([{"token": "x"}]) == [{"token": "[REDACTED]"}]


async def test_unhandled_errors_are_generic(redis):
    app = create_app()
    app.state.redis = redis

    @app.get("/boom")
    async def boom():
        raise RuntimeError("db password is hunter2 and the query was SELECT ...")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/boom")
    assert r.status_code == 500
    body = r.json()
    assert body["detail"] == "Internal server error" and len(body["error_id"]) == 32
    assert "hunter2" not in r.text and "SELECT" not in r.text


def test_docs_disabled_in_prod(monkeypatch):
    from app import config
    monkeypatch.setenv("ENV", "prod")
    config.get_settings.cache_clear()
    try:
        prod = create_app()
        assert prod.docs_url is None and prod.openapi_url is None
    finally:
        monkeypatch.setenv("ENV", "test")
        config.get_settings.cache_clear()
