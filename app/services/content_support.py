from sqlalchemy import select

from app.core.errors import AppError
from app.models.engine import CreatorProfile, EngineEvent, IdeaState, IdeaVersion
from app.models.entities import ContentIdea, now
from app.schemas.support import DailyStoriesInput, DistributionSupport
from app.services.generation import GenerationService
from app.services.planner import PlannerService
from app.services.versions import VersionService


async def story_boosts(db, user_id, run_id, idea_id, body):
    from app.schemas.support import StoryBoostBatch

    await VersionService(db, user_id).state(idea_id)
    selected = await db.scalar(
        select(IdeaVersion).where(
            IdeaVersion.user_id == user_id,
            IdeaVersion.idea_id == idea_id,
            IdeaVersion.number == body.version,
        )
    )
    if not selected:
        raise AppError("VERSION_NOT_FOUND", "Select an exact saved content version", 404)
    key = f"story-boosts:{idea_id}:{body.version}:{body.count}"
    prior = await db.scalar(
        select(EngineEvent).where(EngineEvent.user_id == user_id, EngineEvent.event_key == key)
    )
    if prior:
        return {"boost_id": prior.id, **prior.data}
    generator = GenerationService(db, user_id, run_id)
    plan_key = key + ":plan"
    plan = await db.scalar(
        select(EngineEvent).where(EngineEvent.user_id == user_id, EngineEvent.event_key == plan_key)
    )
    if not plan:
        generated = await generator.llm.generate(
            "story_boosts",
            {
                "selected_brief": selected.data,
                "count": body.count,
                "guidance_tier": "general",
            },
            StoryBoostBatch,
        )
        plan = EngineEvent(
            user_id=user_id,
            event_key=plan_key,
            kind="story_boost_plan",
            subject_id=idea_id,
            data=generated.model_dump(),
        )
        db.add(plan)
        await db.commit()
    cards = []
    for index, item in enumerate(plan.data["ideas"]):
        state = await db.scalar(
            select(IdeaState).where(
                IdeaState.user_id == user_id,
                IdeaState.metadata_json["story_boost_key"].as_string() == key,
                IdeaState.metadata_json["boost_index"].as_integer() == index,
            )
        )
        if state:
            idea = await db.get(ContentIdea, state.idea_id)
            if not idea:
                raise AppError("BOOST_SOURCE_MISSING", "Saved boost history is unavailable", 409)
        else:
            data = {
                "lane": "own",
                "format": "story",
                "objective": "engage",
                "content": item["story"],
                "evidence": [],
                "rationale": "General Story support for exact selected brief",
                "limitations": ["Own Story performance evidence unavailable."],
                "category": "topic",
            }
            idea = await generator.save(
                data,
                metadata={
                    "artifact_type": "story_boost",
                    "story_boost_key": key,
                    "boost_index": index,
                    "parent_idea_id": idea_id,
                    "parent_version": body.version,
                    "purpose": item["purpose"],
                    "daily3_slot_filled": False,
                },
            )
            await db.commit()
        cards.append({"idea_id": idea.id, "purpose": item["purpose"], "content": idea.data})
    data = {
        "parent_idea_id": idea_id,
        "parent_version": body.version,
        "count": body.count,
        "cards": cards,
        "guidance_tier": "general",
        "daily3_slot_filled": False,
    }
    event = EngineEvent(
        user_id=user_id, event_key=key, kind="story_boosts", subject_id=idea_id, data=data
    )
    db.add(event)
    await db.flush()
    return {"boost_id": event.id, **data}


async def distribution_support(db, user_id, run_id, idea_id, version):
    await VersionService(db, user_id).state(idea_id)
    selected = await db.scalar(
        select(IdeaVersion).where(
            IdeaVersion.user_id == user_id,
            IdeaVersion.idea_id == idea_id,
            IdeaVersion.number == version,
        )
    )
    if not selected:
        raise AppError("VERSION_NOT_FOUND", "Select the exact saved content version", 404)
    key = f"distribution-support:{idea_id}:{version}"
    existing = await db.scalar(
        select(EngineEvent).where(EngineEvent.user_id == user_id, EngineEvent.event_key == key)
    )
    if existing:
        return {"support_id": existing.id, **existing.data}
    generated = await GenerationService(db, user_id, run_id).llm.generate(
        "distribution_support",
        {"selected_version": version, "content": selected.data},
        DistributionSupport,
    )
    result = DistributionSupport.model_validate(generated.model_dump())
    data = {
        "idea_id": idea_id,
        "version": version,
        "support": result.model_dump(),
        "automatic_actions_performed": False,
        "performance_predictions": None,
    }
    event = EngineEvent(
        user_id=user_id, event_key=key, kind="distribution_support", subject_id=idea_id, data=data
    )
    db.add(event)
    await db.flush()
    return {"support_id": event.id, **data}


async def daily_stories(
    db, user_id, run_id, body: DailyStoriesInput, delivery_day=None, scheduled=False
):
    planner = PlannerService(db, user_id)
    account = await planner.account()
    day = (await planner.clock()).date()
    profile = await db.scalar(select(CreatorProfile).where(CreatorProfile.user_id == user_id))
    if scheduled and (
        not profile
        or not profile.data.get("daily_story_auto_generate")
        or profile.data.get("paused")
        or (profile.data.get("holiday_until") and str(day) <= profile.data["holiday_until"])
    ):
        return {"status": "paused", "cards": [], "day": str(day)}
    if delivery_day and str(day) != delivery_day:
        return {"status": "delivery_expired", "day": delivery_day, "cards": []}
    key = f"daily-stories:{account.id}:{day}"
    existing = await db.scalar(
        select(EngineEvent).where(EngineEvent.user_id == user_id, EngineEvent.event_key == key)
    )
    if existing:
        if existing.data["count"] != body.count:
            raise AppError("STORY_SET_FROZEN", "Today's story count is already frozen", 409)
        return existing.data
    generator = GenerationService(db, user_id, run_id)
    checkpoint_key = key + ":source"
    checkpoint = await db.scalar(
        select(EngineEvent).where(
            EngineEvent.user_id == user_id, EngineEvent.event_key == checkpoint_key
        )
    )
    if checkpoint:
        if checkpoint.data["count"] != body.count:
            raise AppError("STORY_SET_FROZEN", "Today's story count is already reserved", 409)
        evidence = checkpoint.data["evidence"]
    else:
        evidence = await generator.evidence("own")
        if not evidence:
            raise AppError(
                "OWN_CONTEXT_REQUIRED", "Complete creator profile or scan own content first", 409
            )
        db.add(
            EngineEvent(
                user_id=user_id,
                event_key=checkpoint_key,
                kind="daily_story_source",
                subject_id=account.id,
                data={"evidence": evidence, "day": str(day), "count": body.count},
            )
        )
        await db.commit()
    cards = []
    excluded = [item["data"] for item in await generator.recent()]
    for index in range(body.count):
        state = await db.scalar(
            select(IdeaState).where(
                IdeaState.user_id == user_id,
                IdeaState.metadata_json["daily_story_key"].as_string() == key,
                IdeaState.metadata_json["story_index"].as_integer() == index,
            )
        )
        if state:
            idea = await db.get(ContentIdea, state.idea_id)
        else:
            data = await generator.generate(
                "own",
                "story",
                objective="engage",
                frozen_evidence=evidence,
                exclude=excluded,
                instruction="Create a standalone daily Story idea, not support for a Daily3 card. Use general guidance unless qualified own Story evidence exists.",
            )
            idea = await generator.save(
                data,
                metadata={
                    "artifact_type": "daily_story",
                    "daily_story_key": key,
                    "story_index": index,
                    "day": str(day),
                    "daily3_slot_filled": False,
                },
            )
            await db.commit()
        cards.append({"idea_id": idea.id, "content": idea.data})
        excluded.append(idea.data)
    result = {
        "day": str(day),
        "count": body.count,
        "cards": cards,
        "daily3_slot_filled": False,
        "created_at": now().isoformat(),
        "guidance": "general_unless_own_story_evidence_available",
    }
    db.add(
        EngineEvent(
            user_id=user_id, event_key=key, kind="daily_stories", subject_id=account.id, data=result
        )
    )
    await db.flush()
    return result
