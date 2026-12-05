from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Order


async def get_order_for_user(session: AsyncSession, order_id: int, user_id: int) -> Order | None:
    """The only way code reads an order: ownership is part of the query (Part 4.1)."""
    return (await session.scalars(
        select(Order).where(Order.id == order_id, Order.buyer_id == user_id)
    )).first()
