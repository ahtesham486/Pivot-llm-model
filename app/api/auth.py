from datetime import timedelta

from anyio import to_thread
from argon2.exceptions import VerificationError
from fastapi import APIRouter, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.api.deps import DB, CurrentUser, quota
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.security import decode, passwords, token
from app.models.entities import RefreshToken, User, now, uid

router = APIRouter()


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)


class RefreshInput(BaseModel):
    refresh_token: str


class Tokens(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


async def issue(db, user_id):
    s = get_settings()
    jti = uid()
    db.add(
        RefreshToken(
            id=jti, user_id=user_id, expires_at=now() + timedelta(days=s.refresh_token_days)
        )
    )
    await db.commit()
    return Tokens(
        access_token=token(user_id, "access", s.access_token_minutes * 60),
        refresh_token=token(user_id, "refresh", s.refresh_token_days * 86400, jti),
    )


async def auth_limit(request):
    await quota(request.app.state.redis, f"auth:{request.client.host}", 10, 60)


@router.post("/auth/register", response_model=Tokens, status_code=201, tags=["Auth"])
async def register(body: Credentials, request: Request, db: DB):
    await auth_limit(request)
    password_hash = await to_thread.run_sync(passwords.hash, body.password)
    user = User(email=str(body.email).lower(), password_hash=password_hash)
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise AppError("EMAIL_EXISTS", "Email is already registered", 409) from None
    return await issue(db, user.id)


@router.post("/auth/login", response_model=Tokens, tags=["Auth"])
async def login(body: Credentials, request: Request, db: DB):
    await auth_limit(request)
    user = await db.scalar(select(User).where(User.email == str(body.email).lower()))
    try:
        if not user or not await to_thread.run_sync(
            passwords.verify, user.password_hash, body.password
        ):
            raise VerificationError()
    except VerificationError:
        raise AppError("INVALID_CREDENTIALS", "Email or password is incorrect", 401) from None
    return await issue(db, user.id)


@router.post("/auth/refresh", response_model=Tokens, tags=["Auth"])
async def refresh(body: RefreshInput, request: Request, db: DB):
    await auth_limit(request)
    claims = decode(body.refresh_token, "refresh")
    deleted = await db.execute(
        delete(RefreshToken)
        .where(
            RefreshToken.id == claims["jti"],
            RefreshToken.user_id == claims["sub"],
            RefreshToken.expires_at > now(),
        )
        .returning(RefreshToken.id)
    )
    if not deleted.scalar_one_or_none():
        raise AppError("INVALID_TOKEN", "Refresh token was revoked or already used", 401)
    return await issue(db, claims["sub"])


@router.get("/me", tags=["User"])
async def me(user: CurrentUser):
    return {"id": user.id, "email": user.email}


@router.delete("/me", status_code=204, tags=["User"])
async def remove_me(user: CurrentUser, db: DB):
    await db.delete(user)
    await db.commit()
