import base64
import hashlib
import hmac
import json
from datetime import timedelta
from urllib.parse import urlencode

import httpx
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.security import cipher, decode, token
from app.models.entities import (
    AuditRun,
    ContentIdea,
    IdeaFeedback,
    Influencer,
    InstagramAccount,
    LLMCall,
    PerformanceSnapshot,
    ProfileSnapshot,
    Reel,
    ScrapeCache,
    UserMemory,
    UserSummary,
    now,
)


class InstagramService:
    def __init__(self, client=None):
        self.settings = get_settings()
        self.client = client

    async def request(self, method, url, **kwargs):
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await (self.client or client).request(method, url, **kwargs)
                response.raise_for_status()
                data = response.json()
                if "error" in data:
                    raise ValueError()
                return data
        except (httpx.HTTPError, ValueError):
            raise AppError(
                "INSTAGRAM_ERROR", "Instagram request failed; reconnect if the token expired", 502
            ) from None

    async def authorization_url(self, user_id, redis):
        if not self.settings.meta_app_id:
            raise AppError("CONFIGURATION_ERROR", "META_APP_ID is not configured", 503)
        state = token(user_id, "oauth", 600)
        claims = decode(state, "oauth")
        await redis.set(f"oauth:{claims['jti']}", user_id, ex=600)
        scope = "instagram_business_basic"
        if self.settings.meta_insights_enabled:
            scope += ",instagram_business_manage_insights"
        return "https://www.instagram.com/oauth/authorize?" + urlencode(
            {
                "client_id": self.settings.meta_app_id,
                "redirect_uri": self.settings.meta_redirect_uri,
                "scope": scope,
                "response_type": "code",
                "state": state,
            }
        )

    async def consume_state(self, state, redis):
        claims = decode(state, "oauth")
        stored = await redis.getdel(f"oauth:{claims['jti']}")
        if isinstance(stored, bytes):
            stored = stored.decode()
        if stored != claims["sub"]:
            raise AppError("INVALID_STATE", "OAuth state is expired or already used", 400)
        return claims["sub"]

    async def exchange(self, code):
        short = await self.request(
            "POST",
            "https://api.instagram.com/oauth/access_token",
            data={
                "client_id": self.settings.meta_app_id,
                "client_secret": self.settings.meta_app_secret.get_secret_value(),
                "grant_type": "authorization_code",
                "redirect_uri": self.settings.meta_redirect_uri,
                "code": code,
            },
        )
        return await self.request(
            "GET",
            "https://graph.instagram.com/access_token",
            params={
                "grant_type": "ig_exchange_token",
                "client_secret": self.settings.meta_app_secret.get_secret_value(),
                "access_token": short["access_token"],
            },
        )

    async def profile(self, access_token):
        data = await self.request(
            "GET",
            "https://graph.instagram.com/me",
            params={
                "fields": "user_id,username,name,account_type,profile_picture_url,followers_count,follows_count,media_count,biography",
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if data.get("account_type", "").upper() not in {"BUSINESS", "MEDIA_CREATOR", "CREATOR"}:
            raise AppError(
                "IG_ACCOUNT_NOT_PROFESSIONAL",
                "Connect a Business or Creator Instagram account",
                422,
            )
        data.pop("profile_picture_url", None)
        return data

    async def connect(self, db, user_id, code):
        fernet = cipher()
        result = await self.exchange(code)
        profile = await self.profile(result["access_token"])
        account = await db.scalar(
            select(InstagramAccount).where(InstagramAccount.user_id == user_id)
        )
        if account is None:
            account = InstagramAccount(user_id=user_id)
            db.add(account)
        account.ig_user_id = str(profile["user_id"])
        account.username = profile["username"]
        account.account_type = profile["account_type"]
        account.encrypted_token = fernet.encrypt(result["access_token"].encode()).decode()
        account.expires_at = now() + timedelta(seconds=result.get("expires_in", 5184000))
        account.last_sync = now()
        account.profile = profile
        await db.commit()

    async def refresh(self, account):
        result = await self.request(
            "GET",
            "https://graph.instagram.com/refresh_access_token",
            params={
                "grant_type": "ig_refresh_token",
                "access_token": cipher().decrypt(account.encrypted_token.encode()).decode(),
            },
        )
        account.encrypted_token = cipher().encrypt(result["access_token"].encode()).decode()
        account.expires_at = now() + timedelta(seconds=result.get("expires_in", 5184000))
        account.last_sync = now()

    def signed_request(self, signed):
        secret = self.settings.meta_app_secret.get_secret_value()
        if not secret:
            raise AppError("CONFIGURATION_ERROR", "Meta callbacks are not configured", 503)
        try:
            signature, payload = signed.split(".", 1)
            decoded = base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))
            expected = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()
            if not hmac.compare_digest(decoded, expected):
                raise ValueError()
            data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
            if data.get("algorithm", "").upper() != "HMAC-SHA256" or not data.get("user_id"):
                raise ValueError()
            return str(data["user_id"])
        except (ValueError, KeyError, TypeError):
            raise AppError("INVALID_SIGNATURE", "Invalid Meta signed request", 400) from None


async def purge_instagram(db, user_id):
    # Derived analyses and memory may contain Instagram personal data too.
    for model in (
        IdeaFeedback,
        ContentIdea,
        PerformanceSnapshot,
        LLMCall,
        AuditRun,
        ProfileSnapshot,
        Reel,
        Influencer,
        ScrapeCache,
        UserMemory,
        UserSummary,
        InstagramAccount,
    ):
        await db.execute(delete(model).where(model.user_id == user_id))
    await db.commit()
