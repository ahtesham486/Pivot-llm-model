import base64
import hashlib
import hmac
import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.errors import AppError
from app.models.entities import AuditRun, InstagramAccount, User, UserMemory
from app.services.instagram import InstagramService
from app.services.memory import MemoryService
from tests.conftest import register
from tests.test_pipeline import seed


async def test_oauth_state_single_use_and_wrong_token_type(harness, monkeypatch):
    _, _, redis = harness
    monkeypatch.setenv("META_APP_ID", "123")
    get_settings.cache_clear()
    from urllib.parse import parse_qs, urlparse

    service = InstagramService()
    url = await service.authorization_url("user", redis)
    state = parse_qs(urlparse(url).query)["state"][0]
    assert await service.consume_state(state, redis) == "user"
    with pytest.raises(AppError):
        await service.consume_state(state, redis)
    from app.core.security import token

    with pytest.raises(AppError):
        await service.consume_state(token("user", "access", 600), redis)


async def test_meta_deletion_clears_derived_data(harness, monkeypatch):
    client, factory, _ = harness
    headers, _ = await register(client)
    await seed(factory)
    monkeypatch.setenv("META_APP_SECRET", "meta-test-secret")
    get_settings.cache_clear()
    async with factory() as db:
        user_id = await db.scalar(select(User.id))
        db.add(
            UserMemory(
                user_id=user_id,
                fact_key="profile.bio",
                kind="profile_fact",
                content="Cooking",
                source="audit",
                importance=3,
            )
        )
        db.add(AuditRun(user_id=user_id, kind="audit", context={"profile": "private derived data"}))
        await db.commit()
    payload = (
        base64.urlsafe_b64encode(
            json.dumps({"algorithm": "HMAC-SHA256", "user_id": "123"}).encode()
        )
        .decode()
        .rstrip("=")
    )
    signature = (
        base64.urlsafe_b64encode(
            hmac.new(b"meta-test-secret", payload.encode(), hashlib.sha256).digest()
        )
        .decode()
        .rstrip("=")
    )
    response = await client.post(
        "/api/v1/instagram/data-deletion", data={"signed_request": signature + "." + payload}
    )
    assert response.status_code == 200
    code = response.json()["confirmation_code"]
    assert (await client.get(f"/api/v1/instagram/data-deletion/status/{code}")).json()[
        "status"
    ] == "completed"
    async with factory() as db:
        assert await db.scalar(select(InstagramAccount)) is None
        assert await db.scalar(select(UserMemory)) is None
        assert await db.scalar(select(AuditRun)) is None
    assert (await client.get("/api/v1/me", headers=headers)).status_code == 200


async def test_explicit_memory_edits_win_and_rate_limit_is_enforced(harness):
    from app.api.deps import quota
    from app.schemas.audit import MemoryExtraction

    client, factory, redis = harness
    headers, _ = await register(client)
    async with factory() as db:
        user_id = await db.scalar(select(User.id))
        item = UserMemory(
            user_id=user_id,
            fact_key="camera",
            kind="preference",
            content="Hands only",
            source="audit",
            importance=3,
        )
        db.add(item)
        await db.commit()
        memory_id = item.id
    response = await client.patch(
        f"/api/v1/memory/{memory_id}",
        headers=headers,
        json={"content": "Face is okay", "importance": 5},
    )
    assert response.status_code == 200
    llm = AsyncMock()
    llm.generate.return_value = MemoryExtraction(
        facts=[
            {"fact_key": "camera", "kind": "preference", "content": "Hands only", "importance": 3}
        ],
        summary="Old summary",
    )
    async with factory() as db:
        await MemoryService(db, user_id, llm).update({}, "audit")
        assert (await db.get(UserMemory, memory_id)).content == "Face is okay"
    assert (await client.get("/api/v1/memory/summary", headers=headers)).json()[
        "summary"
    ] == "Face is okay"
    await quota(redis, "limit-test", 1, 60)
    with pytest.raises(AppError) as exc:
        await quota(redis, "limit-test", 1, 60)
    assert exc.value.status == 429
