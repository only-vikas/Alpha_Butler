"""Exhaustive unit tests for the pure room-status state machine."""

import pytest
from prisma.enums import RoomStatus

from app.services.state_machine import (
    CreateCleaningTaskIntent,
    InvalidRoomTransitionError,
    RoomEvent,
    transition_room,
)


def test_checkout_on_occupied_moves_to_dirty_and_creates_cleaning_task() -> None:
    result = transition_room(RoomStatus.OCCUPIED, RoomEvent.CHECKOUT)

    assert result.previous_status == RoomStatus.OCCUPIED
    assert result.new_status == RoomStatus.DIRTY
    assert result.event == RoomEvent.CHECKOUT
    assert len(result.intents) == 1
    assert isinstance(result.intents[0], CreateCleaningTaskIntent)


def test_cleaning_task_completed_on_dirty_without_other_tasks_moves_to_ready() -> None:
    result = transition_room(
        RoomStatus.DIRTY,
        RoomEvent.CLEANING_TASK_COMPLETED,
        has_other_open_cleaning_tasks=False,
    )

    assert result.new_status == RoomStatus.READY
    assert result.intents == ()


def test_cleaning_task_completed_on_dirty_with_other_open_tasks_stays_dirty() -> None:
    result = transition_room(
        RoomStatus.DIRTY,
        RoomEvent.CLEANING_TASK_COMPLETED,
        has_other_open_cleaning_tasks=True,
    )

    assert result.new_status == RoomStatus.DIRTY
    assert result.intents == ()


@pytest.mark.parametrize("initial_status", [RoomStatus.READY, RoomStatus.DIRTY])
def test_checkin_on_ready_or_dirty_moves_to_occupied(initial_status: RoomStatus) -> None:
    result = transition_room(initial_status, RoomEvent.CHECKIN)

    assert result.previous_status == initial_status
    assert result.new_status == RoomStatus.OCCUPIED
    assert result.intents == ()


def test_supervisor_reopen_on_ready_moves_to_dirty_with_cleaning_task() -> None:
    result = transition_room(RoomStatus.READY, RoomEvent.REOPEN_DIRTY)

    assert result.previous_status == RoomStatus.READY
    assert result.new_status == RoomStatus.DIRTY
    assert len(result.intents) == 1
    assert isinstance(result.intents[0], CreateCleaningTaskIntent)


@pytest.mark.parametrize(
    ("current_status", "event"),
    [
        (RoomStatus.DIRTY, RoomEvent.CHECKOUT),
        (RoomStatus.READY, RoomEvent.CHECKOUT),
        (RoomStatus.OCCUPIED, RoomEvent.CLEANING_TASK_COMPLETED),
        (RoomStatus.READY, RoomEvent.CLEANING_TASK_COMPLETED),
        (RoomStatus.OCCUPIED, RoomEvent.CHECKIN),
        (RoomStatus.OCCUPIED, RoomEvent.REOPEN_DIRTY),
        (RoomStatus.DIRTY, RoomEvent.REOPEN_DIRTY),
    ],
)
def test_invalid_transitions_raise_typed_error_naming_state_and_event(
    current_status: RoomStatus,
    event: RoomEvent,
) -> None:
    with pytest.raises(InvalidRoomTransitionError) as exc_info:
        transition_room(current_status, event)

    msg = str(exc_info.value)
    assert current_status.value in msg
    assert event.value in msg
