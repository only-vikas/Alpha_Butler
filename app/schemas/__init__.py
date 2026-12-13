"""Pydantic v2 request and response schema modules."""

from app.schemas.event import (
    BookingEventIn,
    BookingEventResponse,
    StreamEventEnvelope,
    StreamEventType,
)
from app.schemas.guest_request import (
    GuestRequestParseInput,
    GuestRequestParseResponse,
    GuestRequestRead,
    ParsedGuestRequestPayload,
    ReviewResolutionRequest,
    ReviewResolutionResponse,
)
from app.schemas.room import RoomDetailRead, RoomRead, RoomUpdateRequest, StaffRead
from app.schemas.task import (
    TaskAssignRequest,
    TaskAssignResponse,
    TaskCompleteResponse,
    TaskRead,
)

# Resolve forward reference to RoomRead inside task response models.
TaskCompleteResponse.model_rebuild()
TaskAssignResponse.model_rebuild()

__all__ = (
    "BookingEventIn",
    "BookingEventResponse",
    "GuestRequestParseInput",
    "GuestRequestParseResponse",
    "GuestRequestRead",
    "ParsedGuestRequestPayload",
    "ReviewResolutionRequest",
    "ReviewResolutionResponse",
    "RoomDetailRead",
    "RoomRead",
    "RoomUpdateRequest",
    "StaffRead",
    "StreamEventEnvelope",
    "StreamEventType",
    "TaskAssignRequest",
    "TaskAssignResponse",
    "TaskCompleteResponse",
    "TaskRead",
)
