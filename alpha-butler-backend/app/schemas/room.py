"""Pydantic v2 request and response schemas for Room and Staff resources."""

from datetime import datetime

from prisma.enums import RoomStatus, StaffRole
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.schemas.guest_request import GuestRequestRead
from app.schemas.task import TaskRead


class StaffRead(BaseModel):
    """Serialized Staff member summary."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    role: StaffRole
    createdAt: datetime


class RoomRead(BaseModel):
    """Serialized Room record with optional assigned staff member."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    number: str
    floor: int
    status: RoomStatus
    isArrivingToday: bool
    assignedToId: str | None = None
    assignedTo: StaffRead | None = None
    lastBookingEventAt: datetime | None = None
    createdAt: datetime
    updatedAt: datetime


class RoomDetailRead(RoomRead):
    """Detailed Room representation including open tasks and guest requests."""

    tasks: list[TaskRead] = Field(default_factory=list)
    guestRequests: list[GuestRequestRead] = Field(default_factory=list)


class RoomUpdateRequest(BaseModel):
    """Payload for PATCH /rooms/{id} (assign cleaner, toggle arriving, or reopen dirty)."""

    model_config = ConfigDict(populate_by_name=True)

    assignedToId: str | None = Field(
        default=None,
        validation_alias=AliasChoices("assignedToId", "assigned_to_id", "staffId", "staff_id"),
    )
    isArrivingToday: bool | None = Field(
        default=None,
        validation_alias=AliasChoices("isArrivingToday", "is_arriving_today"),
    )
    status: RoomStatus | None = None
