"""Atomic PostgreSQL-backed rate limiter with HMAC IP pseudonymization.

Properties:
- Survives process restarts, cold starts, and overlapping Cloud Run revisions.
- Single atomic `INSERT ... ON CONFLICT DO UPDATE ... RETURNING` statement.
- Uses HMAC-SHA256 for IP pseudonyms (never stores raw IP addresses and never
  trusts arbitrary client-supplied `X-Forwarded-For` headers).
- Fails CLOSED with HTTP 503 if PostgreSQL is unreachable for security-critical limits.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import math
import random
from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings

logger = logging.getLogger("beru.ratelimit")


def hmac_ip_pseudonym(client_host: str | None, *, secret_key: str | None = None) -> str:
    """Derive a stable non-PII HMAC-SHA256 pseudonym for a peer IP string."""
    raw_ip = (client_host or "unknown").strip().lower()
    key = secret_key if secret_key is not None else settings.secret_key
    digest = hmac.new(
        key.encode("utf-8"),
        f"ratelimit-ip:{raw_ip}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return digest[:32]


def student_bucket_key(scope: str, student_id: UUID) -> str:
    return f"{scope}:{student_id}"


async def check_persistent_limit(
    session: AsyncSession,
    *,
    bucket_key: str,
    max_requests: int,
    window_seconds: int,
    fail_closed_code: str = "RATE_LIMIT_UNAVAILABLE",
) -> None:
    """Enforce an atomic persistent rate limit; fail closed (503) on DB error."""
    stmt = text(
        """
        INSERT INTO rate_limit_buckets (
            bucket_key, window_start, request_count, expires_at
        )
        VALUES (
            :bucket_key, now(), 1, now() + make_interval(secs => :window_secs)
        )
        ON CONFLICT (bucket_key) DO UPDATE
        SET window_start = CASE
                WHEN rate_limit_buckets.expires_at <= now() THEN now()
                ELSE rate_limit_buckets.window_start
            END,
            request_count = CASE
                WHEN rate_limit_buckets.expires_at <= now() THEN 1
                ELSE rate_limit_buckets.request_count + 1
            END,
            expires_at = CASE
                WHEN rate_limit_buckets.expires_at <= now()
                    THEN now() + make_interval(secs => :window_secs)
                ELSE rate_limit_buckets.expires_at
            END
        RETURNING request_count, expires_at
        """
    )
    try:
        res = await session.execute(
            stmt,
            {
                "bucket_key": bucket_key[:128],
                "window_secs": float(window_seconds),
            },
        )
        row = res.first()
        # Opportunistically prune old expired buckets (~2% of writes)
        if random.random() < 0.02:  # noqa: S311
            await session.execute(
                text(
                    "DELETE FROM rate_limit_buckets "
                    "WHERE expires_at < now() - interval '1 hour'"
                )
            )
        await session.commit()
    except Exception as exc:
        try:
            await session.rollback()
        except Exception:
            logger.warning("rate_limit_rollback_failed")
        logger.warning("rate_limit_unavailable key_prefix=%s", bucket_key.split(":", 1)[0])
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error_code": fail_closed_code},
        ) from exc

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"error_code": fail_closed_code},
        )

    count = int(row.request_count)
    if count > max_requests:
        exp = row.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
        retry_after = max(1, math.ceil((exp - datetime.now(UTC)).total_seconds()))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"error_code": "RATE_LIMITED"},
            headers={"Retry-After": str(retry_after)},
        )


async def cleanup_expired_rate_limits(session: AsyncSession) -> int:
    """Explicit helper to prune expired rate-limit buckets."""
    res = await session.execute(
        text("DELETE FROM rate_limit_buckets WHERE expires_at <= now()")
    )
    await session.commit()
    return int(getattr(res, "rowcount", 0) or 0)
