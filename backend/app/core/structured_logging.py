"""Structured allowlisted logging and secret redaction utilities.

Primary defense: `log_event()` emits JSON containing ONLY explicitly allowlisted
primitive fields. Free-form text, raw HTTP requests/responses, exception strings,
tokens, cookies, passwords, and query strings are rejected or dropped.

Secondary defense: `SecretRedactionFilter` scrubs unforeseen third-party library
log messages, and noisy HTTP/SQL loggers are clamped to WARNING by default.
"""

from __future__ import annotations

import json
import logging
import re
import time
import traceback
from typing import Any

ALLOWED_LOG_FIELDS: frozenset[str] = frozenset({
    "event",
    "student_id",
    "user_id",
    "session_id",
    "chat_id",
    "chat_type",
    "update_id",
    "message_id",
    "message_type",
    "text_length",
    "portal",
    "operation",
    "status",
    "error_code",
    "reason_code",
    "error_type",
    "provider",
    "model",
    "tool_name",
    "http_method",
    "http_status",
    "route_template",
    "latency_ms",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "attempt_count",
    "count",
    "key_id",
    "binding_trust_level",
})

_SAFE_PRIMITIVE_TYPES = (str, int, float, bool, type(None))

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"bot\d+:[A-Za-z0-9_-]{10,}"), "bot[REDACTED]"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-+/=]+"), "Bearer [REDACTED]"),
    (re.compile(r"(?i)(studentid|student_id)=[^&\s\"']+"), r"\1=[REDACTED]"),
    (re.compile(r"(?i)(code|state|nonce|id_token|access_token|refresh_token)=[^&\s\"']+"), r"\1=[REDACTED]"),
    (re.compile(r"(?i)(password|csrf_token|verification_token)=[^&\s\"']+"), r"\1=[REDACTED]"),
)

_SENSITIVE_LOGGERS: tuple[str, ...] = (
    "httpx",
    "httpcore",
    "aiohttp",
    "aiohttp.client",
    "aiohttp.access",
    "sqlalchemy.engine",
    "sqlalchemy.engine.Engine",
)


def redact_secrets(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Secondary defense: scrub secret patterns and exact configured secret values."""
    if not text:
        return ""
    out = text
    for secret in extra_secrets:
        if secret and len(secret) >= 6:
            out = out.replace(secret, "[REDACTED]")
    for pattern, replacement in _SECRET_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


class SecretRedactionFilter(logging.Filter):
    """Emergency fallback filter attached to root handlers to catch third-party leaks."""

    def __init__(self, secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        self._secrets = tuple(s for s in secrets if s and len(s) >= 6)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = redact_secrets(rendered, self._secrets)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
            if record.exc_info:
                formatted_exc = "".join(traceback.format_exception(*record.exc_info))
                record.exc_text = redact_secrets(formatted_exc, self._secrets)
                record.exc_info = None
            elif record.exc_text:
                record.exc_text = redact_secrets(record.exc_text, self._secrets)
        except Exception:
            record.msg = "[LOG_REDACTION_ERROR]"
            record.args = ()
            record.exc_info = None
            record.exc_text = None
        return True


def configure_structured_logging(
    log_level: str = "INFO",
    *,
    db_echo: bool = False,
    known_secrets: tuple[str, ...] = (),
) -> None:
    """Configure root logger level, fallback redaction filter, and library clamps."""
    level = getattr(logging, log_level.upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)

    redaction_filter = SecretRedactionFilter(known_secrets)
    for handler in root.handlers:
        if not any(isinstance(f, SecretRedactionFilter) for f in handler.filters):
            handler.addFilter(redaction_filter)

    for name in _SENSITIVE_LOGGERS:
        if db_echo and name.startswith("sqlalchemy.engine"):
            continue
        logging.getLogger(name).setLevel(logging.WARNING)


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    **fields: Any,
) -> None:
    """Emit a structured JSON log record containing strictly allowlisted primitives."""
    payload: dict[str, Any] = {"event": event}
    for key, value in fields.items():
        if key not in ALLOWED_LOG_FIELDS:
            continue
        if isinstance(value, _SAFE_PRIMITIVE_TYPES):
            payload[key] = value
        else:
            payload[key] = type(value).__name__
    logger.log(level, json.dumps(payload, separators=(",", ":"), sort_keys=True))


async def safe_access_log_middleware(request: Any, call_next: Any) -> Any:
    """Minimal access logger emitting route template only (never query string/body/headers)."""
    access_logger = logging.getLogger("beru.access")
    start = time.monotonic()
    response = await call_next(request)
    latency_ms = int((time.monotonic() - start) * 1000)
    route = request.scope.get("route")
    route_template = getattr(route, "path", "unmatched")
    log_event(
        access_logger,
        logging.INFO,
        "http_request",
        http_method=request.method,
        route_template=route_template,
        http_status=response.status_code,
        latency_ms=latency_ms,
    )
    return response
