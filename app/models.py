from datetime import datetime, timezone

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("idp_issuer", "idp_subject"),)
    id: int | None = Field(default=None, primary_key=True)
    email: str | None = Field(default=None, index=True, unique=True, max_length=254)
    password_hash: str | None = None          # None for accounts that log in through an IdP
    idp_issuer: str | None = Field(default=None, max_length=300)   # "iss" of the IdP token
    idp_subject: str | None = Field(default=None, max_length=300)  # "sub" of the IdP token
    role: str = Field(default="buyer")        # buyer | seller | admin
    is_active: bool = True


class Product(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    seller_id: int = Field(foreign_key="user.id", index=True)
    name: str = Field(max_length=200, index=True)
    description: str = Field(default="", max_length=5000)
    price_cents: int = Field(ge=0)            # money as integer cents, never float
    stock: int = Field(default=0, ge=0)


class Order(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    buyer_id: int = Field(foreign_key="user.id", index=True)
    product_id: int = Field(foreign_key="product.id")
    quantity: int
    total_cents: int
    shipping_address: str
    status: str = Field(default="pending", max_length=20)   # pending | paid | payment_failed


class Review(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    product_id: int = Field(foreign_key="product.id", index=True)
    author_id: int = Field(foreign_key="user.id")
    body: str = Field(max_length=2000)


class IdempotencyRecord(SQLModel, table=True):
    """Written in the SAME transaction as the order it describes (Part 15)."""
    __table_args__ = (UniqueConstraint("user_id", "key"),)
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id")
    key: str = Field(max_length=100)
    request_hash: str = Field(max_length=64)
    response: str                             # the JSON we answered with, for replays
    created_at: datetime = Field(default_factory=utcnow)


class ProcessedWebhookEvent(SQLModel, table=True):
    """Written in the SAME transaction as the change the event causes (Part 8.5)."""
    event_id: str = Field(primary_key=True, max_length=100)
    processed_at: datetime = Field(default_factory=utcnow)
