from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import select

from app.core.errors import ScrapeError
from app.models.entities import ScrapeCache, User
from app.services.apify import ApifyService
from tests.conftest import register


async def test_fake_apify_cache_cost_limits_and_normalization(harness):
    client, factory, redis = harness
    await register(client)
    actor = Mock(start=AsyncMock(return_value={"id": "run"}))
    run = Mock(
        wait_for_finish=AsyncMock(
            return_value={"status": "SUCCEEDED", "defaultDatasetId": "dataset"}
        ),
        abort=AsyncMock(),
    )
    dataset = Mock(
        list_items=AsyncMock(
            return_value=SimpleNamespace(
                items=[
                    {
                        "shortCode": "ABC",
                        "likesCount": -1,
                        "transcript": ".",
                        "videoUrl": "https://signed",
                    }
                ]
            )
        )
    )
    fake = Mock(
        actor=Mock(return_value=actor),
        run=Mock(return_value=run),
        dataset=Mock(return_value=dataset),
    )
    async with factory() as db:
        user_id = await db.scalar(select(User.id))
        service = ApifyService(db, user_id, redis, fake)
        first = await service.get_recent_reels("creator", 10)
        second = await service.get_recent_reels("creator", 10)
        assert first == second
        assert first[0].likes_count is None
        assert actor.start.call_count == 1
        assert actor.start.call_args.kwargs["max_items"] == 10
        assert actor.start.call_args.kwargs["max_total_charge_usd"] == 2
        cached = await db.scalar(select(ScrapeCache))
        assert "signed" not in str(cached.data)
        with pytest.raises(ScrapeError):
            await service.get_recent_reels("creator", 999)


async def test_private_profile_not_cached(harness):
    client, factory, redis = harness
    await register(client)
    fake = Mock()
    fake.actor.return_value.start = AsyncMock(return_value={"id": "run"})
    fake.run.return_value.wait_for_finish = AsyncMock(
        return_value={"status": "SUCCEEDED", "defaultDatasetId": "data"}
    )
    fake.run.return_value.abort = AsyncMock()
    fake.dataset.return_value.list_items = AsyncMock(
        return_value=SimpleNamespace(items=[{"username": "private", "private": True}])
    )
    async with factory() as db:
        user_id = await db.scalar(select(User.id))
        with pytest.raises(ScrapeError, match="public"):
            await ApifyService(db, user_id, redis, fake).get_profile("private")
        assert await db.scalar(select(ScrapeCache)) is None
