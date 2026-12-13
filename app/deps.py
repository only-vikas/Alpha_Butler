"""Shared FastAPI dependencies for settings, Prisma database client, HTTP client, and SSE bus."""

from collections.abc import AsyncIterator

import httpx
from fastapi import Depends, HTTPException, Request, status
from prisma import Prisma

from app.config import Settings, get_settings
from app.services.event_bus import EventBus


def get_app_settings() -> Settings:
    """Provide validated application settings as a FastAPI dependency."""
    return get_settings()


async def get_db(request: Request) -> Prisma:
    """Return the connected Prisma client attached to application state."""
    db: Prisma | None = getattr(request.app.state, "db", None)
    if db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database client is not initialized.",
        )
    return db


def get_event_bus(request: Request) -> EventBus:
    """Return the in-memory SSE EventBus attached to application state."""
    bus: EventBus | None = getattr(request.app.state, "event_bus", None)
    if bus is None:
        bus = EventBus()
        request.app.state.event_bus = bus
    return bus


async def get_http_client(
    settings: Settings = Depends(get_app_settings),
) -> AsyncIterator[httpx.AsyncClient]:
    """Provide a scoped httpx.AsyncClient for outbound OpenRouter calls."""
    async with httpx.AsyncClient(timeout=settings.OPENROUTER_TIMEOUT_SECONDS) as client:
        yield client
