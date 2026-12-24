import ssl
from collections.abc import AsyncGenerator
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings


def normalize_database_url(url: str) -> str:
    """Normalize managed Postgres URLs to SQLAlchemy asyncpg driver scheme."""
    normalized, _ = normalize_database_url_and_connect_args(url)
    return normalized


def normalize_database_url_and_connect_args(
    url: str,
) -> tuple[str, dict[str, Any]]:
    """Convert Postgres URL scheme to `asyncpg` and map `sslmode` to `connect_args`."""
    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://") :]

    parts = urlsplit(url)
    query_pairs = parse_qsl(parts.query, keep_blank_values=True)
    sslmode_val: str | None = None
    remaining: list[tuple[str, str]] = []
    for k, v in query_pairs:
        if k.lower() == "sslmode":
            sslmode_val = v.strip().lower()
        else:
            remaining.append((k, v))

    connect_args: dict[str, Any] = {}
    if sslmode_val is not None:
        if sslmode_val == "disable":
            connect_args["ssl"] = False
        elif sslmode_val == "require":
            # Match libpq `sslmode=require`: encrypted TLS without hostname/CA enforcement
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            connect_args["ssl"] = ctx
        elif sslmode_val in ("verify-ca", "verify-full"):
            ctx = ssl.create_default_context()
            ctx.check_hostname = sslmode_val == "verify-full"
            ctx.verify_mode = ssl.CERT_REQUIRED
            connect_args["ssl"] = ctx
        elif sslmode_val in ("prefer", "allow"):
            connect_args["ssl"] = sslmode_val

    clean_url = urlunsplit(parts._replace(query=urlencode(remaining)))
    return clean_url, connect_args


DB_POOL_SIZE = 2
DB_MAX_OVERFLOW = 3
DB_POOL_TIMEOUT_SECONDS = 15
DB_POOL_RECYCLE_SECONDS = 1800


def create_engine() -> AsyncEngine:
    db_url, connect_args = normalize_database_url_and_connect_args(settings.database_url)
    return create_async_engine(
        db_url,
        echo=settings.db_echo,
        future=True,
        pool_size=DB_POOL_SIZE,
        max_overflow=DB_MAX_OVERFLOW,
        pool_timeout=DB_POOL_TIMEOUT_SECONDS,
        pool_pre_ping=True,
        pool_recycle=DB_POOL_RECYCLE_SECONDS,
        connect_args=connect_args,
    )


engine: AsyncEngine = create_engine()

async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_factory() as session:
        yield session
