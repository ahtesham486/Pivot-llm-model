import asyncio
import hashlib
import json
from datetime import timedelta
from decimal import Decimal

import httpx
from apify_client import ApifyClientAsync
from apify_client.errors import ApifyApiError
from sqlalchemy import select

from app.core.config import get_settings
from app.core.errors import ScrapeError
from app.models.entities import ScrapeCache, now
from app.schemas.normalized import (
    ProfileNormalized,
    ReelNormalized,
    normalize_profile,
    normalize_reel,
)


class ApifyService:
    def __init__(self, db, user_id, redis, client=None):
        self.db, self.user_id, self.redis = db, user_id, redis
        self.settings = get_settings()
        self.client = client or ApifyClientAsync(
            token=self.settings.apify_token.get_secret_value(), max_retries=0, timeout_secs=30
        )

    async def read_with_retry(self, operation):
        for attempt in range(3):
            try:
                return await operation()
            except (httpx.TransportError, ApifyApiError) as exc:
                status = getattr(exc, "status_code", 503)
                if attempt == 2 or status not in {408, 429, 500, 502, 503, 504}:
                    raise
                await asyncio.sleep(2**attempt)

    async def scrape(self, actor, payload, kind, limit):
        s = self.settings
        if limit < 1 or limit > s.apify_max_results:
            raise ScrapeError("Requested scrape exceeds configured result limit")
        key = hashlib.sha256(json.dumps([actor, payload], sort_keys=True).encode()).hexdigest()
        # Per-user cache avoids cross-tenant retention/deletion conflicts.
        async with self.redis.lock(
            f"scrape:{self.user_id}:{key}", timeout=s.apify_timeout_seconds + 90, blocking_timeout=5
        ):
            cached = await self.db.scalar(
                select(ScrapeCache).where(
                    ScrapeCache.user_id == self.user_id,
                    ScrapeCache.cache_key == key,
                    ScrapeCache.expires_at > now(),
                )
            )
            if cached:
                return cached.data
            run = None
            try:
                # Do not retry an ambiguous actor start: it may already be billable.
                run = await self.client.actor(actor).start(
                    run_input=payload,
                    memory_mbytes=s.apify_memory_mb,
                    timeout_secs=s.apify_timeout_seconds,
                    max_items=limit,
                    max_total_charge_usd=Decimal(str(s.apify_max_charge_usd)),
                )
                completed = await asyncio.wait_for(
                    self.read_with_retry(
                        lambda: self.client.run(run["id"]).wait_for_finish(
                            wait_secs=s.apify_timeout_seconds
                        )
                    ),
                    timeout=s.apify_timeout_seconds + 10,
                )
                if not completed or completed["status"] != "SUCCEEDED":
                    raise ScrapeError("Scrape did not complete within its time or cost budget")
                items = await self.read_with_retry(
                    lambda: self.client.dataset(completed["defaultDatasetId"]).list_items(
                        limit=limit
                    )
                )
                normalizer = normalize_profile if kind == "profile" else normalize_reel
                normalized = [
                    normalizer(item).model_dump(mode="json") for item in items.items[:limit]
                ]
                if kind == "profile" and any(p["is_private"] for p in normalized):
                    raise ScrapeError("Only public Instagram profiles can be analyzed")
            except asyncio.CancelledError:
                if run:
                    await self.client.run(run["id"]).abort()
                raise
            except Exception as exc:
                if run:
                    try:
                        await self.client.run(run["id"]).abort()
                    except Exception:
                        pass
                if isinstance(exc, ScrapeError):
                    raise
                raise ScrapeError() from None
            old = await self.db.scalar(
                select(ScrapeCache).where(
                    ScrapeCache.user_id == self.user_id, ScrapeCache.cache_key == key
                )
            )
            if old:
                old.data, old.expires_at = (
                    normalized,
                    now() + timedelta(seconds=s.scrape_cache_ttl_seconds),
                )
            else:
                self.db.add(
                    ScrapeCache(
                        user_id=self.user_id,
                        cache_key=key,
                        data=normalized,
                        expires_at=now() + timedelta(seconds=s.scrape_cache_ttl_seconds),
                    )
                )
            await self.db.commit()
            return normalized

    async def get_profile(self, username):
        data = await self.scrape(
            self.settings.apify_profile_actor,
            {
                "directUrls": [f"https://www.instagram.com/{username}/"],
                "resultsType": "details",
                "resultsLimit": 1,
            },
            "profile",
            1,
        )
        if not data or not data[0]["username"]:
            raise ScrapeError("Public profile was not found")
        return ProfileNormalized.model_validate(data[0])

    async def get_recent_reels(self, username, limit=10):
        data = await self.scrape(
            self.settings.apify_reel_actor,
            {
                "username": [username],
                "resultsLimit": limit,
                "skipPinnedPosts": True,
                "includeTranscript": False,
                "includeDownloadedVideo": False,
            },
            "reel",
            limit,
        )
        reels = [ReelNormalized.model_validate(item) for item in data]
        return sorted(
            reels, key=lambda r: r.timestamp.timestamp() if r.timestamp else 0, reverse=True
        )[:limit]

    async def get_reel_transcripts(self, shortcodes_or_urls):
        if not shortcodes_or_urls:
            return []
        urls = [
            value
            if value.startswith("https://www.instagram.com/reel/")
            else f"https://www.instagram.com/reel/{value}/"
            for value in shortcodes_or_urls
        ]
        data = await self.scrape(
            self.settings.apify_reel_actor,
            {
                "username": urls,
                "resultsLimit": 1,
                "includeTranscript": self.settings.apify_include_transcript,
                "includeDownloadedVideo": self.settings.apify_include_downloaded_video,
            },
            "reel",
            len(urls),
        )
        return [ReelNormalized.model_validate(item) for item in data]

    async def search(self, niche):
        return await self.scrape(
            self.settings.apify_profile_actor,
            {
                "search": niche,
                "searchType": "user",
                "searchLimit": 3,
                "resultsType": "details",
                "resultsLimit": 3,
            },
            "profile",
            3,
        )
