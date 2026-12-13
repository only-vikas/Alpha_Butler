"""Integration tests for rooms, tasks, booking events, and SSE event publishing against Neon."""

import asyncio
from collections.abc import AsyncIterator
import uuid

import httpx
import pytest
import pytest_asyncio
from prisma import Prisma
from prisma.enums import EventProcessingStatus, RoomStatus, StaffRole, TaskKind

from app.main import create_app


@pytest_asyncio.fixture
async def api_env() -> AsyncIterator[tuple[httpx.AsyncClient, Prisma, object]]:
    """Provide an HTTP client bound to FastAPI with connected Prisma and isolated test cleanup."""
    app = create_app()
    db = Prisma()
    await db.connect()
    app.state.db = db

    # Snapshot initial rooms so Neon returns cleanly to the seeded Phase 2 state.
    original_rooms = await db.room.find_many()
    original_room_map = {r.id: r for r in original_rooms}
    created_event_ids: list[str] = []

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client, db, app.state.event_bus, created_event_ids
    finally:
        await db.task.delete_many()
        await db.guestrequest.delete_many()
        if created_event_ids:
            await db.bookingevent.delete_many(
                where={"externalEventId": {"in": created_event_ids}}
            )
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
async def test_rooms_list_filter_and_detail(api_env) -> None:
    client, db, _, _ = api_env

    all_resp = await client.get("/rooms")
    assert all_resp.status_code == 200
    rooms = all_resp.json()
    assert len(rooms) == 10
    assert rooms[0]["number"] == "101"

    dirty_resp = await client.get("/rooms", params={"status": "dirty"})
    assert dirty_resp.status_code == 200
    dirty_numbers = [r["number"] for r in dirty_resp.json()]
    assert dirty_numbers == ["101", "104"]

    room_101 = next(r for r in rooms if r["number"] == "101")
    extra_task = await db.task.create(
        data={"roomId": room_101["id"], "kind": TaskKind.CLEANING, "title": "Inspect bath"}
    )
    done_task = await db.task.create(
        data={
            "roomId": room_101["id"],
            "kind": TaskKind.CLEANING,
            "title": "Done task",
            "isComplete": True,
        }
    )

    detail_resp = await client.get(f"/rooms/{room_101['id']}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    task_ids = [t["id"] for t in detail["tasks"]]
    assert extra_task.id in task_ids
    assert done_task.id not in task_ids
    assert detail["guestRequests"] == []


@pytest.mark.asyncio
async def test_booking_event_idempotency_staleness_and_sse(api_env) -> None:
    client, db, event_bus, created_event_ids = api_env
    prefix = uuid.uuid4().hex[:8]
    e_checkout = f"{prefix}-e1"
    e_checkin = f"{prefix}-e2"
    e_stale = f"{prefix}-e3"
    e_invalid = f"{prefix}-e4"
    created_event_ids.extend([e_checkout, e_checkin, e_stale, e_invalid])

    async with event_bus.subscribe() as queue:
        # 1. Room 102 starts OCCUPIED -> checkout transitions to DIRTY + creates CLEANING task
        resp1 = await client.post(
            "/events/booking",
            json={
                "event_id": e_checkout,
                "type": "checkout",
                "room": "102",
                "occurred_at": "2027-01-10T10:00:00Z",
            },
        )
        assert resp1.status_code == 200
        assert resp1.json()["status"] == "applied"
        assert resp1.json()["room_status"] == "DIRTY"

        sse1 = await asyncio.wait_for(queue.get(), timeout=1.0)
        assert sse1["type"] == "room.status_changed"
        assert sse1["room_number"] == "102"
        assert sse1["previous_status"] == "OCCUPIED"
        assert sse1["new_status"] == "DIRTY"
        assert sse1["reason"] == "booking.checkout"
        assert sse1["rail_only"] is False

        # 2. Duplicate externalEventId -> ignored_duplicate via DB unique constraint + rail_only SSE
        resp_dup = await client.post(
            "/events/booking",
            json={
                "event_id": e_checkout,
                "type": "checkout",
                "room": "102",
                "occurred_at": "2027-01-10T10:00:00Z",
            },
        )
        assert resp_dup.status_code == 200
        assert resp_dup.json() == {"status": "ignored_duplicate"}
        sse_dup = await asyncio.wait_for(queue.get(), timeout=1.0)
        assert sse_dup["type"] == "pms.event_ignored"
        assert sse_dup["reason"] == "duplicate"
        assert sse_dup["rail_only"] is True
        assert e_checkout in sse_dup["rail_message"]

        # 3. Checkin on DIRTY room 102 (interrupting clean) -> OCCUPIED
        resp_in = await client.post(
            "/events/booking",
            json={
                "event_id": e_checkin,
                "type": "checkin",
                "room": "102",
                "occurred_at": "2027-01-10T14:00:00Z",
            },
        )
        assert resp_in.status_code == 200
        assert resp_in.json()["status"] == "applied"
        assert resp_in.json()["room_status"] == "OCCUPIED"
        sse2 = await asyncio.wait_for(queue.get(), timeout=1.0)
        assert sse2["type"] == "room.status_changed"
        assert sse2["new_status"] == "OCCUPIED"
        assert sse2["reason"] == "booking.checkin"

        # 4. Stale older event (09:00 < 14:00) -> recorded IGNORED_STALE, room stays OCCUPIED
        resp_stale = await client.post(
            "/events/booking",
            json={
                "event_id": e_stale,
                "type": "checkout",
                "room": "102",
                "occurred_at": "2027-01-10T09:00:00Z",
            },
        )
        assert resp_stale.status_code == 200
        assert resp_stale.json() == {"status": "ignored_stale"}
        sse_stale = await asyncio.wait_for(queue.get(), timeout=1.0)
        assert sse_stale["type"] == "pms.event_ignored"
        assert sse_stale["reason"] == "stale"
        assert sse_stale["rail_only"] is True

        stale_row = await db.bookingevent.find_unique(where={"externalEventId": e_stale})
        assert stale_row is not None
        assert stale_row.status == EventProcessingStatus.IGNORED_STALE
        room_102 = await db.room.find_unique(where={"number": "102"})
        assert room_102 is not None
        assert room_102.status == RoomStatus.OCCUPIED

        # 5. Invalid transition (CHECKOUT on READY room 103) -> 409 and rolled back (not persisted)
        resp_bad = await client.post(
            "/events/booking",
            json={
                "event_id": e_invalid,
                "type": "checkout",
                "room": "103",
                "occurred_at": "2027-01-10T15:00:00Z",
            },
        )
        assert resp_bad.status_code == 409
        assert "READY" in resp_bad.json()["detail"]
        assert "CHECKOUT" in resp_bad.json()["detail"]
        assert await db.bookingevent.find_unique(where={"externalEventId": e_invalid}) is None


@pytest.mark.asyncio
async def test_room_patch_task_assign_and_task_complete_lifecycle(api_env) -> None:
    client, db, event_bus, _ = api_env

    elena = await db.staff.find_first(where={"role": StaffRole.ATTENDANT})
    room_103 = await db.room.find_unique(where={"number": "103"})  # READY
    room_102 = await db.room.find_unique(where={"number": "102"})  # OCCUPIED
    assert elena is not None and room_103 is not None and room_102 is not None

    async with event_bus.subscribe() as queue:
        # 1. Supervisor re-opens READY room 103 back to DIRTY + toggles arriving
        reopen_resp = await client.patch(
            f"/rooms/{room_103.id}",
            json={"status": "DIRTY", "isArrivingToday": True},
        )
        assert reopen_resp.status_code == 200
        assert reopen_resp.json()["status"] == "DIRTY"
        assert reopen_resp.json()["isArrivingToday"] is True
        sse_reopen = await asyncio.wait_for(queue.get(), timeout=1.0)
        assert sse_reopen["type"] == "room.status_changed"
        assert sse_reopen["previous_status"] == "READY"
        assert sse_reopen["new_status"] == "DIRTY"
        assert sse_reopen["reason"] == "supervisor.reopen"

        detail_103 = await client.get(f"/rooms/{room_103.id}")
        assert detail_103.status_code == 200
        first_task_id = detail_103.json()["tasks"][0]["id"]

        # 2. Add a second open CLEANING task on 103 to test multi-task guard
        second_task = await db.task.create(
            data={"roomId": room_103.id, "kind": TaskKind.CLEANING, "title": "Deep clean"}
        )

        # 3. Assign cleaner via PATCH /tasks/{id}/assign
        assign_resp = await client.patch(
            f"/tasks/{first_task_id}/assign",
            json={"assignedToId": elena.id},
        )
        assert assign_resp.status_code == 200
        assert assign_resp.json()["room"]["assignedToId"] == elena.id
        sse_assign = await asyncio.wait_for(queue.get(), timeout=1.0)
        assert sse_assign["type"] == "task.updated"
        assert sse_assign["reason"] == "task.assigned"

        # 4. Completing first CLEANING task while second is open keeps room DIRTY
        comp1 = await client.post(f"/tasks/{first_task_id}/complete")
        assert comp1.status_code == 200
        assert comp1.json()["task"]["isComplete"] is True
        assert comp1.json()["room"]["status"] == "DIRTY"
        sse_comp1 = await asyncio.wait_for(queue.get(), timeout=1.0)
        assert sse_comp1["type"] == "task.updated"

        # 5. Completing last CLEANING task moves room DIRTY -> READY
        comp2 = await client.post(f"/tasks/{second_task.id}/complete")
        assert comp2.status_code == 200
        assert comp2.json()["room"]["status"] == "READY"
        sse_comp2 = await asyncio.wait_for(queue.get(), timeout=1.0)
        assert sse_comp2["type"] == "room.status_changed"
        assert sse_comp2["previous_status"] == "DIRTY"
        assert sse_comp2["new_status"] == "READY"

        # 6. Completing a CLEANING task on an OCCUPIED room must be rejected with 409
        occ_task = await db.task.create(
            data={"roomId": room_102.id, "kind": TaskKind.CLEANING, "title": "Stale clean"}
        )
        bad_comp = await client.post(f"/tasks/{occ_task.id}/complete")
        assert bad_comp.status_code == 409
        assert "OCCUPIED" in bad_comp.json()["detail"]
        assert "CLEANING_TASK_COMPLETED" in bad_comp.json()["detail"]
