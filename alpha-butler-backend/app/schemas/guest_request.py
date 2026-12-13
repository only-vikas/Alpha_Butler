"""Pydantic v2 request and response schemas for AI-parsed guest requests and reviews."""

from datetime import datetime
from typing import Annotated, Any, Literal

from prisma.enums import GuestActionType, ReviewStatus
from pydantic import AliasChoices, BaseModel, BeforeValidator, ConfigDict, Field, field_validator

from app.schemas.task import TaskRead


def _normalize_review_action(value: Any) -> Any:
    """Allow case-insensitive 'approve'/'dismiss' actions."""
    if isinstance(value, str):
        return value.strip().lower()
    return value


class GuestRequestRead(BaseModel):
    """Serialized GuestRequest record attached to room detail and parser responses."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    roomId: str | None = None
    rawMessage: str
    actionType: GuestActionType
    confidence: float
    status: ReviewStatus
    createdAt: datetime
    resolvedAt: datetime | None = None


class GuestRequestParseInput(BaseModel):
    """Incoming guest message payload for POST /ai/parse-request."""

    model_config = ConfigDict(populate_by_name=True)

    rawMessage: str = Field(
        ...,
        min_length=1,
        validation_alias=AliasChoices("raw_message", "rawMessage", "message"),
    )
    roomNumber: str | None = Field(
        default=None,
        validation_alias=AliasChoices("room_number", "roomNumber"),
    )


class ParsedGuestRequestPayload(BaseModel):
    """Strict JSON shape expected back from the OpenRouter model."""

    model_config = ConfigDict(extra="ignore")

    room_number: str | None
    action_type: GuestActionType
    summary: str = Field(..., min_length=1)
    confidence: float = Field(..., ge=0.0, le=1.0)

    @field_validator("confidence", mode="before")
    @classmethod
    def _reject_bool_confidence(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("confidence must be a number, not a boolean")
        return value


class GuestRequestParseResponse(GuestRequestRead):
    """Response returned by POST /ai/parse-request."""

    summary: str | None = None
    modelUsed: str | None = None
    createdTask: TaskRead | None = None


class ReviewResolutionRequest(BaseModel):
    """Payload for POST /ai/reviews/{id}/resolve."""

    model_config = ConfigDict(populate_by_name=True)

    action: Annotated[
        Literal["approve", "dismiss"],
        BeforeValidator(_normalize_review_action),
    ]
    roomNumber: str | None = Field(
        default=None,
        validation_alias=AliasChoices("room_number", "roomNumber"),
    )
    title: str | None = Field(
        default=None,
        validation_alias=AliasChoices("title", "summary"),
    )


class ReviewResolutionResponse(BaseModel):
    """Response returned after resolving a human-review GuestRequest item."""

    guestRequest: GuestRequestRead
    createdTask: TaskRead | None = None
