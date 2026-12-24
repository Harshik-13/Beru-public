import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import app.models
from app.api.health import router as health_router
from app.api.v1.assistant import router as assistant_v1_router
from app.api.v1.attendance import router as attendance_v1_router
from app.api.v1.auth import router as auth_v1_router
from app.api.v1.portal import router as portal_v1_router
from app.core.config import settings
from app.core.database import async_session_factory
from app.core.structured_logging import (
    configure_structured_logging,
    safe_access_log_middleware,
)
from app.intelligence.providers import create_llm_provider
from app.intelligence.services.rate_limiter import (
    RateLimitConfig,
    create_rate_limiter,
)
from app.telegram import telegram_provider_registry
from app.telegram.message_handler import (
    TelegramMessageHandler,
    TelegramMessageHandlerConfig,
)
from app.workers.briefing_scheduler import create_briefing_scheduler

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
configure_structured_logging(
    settings.log_level,
    db_echo=settings.db_echo,
    known_secrets=(
        settings.secret_key,
        settings.telegram_bot_token,
        settings.llm_api_key,
        settings.llm_fallback_api_key,
        settings.portal_credential_encryption_key,
        settings.portal_identity_hmac_key,
        settings.google_client_secret,
    ),
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Startup security validation
    settings.validate_security_config()
    create_rate_limiter(
        RateLimitConfig(
            max_requests=settings.llm_rate_limit_max_requests,
            window_seconds=settings.llm_rate_limit_window_seconds,
        )
    )

    # Initialize Telegram adapter if enabled
    telegram_message_handler = None
    telegram_adapter = None
    briefing_scheduler = None
    llm_provider = None
    try:
        if settings.telegram_enabled:
            if not settings.telegram_bot_token:
                raise RuntimeError(
                    "TELEGRAM_BOT_TOKEN is required when TELEGRAM_ENABLED=true"
                )

            logger.info("Initializing Telegram adapter...")
            provider_class = telegram_provider_registry.get("telegram_bot")
            telegram_adapter = provider_class()

            from app.telegram.provider import TelegramProviderConfig

            await telegram_adapter.initialize(
                TelegramProviderConfig(
                    provider_name="telegram_bot",
                    config={
                        "bot_token": settings.telegram_bot_token,
                        "poll_timeout": settings.telegram_poll_timeout_seconds,
                        "drop_pending_updates": settings.telegram_drop_pending_updates,
                    },
                )
            )
            logger.info("Telegram adapter initialized successfully")

            # Initialize LLM provider
            llm_provider = await create_llm_provider()
            if llm_provider:
                logger.info(f"LLM provider initialized: {llm_provider.provider_name}")
            else:
                logger.warning("No LLM provider configured, using mock")

            # Initialize message handler with live session factory
            telegram_message_handler = TelegramMessageHandler(
                adapter=telegram_adapter,
                session_factory=async_session_factory,
                llm_provider=llm_provider,
                config=TelegramMessageHandlerConfig(),
            )

            # Start the adapter and message handler
            logger.info("Starting Telegram adapter (long polling)...")
            await telegram_adapter.start()
            logger.info("Telegram adapter started (polling loop running)")

            logger.info("Starting Telegram message handler...")
            await telegram_message_handler.start()
            logger.info("Telegram message handler started")

            # Initialize and start briefing scheduler
            logger.info("Starting briefing scheduler...")
            briefing_scheduler = create_briefing_scheduler(
                session_factory=async_session_factory,
                telegram_adapter=telegram_adapter,
                interval_seconds=settings.briefing_scheduler_interval_seconds,
            )
            await briefing_scheduler.start()
            logger.info("Briefing scheduler started")

            app.state.telegram_adapter = telegram_adapter
            app.state.telegram_message_handler = telegram_message_handler
            app.state.briefing_scheduler = briefing_scheduler
            app.state.llm_provider = llm_provider

            logger.info("Application startup complete")
        else:
            logger.info("Telegram is disabled (TELEGRAM_ENABLED=false)")
    except Exception as e:
        logger.exception(f"Failed to start application: {e}")
        # Cleanup on startup failure
        if briefing_scheduler:
            await briefing_scheduler.stop()
        if telegram_message_handler:
            await telegram_message_handler.stop()
        if telegram_adapter:
            await telegram_adapter.stop()
        if llm_provider:
            await llm_provider.close()
        raise

    yield

    # Shutdown
    logger.info("Shutting down...")
    if hasattr(app.state, "llm_provider") and app.state.llm_provider:
        await app.state.llm_provider.close()
        logger.info("LLM provider closed")
    if hasattr(app.state, "briefing_scheduler") and app.state.briefing_scheduler:
        await app.state.briefing_scheduler.stop()
    if hasattr(app.state, "telegram_message_handler") and (
        app.state.telegram_message_handler
    ):
        await app.state.telegram_message_handler.stop()
    if hasattr(app.state, "telegram_adapter") and app.state.telegram_adapter:
        await app.state.telegram_adapter.stop()
    logger.info("Shutdown complete")


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    docs_url="/docs" if settings.app_env.value != "production" else None,
    redoc_url=None,
    lifespan=lifespan,
)

@app.exception_handler(RequestValidationError)
async def _safe_validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    # Never echo rejected raw `input` values (e.g., passwords) in 422 responses
    return JSONResponse(
        status_code=400,
        content={"detail": {"error_code": "INVALID_INPUT"}},
    )


_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


async def security_headers_middleware(request: Request, call_next: Any) -> Any:
    """Attach baseline security headers to all HTTP responses."""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
    )
    is_dev_docs = (
        settings.app_env.value != "production"
        and request.url.path in ("/docs", "/openapi.json")
    )
    if not is_dev_docs:
        response.headers.setdefault("Content-Security-Policy", _CONTENT_SECURITY_POLICY)
    if settings.app_env.value == "production":
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response


app.middleware("http")(security_headers_middleware)
app.middleware("http")(safe_access_log_middleware)
app.include_router(health_router)
app.include_router(auth_v1_router)
app.include_router(portal_v1_router)
app.include_router(attendance_v1_router)
app.include_router(assistant_v1_router)


def _resolve_frontend_dist() -> Path:
    return (Path(__file__).resolve().parents[2] / "frontend" / "dist").resolve()


def _mount_spa(target_app: FastAPI, dist_dir: Path) -> None:
    """Serve built Vite assets and SPA routes without intercepting API/health paths."""
    if not dist_dir.is_dir():
        return
    assets_dir = dist_dir / "assets"
    if assets_dir.is_dir():
        target_app.mount(
            "/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets"
        )
    index_file = dist_dir / "index.html"
    if not index_file.is_file():
        return

    @target_app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str) -> FileResponse:
        if (
            full_path == "api"
            or full_path.startswith("api/")
            or full_path in ("health", "ready", "docs", "openapi.json")
        ):
            raise HTTPException(status_code=404, detail="Not found")
        if full_path:
            candidate = (dist_dir / full_path).resolve()
            if candidate.is_relative_to(dist_dir) and candidate.is_file():
                return FileResponse(str(candidate))
        return FileResponse(
            str(index_file), headers={"Cache-Control": "no-store"}
        )


_mount_spa(app, _resolve_frontend_dist())
