#!/usr/bin/env python3

"""
Wolloyewa Store Bot - Main Entry Point
Ethiopian E-commerce Telegram Bot with Multi-Vendor Support

Author: Wolloyewa Team
Version: 1.0.0
License: Proprietary
"""

import asyncio
import logging
import os
import socket
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from core.config import settings
from core.exceptions import WolloyewaException
from core.lifespan import lifespan_manager
from core.logger import setup_logging
from core.security.middleware import SecurityHeadersMiddleware

setup_logging()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan - startup and shutdown."""
    logger.info(f"Starting {settings.PROJECT_NAME} v{get_version()}")
    logger.info(f"Environment: {settings.ENVIRONMENT}")

    close_db = None
    close_redis = None
    shutdown_bot = None
    stop_scheduler = None
    application_instance = None

    # Database
    try:
        from infrastructure.database.session import close_db, init_db

        await init_db()
        logger.info("Database connection pool initialized")
        if settings.ENVIRONMENT == "production":
            logger.info("Production schema management is delegated to Alembic")
        else:
            import re

            from sqlalchemy.ext.asyncio import create_async_engine
            from sqlalchemy.pool import NullPool

            import apps.common.models
            import apps.inventory.models
            import apps.marketing.models
            import apps.orders.models
            import apps.products.models
            import apps.store_settings.models
            import apps.support.models
            import apps.users.models  # noqa: F401
            from infrastructure.database.base import Base

            raw_url = str(settings.DATABASE_URL)
            raw_url = re.sub(r"[?&]sslmode=[^&]*", "", raw_url).rstrip("?")
            db_url = raw_url.replace("postgresql://", "postgresql+asyncpg://")
            _schema_engine = create_async_engine(db_url, poolclass=NullPool)
            try:
                async with _schema_engine.begin() as conn:
                    await conn.run_sync(Base.metadata.create_all, checkfirst=True)
            finally:
                await _schema_engine.dispose()
            logger.info("Database schema verified/created")
    except Exception as e:
        logger.error("Database initialization failed (%s); refusing to start", type(e).__name__)
        raise RuntimeError("Database initialization failed; refusing to start") from e

    try:
        from core.events import event_bus
        from infrastructure.notifications.lifecycle import register_notification_handlers

        register_notification_handlers()
        await event_bus.start()
        logger.info("Lifecycle notification event dispatch started")
    except Exception as e:
        logger.warning("Notification event dispatch could not start (%s)", type(e).__name__)

    # Redis is optional in local development, but production rate limits must be shared.
    try:
        from core.rate_limiter import rate_limiter
        from infrastructure.redis.client import close_redis, get_redis_client, init_redis

        await init_redis()
        redis_wrapper = await get_redis_client()
        rate_limiter.set_redis_client(await redis_wrapper.get_client())
        logger.info("Redis connection initialized")
    except Exception as e:
        if settings.ENVIRONMENT == "production":
            logger.error("Redis initialization failed in production (%s)", type(e).__name__)
            raise RuntimeError("Redis initialization failed; refusing to start") from e
        logger.warning("Redis initialization failed; continuing (%s)", type(e).__name__)

    # Telegram Bot with retry
    try:
        from bot.bot_instance import init_bot, shutdown_bot
        from bot.webhooks import set_webhook

        if not settings.TELEGRAM_BOT_TOKEN:
            logger.warning(
                "Telegram bot is disabled because TELEGRAM_BOT_TOKEN is not configured"
            )
        else:
            for attempt in range(3):
                try:
                    application_instance = await init_bot()
                    logger.info("Telegram bot initialized")
                    break
                except Exception as net_err:
                    if attempt < 2:
                        logger.warning(
                            "Bot init attempt %s failed, retrying in 3s (%s)",
                            attempt + 1,
                            type(net_err).__name__,
                        )
                        await asyncio.sleep(3)
                    else:
                        raise net_err

            if settings.TELEGRAM_WEBHOOK_URL:
                if not await set_webhook():
                    raise RuntimeError("Telegram webhook could not be configured")
                logger.info("Telegram webhook configured")
                await application_instance.start()
                logger.info("Telegram webhook update processor started")

        # Polling is only intended for local development. Deployed instances use webhooks.
        _is_deployed = os.environ.get("REPLIT_DEPLOYMENT", "").strip() == "1"
        if (
            settings.ENVIRONMENT == "development"
            and application_instance
            and not _is_deployed
            and not settings.DISABLE_BOT_POLLING
            and not settings.TELEGRAM_WEBHOOK_URL
        ):
            logger.info("Starting Telegram bot in POLLING mode...")
            for _attempt in range(5):
                try:
                    await application_instance.bot.delete_webhook(drop_pending_updates=True)
                    logger.info("Webhook cleared, starting polling...")
                    break
                except Exception as wh_err:
                    logger.warning(
                        "Could not delete Telegram webhook (attempt %s, %s)",
                        _attempt + 1,
                        type(wh_err).__name__,
                    )
                    await asyncio.sleep(3)
            await asyncio.sleep(5)
            await application_instance.start()
            await application_instance.updater.start_polling(
                drop_pending_updates=True,
                allowed_updates=["message", "callback_query", "inline_query"],
                error_callback=lambda err: logger.warning(
                    "Telegram polling error (will retry): %s", type(err).__name__
                ),
            )
            logger.info("Telegram bot polling started!")
        elif settings.ENVIRONMENT == "development" and application_instance and not _is_deployed:
            logger.info("Bot polling disabled for local run to avoid duplicate Telegram sessions")

    except Exception as e:
        # Telegram SDK errors can include the full bot token in their request URL.
        logger.warning("Telegram bot initialization failed (continuing): %s", type(e).__name__)

    # Scheduler
    try:
        from infrastructure.queues.scheduled_tasks import start_scheduler, stop_scheduler

        await start_scheduler()
        logger.info("Background task scheduler started")
    except Exception as e:
        logger.warning(f"Scheduler initialization failed (continuing): {e}")

    # Lifespan hooks
    try:
        await lifespan_manager.on_startup()
    except Exception as e:
        logger.warning(f"Lifespan manager startup failed (continuing): {e}")

    logger.info("Application startup completed")

    yield

    # Shutdown
    logger.info("Shutting down application...")

    try:
        from core.events import event_bus

        await event_bus.wait_for_empty(timeout=5)
        await event_bus.stop()
    except Exception as e:
        logger.warning("Notification event dispatch shutdown failed (%s)", type(e).__name__)

    if application_instance:
        try:
            if application_instance.updater and application_instance.updater.running:
                await application_instance.updater.stop()
            if application_instance.running:
                logger.info("Stopping Telegram application...")
                await application_instance.stop()
        except Exception as e:
            logger.error("Error stopping Telegram application: %s", type(e).__name__)

    if stop_scheduler:
        try:
            await stop_scheduler()
        except Exception as e:
            logger.error(f"Error stopping scheduler: {e}")

    if close_db:
        try:
            await close_db()
        except Exception as e:
            logger.error(f"Error closing DB: {e}")

    if close_redis:
        try:
            await close_redis()
        except Exception as e:
            logger.error(f"Error closing Redis: {e}")

    if shutdown_bot:
        try:
            await shutdown_bot()
        except Exception as e:
            logger.error(f"Error shutting down bot: {e}")

    try:
        await lifespan_manager.on_shutdown()
    except Exception as e:
        logger.error(f"Error in lifespan shutdown: {e}")

    logger.info("Application shutdown completed")


def get_version() -> str:
    """Return application version."""
    try:
        import tomllib

        with open("pyproject.toml", "rb") as f:
            data = tomllib.load(f)
            return data.get("tool", {}).get("poetry", {}).get("version", "1.0.0")
    except Exception:
        return "1.0.0"


# Create FastAPI application
app = FastAPI(
    title=settings.PROJECT_NAME,
    version=get_version(),
    description="Wolloyewa Store Bot - Ethiopian E-commerce Telegram Bot API",
    docs_url="/api/docs" if settings.ENVIRONMENT != "production" else None,
    redoc_url="/api/redoc" if settings.ENVIRONMENT != "production" else None,
    openapi_url="/api/openapi.json" if settings.ENVIRONMENT != "production" else None,
    lifespan=lifespan,
)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Requested-With", "Accept", "Origin"],
    expose_headers=[],
    max_age=600,
)

# Reject requests with Host headers outside the configured allowlist.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.ALLOWED_HOSTS)

# Security headers middleware
app.add_middleware(SecurityHeadersMiddleware)


@app.get("/health")
async def health_check():
    """Health check endpoint."""
    try:
        from core.monitoring.health_checks import health_checker

        result = await health_checker.check_all()
        status_code = 200 if result.get("status") == "healthy" else 503
        if settings.ENVIRONMENT == "production":
            return JSONResponse(
                status_code=status_code,
                content={"status": result.get("status", "unknown")},
            )
        return JSONResponse(status_code=status_code, content=result)
    except Exception:
        logger.exception("Health check failed")
        if settings.ENVIRONMENT == "production":
            return JSONResponse(status_code=503, content={"status": "degraded"})
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "error": "Health check failed"},
        )


@app.get("/")
async def root():
    """Root endpoint — redirect to web app."""
    from fastapi.responses import RedirectResponse

    return RedirectResponse(url="/app/", status_code=302)


@app.get("/status")
async def status():
    """API status endpoint."""
    return {
        "name": settings.PROJECT_NAME,
        "version": get_version(),
        "environment": settings.ENVIRONMENT,
        "status": "running",
        "documentation": "/api/docs" if settings.ENVIRONMENT != "production" else None,
    }


@app.get("/ready")
async def readiness_probe():
    from fastapi import HTTPException

    from core.monitoring.health_checks import health_checker

    if not await health_checker.is_ready():
        raise HTTPException(status_code=503, detail="Application dependencies are not ready")
    return {"ready": True}


@app.get("/health/ready")
async def health_readiness_alias():
    from core.monitoring.health_checks import health_checker

    is_ready = await health_checker.is_ready()
    return JSONResponse(
        status_code=200 if is_ready else 503,
        content={"ready": is_ready, "service": settings.PROJECT_NAME},
    )


@app.get("/live")
async def liveness_probe():
    return {"alive": True}


@app.get("/health/live")
async def health_liveness_alias():
    return await liveness_probe()


def register_routers() -> None:
    """Register all API routers."""
    from bot.webhooks import router as webhook_router
    from infrastructure.api.v1.router import api_router

    app.include_router(api_router, prefix="/api/v1")
    logger.info("API v1 router registered")
    app.include_router(webhook_router, prefix="/webhook")
    logger.info("Webhook router registered")

    if settings.ENABLE_WEB_APP:
        from bot.web_app.router import web_app_router

        app.include_router(web_app_router)
        logger.info("Web app router registered")


register_routers()

# Mount web app static files
try:
    import os as _os

    _static_dir = _os.path.join(_os.path.dirname(__file__), "bot", "web_app", "static")
    if _os.path.isdir(_static_dir):
        app.mount("/app/static", StaticFiles(directory=_static_dir), name="web_app_static")
        logger.info("Web app static files mounted at /app/static")
except Exception as _e:
    logger.warning(f"Could not mount static files: {_e}")


def find_available_port(start_port: int, host: str = "0.0.0.0", max_attempts: int = 20) -> int:
    """Return the first free port starting from the preferred port."""
    for port in range(start_port, start_port + max_attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
                return port
            except OSError:
                continue
    raise RuntimeError(f"No available port found starting from {start_port}")


def main() -> None:
    """Main entry point."""
    try:
        import uvicorn

        preferred_port = int(getattr(settings, "PORT", 8000))
        host = settings.HOST if hasattr(settings, "HOST") else "0.0.0.0"
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind((host, preferred_port))
            selected_port = preferred_port
        except OSError:
            selected_port = find_available_port(preferred_port + 1, host=host)
            logger.warning(f"Port {preferred_port} is busy; using port {selected_port} instead")

        if selected_port != preferred_port:
            settings.PORT = selected_port
            os.environ["PORT"] = str(selected_port)
            settings.WEB_APP_URL = f"http://localhost:{selected_port}/app/"

        loop_policy = "asyncio" if sys.platform == "win32" else "uvloop"
        uvicorn.run(
            "main:app",
            host=host,
            port=selected_port,
            reload=False,
            log_level=settings.LOG_LEVEL.lower(),
            access_log=settings.DEBUG,
            workers=1,
            loop=loop_policy,
            http="httptools",
        )
    except KeyboardInterrupt:
        logger.info("Application stopped by user")
        sys.exit(0)
    except Exception as e:
        logger.error(f"Application failed to start: {e}")
        sys.exit(1)


# Global exception handler — WolloyewaException subclasses (AuthenticationError,
# PermissionError, NotFoundError, RateLimitError, etc.) carry their own status_code.
# This handler must be registered BEFORE the generic Exception handler so FastAPI
# checks the more specific handler first.


@app.exception_handler(WolloyewaException)
async def wolloyewa_exception_handler(request, exc: WolloyewaException):
    status_code = getattr(exc, "status_code", 500)
    logger.warning(f"Application error [{status_code}]: {exc.message}")
    return JSONResponse(
        status_code=status_code,
        content={
            "detail": exc.message if status_code < 500 else "Internal server error",
            "error": exc.code,
        },
    )


@app.exception_handler(Exception)
async def global_exception_handler(request, exc):
    logger.exception("Unhandled application exception")
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
    )


if __name__ == "__main__":
    main()
