"""Provider factory: turn settings into a concrete AI provider.

Returns ``None`` when AI is disabled — callers must then use the rule-based
layer. Configuration problems raise :class:`AIUnavailable` with an actionable
message instead of failing silently mid-run.
"""

from __future__ import annotations

from ..config import Settings
from ..logging_setup import get_logger
from .base import AIProvider, AIUnavailable, AIClassifier, AIResult, AIUsage
from .deepseek_provider import DeepSeekProvider
from .ollama_provider import OllamaProvider
from .openai_provider import OpenAICompatibleProvider

logger = get_logger(__name__)

__all__ = [
    "AIProvider",
    "AIClassifier",
    "AIUnavailable",
    "AIResult",
    "AIUsage",
    "build_provider",
    "describe_providers",
]

SUPPORTED = ("openai", "deepseek", "ollama")


def build_provider(settings: Settings, provider_name: str | None = None) -> AIProvider | None:
    if not settings.ai_enabled:
        return None
    name = (provider_name or settings.ai_provider or "").strip().lower()
    if not name:
        raise AIUnavailable(
            "AI_ENABLED=true tetapi AI_PROVIDER kosong. Pilih salah satu: openai, deepseek, ollama."
        )
    if name not in SUPPORTED:
        raise AIUnavailable(f"provider '{name}' tidak didukung; pilih: {', '.join(SUPPORTED)}")

    model = settings.ai_model
    if not model:
        raise AIUnavailable("AI_MODEL kosong; tentukan model yang akan dipakai.")

    try:
        if name == "ollama":
            return OllamaProvider(
                model=model,
                base_url=settings.ai_base_url,
                timeout=settings.ai_timeout_seconds,
            )
        if name == "deepseek":
            if not settings.ai_api_key:
                raise AIUnavailable("DEEPSEEK membutuhkan AI_API_KEY.")
            return DeepSeekProvider(
                model=model,
                api_key=settings.ai_api_key,
                base_url=settings.ai_base_url,
                timeout=settings.ai_timeout_seconds,
            )
        if not settings.ai_base_url:
            raise AIUnavailable("provider 'openai' membutuhkan AI_BASE_URL (endpoint OpenAI-compatible).")
        if not settings.ai_api_key:
            raise AIUnavailable("provider 'openai' membutuhkan AI_API_KEY.")
        return OpenAICompatibleProvider(
            model=model,
            base_url=settings.ai_base_url,
            api_key=settings.ai_api_key,
            timeout=settings.ai_timeout_seconds,
        )
    except ValueError as exc:
        raise AIUnavailable(str(exc)) from exc


def describe_providers() -> list[dict[str, str]]:
    return [
        {"id": "openai", "label": "OpenAI-compatible", "requires": "AI_BASE_URL, AI_API_KEY, AI_MODEL"},
        {"id": "deepseek", "label": "DeepSeek", "requires": "AI_API_KEY, AI_MODEL"},
        {"id": "ollama", "label": "Ollama (lokal)", "requires": "AI_MODEL, opsional AI_BASE_URL"},
    ]
