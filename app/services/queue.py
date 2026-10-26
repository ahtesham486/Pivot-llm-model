from datetime import timedelta

from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.errors import AppError
from app.models.entities import AuditRun, InstagramAccount, User, now

STEPS = [
    "PROFILE",
    "REELS_ANALYSIS",
    "INFLUENCERS",
    "DEEP_DIVE",
    "QUESTIONNAIRE",
    "AUDIT_GENERATION",
    "MEMORY_UPDATE",
]
KIND_STEPS = {
    "audit": STEPS,
    "profile": ["PROFILE"],
    "reels": ["PROFILE", "REELS_ANALYSIS"],
    "deep_dive": ["PROFILE", "REELS_ANALYSIS", "DEEP_DIVE"],
    "influencer": ["INFLUENCERS"],
    "influencer_add": ["INFLUENCER_ADD"],
    "suggest": ["SUGGEST"],
    "regenerate": ["REGENERATE"],
    "recommendations": ["RECOMMENDATIONS"],
    "memory": ["MEMORY_UPDATE"],
}


async def create_job(db, redis, user_id, kind, context=None, *, commit=True):
    # Row lock serializes daily quota decisions across API processes.
    await db.scalar(select(User).where(User.id == user_id).with_for_update())
    s = get_settings()
    midnight = now().replace(hour=0, minute=0, second=0, microsecond=0)
    query = (
        select(func.count())
        .select_from(AuditRun)
        .where(AuditRun.user_id == user_id, AuditRun.created_at >= midnight)
    )
    if kind == "audit":
        count = await db.scalar(query.where(AuditRun.kind == "audit"))
        limit = s.daily_audit_limit
    else:
        count = await db.scalar(query.where(AuditRun.kind != "audit"))
        limit = s.daily_job_limit
    if (count or 0) >= limit:
        raise AppError("DAILY_LIMIT", "Daily job allowance reached", 429)
    if kind in {"audit", "profile", "reels", "deep_dive"}:
        account = await db.scalar(
            select(InstagramAccount).where(InstagramAccount.user_id == user_id)
        )
        if not account or account.expires_at.timestamp() <= now().timestamp():
            raise AppError(
                "PREREQUISITES_MISSING", "Connect Instagram first", 422, missing=["instagram"]
            )
    run = AuditRun(
        user_id=user_id,
        kind=kind,
        context=context or {},
        status="queued",
        steps={
            step: {"status": "pending", "progress": 0, "attempts": 0} for step in KIND_STEPS[kind]
        },
    )
    db.add(run)
    await db.flush()
    if not commit:
        return run
    await db.commit()
    # The committed row is a durable outbox. A cron dispatcher recovers failed enqueue attempts.
    try:
        await dispatch(redis, run)
    except Exception:
        pass
    return run


async def safe_dispatch(redis, run):
    try:
        await dispatch(redis, run)
    except Exception:
        pass  # The durable outbox is retried by recover_jobs.


async def dispatch(redis, run):
    for step in KIND_STEPS[run.kind]:
        state = run.steps.get(step, {})
        if state.get("status") != "completed":
            attempt = state.get("attempts", 0)
            return await redis.enqueue_job(
                "run_step", run.id, step, _job_id=f"{run.id}:{step}:{attempt}"
            )


async def recover_jobs(ctx):
    from app.db.session import Session

    async with Session() as db:
        rows = (
            await db.scalars(
                select(AuditRun).where(
                    AuditRun.status.in_(["queued", "running"]),
                    AuditRun.updated_at < now() - timedelta(seconds=30),
                )
            )
        ).all()
        for run in rows:
            await dispatch(ctx["redis"], run)
