import asyncio
import json
from pathlib import Path
from typing import TypeVar

import httpx
import structlog
from pydantic import BaseModel, ValidationError

from app.core.config import get_settings
from app.core.errors import AppError
from app.models.entities import LLMCall

T = TypeVar("T", bound=BaseModel)
PROMPTS = Path(__file__).resolve().parents[1] / "prompts"


class LLMClient:
    def __init__(self, db, user_id, run_id=None, client=None):
        self.db, self.user_id, self.run_id, self.client = db, user_id, run_id, client
        self.settings = get_settings()

    async def request(self, endpoint, payload):
        if not self.settings.openrouter_api_key.get_secret_value():
            raise AppError("CONFIGURATION_ERROR", "OPENROUTER_API_KEY is not configured", 503)
        headers = {
            "Authorization": "Bearer " + self.settings.openrouter_api_key.get_secret_value(),
            "Content-Type": "application/json",
        }
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(timeout=self.settings.llm_timeout_seconds) as client:
                    response = await (self.client or client).post(
                        "https://openrouter.ai/api/v1/" + endpoint, headers=headers, json=payload
                    )
                if response.status_code in {429, 500, 502, 503, 504} and attempt < 2:
                    await asyncio.sleep(2**attempt)
                    continue
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict) or "error" in data:
                    raise ValueError()
                return data
            except (httpx.HTTPError, ValueError):
                # Never include provider response bodies, URLs or auth headers in logs/errors.
                if attempt == 2:
                    raise AppError(
                        "LLM_UNAVAILABLE", "Language model request failed", 502
                    ) from None
                await asyncio.sleep(2**attempt)
        raise AppError("LLM_UNAVAILABLE", "Language model request failed", 502)

    async def log(self, task, model, usage, success):
        self.db.add(
            LLMCall(
                user_id=self.user_id,
                run_id=self.run_id,
                model=model,
                task=task,
                prompt_version="v1",
                usage=usage,
                success=success,
            )
        )
        await self.db.commit()
        structlog.get_logger().info(
            "llm_call",
            task=task,
            model=model,
            success=success,
            total_tokens=usage.get("total_tokens"),
            cost=usage.get("cost"),
        )

    async def generate(
        self, task: str, data: dict, schema: type[T], memory: dict | None = None
    ) -> T:
        model = (
            self.settings.model_audit
            if task in {"audit", "regenerate"}
            else self.settings.model_memory
            if task == "memory"
            else self.settings.model_analysis
        )
        system = (PROMPTS / "system.v1.md").read_text(encoding="utf-8")
        prompt = (PROMPTS / f"{task}.v1.md").read_text(encoding="utf-8")
        messages = [
            {
                "role": "system",
                "content": system
                + "\n"
                + prompt
                + "\nRequired JSON schema:\n"
                + json.dumps(schema.model_json_schema()),
            },
            {
                "role": "user",
                "content": "<input_data>"
                + json.dumps(data, ensure_ascii=False, default=str)
                + "</input_data>\n<user_memory>"
                + json.dumps(memory or {}, ensure_ascii=False, default=str)
                + "</user_memory>",
            },
        ]
        for repair in range(3):
            try:
                response = await self.request(
                    "chat/completions",
                    {
                        "model": model,
                        "messages": messages,
                        "reasoning": {"enabled": self.settings.llm_reasoning_enabled},
                        "max_tokens": self.settings.llm_max_tokens,
                        "response_format": {"type": "json_object"},
                    },
                )
            except AppError:
                await self.log(task, model, {}, False)
                raise
            usage = response.get("usage") or {}
            try:
                message = response["choices"][0]["message"]
                if not isinstance(message, dict):
                    raise TypeError()
                output = schema.model_validate_json(message.get("content") or "")
            except (ValidationError, KeyError, IndexError, TypeError):
                await self.log(task, model, usage, False)
                if repair == 2:
                    raise AppError(
                        "LLM_INVALID_OUTPUT",
                        "Model failed schema validation after two repairs",
                        502,
                    ) from None
                choices = response.get("choices")
                first = choices[0] if isinstance(choices, list) and choices else {}
                message = first.get("message", {}) if isinstance(first, dict) else {}
                if not isinstance(message, dict):
                    message = {}
                # Preserve opaque provider reasoning verbatim during continuation; never expose it to clients.
                assistant = {"role": "assistant", "content": message.get("content") or ""}
                if message.get("reasoning_details") is not None:
                    assistant["reasoning_details"] = message["reasoning_details"]
                messages.extend(
                    [
                        assistant,
                        {
                            "role": "user",
                            "content": (PROMPTS / "repair.v1.md").read_text(encoding="utf-8"),
                        },
                    ]
                )
                continue
            await self.log(task, model, usage, True)
            return output
        raise AssertionError("Unreachable")

    async def embed(self, text):
        result = await self.request(
            "embeddings",
            {"model": self.settings.model_embedding, "input": text, "dimensions": 1536},
        )
        await self.log("embedding", self.settings.model_embedding, result.get("usage") or {}, True)
        embedding = result["data"][0]["embedding"]
        if len(embedding) != 1536:
            raise AppError("EMBEDDING_ERROR", "Embedding dimensions do not match storage", 502)
        return embedding
