from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import SessionDep
from app.models import Order, ProcessedWebhookEvent
from app.security.webhooks import verify_webhook

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


class PaymentEvent(BaseModel):
    id: str = Field(min_length=1, max_length=100)        # the provider's event ID
    type: Literal["payment.succeeded", "payment.failed"]
    order_id: int = Field(gt=0)
    amount_cents: int = Field(ge=0)


async def apply_payment_event(session: AsyncSession, event: PaymentEvent) -> None:
    order = await session.get(Order, event.order_id)
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown order")
    if event.type == "payment.succeeded":
        if event.amount_cents != order.total_cents:      # never trust the amount blindly
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Amount mismatch")
        order.status = "paid"
    else:
        order.status = "payment_failed"


@router.post("/payments", status_code=204)
async def payment_webhook(
    request: Request, session: SessionDep,
    x_signature: Annotated[str, Header()], x_timestamp: Annotated[str, Header()],
):
    body = await request.body()                           # raw bytes, before any JSON parsing
    secret = get_settings().webhook_secret.get_secret_value().encode()
    if not verify_webhook(body, x_timestamp, x_signature, secret):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid signature")
    event = PaymentEvent.model_validate_json(body)

    # The "already processed" record and the order change are ONE transaction:
    # both are saved, or neither is. If anything fails before commit, the record
    # disappears with the change, and the provider's retry is processed for real.
    try:
        session.add(ProcessedWebhookEvent(event_id=event.id))
        await session.flush()                              # a duplicate event fails HERE
    except IntegrityError:
        await session.rollback()
        return Response(status_code=204)                   # seen before: acknowledge, do nothing
    await apply_payment_event(session, event)
    await session.commit()
