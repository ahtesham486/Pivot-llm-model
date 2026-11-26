import re
from datetime import datetime, timedelta

from sqlalchemy import select

from app.core.errors import AppError
from app.models.engine import SourceEvidence
from app.models.entities import InstagramAccount, now
from app.services.apify import ApifyService


class SourceService:
    """Capture repeated public observations; high views alone never qualify proven trends."""

    def __init__(self, db, redis, user_id):
        self.db, self.redis, self.user_id = db, redis, user_id

    async def bootstrap(self, *, force: bool = False):
        from app.services.ingestion import IngestionService

        # Discover still admits the initial 50 posts for a new account. Reopening
        # onboarding must not reset completed analysis or repeat a fresh sync.
        result = await IngestionService(self.db, self.user_id, self.redis).synchronize(
            "bootstrap" if force else "discover", force=force
        )
        return {
            **result,
            "imported_posts": min(50, result["data"]["metadata_observed"]),
            "requested_posts": 50,
            "content_completeness": "pending_per_post_analysis",
        }

    async def niche_hashtags(self, limit: int = 3) -> list[str]:
        """Derive safe Instagram hashtag tokens from the creator profile niches."""
        from app.models.engine import CreatorProfile

        profile = await self.db.scalar(
            select(CreatorProfile).where(CreatorProfile.user_id == self.user_id)
        )
        areas = list((profile.data or {}).get("content_areas") or []) if profile else []
        tags: list[str] = []
        for area in areas:
            token = re.sub(r"[^a-z0-9]", "", str(area).lower())
            if 2 <= len(token) <= 80 and token not in tags:
                tags.append(token)
            if len(tags) >= limit:
                break
        if not tags:
            tags = ["reels"]
        return tags[:limit]

    async def _identity(self):
        return await self.db.scalar(
            select(InstagramAccount).where(InstagramAccount.user_id == self.user_id)
        )

    async def refresh(self, hashtags, *, commit: bool = True):
        if not hashtags or len(hashtags) > 3:
            raise AppError("TREND_QUERY", "Supply 1-3 niche-relevant hashtags", 422)
        account = await self._identity()
        scraper = ApifyService(self.db, self.user_id, self.redis)
        results = []
        for hashtag in hashtags:
            if not re.fullmatch(r"[\w]{1,80}", hashtag, re.UNICODE):
                raise AppError("TREND_QUERY", "Use hashtag text without URLs or #", 422)
            rows = await scraper.scrape(
                scraper.settings.apify_profile_actor,
                {
                    "directUrls": [f"https://www.instagram.com/explore/tags/{hashtag}/"],
                    "resultsType": "posts",
                    "resultsLimit": 20,
                },
                "reel",
                20,
            )
            for payload in rows:
                code = payload.get("shortcode")
                if not code:
                    continue
                prior = await self.db.scalar(
                    select(SourceEvidence).where(
                        SourceEvidence.user_id == self.user_id,
                        SourceEvidence.lane == "trend",
                        SourceEvidence.external_id == code,
                    )
                )
                captured = (
                    datetime.fromisoformat(payload["_acquired_at"])
                    if payload.get("_acquired_at")
                    else now()
                )
                metrics = {
                    k: payload.get(k)
                    for k in (
                        "play_count",
                        "view_count",
                        "likes_count",
                        "comments_count",
                        "shares_count",
                    )
                }
                data = {
                    "account_id": account.id if account else None,
                    "provider_user_id": account.ig_user_id if account else None,
                    "caption": payload.get("caption", ""),
                    "transcript": payload.get("transcript"),
                    "metrics": metrics,
                    "topic": hashtag,
                    "owner_id": payload.get("owner_id"),
                    "source_url": payload.get("url"),
                    "acquisition": "apify",
                    "verification": "provider_observation",
                    "authorized": True,
                    "support_accounts": None,
                    "qualification": "observed_sample_not_proven_pattern",
                    "qualification_block": "independent_creator_support_and_saturation_unproven",
                }
                if prior:
                    from app.services.engine_policy import aware

                    if captured <= aware(prior.observed_at):
                        # Still re-stamp identity so Daily 3 evidence queries can see the row.
                        prior.data = {
                            **prior.data,
                            "account_id": account.id if account else prior.data.get("account_id"),
                            "provider_user_id": account.ig_user_id
                            if account
                            else prior.data.get("provider_user_id"),
                        }
                        results.append(
                            {
                                "id": prior.id,
                                "external_id": code,
                                "eligible": prior.eligible,
                                "reason": "cached_observation_no_new_velocity",
                            }
                        )
                        continue
                    data["previous_metrics"] = prior.data.get("metrics", {})
                    data["previous_observed_at"] = prior.observed_at.isoformat()
                    prior.data, prior.observed_at, prior.expires_at = (
                        data,
                        captured,
                        captured + timedelta(days=3),
                    )
                    prior.eligible = False
                else:
                    prior = SourceEvidence(
                        user_id=self.user_id,
                        lane="trend",
                        external_id=code,
                        format="reel",
                        data=data,
                        observed_at=captured,
                        expires_at=captured + timedelta(days=3),
                        eligible=False,
                    )
                    self.db.add(prior)
                await self.db.flush()
                results.append(
                    {
                        "id": prior.id,
                        "external_id": code,
                        "eligible": False,
                        "reason": data["qualification_block"],
                    }
                )
        provisioned = await self._provision_daily_samples(hashtags)
        if commit:
            await self.db.commit()
        return {
            "observations": results,
            "qualified_trends": provisioned,
            "limitations": [
                "Daily 3 may use observed niche samples. Proven multi-creator trend "
                "qualification still requires independent support verification."
            ],
        }

    async def _provision_daily_samples(self, hashtags: list[str]) -> int:
        """Mark recent observed posts eligible for Daily 3 (not proven-pattern claims)."""
        from app.services.engine_policy import aware

        clock = now()
        provisioned = 0
        for hashtag in hashtags:
            rows = (
                await self.db.scalars(
                    select(SourceEvidence)
                    .where(
                        SourceEvidence.user_id == self.user_id,
                        SourceEvidence.lane == "trend",
                        SourceEvidence.data["topic"].as_string() == hashtag,
                    )
                    .order_by(SourceEvidence.observed_at.desc())
                    .limit(20)
                )
            ).all()
            fresh = [
                row
                for row in rows
                if row.expires_at is None or aware(row.expires_at) > clock
            ]
            if len(fresh) < 3:
                continue
            for row in fresh[:5]:
                row.eligible = True
                row.data = {
                    **row.data,
                    "qualification": "observed_sample_not_proven_pattern",
                    "served_as": "provisional_trend_sample",
                }
                provisioned += 1
        await self.db.flush()
        return provisioned
