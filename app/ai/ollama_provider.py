"""Ollama provider (local models, no API key required).

Uses ``POST /api/chat`` with ``format="json"`` so the model is constrained to
JSON output. No tools are exposed to the model.
"""

from __future__ import annotations

import httpx

from .base import AIProvider, AIUsage

DEFAULT_BASE_URL = "http://127.0.0.1:11434"


class OllamaProvider(AIProvider):
    name = "ollama"

    def __init__(self, *, model: str, base_url: str = "", api_key: str = "", timeout: float = 90.0) -> None:
        super().__init__(
            model=model,
            base_url=(base_url or DEFAULT_BASE_URL).rstrip("/"),
            api_key=api_key,
            timeout=timeout,
        )
        if not model:
            raise ValueError("model wajib untuk provider ollama")

    async def complete(
        self, *, system: str, user: str, max_tokens: int, temperature: float
    ) -> tuple[str, AIUsage]:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "format": "json",
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(f"{self.base_url}/api/chat", json=payload)
        if response.status_code >= 400:
            raise RuntimeError(f"HTTP {response.status_code} dari Ollama: {response.text[:300]}")
        data = response.json()
        try:
            content = data["message"]["content"]
        except (KeyError, TypeError) as exc:
            raise RuntimeError("respons Ollama tidak memiliki message.content") from exc
        usage = AIUsage(
            prompt_tokens=int(data.get("prompt_eval_count") or 0),
            completion_tokens=int(data.get("eval_count") or 0),
        )
        return str(content), usage
