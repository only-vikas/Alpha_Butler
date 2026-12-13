"""AI guest-request parsing and human-review resolution API router."""

from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from prisma import Prisma
from prisma.enums import ReviewStatus, TaskKind

from app.config import Settings
from app.deps import get_app_settings, get_db, get_event_bus, get_http_client
from app.schemas.event import StreamEventType
from app.schemas.guest_request import (
    GuestRequestParseInput,
    GuestRequestParseResponse,
    GuestRequestRead,
    ReviewResolutionRequest,
    ReviewResolutionResponse,
)
from app.schemas.task import TaskRead
from app.services.ai_parser import parse_guest_request
from app.services.event_bus import EventBus
from app.services.room_persistence import TX_MAX_WAIT, TX_TIMEOUT

router = APIRouter(prefix="/ai", tags=["ai"])


@router.post("/parse-request", response_model=GuestRequestParseResponse)
async def parse_guest_message_endpoint(
    payload: GuestRequestParseInput,
    db: Prisma = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    http_client: httpx.AsyncClient = Depends(get_http_client),
    event_bus: EventBus = Depends(get_event_bus),
) -> GuestRequestParseResponse:
    """Parse a raw guest message via OpenRouter with safe fallback to NEEDS_REVIEW."""
    result = await parse_guest_request(
        raw_message=payload.rawMessage,
        db=db,
        settings=settings,
        room_number_hint=payload.roomNumber,
        client=http_client,
    )

    guest_req_schema = GuestRequestRead.model_validate(result.guest_request)
    created_task_schema = (
        TaskRead.model_validate(result.created_task)
        if result.created_task is not None
        else None
    )

    response = GuestRequestParseResponse(
        **guest_req_schema.model_dump(),
        summary=result.summary,
        modelUsed=result.model_used,
        createdTask=created_task_schema,
    )

    resolved_room = (
        await db.room.find_unique(where={"id": result.guest_request.roomId})
        if result.guest_request.roomId is not None
        else None
    )
    room_number = resolved_room.number if resolved_room is not None else None
    room_status = resolved_room.status if resolved_room is not None else None

    if result.guest_request.status == ReviewStatus.NEEDS_REVIEW:
        room_suffix = f" (Room {room_number})" if room_number else ""
        await event_bus.publish(
            StreamEventType.AI_REVIEW_CREATED,
            room_number=room_number,
            previous_status=room_status,
            new_status=room_status,
            reason="ai.needs_review",
            rail_message=f"Guest request queued for review{room_suffix}",
        )
    else:
        await event_bus.publish(
            StreamEventType.AI_REQUEST_RESOLVED,
            room_number=room_number,
            previous_status=room_status,
            new_status=room_status,
            reason=f"ai.auto_approved.{str(result.guest_request.actionType).lower()}",
            rail_message=f"AI auto-approved {result.guest_request.actionType} for Room {room_number}",
        )
    return response


@router.post("/reviews/{review_id}/resolve", response_model=ReviewResolutionResponse)
async def resolve_review_item(
    review_id: str,
    payload: ReviewResolutionRequest,
    db: Prisma = Depends(get_db),
    event_bus: EventBus = Depends(get_event_bus),
) -> ReviewResolutionResponse:
    """Approve or dismiss a NEEDS_REVIEW guest request and publish an SSE update."""
    async with db.tx(max_wait=TX_MAX_WAIT, timeout=TX_TIMEOUT) as tx:
        guest_request = await tx.guestrequest.find_unique(where={"id": review_id})
        if guest_request is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Guest request '{review_id}' not found.",
            )

        if guest_request.status != ReviewStatus.NEEDS_REVIEW:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Guest request '{review_id}' is already resolved ({guest_request.status}).",
            )

        target_room_id = guest_request.roomId
        if payload.roomNumber is not None:
            room = await tx.room.find_unique(where={"number": payload.roomNumber.strip()})
            if room is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Room '{payload.roomNumber}' not found.",
                )
            target_room_id = room.id

        now_utc = datetime.now(timezone.utc)
        created_task = None

        if payload.action == "approve":
            if target_room_id is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="A valid room_number is required to approve a request with no resolved room.",
                )

            resolved_title = (payload.title or guest_request.rawMessage).strip()[:200]
            updated_request = await tx.guestrequest.update(
                where={"id": guest_request.id},
                data={
                    "roomId": target_room_id,
                    "status": ReviewStatus.APPROVED,
                    "resolvedAt": now_utc,
                },
            )
            created_task = await tx.task.create(
                data={
                    "roomId": target_room_id,
                    "kind": TaskKind.GUEST_REQUEST,
                    "title": resolved_title,
                    "isComplete": False,
                    "sourceGuestRequestId": updated_request.id,
                }
            )
        else:
            updated_request = await tx.guestrequest.update(
                where={"id": guest_request.id},
                data={
                    "roomId": target_room_id,
                    "status": ReviewStatus.DISMISSED,
                    "resolvedAt": now_utc,
                },
            )

    resolved_room = (
        await db.room.find_unique(where={"id": updated_request.roomId})
        if updated_request.roomId is not None
        else None
    )
    room_number = resolved_room.number if resolved_room is not None else None
    room_status = resolved_room.status if resolved_room is not None else None

    response = ReviewResolutionResponse(
        guestRequest=GuestRequestRead.model_validate(updated_request),
        createdTask=(
            TaskRead.model_validate(created_task) if created_task is not None else None
        ),
    )
    room_suffix = f" for Room {room_number}" if room_number else ""
    await event_bus.publish(
        StreamEventType.AI_REQUEST_RESOLVED,
        room_number=room_number,
        previous_status=room_status,
        new_status=room_status,
        reason=f"review.{payload.action}",
        rail_message=f"Guest request review {payload.action}d{room_suffix}",
    )
    return response
