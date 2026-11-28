"""Structured logging with secret redaction.

Logs go to stderr (Rich renders them alongside progress) and to a rotating
file under ``storage/logs``. Message bodies are scrubbed of anything that looks
like a credential before they are written.
"""

from __future__ import annotations

import logging
import logging.handlers
import re
import sys
from pathlib import Path
from typing import Any

_SECRET_PATTERNS = (
    re.compile(r"(api[_-]?key\s*[=:]\s*)([^\s,;\"']+)", re.IGNORECASE),
    re.compile(r"(authorization\s*[=:]\s*bearer\s+)([^\s,;\"']+)", re.IGNORECASE),
    re.compile(r"(token\s*[=:]\s*)([^\s,;\"']+)", re.IGNORECASE),
    re.compile(r"(sk-[A-Za-z0-9]{8})[A-Za-z0-9]+"),
)

_CONFIGURED = False


def redact(text: str) -> str:
    """Remove obvious secrets from a log line."""
    if not text:
        return text
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) if m.lastindex and m.lastindex >= 1 else "") + "***", text)
    return text


def sanitize_excerpt(text: str, limit: int = 400) -> str:
    """Collapse whitespace and control characters for storage/display."""
    if not text:
        return ""
    cleaned = "".join(ch if ch.isprintable() or ch in "\n\t" else " " for ch in text)
    cleaned = re.sub(r"[ \t\r\f\v]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()[:limit]


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003 - logging API
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - defensive
            message = str(record.msg)
        record.msg = redact(message)
        record.args = ()
        return True


class PlainFormatter(logging.Formatter):
    """Compact one-line format that stays readable in a terminal."""

    def format(self, record: logging.LogRecord) -> str:
        base = f"{self.formatTime(record, '%H:%M:%S')} {record.levelname:<7} {record.name:<28} {record.getMessage()}"
        if record.exc_info:
            base += "\n" + self.formatException(record.exc_info)
        return base


def setup_logging(level: str = "INFO", log_dir: Path | None = None, quiet: bool = False) -> None:
    """Configure root logging once per process."""
    global _CONFIGURED

    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    if _CONFIGURED:
        return

    for handler in list(root.handlers):
        root.removeHandler(handler)

    formatter = PlainFormatter()
    redactor = RedactingFilter()

    if not quiet:
        stream = logging.StreamHandler(stream=sys.stderr)
        stream.setFormatter(formatter)
        stream.addFilter(redactor)
        root.addHandler(stream)

    if log_dir is not None:
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            file_handler = logging.handlers.RotatingFileHandler(
                log_dir / "judolwatch.log",
                maxBytes=2_000_000,
                backupCount=3,
                encoding="utf-8",
            )
            file_handler.setFormatter(formatter)
            file_handler.addFilter(redactor)
            root.addHandler(file_handler)
        except OSError:
            # A read-only log directory must never crash analysis.
            pass

    for noisy in ("httpx", "httpcore", "urllib3", "asyncio", "playwright"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


class StructuredError(dict):
    """Small helper so errors are persisted with a stable shape."""

    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(code=code, message=redact(str(message)), **extra)
