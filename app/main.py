import logging
from contextlib import asynccontextmanager
from uuid import uuid4

import structlog
from arq import create_pool
from arq.connections import RedisSettings
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.exceptions import LockError, RedisError
from sqlalchemy import text
from starlette.exceptions import HTTPException

from app.api.audits import router as audits_router
from app.api.auth import router as auth_router
from app.api.creator import router as creator_router
from app.api.instagram import router as instagram_router
from app.api.memory import router as memory_router
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.session import Session, engine
from app.schemas.responses import ErrorResponse

s = get_settings()
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
structlog.configure(
    processors=[structlog.processors.TimeStamper(fmt="iso"), structlog.processors.JSONRenderer()]
)


@asynccontextmanager
async def lifespan(app):
    app.state.redis = await create_pool(RedisSettings.from_dsn(s.redis_url))
    yield
    await app.state.redis.aclose()
    await engine.dispose()


app = FastAPI(
    title="Instagram Creator Audit API",
    version="1.0.0",
    lifespan=lifespan,
    description="Async creator audits. Authenticate with a Bearer access token; poll queued jobs or use authenticated SSE.",
    responses={
        code: {"model": ErrorResponse} for code in (400, 401, 404, 409, 422, 429, 500, 502, 503)
    },
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[s.frontend_url],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    expose_headers=["X-Request-ID"],
)


@app.middleware("http")
async def request_id(request: Request, call_next):
    request.state.request_id = str(uuid4())
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    return response


@app.exception_handler(AppError)
async def app_error(request, exc):
    return JSONResponse(
        {"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
        status_code=exc.status,
    )


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    errors = [{"loc": e["loc"], "type": e["type"], "message": e["msg"]} for e in exc.errors()]
    return JSONResponse(
        {
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "Invalid request",
                "details": {"errors": errors},
            }
        },
        status_code=422,
    )


@app.exception_handler(HTTPException)
async def http_error(request, exc):
    return JSONResponse(
        {"error": {"code": "HTTP_ERROR", "message": str(exc.detail), "details": {}}},
        status_code=exc.status_code,
    )


@app.exception_handler(Exception)
async def unexpected_error(request, exc):
    structlog.get_logger().error("request_failed", error_type=type(exc).__name__)
    return JSONResponse(
        {"error": {"code": "INTERNAL_ERROR", "message": "Request failed", "details": {}}},
        status_code=500,
    )


@app.exception_handler(RedisError)
async def redis_error(request, exc):
    if isinstance(exc, LockError):
        return await app_error(
            request,
            AppError("RESOURCE_BUSY", "A job is updating this resource; retry shortly", 409),
        )
    return await app_error(
        request, AppError("QUEUE_UNAVAILABLE", "Redis is temporarily unavailable", 503)
    )


@app.get("/health", tags=["Ops"])
async def health():
    return {"status": "ok"}


@app.get("/ready", tags=["Ops"])
async def ready(request: Request):
    try:
        async with Session() as db:
            await db.execute(text("SELECT 1"))
        await request.app.state.redis.ping()
    except Exception:
        raise AppError("NOT_READY", "Database or Redis is unavailable", 503) from None
    return {"status": "ready"}


app.include_router(auth_router, prefix="/api/v1")
app.include_router(instagram_router, prefix="/api/v1")
app.include_router(creator_router, prefix="/api/v1")
app.include_router(audits_router, prefix="/api/v1")
app.include_router(memory_router, prefix="/api/v1")
