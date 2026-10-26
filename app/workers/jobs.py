import asyncio
from datetime import timedelta

import structlog
from arq import cron
from arq.connections import RedisSettings
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.core.errors import AppError
from app.db.session import Session
from app.models.entities import AuditRun, InstagramAccount, LLMCall, ScrapeCache, now
from app.services.instagram import InstagramService
from app.services.pipeline import Pipeline
from app.services.queue import KIND_STEPS, recover_jobs, safe_dispatch


async def run_step(ctx, run_id, step):
    redis = ctx["redis"]
    async with Session() as db:
        run = await db.get(AuditRun, run_id)
        if not run or run.status in {"cancelled", "completed", "failed"}:
            return
        # Serialize this user's jobs and memory merges across all worker processes.
        lock = redis.lock(f"worker:user:{run.user_id}", timeout=1800, blocking_timeout=1)
        if not await lock.acquire():
            return  # Durable dispatcher retries the pending row.
        try:
            await db.refresh(run, with_for_update=True)
            if run.status in {"cancelled", "completed", "failed"}:
                return
            pending = next(
                (s for s in KIND_STEPS[run.kind] if run.steps[s]["status"] != "completed"), None
            )
            if pending != step:
                return
            state = dict(run.steps[step])
            state.update(status="running", progress=10, attempts=state.get("attempts", 0) + 1)
            run.steps = {**run.steps, step: state}
            run.status, run.updated_at = "running", now()
            await db.commit()
            try:
                result, warnings = await asyncio.wait_for(
                    Pipeline(db, redis, run).execute(step), timeout=1500
                )
                await db.refresh(run, with_for_update=True)
                if run.status == "cancelled":
                    return
                if step == "QUESTIONNAIRE" and result is None:
                    run.status = "waiting_questionnaire"
                    run.steps = {**run.steps, step: {**state, "status": "waiting", "progress": 0}}
                    await db.commit()
                    return
                run.context = {**run.context, step: result, "result": result}
                run.warnings = list(dict.fromkeys([*run.warnings, *warnings]))
                run.steps = {**run.steps, step: {**state, "status": "completed", "progress": 100}}
                run.status = (
                    "completed"
                    if all(v["status"] == "completed" for v in run.steps.values())
                    else "queued"
                )
                calls = (await db.scalars(select(LLMCall).where(LLMCall.run_id == run.id))).all()
                run.cost_totals = {
                    "llm_reported_usd": sum(float(c.usage.get("cost") or 0) for c in calls),
                    "llm_tokens": sum(int(c.usage.get("total_tokens") or 0) for c in calls),
                    "unpriced_calls": sum(1 for c in calls if c.usage.get("cost") is None),
                }
                run.updated_at = now()
                await db.commit()
                if run.status == "queued":
                    await safe_dispatch(redis, run)
            except Exception as exc:
                await db.rollback()
                run = await db.get(AuditRun, run_id, populate_existing=True, with_for_update=True)
                if not run or run.status == "cancelled":
                    return
                code = exc.code if isinstance(exc, AppError) else "STEP_FAILED"
                retryable = code in {"STEP_FAILED", "SCRAPE_ERROR", "LLM_UNAVAILABLE"}
                retry = retryable and state["attempts"] < 3
                run.steps = {
                    **run.steps,
                    step: {**state, "status": "pending" if retry else "failed", "error": code},
                }
                run.status, run.updated_at = ("queued" if retry else "failed"), now()
                await db.commit()
                structlog.get_logger().warning("step_failed", run_id=run_id, step=step, code=code)
                if retry:
                    await redis.enqueue_job(
                        "run_step",
                        run.id,
                        step,
                        _job_id=f"{run.id}:{step}:{state['attempts']}",
                        _defer_by=timedelta(seconds=10 * state["attempts"]),
                    )
        finally:
            await lock.release()


async def refresh_instagram_tokens(ctx):
    async with Session() as db:
        accounts = (
            await db.scalars(
                select(InstagramAccount).where(
                    InstagramAccount.expires_at < now() + timedelta(days=7),
                    InstagramAccount.expires_at > now(),
                    InstagramAccount.last_sync < now() - timedelta(days=1),
                )
            )
        ).all()
        for account in accounts:
            try:
                await InstagramService().refresh(account)
                await db.commit()
            except AppError:
                await db.rollback()
                structlog.get_logger().warning("instagram_refresh_failed")
        await db.execute(delete(ScrapeCache).where(ScrapeCache.expires_at < now()))
        await db.commit()


class WorkerSettings:
    functions = [run_step]
    cron_jobs = [
        cron(recover_jobs, second={0, 30}, run_at_startup=True),
        cron(refresh_instagram_tokens, hour=3, minute=0),
    ]
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 8
    job_timeout = 1600
    keep_result = 0
    max_tries = 3
    allow_abort_jobs = True
