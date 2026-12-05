from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import get_settings
from app.db import SessionDep
from app.models import User
from app.redis_client import RedisDep
from app.security.oidc import user_from_idp_claims, verify_idp_token
from app.security.tokens import decode_access_token, is_access_token_revoked

# Plain "Authorization: Bearer <token>". Not OAuth2PasswordBearer: that would advertise the
# OAuth 2.0 password grant in the OpenAPI schema, which RFC 9700 says must not be used.
bearer_scheme = HTTPBearer(auto_error=False)
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)]

CREDENTIALS_ERROR = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Could not validate credentials",
    headers={"WWW-Authenticate": "Bearer"},
)


async def local_token_claims(token: str, redis) -> dict:
    """Verify a token THIS API issued (Part 3)."""
    try:
        claims = decode_access_token(token)
    except jwt.InvalidTokenError:
        raise CREDENTIALS_ERROR from None      # same answer for every failure reason
    if await is_access_token_revoked(redis, claims["jti"]):
        raise CREDENTIALS_ERROR
    return claims


async def get_token_claims(creds: Credentials, redis: RedisDep) -> dict:
    if creds is None:
        raise CREDENTIALS_ERROR
    return await local_token_claims(creds.credentials, redis)


async def get_current_user(creds: Credentials, session: SessionDep, redis: RedisDep) -> User:
    if creds is None:
        raise CREDENTIALS_ERROR
    if get_settings().auth_mode == "oidc":     # tokens from Keycloak / Entra ID (Part 3.10)
        claims = await verify_idp_token(creds.credentials)
        user = await user_from_idp_claims(session, claims)
    else:                                      # tokens this API issued itself (Part 3.4)
        claims = await local_token_claims(creds.credentials, redis)
        user = await session.get(User, int(claims["sub"]))
    if user is None or not user.is_active:     # deleted or banned since the token was issued
        raise CREDENTIALS_ERROR
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_role(*allowed: str):
    async def checker(user: CurrentUser) -> User:
        # role read from the database, not from the token: a demotion applies immediately
        if user.role not in allowed:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Not enough permissions")
        return user
    return checker
