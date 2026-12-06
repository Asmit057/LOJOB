"""Chat completions through any OpenAI-compatible API (OpenAI, Gemini, Groq, ...)."""

import json
import re
from typing import Any

import openai

from app.ai_engine.provider import LLMError, rate_limiter
from app.core.config import AIConfig

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)


def parse_json_object(content: str) -> dict[str, Any]:
    """Parse a JSON object from a model reply, tolerating ```json fences and text around the object."""
    text = _FENCE.sub("", content.strip())
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise LLMError("The AI returned invalid JSON") from None
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError as exc:
            raise LLMError("The AI returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise LLMError("The AI returned JSON that is not an object")
    return data


class OpenAIProvider:
    def __init__(self, cfg: AIConfig) -> None:
        self.name = cfg.provider
        self._cfg = cfg
        self._client = openai.AsyncOpenAI(api_key=cfg.api_key, base_url=cfg.base_url, timeout=cfg.timeout,
                                          max_retries=2)
        self._model = cfg.model
        self._json_mode = True

    async def _create(self, messages: list[dict[str, str]]) -> Any:
        await rate_limiter.wait(self._cfg.requests_per_minute)
        kwargs: dict[str, Any] = {"model": self._model, "messages": messages}
        if self._json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        return await self._client.chat.completions.create(**kwargs)

    async def complete_json(self, *, system: str, user: str) -> dict[str, Any]:
        messages = [{"role": "system", "content": system + "\nReply with one JSON object only."},
                    {"role": "user", "content": user}]
        try:
            try:
                response = await self._create(messages)
            except openai.BadRequestError:
                if not self._json_mode:
                    raise
                self._json_mode = False   # some compatible servers don't support JSON mode: ask in the prompt only
                response = await self._create(messages)
        except openai.OpenAIError as exc:
            raise LLMError(f"AI request failed ({self.name}): {type(exc).__name__}") from exc
        content = (response.choices[0].message.content or "") if response.choices else ""
        return parse_json_object(content)
