import base64
import hashlib
import hmac
import json

import httpx
import pytest
import respx

from app.core.config import get_settings
from app.core.errors import AppError
from app.services.instagram import InstagramService


@respx.mock
async def test_exchange_and_professional_profile():
    respx.post("https://api.instagram.com/oauth/access_token").mock(
        return_value=httpx.Response(200, json={"access_token": "short"})
    )
    respx.get("https://graph.instagram.com/access_token").mock(
        return_value=httpx.Response(200, json={"access_token": "long", "expires_in": 5184000})
    )
    route = respx.get("https://graph.instagram.com/me").mock(
        return_value=httpx.Response(
            200,
            json={
                "user_id": "42",
                "username": "creator",
                "account_type": "BUSINESS",
                "profile_picture_url": "https://cdn/expired",
            },
        )
    )
    service = InstagramService()
    assert (await service.exchange("code"))["access_token"] == "long"
    assert "profile_picture_url" not in await service.profile("long")
    route.mock(return_value=httpx.Response(200, json={"account_type": "PERSONAL"}))
    with pytest.raises(AppError, match="Business or Creator"):
        await service.profile("long")


def test_signed_request(monkeypatch):
    monkeypatch.setenv("META_APP_SECRET", "test-secret")
    get_settings.cache_clear()

    def encode(b):
        return base64.urlsafe_b64encode(b).decode().rstrip("=")

    payload = encode(json.dumps({"algorithm": "HMAC-SHA256", "user_id": "42"}).encode())
    signature = encode(hmac.new(b"test-secret", payload.encode(), hashlib.sha256).digest())
    assert InstagramService().signed_request(signature + "." + payload) == "42"
    with pytest.raises(AppError):
        InstagramService().signed_request("bad." + payload)
    get_settings.cache_clear()
