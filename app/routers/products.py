from typing import Annotated, Literal

import nh3
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select

from app.db import SessionDep
from app.models import Product, Review
from app.schemas import ProductPublic, ProductUpdate, ReviewCreate, ReviewPublic
from app.security.deps import CurrentUser, require_role
from app.security.rate_limit import RateLimit

router = APIRouter(prefix="/products", tags=["products"])

# Allow-list: the client picks a name, the server picks the column.
SORT_COLUMNS = {
    "name": Product.name,
    "price": Product.price_cents,
    "newest": Product.id,
}


def escape_like(term: str) -> str:
    """Make %, _ and \\ match literally inside a LIKE pattern."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("", response_model=list[ProductPublic],
            dependencies=[Depends(RateLimit(limit=60, window_seconds=60, scope="search"))])
async def search_products(
    session: SessionDep,
    q: Annotated[str | None, Query(max_length=100)] = None,
    sort: Literal["name", "price", "newest"] = "newest",   # anything else -> 422
    order: Literal["asc", "desc"] = "asc",
    limit: Annotated[int, Query(ge=1, le=50)] = 20,         # cap page size (API4)
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
):
    column = SORT_COLUMNS[sort]
    stmt = select(Product)
    if q:
        # bound parameter: the value never becomes SQL text
        stmt = stmt.where(Product.name.ilike(f"%{escape_like(q)}%", escape="\\"))
    stmt = stmt.order_by(column.desc() if order == "desc" else column.asc())
    stmt = stmt.limit(limit).offset(offset)
    return (await session.scalars(stmt)).all()


@router.patch("/{product_id}", response_model=ProductPublic)
async def update_product(
    product_id: int, data: ProductUpdate, session: SessionDep,
    user: Annotated[object, Depends(require_role("seller", "admin"))],
):
    product = await session.get(Product, product_id)
    # function-level check passed (seller); now the object-level check
    if product is None or (product.seller_id != user.id and user.role != "admin"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Product not found")
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(product, field, value)          # only fields ProductUpdate allows
    await session.commit()
    await session.refresh(product)
    return product


@router.delete("/{product_id}", status_code=204,
               dependencies=[Depends(require_role("admin"))])
async def delete_product(product_id: int, session: SessionDep):
    product = await session.get(Product, product_id)
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Product not found")
    await session.delete(product)
    await session.commit()


# ---------- reviews: user-written text that a browser will display ----------

ALLOWED_TAGS = {"p", "br", "b", "strong", "i", "em", "ul", "ol", "li", "a"}
ALLOWED_ATTRIBUTES = {"a": {"href"}}


def sanitize_review_html(raw: str) -> str:
    return nh3.clean(
        raw,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        url_schemes={"https"},                    # blocks javascript: and data: URLs
        link_rel="nofollow noopener noreferrer",
    )


@router.post("/{product_id}/reviews", response_model=ReviewPublic, status_code=201)
async def create_review(product_id: int, data: ReviewCreate,
                        user: CurrentUser, session: SessionDep):
    if await session.get(Product, product_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Product not found")
    review = Review(product_id=product_id, author_id=user.id,
                    body=sanitize_review_html(data.body))
    session.add(review)
    await session.commit()
    await session.refresh(review)
    return review
