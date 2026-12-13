"""Phase 5 messy-event acceptance test against tests/fixtures/events.jsonl."""

import asyncio
from collections.abc import AsyncIterator
import json
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from prisma import Prisma
from prisma.enums import EventProcessingStatus, RoomStatus, TaskKind

from app.main import create_app

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "events.jsonl"


@pytest_asyncio.fixture
async def messy_events_env() -> AsyncIterator[tuple[httpx.AsyncClient, Prisma, object]]:
    """Configure Rooms 101 and 102 in pre-fixture state and restore seeded state afterwards."""
    app = create_app()
    db = Prisma()
    await db.connect()
    app.state.db = db

    original_rooms = await db.room.find_many()
    original_room_map = {r.id: r for r in original_rooms}

    # Prepare clean starting state for the four fixture events:
    # e1 checks out Room 101 (so 101 begins OCCUPIED),
    # e2 checks into Room 102 (so 102 begins READY).
    await db.task.delete_many()
    await db.bookingevent.delete_many(where={"externalEventId": {"in": ["e1", "e2", "e3"]}})
    await db.room.update(
        where={"number": "101"},
        data={"status": RoomStatus.OCCUPIED, "lastBookingEventAt": None},
    )
    await db.room.update(
        where={"number": "102"},
        data={"status": RoomStatus.READY, "lastBookingEventAt": None},
    )

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client, db, app.state.event_bus
    finally:
        await db.task.delete_many()
        await db.bookingevent.delete_many(where={"externalEventId": {"in": ["e1", "e2", "e3"]}})
        for room_id, orig in original_room_map.items():
            await db.room.update(
                where={"id": room_id},
                data={
                    "status": orig.status,
                    "isArrivingToday": orig.isArrivingToday,
                    "assignedToId": orig.assignedToId,
                    "lastBookingEventAt": orig.lastBookingEventAt,
                },
            )
        await db.disconnect()


@pytest.mark.asyncio
async def test_messy_events_jsonl_acceptance(messy_events_env) -> None:
    """POST all four lines of tests/fixtures/events.jsonl in order and verify final state."""
    client, db, event_bus = messy_events_env
    lines = [
        json.loads(line)
        for line in FIXTURE_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(lines) == 4

    responses = []
    envelopes = []

    async with event_bus.subscribe() as queue:
        for payload in lines:
            resp = await client.post("/events/booking", json=payload)
            assert resp.status_code == 200
            responses.append(resp.json())
            envelopes.append(await asyncio.wait_for(queue.get(), timeout=1.0))

    assert responses[0]["status"] == "applied"
    assert responses[1] == {"status": "ignored_duplicate"}
    assert responses[2]["status"] == "applied"
    assert responses[3] == {"status": "ignored_stale"}

    # Verify typed SSE envelopes emitted for each step.
    assert envelopes[0]["type"] == "room.status_changed"
    assert envelopes[0]["room_number"] == "101"
    assert envelopes[0]["previous_status"] == "OCCUPIED"
    assert envelopes[0]["new_status"] == "DIRTY"
    assert envelopes[0]["rail_only"] is False

    assert envelopes[1]["type"] == "pms.event_ignored"
    assert envelopes[1]["reason"] == "duplicate"
    assert envelopes[1]["rail_only"] is True
    assert "e1" in envelopes[1]["rail_message"]

    assert envelopes[2]["type"] == "room.status_changed"
    assert envelopes[2]["room_number"] == "102"
    assert envelopes[2]["previous_status"] == "READY"
    assert envelopes[2]["new_status"] == "OCCUPIED"
    assert envelopes[2]["rail_only"] is False

    assert envelopes[3]["type"] == "pms.event_ignored"
    assert envelopes[3]["reason"] == "stale"
    assert envelopes[3]["rail_only"] is True

    # Room 101 ends DIRTY with exactly one open CLEANING task.
    room_101 = await db.room.find_unique(
        where={"number": "101"},
        include={"tasks": True},
    )
    assert room_101 is not None
    assert room_101.status == RoomStatus.DIRTY
    open_cleaning_tasks = [
        t for t in (room_101.tasks or []) if t.kind == TaskKind.CLEANING and not t.isComplete
    ]
    assert len(open_cleaning_tasks) == 1

    # Room 102 ends OCCUPIED (stale 09:00 checkout ignored against 14:00 checkin).
    room_102 = await db.room.find_unique(where={"number": "102"})
    assert room_102 is not None
    assert room_102.status == RoomStatus.OCCUPIED

    stale_row = await db.bookingevent.find_unique(where={"externalEventId": "e3"})
    assert stale_row is not None
    assert stale_row.status == EventProcessingStatus.IGNORED_STALE
