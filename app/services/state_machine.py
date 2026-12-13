"""Pure deterministic room-status state machine transitions.

All transition functions in this module are pure and perform zero I/O so they
can be unit-tested exhaustively without a database or event loop.
"""

from dataclasses import dataclass
from enum import Enum

from prisma.enums import RoomStatus


class RoomEvent(str, Enum):
    """Domain events that trigger room status transitions."""

    CHECKOUT = "CHECKOUT"
    CLEANING_TASK_COMPLETED = "CLEANING_TASK_COMPLETED"
    CHECKIN = "CHECKIN"
    REOPEN_DIRTY = "REOPEN_DIRTY"


@dataclass(frozen=True)
class CreateCleaningTaskIntent:
    """Side-effect intent instructing the caller to create a CLEANING task."""

    title: str
    reason: str


SideEffectIntent = CreateCleaningTaskIntent


@dataclass(frozen=True)
class TransitionResult:
    """Pure transition output containing the next status and side-effect intents."""

    previous_status: RoomStatus
    new_status: RoomStatus
    event: RoomEvent
    intents: tuple[SideEffectIntent, ...] = ()


class InvalidRoomTransitionError(ValueError):
    """Raised when an event is not valid for the room's current status."""

    def __init__(
        self,
        current_status: RoomStatus | str,
        event: RoomEvent | str,
        detail: str | None = None,
    ) -> None:
        self.current_status = RoomStatus(current_status)
        self.event = RoomEvent(event)
        message = (
            f"Invalid room transition: cannot apply event '{self.event.value}' "
            f"from current state '{self.current_status.value}'."
        )
        if detail:
            message = f"{message} {detail}"
        super().__init__(message)


def transition_room(
    current_status: RoomStatus | str,
    event: RoomEvent | str,
    *,
    has_other_open_cleaning_tasks: bool = False,
) -> TransitionResult:
    """Compute the next room status and side-effect intents for an event.

    Rules enforced:
    - CHECKOUT on OCCUPIED -> DIRTY + CreateCleaningTaskIntent
    - CLEANING_TASK_COMPLETED on DIRTY:
        - with no other open cleaning tasks -> READY
        - with other open cleaning tasks -> remains DIRTY
    - CHECKIN on READY or DIRTY -> OCCUPIED
    - REOPEN_DIRTY on READY -> DIRTY + CreateCleaningTaskIntent
    - Any other combination raises InvalidRoomTransitionError naming state & event.
    """
    current_status = RoomStatus(current_status)
    event = RoomEvent(event)
    if event == RoomEvent.CHECKOUT:
        if current_status == RoomStatus.OCCUPIED:
            return TransitionResult(
                previous_status=current_status,
                new_status=RoomStatus.DIRTY,
                event=event,
                intents=(
                    CreateCleaningTaskIntent(
                        title="Turnover cleaning",
                        reason="checkout",
                    ),
                ),
            )
        raise InvalidRoomTransitionError(current_status, event)

    if event == RoomEvent.CLEANING_TASK_COMPLETED:
        if current_status == RoomStatus.DIRTY:
            next_status = (
                RoomStatus.DIRTY if has_other_open_cleaning_tasks else RoomStatus.READY
            )
            return TransitionResult(
                previous_status=current_status,
                new_status=next_status,
                event=event,
                intents=(),
            )
        raise InvalidRoomTransitionError(current_status, event)

    if event == RoomEvent.CHECKIN:
        if current_status in (RoomStatus.READY, RoomStatus.DIRTY):
            return TransitionResult(
                previous_status=current_status,
                new_status=RoomStatus.OCCUPIED,
                event=event,
                intents=(),
            )
        raise InvalidRoomTransitionError(current_status, event)

    if event == RoomEvent.REOPEN_DIRTY:
        if current_status == RoomStatus.READY:
            return TransitionResult(
                previous_status=current_status,
                new_status=RoomStatus.DIRTY,
                event=event,
                intents=(
                    CreateCleaningTaskIntent(
                        title="Re-clean requested by supervisor",
                        reason="reopen",
                    ),
                ),
            )
        raise InvalidRoomTransitionError(current_status, event)

    raise InvalidRoomTransitionError(current_status, event)
