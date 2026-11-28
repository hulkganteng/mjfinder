"""OpenAI-compatible chat completions provider.

Works with any endpoint that implements ``POST /chat/completions`` in the
OpenAI shape. Only documented request fields are used; no tools, no functions,
no streaming, no server-side retrieval.
"""

from __future__ import annotations

import httpx

from ..logging_setup import get_logger
from .base import AIProvider, AIUsage

logger = get_logger(__name__)


class OpenAICompatibleProvider(AIProvider):
    name = "openai"

    def __init__(
        self,
        *,
        model: str,
        base_url: str,
        api_key: str,
        timeout: float = 45.0,
        name: str | None = None,
    ) -> None:
        super().__init__(model=model, base_url=base_url, api_key=api_key, timeout=timeout)
        if name:
            self.name = name
        if not base_url:
            raise ValueError("base_url wajib untuk provider OpenAI-compatible")
        if not model:
            raise ValueError("model wajib untuk provider OpenAI-compatible")

    def _endpoint(self) -> str:
        base = self.base_url
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    async def complete(
        self, *, system: str, user: str, max_tokens: int, temperature: float
    ) -> tuple[str, AIUsage]:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
            "response_format": {"type": "json_object"},
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(self._endpoint(), json=payload, headers=headers)
        if response.status_code == 429:
            raise RuntimeError("rate limited oleh provider (429)")
        if response.status_code >= 400:
            raise RuntimeError(f"HTTP {response.status_code} dari provider: {response.text[:300]}")
        data = response.json()
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("respons provider tidak memiliki choices[0].message.content") from exc
        usage_payload = data.get("usage") or {}
        usage = AIUsage(
            prompt_tokens=int(usage_payload.get("prompt_tokens") or 0),
            completion_tokens=int(usage_payload.get("completion_tokens") or 0),
        )
        return str(content), usage
