"""Pydantic v2 request and response schemas for Housekeeping and Butler Tasks."""

from datetime import datetime
from typing import TYPE_CHECKING

from prisma.enums import TaskKind
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from app.schemas.room import RoomRead


class TaskRead(BaseModel):
    """Serialized Task record."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    roomId: str
    kind: TaskKind
    title: str
    isComplete: bool
    sourceGuestRequestId: str | None = None
    createdAt: datetime
    completedAt: datetime | None = None


class TaskAssignRequest(BaseModel):
    """Payload for assigning (or unassigning with null) a task's room cleaner."""

    model_config = ConfigDict(populate_by_name=True)

    assignedToId: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "assignedToId",
            "assigned_to_id",
            "staffId",
            "staff_id",
        ),
    )


class TaskCompleteResponse(BaseModel):
    """Response returned after completing a task, including updated room state."""

    task: TaskRead
    room: "RoomRead"


class TaskAssignResponse(BaseModel):
    """Response returned after assigning a task's cleaner, including updated room."""

    task: TaskRead
    room: "RoomRead"
