"""Booking webhook ingestion and Server-Sent Events (SSE) stream router."""

import asyncio
from collections.abc import AsyncIterator
import json

from fastapi import APIRouter, Depends, HTTPException, Request, status
from prisma import Prisma
from prisma.enums import BookingEventType, EventProcessingStatus
from prisma.errors import UniqueViolationError
from sse_starlette.sse import EventSourceResponse

from app.deps import get_db, get_event_bus
from app.schemas.event import BookingEventIn, BookingEventResponse, StreamEventType
from app.services.event_bus import EventBus
from app.services.room_persistence import (
    TX_MAX_WAIT,
    TX_TIMEOUT,
    apply_transition_intents,
    ensure_utc,
)
from app.services.state_machine import (
    InvalidRoomTransitionError,
    RoomEvent,
    transition_room,
)

router = APIRouter(prefix="/events", tags=["events"])

_BOOKING_TYPE_TO_ROOM_EVENT: dict[BookingEventType, RoomEvent] = {
    BookingEventType.CHECKIN: RoomEvent.CHECKIN,
    BookingEventType.CHECKOUT: RoomEvent.CHECKOUT,
}


@router.post(
    "/booking",
    response_model=BookingEventResponse,
    response_model_exclude_none=True,
)
async def ingest_booking_event(
    payload: BookingEventIn,
    db: Prisma = Depends(get_db),
    event_bus: EventBus = Depends(get_event_bus),
) -> BookingEventResponse:
    """Ingest a PMS booking event with DB-enforced idempotency and stale-event guard."""
    occurred_at_utc = ensure_utc(payload.occurred_at)
    room_event = _BOOKING_TYPE_TO_ROOM_EVENT[payload.type]

    applied_room = None
    transition = None
    stale_room_status = None

    try:
        async with db.tx(max_wait=TX_MAX_WAIT, timeout=TX_TIMEOUT) as tx:
            # Insert first inside the transaction so the unique constraint on
            # BookingEvent.externalEventId acts as the atomic duplicate guard.
            booking_event = await tx.bookingevent.create(
                data={
                    "externalEventId": payload.event_id,
                    "type": payload.type,
                    "roomNumber": payload.room,
                    "occurredAt": occurred_at_utc,
                    "status": EventProcessingStatus.APPLIED,
                }
            )

            if hasattr(tx, "query_raw"):
                await tx.query_raw(
                    'SELECT id FROM "Room" WHERE "number" = $1 FOR UPDATE',
                    payload.room,
                )

            room = await tx.room.find_unique(where={"number": payload.room})
            if room is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Room '{payload.room}' not found.",
                )

            if (
                room.lastBookingEventAt is not None
                and occurred_at_utc < ensure_utc(room.lastBookingEventAt)
            ):
                await tx.bookingevent.update(
                    where={"id": booking_event.id},
                    data={"status": EventProcessingStatus.IGNORED_STALE},
                )
                stale_room_status = room.status
            else:
                transition = transition_room(room.status, room_event)
                applied_room = await tx.room.update(
                    where={"id": room.id},
                    data={
                        "status": transition.new_status,
                        "lastBookingEventAt": occurred_at_utc,
                    },
                    include={"assignedTo": True},
                )
                await apply_transition_intents(tx, room.id, transition.intents)

    except UniqueViolationError:
        await event_bus.publish(
            StreamEventType.PMS_EVENT_IGNORED,
            room_number=payload.room,
            reason="duplicate",
            occurred_at=occurred_at_utc,
            rail_message=f"Duplicate event {payload.event_id} ignored",
            rail_only=True,
        )
        return BookingEventResponse(status="ignored_duplicate")
    except InvalidRoomTransitionError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    if stale_room_status is not None:
        await event_bus.publish(
            StreamEventType.PMS_EVENT_IGNORED,
            room_number=payload.room,
            previous_status=stale_room_status,
            new_status=stale_room_status,
            reason="stale",
            occurred_at=occurred_at_utc,
            rail_message=f"Stale event {payload.event_id} ignored for Room {payload.room}",
            rail_only=True,
        )
        return BookingEventResponse(status="ignored_stale")

    assert applied_room is not None and transition is not None

    rail_message = (
        f"Room {applied_room.number} checked out — cleaning task created"
        if payload.type == BookingEventType.CHECKOUT
        else f"Room {applied_room.number} checked in"
    )

    await event_bus.publish(
        StreamEventType.ROOM_STATUS_CHANGED,
        room_number=applied_room.number,
        previous_status=transition.previous_status,
        new_status=transition.new_status,
        reason=f"booking.{payload.type.value.lower()}",
        occurred_at=occurred_at_utc,
        rail_message=rail_message,
        rail_only=False,
    )

    return BookingEventResponse(
        status="applied",
        event_id=payload.event_id,
        room_number=applied_room.number,
        room_status=applied_room.status,
    )


@router.get("/stream")
async def stream_events(
    request: Request,
    event_bus: EventBus = Depends(get_event_bus),
) -> EventSourceResponse:
    """Stream live mutation envelopes over SSE with 15s comment keepalives."""

    async def event_generator() -> AsyncIterator[dict[str, str]]:
        async with event_bus.subscribe() as queue:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    envelope = await asyncio.wait_for(queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                yield {
                    "id": envelope["event_id"],
                    "data": json.dumps(envelope),
                }

    return EventSourceResponse(
        event_generator(),
        ping=15,
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
