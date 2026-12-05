from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import get_settings
from app.db import SessionDep
from app.logging_config import audit
from app.models import User
from app.redis_client import RedisDep
from app.schemas import AccessToken, LoginRequest, UserCreate, UserPublic
from app.security.deps import get_token_claims
from app.security.passwords import DUMMY_HASH, hash_password, verify_password
from app.security.rate_limit import LoginThrottle, RateLimit, client_ip
from app.security.tokens import (
    RefreshTokenError, create_access_token, issue_refresh_token,
    revoke_access_token, revoke_refresh_token, rotate_refresh_token,
)

def require_local_auth() -> None:
    """In OIDC mode the identity provider handles login; these endpoints switch off."""
    if get_settings().auth_mode != "local":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")


router = APIRouter(prefix="/auth", tags=["auth"], dependencies=[Depends(require_local_auth)])
throttle = LoginThrottle(max_failures=5, window_seconds=15 * 60)

INVALID_LOGIN = HTTPException(
    status.HTTP_401_UNAUTHORIZED, "Incorrect email or password",
    headers={"WWW-Authenticate": "Bearer"},
)
REFRESH_COOKIE = "refresh_token"
COOKIE_PATH = "/auth"


def set_refresh_cookie(response: Response, token: str) -> None:
    s = get_settings()
    response.set_cookie(
        REFRESH_COOKIE, token,
        max_age=s.refresh_token_days * 24 * 3600,
        httponly=True,          # JavaScript cannot read it, so XSS cannot steal it
        secure=s.is_prod,       # HTTPS only (relaxed for local http://localhost)
        samesite="strict",      # not sent on cross-site requests
        path=COOKIE_PATH,       # only sent to /auth/*, not to every API call
    )


def refresh_failed(detail: str = "Invalid refresh token") -> JSONResponse:
    """A 401 that ALSO tells the browser to delete the cookie.

    Calling response.delete_cookie() on the injected Response and then raising
    HTTPException does not work: the exception produces a new response, and the
    deletion header is lost. So build and return the error response ourselves.
    """
    s = get_settings()
    resp = JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED, content={"detail": detail})
    resp.delete_cookie(REFRESH_COOKIE, path=COOKIE_PATH, secure=s.is_prod,
                       httponly=True, samesite="strict")
    return resp


@router.post("/register", response_model=UserPublic, status_code=201,
             dependencies=[Depends(RateLimit(limit=5, window_seconds=3600, scope="register"))])
async def register(data: UserCreate, session: SessionDep):
    # Argon2 takes ~0.1 s of CPU: run it in a worker thread so the event loop stays free
    hashed = await run_in_threadpool(hash_password, data.password.get_secret_value())
    user = User(email=data.email.lower(), password_hash=hashed)
    session.add(user)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Registration failed") from None
    await session.refresh(user)
    return user


@router.post("/login", response_model=AccessToken,
             dependencies=[Depends(RateLimit(limit=20, window_seconds=60, scope="login-ip",
                                             fail_closed=True))])
async def login(request: Request, response: Response, data: LoginRequest,
                session: SessionDep, redis: RedisDep):
    email, ip = data.email.lower(), client_ip(request)
    password = data.password.get_secret_value()
    await throttle.check(redis, email, ip)

    user = (await session.scalars(select(User).where(User.email == email))).first()
    if user is None or user.password_hash is None:     # unknown, or an IdP-only account
        await run_in_threadpool(verify_password, password, DUMMY_HASH)   # same cost (Part 20.3)
        await throttle.record_failure(redis, email, ip)
        audit("login", outcome="failure", ip=ip, reason="unknown_account")
        raise INVALID_LOGIN

    valid, new_hash = await run_in_threadpool(verify_password, password, user.password_hash)
    if not valid or not user.is_active:
        await throttle.record_failure(redis, email, ip)
        audit("login", outcome="failure", user_id=user.id, ip=ip,
              reason="bad_password" if not valid else "inactive")
        raise INVALID_LOGIN

    if new_hash:                                      # transparent hash upgrade
        user.password_hash = new_hash
        await session.commit()
    await throttle.reset(redis, email, ip)
    audit("login", outcome="success", user_id=user.id, ip=ip)

    access, _ = create_access_token(user.id, user.role)
    set_refresh_cookie(response, await issue_refresh_token(redis, user.id))
    return AccessToken(access_token=access)


@router.post("/refresh", response_model=AccessToken)
async def refresh(
    request: Request, response: Response, session: SessionDep, redis: RedisDep,
    refresh_token: Annotated[str | None, Cookie(alias=REFRESH_COOKIE)] = None,
):
    # CSRF defence in depth: browsers always send Origin on cross-site POSTs
    origin = request.headers.get("origin")
    if origin and origin not in get_settings().cors_origins:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Bad origin")
    if not refresh_token:
        return refresh_failed("Missing refresh token")
    try:
        user_id, new_refresh = await rotate_refresh_token(redis, refresh_token)
    except RefreshTokenError as exc:
        audit("token_refresh", outcome="failure", ip=client_ip(request), reason=str(exc))
        return refresh_failed()

    user = await session.get(User, user_id)
    if user is None or not user.is_active:
        return refresh_failed()
    access, _ = create_access_token(user.id, user.role)
    set_refresh_cookie(response, new_refresh)
    return AccessToken(access_token=access)


@router.post("/logout", status_code=204)
async def logout(
    response: Response, redis: RedisDep,
    claims: Annotated[dict, Depends(get_token_claims)],
    refresh_token: Annotated[str | None, Cookie(alias=REFRESH_COOKIE)] = None,
):
    await revoke_access_token(redis, claims)
    if refresh_token:
        await revoke_refresh_token(redis, refresh_token)
    response.delete_cookie(REFRESH_COOKIE, path=COOKIE_PATH)
