"""Accepting access tokens issued by an identity provider (Keycloak, Microsoft Entra ID, Auth0...)."""
from functools import lru_cache
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, Security, status
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer, SecurityScopes
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import User
from app.security.tokens import LEEWAY_SECONDS

CREDENTIALS_ERROR = HTTPException(status.HTTP_401_UNAUTHORIZED, "Could not validate credentials",
                                  headers={"WWW-Authenticate": "Bearer"})


def make_jwks_client(jwks_uri: str, lifespan: float = 300) -> jwt.PyJWKClient:
    # The whole key set is cached for `lifespan` seconds and refetched when a token
    # names an unknown kid. cache_keys stays OFF on purpose: that per-key LRU cache has
    # no expiry, so a key the IdP REMOVED (say, after a leak) would stay trusted by this
    # process until it restarts. With it off, a removed key stops working within `lifespan`.
    return jwt.PyJWKClient(jwks_uri, cache_keys=False, lifespan=lifespan)


@lru_cache
def jwks_client() -> jwt.PyJWKClient:
    return make_jwks_client(get_settings().oidc_jwks_uri)


async def verify_idp_token(token: str) -> dict:
    s = get_settings()
    try:
        # may make a blocking HTTP call on a cache miss, so run it in a worker thread
        signing_key = await run_in_threadpool(jwks_client().get_signing_key_from_jwt, token)
        return jwt.decode(token, signing_key.key, algorithms=s.oidc_algorithms,
                          audience=s.oidc_audience, issuer=s.oidc_issuer, leeway=LEEWAY_SECONDS,
                          options={"require": ["exp", "iat", "sub", "iss", "aud"]})
    except jwt.PyJWTError:
        raise CREDENTIALS_ERROR from None


def granted_permissions(claims: dict) -> set[str]:
    # Keycloak, Auth0 and most IdPs: "scope": "orders:read profile" (space-separated).
    # Microsoft Entra ID: delegated permissions in "scp", app permissions in "roles" (a list).
    raw = claims.get("scope") or claims.get("scp") or ""
    return set(raw.split()) | set(claims.get("roles", []))


async def user_from_idp_claims(session: AsyncSession, claims: dict) -> User:
    """Find, or create on first login, the local user for this IdP account.

    Keyed on (iss, sub), which never changes for an account. NEVER on email: emails
    change, and some IdPs let anyone claim an address they haven't verified.
    """
    stmt = select(User).where(User.idp_issuer == claims["iss"], User.idp_subject == claims["sub"])
    user = (await session.scalars(stmt)).first()
    if user is not None:
        return user
    session.add(User(idp_issuer=claims["iss"], idp_subject=claims["sub"]))   # no email, no password
    try:
        await session.commit()
    except IntegrityError:                     # two first requests at the same moment
        await session.rollback()
    return (await session.scalars(stmt)).one()


bearer = HTTPBearer(auto_error=False)


async def idp_claims(
    security_scopes: SecurityScopes,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> dict:
    """Per-endpoint permission check: Security(idp_claims, scopes=["orders:read"])."""
    if creds is None:
        raise CREDENTIALS_ERROR
    claims = await verify_idp_token(creds.credentials)
    missing = set(security_scopes.scopes) - granted_permissions(claims)
    if missing:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Insufficient scope",
            headers={"WWW-Authenticate": f'Bearer error="insufficient_scope", '
                                         f'scope="{security_scopes.scope_str}"'},
        )
    return claims


ReadOrders = Annotated[dict, Security(idp_claims, scopes=["orders:read"])]
