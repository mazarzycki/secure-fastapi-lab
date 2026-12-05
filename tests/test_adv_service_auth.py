import json

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.advanced import service_auth
from app.advanced.service_auth import CallingService, sign_request

SECRET = b"orders-service-secret-from-vault"


@pytest.fixture
async def svc(redis, monkeypatch):
    monkeypatch.setitem(service_auth.SERVICE_KEYS, "orders-service", SECRET)
    app = FastAPI()
    app.state.redis = redis

    @app.post("/internal/refunds")
    async def refund(caller: CallingService):
        return {"caller": caller}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://payments") as c:
        yield c


async def test_signed_requests(svc, monkeypatch):
    body = json.dumps({"order_id": 1043, "amount_cents": 2500}).encode()
    headers = sign_request("POST", "/internal/refunds", body, "orders-service", SECRET)

    ok = await svc.post("/internal/refunds", content=body, headers=headers)
    assert ok.status_code == 200 and ok.json() == {"caller": "orders-service"}

    replay = await svc.post("/internal/refunds", content=body, headers=headers)
    assert replay.status_code == 401 and replay.json()["detail"] == "Replayed request"

    fresh = sign_request("POST", "/internal/refunds", body, "orders-service", SECRET)
    tampered = await svc.post("/internal/refunds", content=body.replace(b"2500", b"250000"), headers=fresh)
    assert tampered.status_code == 401 and tampered.json()["detail"] == "Bad signature"

    wrong_key = sign_request("POST", "/internal/refunds", body, "orders-service", b"guess")
    assert (await svc.post("/internal/refunds", content=body, headers=wrong_key)).status_code == 401

    old = sign_request("POST", "/internal/refunds", body, "orders-service", SECRET)
    monkeypatch.setattr(service_auth.time, "time", lambda: int(old["X-Timestamp"]) + 3600)
    assert (await svc.post("/internal/refunds", content=body, headers=old)).json()["detail"] == "Request expired"


async def test_unsigned_request_is_rejected(svc):
    assert (await svc.post("/internal/refunds", json={})).status_code == 401
