"""Shared Prisma persistence helpers for room transitions, staff validation, and UTC normalization."""

from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from prisma import Prisma
from prisma.enums import TaskKind
from prisma.models import Task

from app.services.state_machine import CreateCleaningTaskIntent, SideEffectIntent

# Extended transaction timeouts accommodate Neon serverless cold-start latency.
TX_MAX_WAIT = timedelta(seconds=5)
TX_TIMEOUT = timedelta(seconds=15)


def ensure_utc(dt: datetime) -> datetime:
    """Normalize naive or offset-aware datetimes to UTC for safe comparison."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def ensure_staff_exists(tx: Prisma, staff_id: str | None) -> None:
    """Verify a referenced Staff member exists when assigning a non-null staff ID."""
    if staff_id is None:
        return
    staff = await tx.staff.find_unique(where={"id": staff_id})
    if staff is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Staff member '{staff_id}' not found.",
        )


async def apply_transition_intents(
    tx: Prisma,
    room_id: str,
    intents: tuple[SideEffectIntent, ...],
) -> list[Task]:
    """Persist side-effect intents emitted by the pure room state machine."""
    created_tasks: list[Task] = []
    for intent in intents:
        if isinstance(intent, CreateCleaningTaskIntent):
            task = await tx.task.create(
                data={
                    "roomId": room_id,
                    "kind": TaskKind.CLEANING,
                    "title": intent.title,
                    "isComplete": False,
                }
            )
            created_tasks.append(task)
    return created_tasks
