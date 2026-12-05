from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Product


async def keyset_page(session: AsyncSession, after_id: int | None, limit: int = 20) -> dict:
    """Cursor ("keyset") pagination: the cost is the same on page 1 and page 10,000.

    OFFSET 200000 makes the database read and throw away 200,000 rows first;
    WHERE id < :after_id jumps straight there using the primary-key index.
    """
    stmt = select(Product).order_by(Product.id.desc()).limit(limit)
    if after_id is not None:
        stmt = stmt.where(Product.id < after_id)
    items = list((await session.scalars(stmt)).all())
    next_cursor = items[-1].id if len(items) == limit else None
    return {"items": items, "next_after_id": next_cursor}
