import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app.admin.router import router as admin_router
from app.answers.router import router as answers_router
from app.applications.router import router as applications_router
from app.auth.router import router as auth_router
from app.automation.router import router as automation_router
from app.core.config import get_settings
from app.core.rate_limit import limiter
from app.job_sources.router import router as sources_router
from app.jobs.router import router as jobs_router
from app.notifications.alerts_router import router as alerts_router
from app.notifications.router import router as notifications_router
from app.profiles.router import router as profile_router
from app.resumes.generated_router import router as generated_resumes_router
from app.resumes.router import router as resumes_router
from app.settings.router import preferences_router, settings_router
from app.tracking.router import router as tracking_router
from app.users.router import router as users_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    task = None
    if settings.SCHEDULER_MODE == "inprocess" and settings.APP_ENV != "test":
        from app.database.session import get_sessionmaker
        from app.scheduler.service import run_forever

        task = asyncio.create_task(run_forever(get_sessionmaker(), settings.SCHEDULER_TICK_SECONDS))
    yield
    if task is not None:
        task.cancel()


def create_app() -> FastAPI:
    settings = get_settings()
    if settings.LOG_FORMAT == "json":
        fmt = '{"time": "%(asctime)s", "level": "%(levelname)s", "logger": "%(name)s", "message": "%(message)s"}'
    else:
        fmt = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    logging.basicConfig(level=logging.DEBUG if settings.DEBUG else logging.INFO, format=fmt)

    app = FastAPI(
        title=settings.APP_NAME,
        version="0.1.0",
        description="AI-powered job discovery, matching and permitted auto-apply.",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )

    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore[arg-type]

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Content-Disposition", "X-Content-SHA256"],
    )

    prefix = settings.API_V1_PREFIX
    routers = (
        auth_router, users_router, profile_router, preferences_router, automation_router, settings_router,
        generated_resumes_router, resumes_router, answers_router, sources_router, tracking_router,
        applications_router, alerts_router, notifications_router, jobs_router, admin_router,
    )
    for router in routers:
        app.include_router(router, prefix=prefix)

    @app.get(f"{prefix}/site", tags=["Health"], summary="Public site facts for the legal pages")
    async def site() -> dict[str, str | None]:
        ai = settings.ai()
        return {"name": settings.APP_NAME, "contact_email": settings.CONTACT_EMAIL,
                "ai_provider": {"openai": "OpenAI", "gemini": "Google Gemini", "groq": "Groq"}.get(
                    ai.provider, ai.provider) if ai else None}

    @app.get("/health", tags=["Health"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready", tags=["Health"], summary="Readiness: the database answers")
    async def ready() -> JSONResponse:
        from sqlalchemy import text

        from app.database.session import get_sessionmaker

        try:
            async with get_sessionmaker()() as db:
                await db.execute(text("SELECT 1"))
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"status": "unavailable", "database": type(exc).__name__}, status_code=503)
        return JSONResponse({"status": "ok", "database": "ok", "scheduler": settings.SCHEDULER_MODE})

    _mount_frontend(app, Path(settings.FRONTEND_DIST))

    return app


def _mount_frontend(app: FastAPI, dist: Path) -> None:
    """Serve the Angular single-page app (and its client-side routes) from the API process."""
    index = dist / "index.html"
    if not index.is_file():
        return
    root = dist.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> FileResponse:
        if path.startswith(("api/", "docs", "redoc", "openapi.json", "health")):
            raise HTTPException(status_code=404)
        candidate = (root / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(root):
            return FileResponse(candidate)
        return FileResponse(index)


app = create_app()
