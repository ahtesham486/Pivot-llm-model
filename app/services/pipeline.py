from sqlalchemy import select

from app.core.config import get_settings
from app.core.errors import AppError, ScrapeError
from app.core.security import cipher
from app.models.entities import (
    AuditResult,
    ContentIdea,
    Influencer,
    InstagramAccount,
    PerformanceSnapshot,
    ProfileSnapshot,
    Questionnaire,
    Reel,
    User,
)
from app.schemas.audit import Analysis, Audit, ContentPiece, DeepDive, Recommendations
from app.schemas.normalized import normalize_profile
from app.services.apify import ApifyService
from app.services.instagram import InstagramService
from app.services.llm import LLMClient
from app.services.metrics import metrics, profile_metrics


class Pipeline:
    def __init__(self, db, redis, run):
        self.db, self.redis, self.run = db, redis, run
        self.s = get_settings()
        self.scraper = ApifyService(db, run.user_id, redis)
        self.llm = LLMClient(db, run.user_id, run.id)

    async def save_reels(self, reels, owner_type):
        for reel in reels:
            existing = await self.db.scalar(
                select(Reel).where(
                    Reel.user_id == self.run.user_id, Reel.shortcode == reel.shortcode
                )
            )
            if existing:
                existing.data = reel.model_dump(mode="json")
            else:
                self.db.add(
                    Reel(
                        user_id=self.run.user_id,
                        shortcode=reel.shortcode,
                        owner_type=owner_type,
                        data=reel.model_dump(mode="json"),
                    )
                )
        await self.db.commit()

    async def execute(self, step):
        return await getattr(self, step.lower())()

    async def profile(self):
        account = await self.db.scalar(
            select(InstagramAccount).where(InstagramAccount.user_id == self.run.user_id)
        )
        if not account:
            raise AppError("IG_DISCONNECTED", "Instagram account is disconnected", 422)
        raw = await InstagramService().profile(
            cipher().decrypt(account.encrypted_token.encode()).decode()
        )
        profile = normalize_profile(raw)
        warnings = []
        try:
            extra = await self.scraper.get_profile(account.username)
            profile = profile.model_copy(update={"external_url": extra.external_url})
        except ScrapeError:
            warnings.append("Profile enrichment unavailable; Graph API profile used.")
        result = {"profile": profile.model_dump(mode="json"), "metrics": profile_metrics(profile)}
        account.profile = raw
        snapshot = await self.db.scalar(
            select(ProfileSnapshot).where(ProfileSnapshot.run_id == self.run.id)
        )
        if snapshot:
            snapshot.data = result
        else:
            self.db.add(ProfileSnapshot(user_id=self.run.user_id, run_id=self.run.id, data=result))
        await self.db.commit()
        return result, warnings

    async def reels_analysis(self):
        profile = self.run.context["PROFILE"]["profile"]
        reels = await self.scraper.get_recent_reels(
            profile["username"], self.run.context.get("limit", 10)
        )
        await self.save_reels(reels, "self")
        computed = metrics(reels, profile.get("followers"))
        data = {"reels": [r.model_dump(mode="json") for r in reels], "metrics": computed}
        data["analysis"] = (await self.llm.generate("analysis", data, Analysis)).model_dump()
        return data, ["No recent public reels found."] if not reels else []

    async def influencers(self):
        query = select(Influencer).where(Influencer.user_id == self.run.user_id)
        if self.run.context.get("influencer_id"):
            query = query.where(Influencer.id == self.run.context["influencer_id"])
        influencers = (await self.db.scalars(query.limit(self.s.max_influencers))).all()
        result, warnings = [], []
        for item in influencers:
            try:
                profile = await self.scraper.get_profile(item.username)
                reels = await self.scraper.get_recent_reels(
                    item.username, self.s.max_reels_per_influencer
                )
                await self.save_reels(reels, "influencer")
                result.append(
                    {
                        "profile": profile.model_dump(),
                        "reels": [r.model_dump(mode="json") for r in reels],
                        "metrics": metrics(reels, profile.followers),
                    }
                )
            except ScrapeError:
                warnings.append(f"Influencer @{item.username} unavailable; skipped.")
        data = {"influencers": result, "creator": self.run.context.get("REELS_ANALYSIS", {})}
        if result:
            data["comparison"] = (await self.llm.generate("analysis", data, Analysis)).model_dump()
        return data, warnings

    async def deep_dive(self):
        own = self.run.context.get("REELS_ANALYSIS", {}).get("reels", [])
        selected = self.run.context.get("reel_shortcodes", [])
        if selected:
            if not set(selected).issubset({r["shortcode"] for r in own}):
                raise AppError(
                    "INVALID_REELS", "Choose shortcodes from the creator's recent reels", 422
                )
            own = [r for r in own if r["shortcode"] in selected]
        own = own[: self.run.context.get("count", self.s.deep_dive_count)]
        others = []
        for influencer in self.run.context.get("INFLUENCERS", {}).get("influencers", []):
            candidates = influencer.get("reels", [])
            candidates = sorted(
                candidates,
                key=lambda r: (
                    (
                        r.get("play_count")
                        if r.get("play_count") is not None
                        else r.get("view_count")
                    )
                    or 0
                ),
                reverse=True,
            )
            others.extend(candidates[:2])
        inputs, warnings = own + others, []
        try:
            enriched = await self.scraper.get_reel_transcripts([r["shortcode"] for r in inputs])
            transcripts = {r.shortcode: r.transcript for r in enriched}
        except ScrapeError:
            transcripts = {}
            warnings.append("Transcript provider unavailable; caption-only analysis.")
        inputs = [
            {**r, "transcript": transcripts.get(r["shortcode"]) or r.get("transcript")}
            for r in inputs
        ]
        own_codes = {r["shortcode"] for r in own}
        from app.schemas.normalized import ReelNormalized

        await self.save_reels(
            [ReelNormalized.model_validate(r) for r in inputs if r["shortcode"] in own_codes],
            "self",
        )
        await self.save_reels(
            [ReelNormalized.model_validate(r) for r in inputs if r["shortcode"] not in own_codes],
            "influencer",
        )
        if any(not r.get("transcript") for r in inputs):
            warnings.append(
                "Some transcripts are unavailable; timing and visual pacing cannot be verified."
            )
        result = await self.llm.generate("deep_dive", {"reels": inputs}, DeepDive)
        return {"analysis": result.model_dump(), "reels": inputs}, warnings

    async def questionnaire(self):
        item = await self.db.scalar(
            select(Questionnaire).where(Questionnaire.user_id == self.run.user_id)
        )
        if not item:
            return None, []
        return item.data, []

    async def audit_generation(self):
        from app.services.memory import MemoryService

        existing = await self.db.scalar(
            select(AuditResult).where(AuditResult.run_id == self.run.id)
        )
        if existing:
            return existing.data, []
        memory = await MemoryService(self.db, self.run.user_id, self.llm).retrieve(
            self.run.context.get("QUESTIONNAIRE", {}).get("niche", "content")
        )
        result = await self.llm.generate("audit", self.run.context, Audit, memory)
        data = result.model_dump(mode="json", by_alias=True)
        await self.ensure_active()
        self.db.add(AuditResult(user_id=self.run.user_id, run_id=self.run.id, data=data))
        for index, idea in enumerate(data["content_ideas"]):
            self.db.add(
                ContentIdea(user_id=self.run.user_id, run_id=self.run.id, position=index, data=idea)
            )
        self.db.add(
            PerformanceSnapshot(
                user_id=self.run.user_id,
                run_id=self.run.id,
                data=self.run.context["REELS_ANALYSIS"]["metrics"],
            )
        )
        await self.db.commit()
        return data, []

    async def ensure_active(self):
        await self.db.refresh(self.run, attribute_names=["status"], with_for_update=True)
        if self.run.status == "cancelled":
            raise AppError("CANCELLED", "Run cancelled", 409)

    async def memory_update(self):
        from app.services.memory import MemoryService

        service = MemoryService(self.db, self.run.user_id, self.llm)
        await service.update(self.run.context, self.run.context.get("source", self.run.id))
        await service.link_performance(self.run.context.get("REELS_ANALYSIS", {}).get("reels", []))
        return {"updated": True}, []

    async def influencer_add(self):
        username = self.run.context["username"]
        existing = await self.db.scalar(
            select(Influencer).where(
                Influencer.user_id == self.run.user_id, Influencer.username == username
            )
        )
        if existing:
            return {"id": existing.id, "username": username, "profile": existing.profile}, []
        profile = await self.scraper.get_profile(username)
        await self.db.scalar(select(User).where(User.id == self.run.user_id).with_for_update())
        count = len(
            (
                await self.db.scalars(
                    select(Influencer).where(Influencer.user_id == self.run.user_id)
                )
            ).all()
        )
        if count >= self.s.max_influencers:
            raise AppError("INFLUENCER_LIMIT", "Maximum saved influencers reached", 422)
        item = Influencer(user_id=self.run.user_id, username=username, profile=profile.model_dump())
        self.db.add(item)
        await self.db.commit()
        return {"id": item.id, "username": username, "profile": item.profile}, []

    async def suggest(self):
        questionnaire, _ = await self.questionnaire()
        if not questionnaire:
            raise AppError("PREREQUISITES_MISSING", "Complete the questionnaire first", 422)
        candidates = await self.scraper.search(questionnaire["niche"])
        analysis = await self.llm.generate(
            "analysis", {"candidates": candidates, "questionnaire": questionnaire}, Analysis
        )
        return {"candidates": candidates, "analysis": analysis.model_dump()}, []

    async def regenerate(self):
        from app.api.deps import owned
        from app.services.memory import MemoryService

        idea = await owned(self.db, ContentIdea, self.run.context["idea_id"], self.run.user_id)
        original = await self.db.scalar(
            select(AuditResult).where(AuditResult.run_id == idea.run_id)
        )
        questionnaire, _ = await self.questionnaire()
        memory = await MemoryService(self.db, self.run.user_id, self.llm).retrieve(
            idea.data["title"]
        )
        replacement = await self.llm.generate(
            "regenerate",
            {
                "audit": original.data,
                "questionnaire": questionnaire,
                "original_idea": idea.data,
                "instruction": self.run.context["instruction"],
            },
            ContentPiece,
            memory,
        )
        await self.ensure_active()
        idea.data = replacement.model_dump()
        updated = dict(original.data)
        updated["content_ideas"] = list(updated["content_ideas"])
        updated["content_ideas"][idea.position] = idea.data
        original.data = updated
        await self.db.commit()
        return {"id": idea.id, "data": idea.data}, []

    async def recommendations(self):
        from app.services.memory import MemoryService

        questionnaire, _ = await self.questionnaire()
        memory = await MemoryService(self.db, self.run.user_id, self.llm).retrieve(
            self.run.context["question"]
        )
        result = await self.llm.generate(
            "recommendations",
            {"question": self.run.context["question"], "questionnaire": questionnaire},
            Recommendations,
            memory,
        )
        return result.model_dump(), []
