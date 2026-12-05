import json
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.advanced.idempotency import find_replay, fingerprint
from app.db import SessionDep
from app.models import IdempotencyRecord, Order, Product
from app.repositories import get_order_for_user
from app.schemas import OrderCreate, OrderPublic
from app.security.deps import CurrentUser, get_current_user
from app.security.rate_limit import per_user_limit

# Deny by default: every route on this router requires a logged-in user
router = APIRouter(prefix="/orders", tags=["orders"],
                   dependencies=[Depends(get_current_user)])


@router.get("/{order_id}", response_model=OrderPublic)
async def get_order(order_id: int, user: CurrentUser, session: SessionDep):
    # Ownership is part of the query itself. Another buyer's order and a
    # missing order give the same 404, so IDs can't be probed.
    order = await get_order_for_user(session, order_id, user.id)
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    return order


@router.get("", response_model=list[OrderPublic])
async def list_my_orders(user: CurrentUser, session: SessionDep):
    return (await session.scalars(
        select(Order).where(Order.buyer_id == user.id).order_by(Order.id.desc()).limit(100)
    )).all()


@router.post("", response_model=OrderPublic, status_code=201,
             dependencies=[Depends(per_user_limit(10, 60, "orders"))])
async def create_order(
    data: OrderCreate, user: CurrentUser, session: SessionDep,
    idempotency_key: Annotated[str | None, Header(min_length=8, max_length=100)] = None,
):
    user_id = user.id      # read now: a rollback expires ORM objects, and reading an expired
                           # attribute later would need a database call (MissingGreenlet in async)
    fp = fingerprint(data.model_dump())
    if idempotency_key and (replay := await find_replay(session, user_id, idempotency_key, fp)):
        return replay                                  # same key, same body: same answer

    try:
        # Check and decrement in ONE statement: two concurrent orders can't both
        # pass a "stock >= quantity" check and oversell (check-then-act race).
        price = (await session.execute(
            update(Product)
            .where(Product.id == data.product_id, Product.stock >= data.quantity)
            .values(stock=Product.stock - data.quantity)
            .returning(Product.price_cents)
        )).scalar_one_or_none()
        if price is None:
            await session.rollback()
            raise HTTPException(status.HTTP_409_CONFLICT, "Product unavailable")
        order = Order(
            buyer_id=user_id,                          # from the token, never the body
            product_id=data.product_id,
            quantity=data.quantity,
            total_cents=price * data.quantity,         # price from the database
            shipping_address=data.shipping_address,
        )
        session.add(order)
        await session.flush()                          # assigns order.id, still uncommitted
        result = OrderPublic.model_validate(order, from_attributes=True).model_dump()
        if idempotency_key:                            # the key travels in the SAME transaction
            session.add(IdempotencyRecord(user_id=user_id, key=idempotency_key,
                                          request_hash=fp, response=json.dumps(result)))
        await session.commit()                         # order + stock + key: all or nothing
    except IntegrityError:
        # A concurrent request with the same key committed first. Ours was rolled
        # back entirely (no second order, stock restored), so answer with theirs.
        await session.rollback()
        if idempotency_key and (replay := await find_replay(session, user_id, idempotency_key, fp)):
            return replay
        raise
    return result                                      # built before commit: nothing after it can fail
