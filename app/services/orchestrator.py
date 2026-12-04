import asyncio
from datetime import timedelta
from time import monotonic
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.core.errors import AppError
from app.models.engine import (
    CreatorProfile,
    DailySet,
    DraftReview,
    EngineEvent,
    IdeaState,
    IntelligenceBrief,
)
from app.models.entities import now
from app.schemas.engine import DraftAssessment, DraftInput, IterateInput, SlotGenerateInput
from app.services.engine_policy import fingerprint
from app.services.generation import GenerationService
from app.services.identity import effective_profile
from app.services.planner import PlannerService
from app.services.versions import VersionService


class EngineOrchestrator:
    def __init__(self, db, redis, run, on_progress=None):
        self.db, self.redis, self.run = db, redis, run
        self.context = run.context
        self.user_id = run.user_id
        # Optional async callable (progress, stage) used by daily() to
        # report real sub-steps to the job poller. Other actions ignore
        # it. Set by Pipeline.engine(); None keeps old behaviour.
        self.on_progress = on_progress

    async def _report(self, progress, stage):
        if self.on_progress is not None:
            await self.on_progress(progress, stage)

    async def execute(self):
        action = self.context["action"]
        follow_up = None
        if action == "instagram_sync":
            from app.services.ingestion import IngestionService

            body = self.context.get("input", {})
            result = await IngestionService(
                self.db, self.user_id, self.redis, self.run.id
            ).synchronize(body.get("mode", "discover"), body.get("force", False))
        elif action == "identity_refresh":
            from app.services.identity import refresh

            result = await refresh(self.db, self.user_id, self.run.id)
        elif action in {"content_understanding", "content_contrasting"}:
            from app.schemas.understanding import UnderstandingInput
            from app.services.understanding import UnderstandingService

            content_service = UnderstandingService(self.db, self.user_id, self.run.id, self.redis)
            result = (
                await content_service.deep_batch(self.context["input"].get("count", 8))
                if action == "content_contrasting"
                else await content_service.analyze(
                    UnderstandingInput.model_validate(self.context["input"])
                )
            )
            if action == "content_understanding" and self.context["input"].get("post_id"):
                post = await content_service.current_post(self.context["input"]["post_id"])
                post.data = {
                    **post.data,
                    "understanding_state": result["data"]["status"],
                    "understanding_review_id": result["id"],
                }
        elif action == "ingest_content":
            from app.services.ingestion import IngestionService

            result = await IngestionService(
                self.db, self.user_id, self.redis, self.run.id
            ).analyze_post(self.context["ingested_post_id"])
        elif action == "ingest_batch":
            # One Apify call for all shortcodes + parallel per-post
            # analysis; see IngestionService.analyze_posts.
            from app.services.ingestion import IngestionService

            result = await IngestionService(
                self.db, self.user_id, self.redis, self.run.id
            ).analyze_posts(self.context["ingested_post_ids"])
        elif action == "caption_extract":
            from app.services.ingestion import IngestionService

            result = await IngestionService(
                self.db, self.user_id, self.redis, self.run.id
            ).extract_caption(
                self.context["ingested_post_id"], self.context.get("caption_fingerprint")
            )
        elif action == "transcribe_upload":
            from app.services.uploads import transcribe

            text, source = await transcribe(
                self.db, self.user_id, self.context["upload_id"], self.run.id
            )
            result = {
                "upload_id": self.context["upload_id"],
                "transcript": text,
                "source": source,
                "requires_creator_review": True,
            }
        elif action == "iterate":
            result = await VersionService(self.db, self.user_id).iterate(
                self.context["idea_id"],
                IterateInput.model_validate(self.context["input"]),
                GenerationService(self.db, self.user_id, self.run.id).llm,
            )
        elif action == "planner_generate":
            result = await PlannerService(self.db, self.user_id, self.run.id).generate_plan(
                self.context["plan_id"]
            )
        elif action == "planner_slot":
            result = await PlannerService(self.db, self.user_id, self.run.id).generate_slot(
                self.context["slot_id"],
                SlotGenerateInput.model_validate(self.context["input"]),
                self.context["request_key"],
            )
        elif action == "pre_post":
            result = await self.pre_post()
        elif action == "pre_post_upload":
            from app.schemas.engine import DraftUploadInput
            from app.services.uploads import transcribe

            body = DraftUploadInput.model_validate(self.context["input"])
            transcript, provenance = await transcribe(
                self.db, self.user_id, body.upload_id, self.run.id
            )
            self.context = {
                **self.context,
                "source_upload_id": body.upload_id,
                "input": {
                    "version": body.version,
                    "transcript": transcript,
                    "transcript_source": provenance,
                    "save": body.save,
                },
            }
            result = await self.pre_post()
            if body.save:
                from app.models.engine import MediaUpload

                upload = await self.db.get(MediaUpload, body.upload_id)
                if upload and upload.user_id == self.user_id:
                    upload.status = "saved_draft"
        elif action == "daily3":
            result = await self.daily()
        elif action == "daily_stories":
            from app.schemas.support import DailyStoriesInput
            from app.services.content_support import daily_stories

            result = await daily_stories(
                self.db,
                self.user_id,
                self.run.id,
                DailyStoriesInput.model_validate(self.context["input"]),
                self.context.get("delivery_day"),
                self.context.get("scheduled", False),
            )
        elif action == "story_boosts":
            from app.schemas.support import StoryBoostInput
            from app.services.content_support import story_boosts

            result = await story_boosts(
                self.db,
                self.user_id,
                self.run.id,
                self.context["idea_id"],
                StoryBoostInput.model_validate(self.context["input"]),
            )
        elif action == "content_discovery":
            from app.schemas.discovery import DiscoveryInput
            from app.services.discovery_support import content_discovery

            result = await content_discovery(
                self.db,
                self.user_id,
                self.run.id,
                self.context["idea_id"],
                DiscoveryInput.model_validate(self.context["input"]),
            )
        elif action == "distribution_support":
            from app.services.content_support import distribution_support

            result = await distribution_support(
                self.db, self.user_id, self.run.id, self.context["idea_id"], self.context["version"]
            )
        elif action == "patterns_refresh":
            from app.services.learning import learning_state

            result = (
                await learning_state(
                    self.db, self.user_id, run_id=self.run.id, allow_model=True, persist=True
                )
            ).model_dump(mode="json")
        elif action == "patterns_discover":
            from app.schemas.learning import DiscoveryInput as PatternDiscoveryInput
            from app.services.learning import discover_patterns

            result = await discover_patterns(
                self.db,
                self.user_id,
                self.run.id,
                PatternDiscoveryInput.model_validate(self.context["input"]),
            )
        elif action == "winner_families":
            from app.schemas.winner_families import WinnerFamilyInput
            from app.services.winner_families import classify_families

            result = await classify_families(
                self.db,
                self.user_id,
                self.run.id,
                WinnerFamilyInput.model_validate(self.context["input"]),
            )
        elif action == "reignite":
            from app.schemas.reignite import ReigniteInput
            from app.services.reignite import generate_reignite

            result = await generate_reignite(
                self.db,
                self.user_id,
                self.run.id,
                ReigniteInput.model_validate(self.context["input"]),
            )
        elif action == "weekly_strategy":
            from app.schemas.weekly import WeeklyStrategyInput
            from app.services.weekly import generate_week

            result = await generate_week(
                self.db,
                self.user_id,
                self.run.id,
                WeeklyStrategyInput.model_validate(self.context["input"]),
            )
        elif action == "metrics_refresh":
            from app.services.metric_refresh import capture_metrics

            result = await capture_metrics(self.db, self.user_id, self.context["publication_id"])
        elif action == "metrics_sync":
            from app.services.metric_refresh import sync_owned_posts

            result = await sync_owned_posts(self.db, self.user_id)
        elif action == "visual_review":
            from app.schemas.vision import VisualReviewInput
            from app.services.vision import review_images

            result = await review_images(
                self.db,
                self.user_id,
                self.run.id,
                VisualReviewInput.model_validate(self.context["input"]),
            )
        elif action == "native_visual_review":
            from app.services.native_visual import review_native

            result = await review_native(
                self.db, self.user_id, self.run.id, self.context["publication_id"]
            )
        elif action == "creation":
            from app.schemas.strategy import CreativeRequest

            creative = CreativeRequest.model_validate(self.context["input"])
            generator = GenerationService(self.db, self.user_id, self.run.id)
            recent = [r["data"] for r in await generator.recent()]
            data = await generator.generate(
                creative.lane,
                creative.format,
                objective=creative.objective,
                instruction=f"Effort tier: {creative.effort}. Creator brief: {creative.brief}",
                exclude=recent,
            )
            idea = await generator.save(
                data,
                metadata={
                    "effort": creative.effort,
                    "series_id": creative.series_id,
                    "occasion_id": creative.occasion_id,
                },
            )
            result = {"idea_id": idea.id, **data}
        elif action == "story_support":
            from app.api.deps import owned
            from app.models.engine import IdeaVersion
            from app.schemas.engine import StoryPackage

            version = await owned(self.db, IdeaVersion, self.context["version_id"], self.user_id)
            generator = GenerationService(self.db, self.user_id, self.run.id)
            story = await generator.llm.generate(
                "story_support",
                {"selected_brief": version.data, "guidance_tier": "general"},
                StoryPackage,
            )
            story_data = {**story.model_dump(mode="json"), "guidance_tier": "general"}
            result_data = {
                "lane": "own",
                "format": "story",
                "objective": "engage",
                "content": story_data,
                "evidence": [],
                "rationale": "Story support for the selected brief; general guidance",
                "limitations": ["Own Story insights unavailable; no Story-performance claim."],
                "category": "topic",
            }
            saved = await generator.save(
                result_data,
                metadata={
                    "parent_idea_id": version.idea_id,
                    "parent_version": version.number,
                    "artifact_type": "story_support",
                },
            )
            result = {"idea_id": saved.id, "content": story_data, "guidance_tier": "general"}
        elif action == "refine_original":
            from pydantic import BaseModel

            from app.schemas.audit import ContentPiece
            from app.schemas.engine import CarouselPackage, OriginalIdeaInput, StaticPackage

            original = OriginalIdeaInput.model_validate(self.context["input"])
            schema_map: dict[str, type[BaseModel]] = {
                "reel": ContentPiece,
                "carousel": CarouselPackage,
                "static": StaticPackage,
            }
            generator = GenerationService(self.db, self.user_id, self.run.id)
            refined = await generator.llm.generate(
                "refine_original",
                {
                    "creator_original": original.original,
                    "format": original.format,
                    "instruction": original.instruction,
                },
                schema_map[original.format],
            )
            content = refined.model_dump(mode="json")
            if original.format == "reel":
                content["why_it_will_work"] = {
                    "text": "Creator-directed refinement; no measured performance claim.",
                    "evidence": ["creator_original"],
                }
                content["references"] = ["creator_original"]
            data = {
                "lane": "own",
                "format": original.format,
                "objective": "both",
                "content": content,
                "evidence": [],
                "rationale": "Creator-directed refinement",
                "limitations": ["Draft has no audience outcome yet."],
                "category": "topic",
            }
            idea = await generator.save(
                data,
                metadata={
                    "creator_original": original.original,
                    "original_fingerprint": fingerprint(original.original),
                    "user_directed": True,
                },
            )
            from app.models.engine import IdeaState

            state = await self.db.scalar(select(IdeaState).where(IdeaState.idea_id == idea.id))
            state.source = "creator_original"
            result = {"idea_id": idea.id, "content": content, "origin": "creator_refined"}
        elif action == "brand_pitch":
            from app.services.commercial import CommercialService

            result = await CommercialService(self.db, self.user_id).pitch(
                self.context["lead_id"], self.context["instruction"], self.run.id
            )
        elif action == "metadata_discovery":
            from app.services.discovery import DiscoveryService

            result = await DiscoveryService(self.db, self.user_id).discover(
                force=bool(self.context.get("force")), redis=self.redis
            )
        elif action == "source_refresh":
            from app.services.sources import SourceService

            result = await SourceService(self.db, self.redis, self.user_id).refresh(
                self.context.get("hashtags", [])
            )
        elif action == "bootstrap":
            from app.services.leaders import assign_curated_leaders
            from app.services.pipeline import Pipeline
            from app.services.sources import SourceService

            sources = SourceService(self.db, self.redis, self.user_id)
            metadata = (
                await sources.bootstrap(force=True)
                if self.context.get("force_refresh")
                else await sources.bootstrap()
            )
            leader_selection = await assign_curated_leaders(self.db, self.user_id)
            pipeline = Pipeline(self.db, self.redis, self.run)
            warnings = []
            for name in ["PROFILE", "INFLUENCERS"]:
                if self.run.context.get(name):
                    continue
                data, notes = await pipeline.execute(name)
                warnings.extend(notes)
                self.run.context = {
                    **self.run.context,
                    name: data,
                    "onboarding_progress": {"last_completed": name, "warnings": warnings},
                }
                await self.db.commit()
            from app.services.identity import refresh as refresh_identity

            identity_result = self.run.context.get("CREATOR_IDENTITY")
            if identity_result is None:
                identity_result = await refresh_identity(self.db, self.user_id, self.run.id)
                self.run.context = {**self.run.context, "CREATOR_IDENTITY": identity_result}
                await self.db.commit()
            sources = SourceService(self.db, self.redis, self.user_id)
            trend_refresh = {"observations": [], "qualified_trends": 0}
            try:
                tags = await sources.niche_hashtags()
                trend_refresh = await sources.refresh(tags, commit=False)
                self.run.context = {**self.run.context, "TREND_REFRESH": trend_refresh}
            except AppError as exc:
                warnings.append(f"trend_refresh_deferred:{exc.code}")
            own_ready = bool(self.run.context.get("REELS_ANALYSIS", {}).get("reels"))
            leaders_ready = bool(self.run.context.get("INFLUENCERS", {}).get("influencers"))
            identity_ready = bool(identity_result.get("observations"))
            trend_rows = await GenerationService(self.db, self.user_id, self.run.id).evidence(
                "trend"
            )
            # Trends are optional for onboarding exit — they keep refining in the
            # background and must not block dashboard or Daily 3 generation.
            result = {
                "metadata": metadata,
                "creator_identity": identity_result,
                "leader_selection": leader_selection,
                "analysis": self.run.context.get("REELS_ANALYSIS", {}),
                "leaders": self.run.context.get("INFLUENCERS", {}),
                "warnings": warnings,
                "trends": {
                    "status": "qualified" if trend_rows else "deferred_optional",
                    "count": len(trend_rows),
                    "refresh": {
                        "observations": len(trend_refresh.get("observations") or []),
                        "provisioned": trend_refresh.get("qualified_trends", 0),
                    },
                },
                "readiness": {
                    "identity_built": identity_ready,
                    "own_content_analyzed": own_ready,
                    "leader_content_analyzed": leaders_ready,
                    "trend_supply_qualified": bool(trend_rows),
                    "core_ready": own_ready and leaders_ready,
                },
            }
            if self.redis and (own_ready or leaders_ready):
                try:
                    from app.services.queue import create_job

                    follow_up = await create_job(
                        self.db,
                        self.redis,
                        self.user_id,
                        "engine",
                        {"action": "daily3", "input": {}, "source": "post_bootstrap"},
                        commit=False,
                    )
                    result["daily3_queued"] = True
                except AppError as exc:
                    warnings.append(f"daily3_deferred:{exc.code}")
                    result["daily3_queued"] = False
                    result["warnings"] = warnings
        elif action == "niche_mix":
            from app.services.niches import refresh_mix

            result = await refresh_mix(self.db, self.user_id, self.run.id)
        elif action == "comments":
            from app.services.comments import CommentService

            service = CommentService(self.db, self.user_id, self.run.id)
            result = {
                "analysis": await service.classify(self.context["post_id"]),
                "requests": await service.requests(self.context["post_id"]),
            }
        elif action == "comments_collect":
            from app.services.comments import CommentService

            comment_service = CommentService(self.db, self.user_id, self.run.id)
            comment_service.redis = self.redis
            result = await comment_service.collect(self.context["post_id"])
        else:
            raise AppError("UNKNOWN_ENGINE_ACTION", "Unregistered engine operation", 422)
        await self.db.commit()
        if follow_up is not None and self.redis:
            from app.services.queue import safe_dispatch

            await safe_dispatch(self.redis, follow_up)
        return result

    async def pre_post(self):
        from app.models.engine import IdeaVersion

        body = DraftInput.model_validate(self.context["input"])
        await VersionService(self.db, self.user_id).state(self.context["idea_id"])
        source = await self.db.scalar(
            select(IdeaVersion).where(
                IdeaVersion.idea_id == self.context["idea_id"],
                IdeaVersion.user_id == self.user_id,
                IdeaVersion.number == body.version,
            )
        )
        if not source:
            raise AppError("VERSION_NOT_FOUND", "Assigned version does not exist", 404)
        assessment = await GenerationService(self.db, self.user_id, self.run.id).llm.generate(
            "draft_review",
            {
                "assigned_brief": source.data,
                "assigned_version": source.number,
                "draft_transcript": body.transcript,
                "transcript_source": body.transcript_source,
            },
            DraftAssessment,
        )
        from app.services.draft_validation import validate_alignment

        validate_alignment(assessment, source.data, body.transcript)
        row = DraftReview(
            user_id=self.user_id,
            idea_id=source.idea_id,
            version=source.number,
            transcript=body.transcript,
            data={
                **assessment.model_dump(),
                "source_upload_id": self.context.get("source_upload_id"),
                "review_modality": "transcript_only",
                "visual_execution_verified": False,
                "published_performance": None,
                "checks": {
                    "spoken_brief_alignment": "quoted_evidence_validated",
                    "visual_execution": "not_checked_transcript_only",
                    "watermark": "not_checked_transcript_only",
                    "originality": "not_determinable_from_transcript_only",
                },
            },
            expires_at=now() + timedelta(days=30),
            saved=body.save,
        )
        self.db.add(row)
        await self.db.flush()
        return {"review_id": row.id, "assessment": row.data, "assigned_version": source.number}

    async def daily(self):
        # Soft 60 s budget for LLM work (see the generate rounds below):
        # a sequential Daily 3 took 80-110 s even on first-try success.
        started = monotonic()
        profile = await self.db.scalar(
            select(CreatorProfile).where(CreatorProfile.user_id == self.user_id)
        )
        zone = ZoneInfo(profile.timezone if profile else "Europe/London")
        day = now().astimezone(zone).date()
        if self.context.get("delivery_day") and self.context["delivery_day"] != str(day):
            return {"status": "delivery_expired", "cards": [], "day": self.context["delivery_day"]}
        if profile and (
            profile.data.get("paused")
            or (profile.data.get("holiday_until") and str(day) <= profile.data["holiday_until"])
        ):
            return {"status": "paused", "cards": []}
        account = await PlannerService(self.db, self.user_id).account()
        prior = await self.db.scalar(
            select(DailySet).where(
                DailySet.user_id == self.user_id,
                DailySet.account_id == account.id,
                DailySet.provider_user_id == account.ig_user_id,
                DailySet.day == day,
            )
        )
        if prior:
            if prior.data.get("provider_user_id") != account.ig_user_id:
                raise AppError(
                    "ACCOUNT_CONTEXT_CHANGED",
                    "Today's historical set belongs to the previously connected account; use standalone creation or the next local delivery day",
                    409,
                )
            existing_cards = list((prior.data or {}).get("cards") or [])
            have = {c.get("lane") for c in existing_cards if isinstance(c, dict)}
            missing = [lane for lane in ("own", "leader", "trend") if lane not in have]
            if not missing or len(existing_cards) >= 3:
                return prior.data
            # Top up missing lanes onto today's pack instead of replacing it.
            generator = GenerationService(self.db, self.user_id, self.run.id)
            brief = await self.db.get(IntelligenceBrief, prior.brief_id)
            if brief is None:
                raise AppError("BRIEF_EXPIRED", "Today's brief is missing; wait for the next day", 409)
            evidence = dict((brief.data or {}).get("evidence") or {})
            objective = (brief.data or {}).get("objective") or "both"
            for lane in missing:
                if not evidence.get(lane):
                    evidence[lane] = await generator.evidence(lane)
            await self._report(25, "evidence_ready")
            blocked = list((prior.data or {}).get("blocked_lanes") or [])
            blocked = [b for b in blocked if isinstance(b, dict) and b.get("lane") not in missing]
            cards = list(existing_cards)
            exclude = [c.get("content") for c in cards if isinstance(c.get("content"), dict)]
            weekly_execution = (brief.data or {}).get("weekly_strategy")
            for lane in missing:
                lane_evidence = evidence.get(lane) or []
                if not lane_evidence:
                    blocked.append(
                        {
                            "lane": lane,
                            "reason": generator.blocked_evidence_reasons.get(
                                lane, "source_unavailable"
                            ),
                        }
                    )
                    continue
                pool, _rejected = await generator.candidates(
                    lane, objective, lane_evidence, exclude, brief
                )
                if not pool:
                    blocked.append({"lane": lane, "reason": "freshness_or_format_exhausted"})
                    continue
                candidate = max(pool, key=lambda row: row.get("selection_score", 0))
                sanitize = (
                    " Do not invent brand, product, dish, venue, or person names. "
                    "Stay generic unless the evidence already names the subject."
                )
                data = None
                last_code = "generation_failed"
                # Two attempts only. The old code had three, but attempts
                # 2 and 3 were byte-identical (same sanitize instruction,
                # concept=None in both), so the third re-spent the whole
                # inner repair+fallback budget for nothing. LLM_INVALID_OUTPUT
                # is not retried here at all: GenerationService.generate()
                # already catches it and returns the deterministic fallback
                # idea, so it never escapes to this loop in practice.
                for attempt, extra in enumerate(("", sanitize)):
                    try:
                        data = await generator.generate(
                            lane,
                            candidate["format"],
                            objective=objective,
                            exclude=exclude,
                            frozen_evidence=lane_evidence,
                            concept=candidate if attempt == 0 else None,
                            instruction=extra.strip(),
                        )
                        break
                    except AppError as exc:
                        last_code = exc.code.lower()
                        if exc.code not in {
                            "PROTECTED_SUBJECT_REVIEW_REQUIRED",
                            "SUBJECT_CONFIRMATION_REQUIRED",
                            "RISK_POLICY_CONFLICT",
                            "PERSISTENT_CONSTRAINT_CONFLICT",
                            "CONCEPT_CHANGED",
                            "SOURCE_MISMATCH",
                            "LLM_UNAVAILABLE",
                        }:
                            raise
                        continue
                if data is None:
                    blocked.append({"lane": lane, "reason": last_code})
                    continue
                data["category"] = candidate.get("category", lane)
                idea = await generator.save(
                    data,
                    metadata={
                        "brief_id": brief.id,
                        "daily_date": str(day),
                        "candidate_index": candidate.get("index"),
                        "format_decision": candidate.get("format_decision"),
                        "weekly_strategy": weekly_execution,
                        "top_up": True,
                    },
                )
                await self.db.commit()
                exclude.append(data["content"])
                cards.append(
                    {
                        "idea_id": idea.id,
                        **data,
                        "format_decision": candidate.get("format_decision"),
                    }
                )
                await self._report(50 + round(25 * len(cards) / 3), "card_saved")
            result = {
                **(prior.data or {}),
                "cards": cards,
                "blocked_lanes": blocked,
                "complete": len(cards) >= 3,
                "status": "ready",
            }
            prior.data = result
            await self.db.commit()
            return result

        from app.models.engine import Capability

        media_proof = await self.db.scalar(
            select(Capability).where(
                Capability.user_id == self.user_id,
                Capability.name == "media",
                Capability.status == "proven",
            )
        )
        if media_proof:
            from app.services.discovery import DiscoveryService

            await DiscoveryService(self.db, self.user_id).discover(redis=self.redis)
        generator = GenerationService(self.db, self.user_id, self.run.id)
        checkpoint_key = f"daily-brief:{account.id}:{account.ig_user_id}:{day}"
        checkpoint = await self.db.scalar(
            select(EngineEvent).where(
                EngineEvent.user_id == self.user_id, EngineEvent.event_key == checkpoint_key
            )
        )
        if checkpoint:
            brief = await self.db.get(IntelligenceBrief, checkpoint.data["brief_id"])
            from app.services.engine_policy import aware

            if brief is None or aware(brief.expires_at) <= now():
                raise AppError(
                    "BRIEF_EXPIRED",
                    "Daily source snapshot expired; wait for the next local delivery day",
                    409,
                )
            evidence, objective = brief.data["evidence"], brief.data["objective"]
            # If a lane was empty when the brief froze (e.g. trends arrived later),
            # refill only the missing lanes without inventing replacements for filled ones.
            generator = GenerationService(self.db, self.user_id, self.run.id)
            for lane in ("own", "leader", "trend"):
                if not evidence.get(lane):
                    evidence[lane] = await generator.evidence(lane)
        else:
            evidence = {lane: await generator.evidence(lane) for lane in ("own", "leader", "trend")}
            objective = (profile.data.get("strategy") if profile else "both") or "both"
            if objective == "balanced":
                objective = "both"
            from app.services.weekly import strategy_for_day

            weekly = await strategy_for_day(self.db, self.user_id, day)
            if weekly:
                objective = weekly["day"]["objective"]
            brief_data = {
                "learning_context": await generator.learning_prompt_context(),
                "policy_versions": self.run.context.get("foundation_snapshot", {}),
                "platform": "instagram",
                "account_id": account.id,
                "day": str(day),
                "timezone": str(zone),
                "objective": objective,
                "weekly_strategy": weekly,
                "evidence": evidence,
                "profile": await effective_profile(self.db, self.user_id),
                "policy": "creator-2026-11-03.1",
            }
            brief = IntelligenceBrief(
                user_id=self.user_id,
                account_id=account.id,
                data=brief_data,
                fingerprint=fingerprint(brief_data),
                expires_at=now().astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
                + timedelta(days=1),
            )
            self.db.add(brief)
            await self.db.flush()
            self.db.add(
                EngineEvent(
                    user_id=self.user_id,
                    event_key=checkpoint_key,
                    kind="brief_frozen",
                    subject_id=brief.id,
                    data={"brief_id": brief.id},
                )
            )
            await self.db.commit()
        await self._report(25, "evidence_ready")
        weekly_execution = brief.data.get("weekly_strategy")
        effort_guidance = weekly_execution["day"] if weekly_execution else None
        if effort_guidance and effort_guidance["action"] == "rest":
            # A deliberate manual request can prepare bank content on a rest day.
            # Never ask the writer to fit a production package into zero minutes.
            effort_guidance = None
        recent = await generator.recent()
        exclude = [r["data"] for r in recent]
        cards, blocked = [], []
        pools = {}
        # Lanes run in parallel: 3 sequential candidates calls (~11 s each)
        # were a third of the 80-110 s Daily 3 floor. Each lane gets its own
        # DB session — one AsyncSession must never be shared across
        # concurrent tasks — and the same pre-loaded learning state, so the
        # lanes do not each re-run (and re-persist) learning_state. The
        # brief is passed as a plain namespace: the lanes only read its id
        # and data, and must not touch the main session's ORM object.
        from app.db.session import Session

        brief_ref = SimpleNamespace(id=brief.id, data=brief.data)
        shared_learning = await generator.learning_context()

        async def _lane_candidates(lane):
            async with Session() as lane_db:
                gen = GenerationService(lane_db, self.user_id, self.run.id)
                gen._learning_state = shared_learning
                # cache=False: the pool is cached on the main session below,
                # after the gather — concurrent lane sessions must not each
                # write the cache row (see cache_candidates).
                pool, rejected = await gen.candidates(
                    lane, objective, evidence[lane], list(exclude), brief_ref, cache=False
                )
                return lane, pool, rejected

        for lane in ("own", "leader", "trend"):
            if not evidence.get(lane):
                blocked.append(
                    {
                        "lane": lane,
                        "reason": generator.blocked_evidence_reasons.get(
                            lane, "source_unavailable"
                        ),
                    }
                )
        for lane, pool, rejected in await asyncio.gather(
            *[
                _lane_candidates(lane)
                for lane in ("own", "leader", "trend")
                if evidence.get(lane)
            ]
        ):
            await generator.cache_candidates(lane, pool, rejected, brief)
            if pool:
                pools[lane] = pool
            else:
                blocked.append({"lane": lane, "reason": "freshness_or_format_exhausted"})
        from itertools import product

        from app.services.engine_policy import freshness

        # When all three lanes have pools, prefer a diverse joint selection.
        # Otherwise pick the best candidate per ready lane so Daily 3 can still
        # return three cards as soon as starter evidence exists.
        selected = []
        if len(pools) == 3:
            eligible_sets = []
            for combination in product(*pools.values()):
                if len({c["category"] for c in combination}) == 1:
                    continue
                if any(
                    not freshness(
                        c,
                        [
                            {"id": str(j), "data": other}
                            for j, other in enumerate(combination[:i])
                        ],
                    )["eligible"]
                    for i, c in enumerate(combination)
                ):
                    continue
                eligible_sets.append(combination)
            if not eligible_sets:
                # Fall back to best-per-lane rather than failing the whole pack.
                selected = [
                    max(pool, key=lambda row: row.get("selection_score", 0))
                    for pool in pools.values()
                ]
            else:
                selected = list(
                    max(eligible_sets, key=lambda combo: sum(c["selection_score"] for c in combo))
                )
        elif pools:
            selected = [
                max(pool, key=lambda row: row.get("selection_score", 0))
                for pool in pools.values()
            ]
        await self._report(50, "candidates_ready")
        soft_codes = {
            "PROTECTED_SUBJECT_REVIEW_REQUIRED",
            "SUBJECT_CONFIRMATION_REQUIRED",
            "RISK_POLICY_CONFLICT",
            "PERSISTENT_CONSTRAINT_CONFLICT",
            "CONCEPT_CHANGED",
            "SOURCE_MISMATCH",
            "LLM_UNAVAILABLE",
        }
        sanitize = (
            " Do not invent brand, product, dish, venue, or person names. "
            "Stay generic unless the evidence already names the subject."
        )
        # Reuse of an already-saved idea for this brief is checked
        # sequentially on the main session; only the LLM generate calls
        # run in parallel, one DB session per lane (see _lane_candidates).
        existing_by_lane = {}
        pending = []
        for candidate in selected:
            lane = candidate["lane"]
            existing = await self.db.scalar(
                select(IdeaState).where(
                    IdeaState.user_id == self.user_id,
                    IdeaState.source == lane,
                    IdeaState.metadata_json["brief_id"].as_string() == brief.id,
                )
            )
            if existing:
                from app.models.entities import ContentIdea

                idea = await self.db.get(ContentIdea, existing.idea_id)
                existing_by_lane[lane] = {
                    "idea_id": idea.id,
                    "lane": lane,
                    "format": existing.format,
                    "objective": existing.objective,
                    "content": idea.data,
                    **existing.metadata_json,
                }
                continue
            pending.append(candidate)

        async def _generate_lane(candidate, concept, instruction):
            async with Session() as lane_db:
                gen = GenerationService(lane_db, self.user_id, self.run.id)
                gen._learning_state = shared_learning
                return await gen.generate(
                    candidate["lane"],
                    candidate["format"],
                    objective=objective,
                    exclude=list(exclude),
                    frozen_evidence=evidence[candidate["lane"]],
                    concept=concept,
                    instruction=instruction,
                )

        # Two attempt rounds, as before: round 0 with the selected concept,
        # round 1 (sanitize, no concept) only for lanes whose round 0 raised
        # a soft-code AppError. Rounds are gathered per round, not per lane,
        # so a lane that succeeds in round 0 is never re-run. LLM_INVALID_OUTPUT
        # is not retried here: GenerationService.generate() already falls back
        # to the deterministic idea inside, so it never escapes to this loop.
        lane_data = {}
        lane_code = {}
        remaining = list(pending)
        for round_index, extra in enumerate(("", sanitize)):
            if not remaining:
                break
            if monotonic() - started > 60:
                # Soft 60 s budget: stop spending LLM time and use the
                # deterministic fallback for the remaining lanes, as the
                # last-resort loop already does on AppError.
                for candidate in remaining:
                    lane_data[candidate["lane"]] = generator._fallback_idea(
                        candidate["lane"],
                        candidate["format"],
                        objective,
                        evidence[candidate["lane"]],
                    )
                remaining = []
                break
            base_instruction = (
                f"Weekly execution guidance: {effort_guidance}. Adapt production effort within the time budget; do not treat format tests as fixed quotas."
                if effort_guidance
                else ""
            )
            outcomes = await asyncio.gather(
                *[
                    _generate_lane(
                        candidate,
                        concept=candidate if round_index == 0 else None,
                        instruction=f"{base_instruction}{extra}".strip(),
                    )
                    for candidate in remaining
                ],
                return_exceptions=True,
            )
            next_remaining = []
            for candidate, outcome in zip(remaining, outcomes):
                lane = candidate["lane"]
                if isinstance(outcome, AppError):
                    lane_code[lane] = outcome.code.lower()
                    if outcome.code in soft_codes and round_index == 0:
                        next_remaining.append(candidate)
                    elif outcome.code in soft_codes:
                        continue  # data stays None -> blocked below
                    else:
                        raise outcome
                elif isinstance(outcome, BaseException):
                    raise outcome
                else:
                    lane_data[lane] = outcome
            remaining = next_remaining
        # Save sequentially on the main session, in selected order, exactly
        # as the old sequential loop did.
        for candidate in selected:
            lane = candidate["lane"]
            if lane in existing_by_lane:
                cards.append(existing_by_lane[lane])
                continue
            data = lane_data.get(lane)
            if data is None:
                blocked.append(
                    {"lane": lane, "reason": lane_code.get(lane, "generation_failed")}
                )
                continue
            data["category"] = candidate["category"]
            idea = await generator.save(
                data,
                metadata={
                    "brief_id": brief.id,
                    "daily_date": str(day),
                    "candidate_index": candidate.get("index"),
                    "format_decision": candidate.get("format_decision"),
                    "weekly_strategy": weekly_execution,
                },
            )
            await self.db.commit()
            exclude.append(data["content"])
            cards.append(
                {"idea_id": idea.id, **data, "format_decision": candidate.get("format_decision")}
            )
            await self._report(50 + round(25 * len(cards) / 3), "card_saved")
        # Last-resort: never leave Daily 3 short of three cards for the demo path.
        have = {c.get("lane") for c in cards if isinstance(c, dict)}
        for lane in ("own", "leader", "trend"):
            if lane in have:
                continue
            lane_evidence = evidence.get(lane) or await generator.evidence(lane)
            if not lane_evidence:
                blocked.append(
                    {
                        "lane": lane,
                        "reason": generator.blocked_evidence_reasons.get(
                            lane, "source_unavailable"
                        ),
                    }
                )
                continue
            fmt = (
                lane_evidence[0].get("format")
                if lane_evidence[0].get("format") in {"reel", "carousel", "static"}
                else "reel"
            )
            if monotonic() - started > 60:
                # Soft 60 s budget: do not spend more LLM time filling a
                # missing lane; use the deterministic fallback directly.
                data = generator._fallback_idea(lane, fmt, objective, lane_evidence)
            else:
                try:
                    data = await generator.generate(
                        lane,
                        fmt,
                        objective=objective,
                        exclude=exclude,
                        frozen_evidence=lane_evidence,
                        instruction="Keep this practical and generic for a first pack.",
                    )
                except AppError:
                    data = generator._fallback_idea(lane, fmt, objective, lane_evidence)
            data["category"] = lane
            idea = await generator.save(
                data,
                metadata={
                    "brief_id": brief.id,
                    "daily_date": str(day),
                    "forced_lane_fill": True,
                    "weekly_strategy": weekly_execution,
                },
            )
            await self.db.commit()
            exclude.append(data["content"])
            cards.append(data | {"idea_id": idea.id})
            await self._report(50 + round(25 * len(cards) / 3), "card_saved")
            blocked = [b for b in blocked if b.get("lane") != lane]
            have.add(lane)
        result_limitations = [
            "Personal priors require current registry proof; exploration remains separately gated."
        ]
        if any(
            b.get("lane") == "leader" and b.get("reason") == "no_public_reels"
            for b in blocked
        ):
            result_limitations.append(
                "Leader lane blocked: the selected influencer has no public reels, "
                "so no leader card was generated from this influencer."
            )
        result = {
            "day": str(day),
            "timezone": str(zone),
            "platform": "instagram",
            "provider_user_id": account.ig_user_id,
            "learning_mode_at_selection": (brief.data.get("learning_context") or {}).get(
                "mode", "peer_led"
            ),
            "cards": cards,
            "blocked_lanes": blocked,
            "brief_id": brief.id,
            "weekly_guidance": weekly_execution,
            "complete": len(cards) == 3,
            "candidate_count": sum(len(pool) for pool in pools.values()),
            "selected_indices": {c["lane"]: c["index"] for c in selected},
            "limitations": result_limitations,
        }
        # Persist partial supply honestly. Same-day reads do not duplicate model spend.
        self.db.add(
            DailySet(
                user_id=self.user_id,
                account_id=account.id,
                provider_user_id=account.ig_user_id,
                day=day,
                brief_id=brief.id,
                data=result,
            )
        )
        return result
