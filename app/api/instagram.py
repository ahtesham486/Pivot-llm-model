from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import DB, CurrentUser
from app.core.config import get_settings
from app.core.errors import AppError
from app.models.entities import DeletionRequest, InstagramAccount, User, uid
from app.services.instagram import InstagramService, purge_instagram

router = APIRouter(prefix="/instagram", tags=["Instagram"])


@router.get("/connect")
async def connect(user: CurrentUser, request: Request):
    return {
        "authorization_url": await InstagramService().authorization_url(
            user.id, request.app.state.redis
        )
    }


@router.get("/callback")
async def callback(request: Request, db: DB, state: str = "", code: str = "", error: str = ""):
    s = get_settings()
    service = InstagramService()
    try:
        user_id = await service.consume_state(state, request.app.state.redis)
        if not await db.get(User, user_id):
            raise AppError("USER_NOT_FOUND", "User no longer exists", 404)
        if error or not code:
            raise AppError("OAUTH_DENIED", "Instagram authorization was denied")
        await service.connect(db, user_id, code)
    except (AppError, IntegrityError) as exc:
        await db.rollback()
        reason = exc.code if isinstance(exc, AppError) else "IG_ALREADY_CONNECTED"
        return RedirectResponse(f"{s.frontend_url}/connect/error?reason={reason}", status_code=303)
    return RedirectResponse(f"{s.frontend_url}/connect/success", status_code=303)


@router.get("/account")
async def account(user: CurrentUser, db: DB):
    item = await db.scalar(select(InstagramAccount).where(InstagramAccount.user_id == user.id))
    return {
        "connected": bool(item),
        "profile": item.profile if item else None,
        "expires_at": item.expires_at if item else None,
    }


@router.delete("/disconnect", status_code=204)
async def disconnect(user: CurrentUser, db: DB):
    await purge_instagram(db, user.id)


async def meta_delete(signed_request, db):
    ig_id = InstagramService().signed_request(signed_request)
    account = await db.scalar(select(InstagramAccount).where(InstagramAccount.ig_user_id == ig_id))
    if account:
        await purge_instagram(db, account.user_id)
    confirmation = DeletionRequest(id=uid())
    db.add(confirmation)
    await db.commit()
    return {
        "confirmation_code": confirmation.id,
        "url": f"{get_settings().public_api_url}/api/v1/instagram/data-deletion/status/{confirmation.id}",
    }


@router.post("/deauthorize")
async def deauthorize(db: DB, signed_request: Annotated[str, Form()]):
    await meta_delete(signed_request, db)
    return {"success": True}


@router.post("/data-deletion")
async def deletion(db: DB, signed_request: Annotated[str, Form()]):
    return await meta_delete(signed_request, db)


@router.get("/data-deletion/status/{code}")
async def deletion_status(code: str, db: DB):
    item = await db.get(DeletionRequest, code)
    if not item:
        raise AppError("NOT_FOUND", "Unknown confirmation code", 404)
    return {"confirmation_code": code, "status": item.status}
