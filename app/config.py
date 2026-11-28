"""Configuration loading.

Order of precedence (highest last):
1. Built-in defaults in :class:`Settings`
2. ``config/settings.json`` (non-secret operator config)
3. Environment variables / ``.env`` (secrets and environment overrides)

Secrets are only ever read from the environment. ``to_public_dict`` exists so
the web UI and CLI can display configuration without leaking them.
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field

from .constants import OFFICIAL_BULK_INTERVAL_SECONDS, OFFICIAL_MAX_BATCH_SIZE, SUBMIT_FORM_STYLE_DEFAULT

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
STORAGE_ROOT = PROJECT_ROOT / "storage"
OUTPUT_ROOT = PROJECT_ROOT / "output"

_SECRET_FIELDS = frozenset(
    {
        "ai_api_key",
        "google_api_key",
        "bing_api_key",
        "search_api_key",
        "telegram_bot_token",
    }
)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "y"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _env_str(name: str, default: str) -> str:
    raw = os.getenv(name)
    return default if raw is None else raw.strip()


class Settings(BaseModel):
    """Runtime configuration for JudolWatch Scanner."""

    model_config = ConfigDict(extra="ignore")

    # --- application -------------------------------------------------------
    app_env: str = "development"
    timezone: str = "Asia/Jakarta"
    log_level: str = "INFO"

    # --- storage -----------------------------------------------------------
    database_path: Path = Field(default=STORAGE_ROOT / "judolwatch.db")
    storage_root: Path = STORAGE_ROOT
    output_root: Path = OUTPUT_ROOT

    # --- safety switches (all off by default) ------------------------------
    live_discovery_enabled: bool = False
    live_verification_enabled: bool = False
    browser_verification_enabled: bool = False
    ai_enabled: bool = False

    #: Only ever set by the automated test-suite. Allows the verifier to reach
    #: a loopback fixture server. Refused outright when ``app_env == "production"``.
    test_mode_allow_loopback: bool = False

    # --- HTTP inspection ---------------------------------------------------
    http_timeout_seconds: float = 12.0
    http_connect_timeout_seconds: float = 6.0
    http_max_bytes: int = 1_500_000
    http_max_redirects: int = 5
    http_user_agent: str = (
        "JudolWatchScanner/0.1 (defensive hackathon tool; public pages only; contact: local operator)"
    )
    http_per_host_rate: float = 1.0  # requests per second per host
    http_per_host_burst: int = 2
    http_concurrency: int = 4
    http_verify_tls: bool = True
    #: Hard ceiling for a single verification command.
    verify_default_limit: int = 50

    # --- browser -----------------------------------------------------------
    browser_timeout_seconds: float = 25.0
    browser_viewport_width: int = 1280
    browser_viewport_height: int = 800

    # --- AI ----------------------------------------------------------------
    ai_provider: str = ""  # openai | deepseek | ollama
    ai_model: str = ""
    ai_base_url: str = ""
    ai_api_key: str = ""
    ai_timeout_seconds: float = 45.0
    ai_max_output_tokens: int = 700
    ai_max_input_chars: int = 6000
    ai_temperature: float = 0.1
    ai_prompt_version: str = "judol-classify-v1"
    ai_cache_enabled: bool = True
    ai_max_calls_per_run: int = 100
    ai_max_cost_usd: float = 1.0
    ai_cost_per_1k_input_tokens: float = 0.0
    ai_cost_per_1k_output_tokens: float = 0.0

    # --- discovery ---------------------------------------------------------
    google_api_key: str = ""
    google_cx: str = ""
    bing_api_key: str = ""
    search_api_key: str = ""
    search_base_url: str = ""
    discovery_max_results_per_query: int = 10

    # --- competition -------------------------------------------------------
    competition_batch_size: int = OFFICIAL_MAX_BATCH_SIZE
    competition_bulk_interval_seconds: int = OFFICIAL_BULK_INTERVAL_SECONDS
    submit_form_style: str = SUBMIT_FORM_STYLE_DEFAULT

    # --- web ---------------------------------------------------------------
    web_host: str = "127.0.0.1"
    web_port: int = 8000

    # ------------------------------------------------------------------
    @property
    def evidence_dir(self) -> Path:
        return self.storage_root / "evidence"

    @property
    def datasets_dir(self) -> Path:
        return self.storage_root / "datasets"

    @property
    def logs_dir(self) -> Path:
        return self.storage_root / "logs"

    @property
    def exports_dir(self) -> Path:
        return self.output_root

    def ensure_dirs(self) -> None:
        for path in (
            self.storage_root,
            self.evidence_dir,
            self.datasets_dir,
            self.logs_dir,
            self.output_root,
            self.output_root / "submission",
            self.database_path.parent,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def to_public_dict(self) -> dict[str, Any]:
        data = self.model_dump(mode="json")
        for key in _SECRET_FIELDS:
            if key in data:
                data[key] = "<set>" if data[key] else ""
        return data

    def validate_safety(self) -> list[str]:
        """Return human-readable problems that must block live behaviour."""
        problems: list[str] = []
        if self.app_env == "production" and self.test_mode_allow_loopback:
            problems.append("test_mode_allow_loopback must be false in production")
        if self.browser_verification_enabled and not self.live_verification_enabled:
            problems.append("browser_verification_enabled requires live_verification_enabled")
        if not (1 <= self.competition_batch_size <= OFFICIAL_MAX_BATCH_SIZE):
            problems.append(
                f"competition_batch_size must be between 1 and {OFFICIAL_MAX_BATCH_SIZE}"
            )
        if self.competition_bulk_interval_seconds < 0:
            problems.append("competition_bulk_interval_seconds cannot be negative")
        if self.submit_form_style not in {"canonical", "original"}:
            problems.append("submit_form_style must be 'canonical' or 'original'")
        if self.http_max_bytes > 20_000_000:
            problems.append("http_max_bytes above 20MB is not permitted by this tool")
        return problems


def _load_settings_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _coerce_overlay(base: Settings, overlay: dict[str, Any]) -> dict[str, Any]:
    """Only allow keys the model already knows, coercing obvious shapes."""
    known = set(Settings.model_fields.keys())
    out: dict[str, Any] = {}
    for key, value in overlay.items():
        if key not in known:
            continue
        field = Settings.model_fields[key]
        annotation = str(field.annotation)
        try:
            if "Path" in annotation:
                out[key] = Path(value)
            elif "bool" in annotation:
                out[key] = bool(value)
            elif "int" in annotation:
                out[key] = int(value)
            elif "float" in annotation:
                out[key] = float(value)
            else:
                out[key] = str(value)
        except (TypeError, ValueError):
            continue
    return out


def build_settings(env_file: Path | None = None) -> Settings:
    load_dotenv(dotenv_path=env_file or (PROJECT_ROOT / ".env"), override=False)

    data = Settings().model_dump()
    data.update(_coerce_overlay(Settings(), _load_settings_json(CONFIG_DIR / "settings.json")))

    env_map: dict[str, tuple[str, Any]] = {
        "app_env": ("APP_ENV", "development"),
        "log_level": ("LOG_LEVEL", "INFO"),
        "database_path": ("DATABASE_PATH", ""),
        "live_discovery_enabled": ("LIVE_DISCOVERY_ENABLED", False),
        "live_verification_enabled": ("LIVE_VERIFICATION_ENABLED", False),
        "browser_verification_enabled": ("BROWSER_VERIFICATION_ENABLED", False),
        "ai_enabled": ("AI_ENABLED", False),
        "test_mode_allow_loopback": ("TEST_MODE_ALLOW_LOOPBACK", False),
        "http_timeout_seconds": ("HTTP_TIMEOUT_SECONDS", 0.0),
        "http_max_bytes": ("HTTP_MAX_BYTES", 0),
        "http_max_redirects": ("HTTP_MAX_REDIRECTS", 0),
        "http_concurrency": ("HTTP_CONCURRENCY", 0),
        "http_per_host_rate": ("HTTP_PER_HOST_RATE", 0.0),
        "http_verify_tls": ("HTTP_VERIFY_TLS", True),
        "ai_provider": ("AI_PROVIDER", ""),
        "ai_model": ("AI_MODEL", ""),
        "ai_base_url": ("AI_BASE_URL", ""),
        "ai_api_key": ("AI_API_KEY", ""),
        "google_api_key": ("GOOGLE_API_KEY", ""),
        "google_cx": ("GOOGLE_CX", ""),
        "bing_api_key": ("BING_API_KEY", ""),
        "search_api_key": ("SEARCH_API_KEY", ""),
        "search_base_url": ("SEARCH_BASE_URL", ""),
        "competition_batch_size": ("COMPETITION_BATCH_SIZE", 0),
        "competition_bulk_interval_seconds": ("COMPETITION_BULK_INTERVAL_SECONDS", 0),
        "submit_form_style": ("SUBMIT_FORM_STYLE", ""),
        "web_host": ("WEB_HOST", ""),
        "web_port": ("WEB_PORT", 0),
    }

    for field_name, (env_name, default) in env_map.items():
        if not env_name or field_name not in Settings.model_fields:
            continue
        current = data.get(field_name, default)
        if isinstance(current, bool) or isinstance(default, bool):
            data[field_name] = _env_bool(env_name, bool(current))
        elif isinstance(current, int) or isinstance(default, int):
            data[field_name] = _env_int(env_name, int(current))
        elif isinstance(current, float) or isinstance(default, float):
            data[field_name] = _env_float(env_name, float(current))
        else:
            text = _env_str(env_name, str(current))
            data[field_name] = text if text != "" else current

    # DATABASE_URL compatibility (sqlite:///relative/path)
    db_url = _env_str("DATABASE_URL", "")
    if db_url.startswith("sqlite:///"):
        tail = db_url[len("sqlite:///") :]
        p = Path(tail)
        data["database_path"] = p if p.is_absolute() else PROJECT_ROOT / p

    settings = Settings(**data)
    settings.ensure_dirs()
    return settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return build_settings()


def reload_settings() -> Settings:
    get_settings.cache_clear()
    return get_settings()


def load_topics() -> dict[str, Any]:
    """Load configurable search topics (``config/search_topics.json``)."""
    path = CONFIG_DIR / "search_topics.json"
    if not path.exists():
        return {"topics": []}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"topics": []}


def load_sources() -> dict[str, Any]:
    path = CONFIG_DIR / "sources.json"
    if not path.exists():
        return {"sources": []}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"sources": []}


def load_classification_rules() -> dict[str, Any]:
    path = CONFIG_DIR / "classification_rules.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
