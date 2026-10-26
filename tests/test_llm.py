import json
from unittest.mock import AsyncMock, Mock

import httpx
import respx

from app.core.config import get_settings
from app.schemas.audit import Recommendations
from app.services.llm import LLMClient


@respx.mock
async def test_repair_preserves_reasoning_and_auth(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake-key")
    get_settings.cache_clear()
    reasoning = [{"type": "reasoning.encrypted", "data": "opaque"}]
    route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "bad", "reasoning_details": reasoning}}],
                    "usage": {"total_tokens": 5},
                },
            ),
            httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "answer": "Try a tutorial",
                                        "recommendations": [],
                                        "limitations": ["No history"],
                                    }
                                )
                            }
                        }
                    ]
                },
            ),
        ]
    )
    db = Mock(commit=AsyncMock())
    result = await LLMClient(db, "u").generate("recommendations", {}, Recommendations)
    assert result.answer == "Try a tutorial"
    second = json.loads(route.calls[1].request.content)
    assert second["messages"][2]["reasoning_details"] == reasoning
    assert all(call.request.headers["Authorization"] == "Bearer fake-key" for call in route.calls)
    assert db.add.call_count == 2
    get_settings.cache_clear()
