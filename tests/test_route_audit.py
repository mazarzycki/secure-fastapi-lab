"""Every route must answer 401 to an anonymous request, unless it is listed as public.

The list of routes comes from the OpenAPI schema, which FastAPI builds from the
EFFECTIVE routes, including every included router. Walking `app.routes` directly is
not enough: in recent FastAPI versions it holds router objects, not the endpoints,
and a filter for `APIRoute` silently finds nothing, so the test passes vacuously.
"""
import re

from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient

from app.main import app, create_app

PUBLIC_ROUTES = {
    ("POST", "/auth/register"),
    ("POST", "/auth/login"),
    ("POST", "/auth/refresh"),            # authenticated by its cookie instead
    ("GET", "/products"),
    ("POST", "/webhooks/payments"),       # authenticated by its HMAC signature instead
    # Networking-lab probes: public on purpose, and they return no user data
    ("GET", "/health"),
    ("GET", "/db-check"),
    ("GET", "/cache-check"),
    ("GET", "/limited"),
}
HTTP_METHODS = {"get", "post", "put", "patch", "delete"}


def operations(application: FastAPI) -> set[tuple[str, str]]:
    application.openapi_schema = None                     # rebuild: routes may have changed
    paths = application.openapi()["paths"]
    return {(m.upper(), p) for p, item in paths.items() for m in item if m in HTTP_METHODS}


async def unprotected_routes(application: FastAPI, client: AsyncClient) -> list[str]:
    problems = []
    for method, path in sorted(operations(application) - PUBLIC_ROUTES):
        url = re.sub(r"\{[^}]+\}", "1", path)              # fill path parameters
        response = await client.request(method, url)       # no Authorization header
        if response.status_code != 401:
            problems.append(f"{method} {path} -> {response.status_code}")
    return problems


def test_audit_sees_the_real_routes():
    found = operations(app)
    # Guard against a vacuous pass: the audit must actually see the marketplace routes
    for expected in [("GET", "/orders/{order_id}"), ("POST", "/orders"),
                     ("PATCH", "/products/{product_id}"), ("DELETE", "/products/{product_id}"),
                     ("POST", "/auth/logout")]:
        assert expected in found
    assert len(found - PUBLIC_ROUTES) >= 6


async def test_every_route_requires_auth_unless_public(client):
    assert await unprotected_routes(app, client) == []


async def test_audit_catches_an_unprotected_route(redis):
    leaky_app = create_app()
    leaky_app.state.redis = redis
    leaky = APIRouter(prefix="/reports")

    @leaky.get("/orders/{order_id}")                      # a new endpoint, auth forgotten
    async def order_report(order_id: int):
        return {"order_id": order_id}

    leaky_app.include_router(leaky)
    transport = ASGITransport(app=leaky_app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        assert await unprotected_routes(leaky_app, c) == ["GET /reports/orders/{order_id} -> 200"]
