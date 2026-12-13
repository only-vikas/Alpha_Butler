"""Room management API router."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from prisma import Prisma
from prisma.enums import RoomStatus
from pydantic import BeforeValidator

from app.deps import get_db, get_event_bus
from app.schemas.event import StreamEventType
from app.schemas.room import RoomDetailRead, RoomRead, RoomUpdateRequest
from app.services.event_bus import EventBus
from app.services.room_persistence import (
    TX_MAX_WAIT,
    TX_TIMEOUT,
    apply_transition_intents,
    ensure_staff_exists,
)
from app.services.state_machine import (
    InvalidRoomTransitionError,
    RoomEvent,
    transition_room,
)

router = APIRouter(prefix="/rooms", tags=["rooms"])


def _normalize_room_status_query(value: Any) -> Any:
    """Allow case-insensitive ?status= query filters while preserving enum validation."""
    if isinstance(value, str):
        return value.strip().upper()
    return value


RoomStatusFilter = Annotated[RoomStatus, BeforeValidator(_normalize_room_status_query)]


@router.get("", response_model=list[RoomRead])
async def list_rooms(
    room_status: RoomStatusFilter | None = Query(default=None, alias="status"),
    db: Prisma = Depends(get_db),
) -> list[RoomRead]:
    """List rooms ordered by room number, optionally filtered by RoomStatus."""
    where = {"status": room_status} if room_status is not None else None
    rooms = await db.room.find_many(
        where=where,
        order={"number": "asc"},
        include={"assignedTo": True},
    )
    return [RoomRead.model_validate(room) for room in rooms]


@router.get("/{room_id}", response_model=RoomDetailRead)
async def get_room_detail(
    room_id: str,
    db: Prisma = Depends(get_db),
) -> RoomDetailRead:
    """Fetch a single room with its assigned cleaner, open tasks, and guest requests."""
    room = await db.room.find_unique(
        where={"id": room_id},
        include={
            "assignedTo": True,
            "tasks": {
                "where": {"isComplete": False},
                "order_by": {"createdAt": "asc"},
            },
            "guestRequests": {
                "order_by": {"createdAt": "desc"},
            },
        },
    )
    if room is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Room '{room_id}' not found.",
        )
    return RoomDetailRead.model_validate(room)


@router.patch("/{room_id}", response_model=RoomRead)
async def update_room(
    room_id: str,
    payload: RoomUpdateRequest,
    db: Prisma = Depends(get_db),
    event_bus: EventBus = Depends(get_event_bus),
) -> RoomRead:
    """Update cleaner assignment, arrival flag, or supervisor reopen-as-dirty transition."""
    if not payload.model_fields_set:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="At least one updatable field must be provided.",
        )

    transition_applied = None
    try:
        async with db.tx(max_wait=TX_MAX_WAIT, timeout=TX_TIMEOUT) as tx:
            room = await tx.room.find_unique(where={"id": room_id})
            if room is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Room '{room_id}' not found.",
                )

            update_data: dict[str, Any] = {}

            if "assignedToId" in payload.model_fields_set:
                await ensure_staff_exists(tx, payload.assignedToId)
                update_data["assignedToId"] = payload.assignedToId

            if "isArrivingToday" in payload.model_fields_set:
                if payload.isArrivingToday is None:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail="isArrivingToday cannot be null.",
                    )
                update_data["isArrivingToday"] = payload.isArrivingToday

            if "status" in payload.model_fields_set and payload.status is not None:
                if payload.status != RoomStatus.DIRTY:
                    raise InvalidRoomTransitionError(
                        room.status,
                        RoomEvent.REOPEN_DIRTY,
                        detail=f"Direct update to '{payload.status.value}' is not allowed via PATCH /rooms/{{id}}.",
                    )
                transition_applied = transition_room(room.status, RoomEvent.REOPEN_DIRTY)
                update_data["status"] = transition_applied.new_status
                await apply_transition_intents(tx, room.id, transition_applied.intents)

            updated_room = await tx.room.update(
                where={"id": room.id},
                data=update_data,
                include={"assignedTo": True},
            )
    except InvalidRoomTransitionError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    serialized_room = RoomRead.model_validate(updated_room)
    if transition_applied is not None:
        await event_bus.publish(
            StreamEventType.ROOM_STATUS_CHANGED,
            room_number=serialized_room.number,
            previous_status=transition_applied.previous_status,
            new_status=transition_applied.new_status,
            reason="supervisor.reopen",
            rail_message=f"Room {serialized_room.number} re-opened as dirty",
        )
    else:
        await event_bus.publish(
            StreamEventType.ROOM_STATUS_CHANGED,
            room_number=serialized_room.number,
            previous_status=serialized_room.status,
            new_status=serialized_room.status,
            reason="room.updated",
            rail_message=f"Room {serialized_room.number} details updated",
        )
    return serialized_room
