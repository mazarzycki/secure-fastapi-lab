import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.redis_client import make_redis
from app.routers import auth, lab, orders, products, webhooks
from app.security.headers import SecurityHeadersMiddleware

log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    app.state.redis = make_redis(s)
    yield
    await app.state.redis.aclose()


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(
        title="Marketplace API",
        lifespan=lifespan,
        # Decide on purpose: in production the schema and docs are off
        docs_url=None if s.is_prod else "/docs",
        redoc_url=None,
        openapi_url=None if s.is_prod else "/openapi.json",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.cors_origins,        # exact list, e.g. ["https://shop.example.com"]
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
    app.add_middleware(SecurityHeadersMiddleware, hsts=s.is_prod)

    @app.exception_handler(RequestValidationError)
    async def validation_failed(request: Request, exc: RequestValidationError):
        # FastAPI's default 422 echoes every rejected value back in an "input" field,
        # including passwords that failed validation. Return only what a client needs
        # to fix its request: where the problem is, and what kind of problem it is.
        errors = [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        # Full detail goes to the log; the client gets an ID to quote to support.
        error_id = uuid.uuid4().hex
        log.exception("unhandled error id=%s path=%s", error_id, request.url.path)
        return JSONResponse(status_code=500,
                            content={"detail": "Internal server error", "error_id": error_id})

    app.include_router(auth.router)
    app.include_router(products.router)
    app.include_router(orders.router)
    app.include_router(webhooks.router)
    app.include_router(lab.router)              # networking-lab endpoints (README chapters 00-05)
    if s.enable_debug_routes:                   # lab-only; off unless explicitly enabled
        app.include_router(lab.debug_router)
    return app


app = create_app()
