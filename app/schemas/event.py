"""Pydantic v2 request and response schemas for booking events and SSE payloads."""

from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal

from prisma.enums import BookingEventType, RoomStatus
from pydantic import BaseModel, BeforeValidator, Field


def _normalize_booking_event_type(value: Any) -> Any:
    """Normalize case-insensitive 'checkin'/'checkout' strings to BookingEventType."""
    if isinstance(value, str):
        return value.strip().upper()
    return value


class BookingEventIn(BaseModel):
    """Incoming PMS booking event matching the events.jsonl schema."""

    event_id: str = Field(..., min_length=1)
    type: Annotated[BookingEventType, BeforeValidator(_normalize_booking_event_type)]
    room: str = Field(..., min_length=1)
    occurred_at: datetime


class BookingEventResponse(BaseModel):
    """Idempotent booking event ingestion result."""

    status: Literal["applied", "ignored_duplicate", "ignored_stale"]
    event_id: str | None = None
    room_number: str | None = None
    room_status: RoomStatus | None = None


class StreamEventType(str, Enum):
    """Canonical event types broadcast over the SSE stream."""

    ROOM_STATUS_CHANGED = "room.status_changed"
    TASK_UPDATED = "task.updated"
    AI_REVIEW_CREATED = "ai.review_created"
    AI_REQUEST_RESOLVED = "ai.request_resolved"
    PMS_EVENT_IGNORED = "pms.event_ignored"


class StreamEventEnvelope(BaseModel):
    """Single typed event envelope published by every mutating endpoint."""

    event_id: str
    type: StreamEventType
    room_number: str | None = None
    previous_status: RoomStatus | None = None
    new_status: RoomStatus | None = None
    reason: str
    occurred_at: datetime
    rail_message: str
    rail_only: bool = False
