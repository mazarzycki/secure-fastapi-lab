from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr


class UserCreate(BaseModel):
    # hide_input_in_errors: str(ValidationError) won't contain the password if it is logged
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    email: EmailStr
    password: SecretStr = Field(min_length=15, max_length=128)   # NIST 800-63B-4: 15+ without MFA


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    email: EmailStr
    password: SecretStr = Field(min_length=1, max_length=128)


class UserPublic(BaseModel):
    # what leaves the API: no password_hash, no is_active
    id: int
    email: EmailStr
    role: str


class AccessToken(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 (a token TYPE, not a secret)


class ProductUpdate(BaseModel):
    # extra="forbid": {"seller_id": 1} or {"price_cents": 1} -> 422, not silently applied
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)


class ProductPublic(BaseModel):
    id: int
    name: str
    description: str
    price_cents: int


class OrderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_id: int = Field(gt=0)
    quantity: int = Field(ge=1, le=10)
    shipping_address: str = Field(min_length=5, max_length=500)
    # note: no price field. The server looks up the price.


class OrderPublic(BaseModel):
    id: int
    product_id: int
    quantity: int
    total_cents: int


class ReviewCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: str = Field(min_length=1, max_length=2000)


class ReviewPublic(BaseModel):
    id: int
    product_id: int
    body: str
