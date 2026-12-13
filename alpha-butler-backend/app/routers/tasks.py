"""Housekeeping and butler task API router."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from prisma import Prisma
from prisma.enums import TaskKind

from app.deps import get_db, get_event_bus
from app.schemas.event import StreamEventType
from app.schemas.room import RoomRead
from app.schemas.task import (
    TaskAssignRequest,
    TaskAssignResponse,
    TaskCompleteResponse,
    TaskRead,
)
from app.services.event_bus import EventBus
from app.services.room_persistence import (
    TX_MAX_WAIT,
    TX_TIMEOUT,
    ensure_staff_exists,
)
from app.services.state_machine import (
    InvalidRoomTransitionError,
    RoomEvent,
    transition_room,
)

router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.post("/{task_id}/complete", response_model=TaskCompleteResponse)
async def complete_task(
    task_id: str,
    db: Prisma = Depends(get_db),
    event_bus: EventBus = Depends(get_event_bus),
) -> TaskCompleteResponse:
    """Complete a task and run the room state machine when completing a CLEANING task."""
    previous_status = None
    try:
        async with db.tx(max_wait=TX_MAX_WAIT, timeout=TX_TIMEOUT) as tx:
            task = await tx.task.find_unique(
                where={"id": task_id},
                include={"room": True},
            )
            if task is None or task.room is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Task '{task_id}' not found.",
                )

            if task.isComplete:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Task '{task_id}' is already completed.",
                )

            previous_status = task.room.status
            if task.kind == TaskKind.CLEANING:
                other_open_count = await tx.task.count(
                    where={
                        "roomId": task.roomId,
                        "kind": TaskKind.CLEANING,
                        "isComplete": False,
                        "id": {"not": task.id},
                    }
                )
                transition = transition_room(
                    task.room.status,
                    RoomEvent.CLEANING_TASK_COMPLETED,
                    has_other_open_cleaning_tasks=other_open_count > 0,
                )
                updated_room = await tx.room.update(
                    where={"id": task.roomId},
                    data={"status": transition.new_status},
                    include={"assignedTo": True},
                )
            else:
                updated_room = await tx.room.find_unique(
                    where={"id": task.roomId},
                    include={"assignedTo": True},
                )

            updated_task = await tx.task.update(
                where={"id": task.id},
                data={
                    "isComplete": True,
                    "completedAt": datetime.now(timezone.utc),
                },
            )
    except InvalidRoomTransitionError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    response = TaskCompleteResponse(
        task=TaskRead.model_validate(updated_task),
        room=RoomRead.model_validate(updated_room),
    )

    if previous_status != response.room.status:
        await event_bus.publish(
            StreamEventType.ROOM_STATUS_CHANGED,
            room_number=response.room.number,
            previous_status=previous_status,
            new_status=response.room.status,
            reason="task.completed",
            rail_message=f"Room {response.room.number} cleaning complete — now Ready",
        )
    else:
        await event_bus.publish(
            StreamEventType.TASK_UPDATED,
            room_number=response.room.number,
            previous_status=response.room.status,
            new_status=response.room.status,
            reason="task.completed",
            rail_message=f"Task '{response.task.title}' completed for Room {response.room.number}",
        )
    return response


@router.patch("/{task_id}/assign", response_model=TaskAssignResponse)
async def assign_task(
    task_id: str,
    payload: TaskAssignRequest,
    db: Prisma = Depends(get_db),
    event_bus: EventBus = Depends(get_event_bus),
) -> TaskAssignResponse:
    """Assign (or unassign with null) a staff member to the task's room."""
    if "assignedToId" not in payload.model_fields_set:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="assignedToId (or staffId) must be provided.",
        )

    async with db.tx(max_wait=TX_MAX_WAIT, timeout=TX_TIMEOUT) as tx:
        task = await tx.task.find_unique(where={"id": task_id})
        if task is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Task '{task_id}' not found.",
            )

        await ensure_staff_exists(tx, payload.assignedToId)
        updated_room = await tx.room.update(
            where={"id": task.roomId},
            data={"assignedToId": payload.assignedToId},
            include={"assignedTo": True},
        )

    response = TaskAssignResponse(
        task=TaskRead.model_validate(task),
        room=RoomRead.model_validate(updated_room),
    )
    assignee_label = (
        response.room.assignedTo.name if response.room.assignedTo is not None else "unassigned"
    )
    await event_bus.publish(
        StreamEventType.TASK_UPDATED,
        room_number=response.room.number,
        previous_status=response.room.status,
        new_status=response.room.status,
        reason="task.assigned",
        rail_message=f"Task '{response.task.title}' on Room {response.room.number} assigned to {assignee_label}",
    )
    return response
