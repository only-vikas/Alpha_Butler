"""FastAPI application factory, CORS setup, Prisma lifespan hooks, and health endpoint."""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from prisma import Prisma

from app.config import get_settings
from app.routers import ai_requests, events, rooms, tasks
from app.services.event_bus import EventBus


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Connect the Prisma client to Neon PostgreSQL on startup and disconnect on shutdown."""
    if getattr(app.state, "event_bus", None) is None:
        app.state.event_bus = EventBus()

    existing_db: Prisma | None = getattr(app.state, "db", None)
    owns_db = existing_db is None
    if owns_db:
        db = Prisma()
        await db.connect()
        app.state.db = db

    try:
        yield
    finally:
        if owns_db and getattr(app.state, "db", None) is not None:
            await app.state.db.disconnect()
            app.state.db = None


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    settings = get_settings()

    application = FastAPI(
        title="Alpha Butler Backend",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.state.db = None
    application.state.event_bus = EventBus()

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.get("/health", tags=["health"])
    async def health_check() -> dict[str, str]:
        """Bare health check confirming Uvicorn + FastAPI boot."""
        return {"status": "ok"}

    application.include_router(rooms.router)
    application.include_router(tasks.router)
    application.include_router(ai_requests.router)
    application.include_router(events.router)

    return application


app = create_app()
