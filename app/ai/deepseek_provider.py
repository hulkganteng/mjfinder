"""DeepSeek provider (OpenAI-compatible endpoint)."""

from __future__ import annotations

from .openai_provider import OpenAICompatibleProvider

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"


class DeepSeekProvider(OpenAICompatibleProvider):
    name = "deepseek"

    def __init__(self, *, model: str, api_key: str, base_url: str = "", timeout: float = 45.0) -> None:
        super().__init__(
            model=model,
            base_url=base_url or DEFAULT_BASE_URL,
            api_key=api_key,
            timeout=timeout,
            name="deepseek",
        )
