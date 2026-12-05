"""Retries on both sides of the commit, for checkout (Part 15) and webhooks (Part 8.5)."""
import asyncio
import hashlib
import hmac
import json
import time

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal
from app.models import Order, ProcessedWebhookEvent, Product
from app.routers import webhooks
from tests.conftest import login, needs_postgres

SECRET = b"whsec_test_secret"


def crash_next_commit(monkeypatch, when: str):
    """Make the next COMMIT fail, either before it happens or right after it succeeded."""
    original = AsyncSession.commit
    armed = {"on": True}

    async def commit(self):
        if armed["on"]:
            armed["on"] = False
            if when == "before":
                await self.rollback()
                raise RuntimeError("process crashed before COMMIT")
            await original(self)
            raise RuntimeError("process crashed after COMMIT, before the response")
        return await original(self)

    monkeypatch.setattr(AsyncSession, "commit", commit)


async def count(model, *where) -> int:
    async with SessionLocal() as s:
        return (await s.execute(select(func.count()).select_from(model).where(*where))).scalar()


async def stock_of(product_id: int) -> int:
    async with SessionLocal() as s:
        return (await s.get(Product, product_id)).stock


# ---------------------------------------------------------------- checkout

@pytest.fixture
async def checkout(client, users):
    alice = await login(client, "alice@example.com", "alice-password-123")
    lamp = users["products"][0]                       # stock 5
    body = {"product_id": lamp.id, "quantity": 1, "shipping_address": "1 Main Street"}

    async def post(key="checkout-7f3a9c21", payload=None):
        return await client.post("/orders", headers={**alice, "Idempotency-Key": key},
                                 json=payload or body)
    return post, lamp, body


async def test_same_key_same_order(checkout):
    post, lamp, _ = checkout
    first, retry = await post(), await post()
    assert first.status_code == retry.status_code == 201
    assert first.json() == retry.json()
    assert await count(Order) == 1 and await stock_of(lamp.id) == 4


async def test_same_key_different_body_is_rejected(checkout):
    post, _, body = checkout
    await post()
    assert (await post(payload={**body, "quantity": 2})).status_code == 422


async def test_crash_before_commit_then_retry_creates_one_order(checkout, monkeypatch):
    post, lamp, _ = checkout
    crash_next_commit(monkeypatch, "before")
    with pytest.raises(RuntimeError):
        await post()
    assert await count(Order) == 0 and await stock_of(lamp.id) == 5   # nothing was saved
    retry = await post()
    assert retry.status_code == 201
    assert await count(Order) == 1 and await stock_of(lamp.id) == 4


async def test_crash_after_commit_then_retry_replays(checkout, monkeypatch):
    post, lamp, _ = checkout
    crash_next_commit(monkeypatch, "after")
    with pytest.raises(RuntimeError):
        await post()                                   # the client never got its answer
    assert await count(Order) == 1                     # ...but the order exists
    retry = await post()
    assert retry.status_code == 201
    async with SessionLocal() as s:
        only_order = (await s.scalars(select(Order))).one()
    assert retry.json()["id"] == only_order.id         # replayed, not created again
    assert await count(Order) == 1 and await stock_of(lamp.id) == 4


@needs_postgres
async def test_concurrent_retries_create_one_order(checkout):
    post, lamp, _ = checkout
    a, b = await asyncio.gather(post(), post())
    assert a.status_code == b.status_code == 201 and a.json() == b.json()
    assert await count(Order) == 1 and await stock_of(lamp.id) == 4


# ---------------------------------------------------------------- webhooks

@pytest.fixture
async def paid_order_event(client, users):
    alice = await login(client, "alice@example.com", "alice-password-123")
    order = (await client.post("/orders", headers=alice, json={
        "product_id": users["products"][0].id, "quantity": 1,
        "shipping_address": "1 Main Street"})).json()
    event = {"id": "evt_1001", "type": "payment.succeeded",
             "order_id": order["id"], "amount_cents": order["total_cents"]}

    async def deliver(payload=None, secret=SECRET):
        body = json.dumps(payload or event).encode()
        ts = str(int(time.time()))
        sig = hmac.new(secret, f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
        return await client.post("/webhooks/payments", content=body,
                                 headers={"X-Timestamp": ts, "X-Signature": sig,
                                          "Content-Type": "application/json"})
    return deliver, order, event


async def order_status(order_id: int) -> str:
    async with SessionLocal() as s:
        return (await s.get(Order, order_id)).status


async def test_webhook_is_processed_once(paid_order_event):
    deliver, order, _ = paid_order_event
    assert (await deliver()).status_code == 204
    assert (await deliver()).status_code == 204         # the provider retried
    assert await order_status(order["id"]) == "paid"
    assert await count(ProcessedWebhookEvent) == 1
    assert (await deliver(secret=b"wrong")).status_code == 400


async def test_webhook_crash_before_commit_retry_is_processed(paid_order_event, monkeypatch):
    deliver, order, _ = paid_order_event
    crash_next_commit(monkeypatch, "before")
    with pytest.raises(RuntimeError):
        await deliver()
    assert await order_status(order["id"]) == "pending"
    assert await count(ProcessedWebhookEvent) == 0     # the dedupe record vanished too
    assert (await deliver()).status_code == 204
    assert await order_status(order["id"]) == "paid"


async def test_webhook_crash_after_commit_retry_is_acknowledged(paid_order_event, monkeypatch):
    deliver, order, _ = paid_order_event
    calls = []
    original = webhooks.apply_payment_event

    async def counting(session, event):
        calls.append(event.id)
        await original(session, event)

    monkeypatch.setattr(webhooks, "apply_payment_event", counting)
    crash_next_commit(monkeypatch, "after")
    with pytest.raises(RuntimeError):
        await deliver()
    assert (await deliver()).status_code == 204
    assert calls == ["evt_1001"]                        # applied exactly once
    assert await order_status(order["id"]) == "paid"


async def test_webhook_amount_mismatch_records_nothing(paid_order_event):
    deliver, order, event = paid_order_event
    assert (await deliver({**event, "amount_cents": 1})).status_code == 422
    assert await count(ProcessedWebhookEvent) == 0 and await order_status(order["id"]) == "pending"
