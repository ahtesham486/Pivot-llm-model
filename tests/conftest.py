from unittest.mock import AsyncMock

import fakeredis.aioredis
import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.db.session import get_db
from app.main import app
from app.models.entities import Base


@pytest.fixture
async def harness(monkeypatch):
    monkeypatch.setenv("FERNET_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    get_settings.cache_clear()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    @event.listens_for(engine.sync_engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def db_override():
        async with factory() as session:
            yield session

    redis = fakeredis.aioredis.FakeRedis()
    redis.enqueue_job = AsyncMock()
    app.state.redis = redis
    app.dependency_overrides[get_db] = db_override
    monkeypatch.setattr("app.workers.jobs.Session", factory)
    monkeypatch.setattr("app.db.session.Session", factory)
    monkeypatch.setattr("app.api.audits.Session", factory)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client, factory, redis
    app.dependency_overrides.clear()
    await redis.aclose()
    await engine.dispose()
    get_settings.cache_clear()


async def register(client, email="creator@example.com"):
    response = await client.post(
        "/api/v1/auth/register", json={"email": email, "password": "StrongPassword123!"}
    )
    assert response.status_code == 201, response.text
    tokens = response.json()
    return {"Authorization": "Bearer " + tokens["access_token"]}, tokens
