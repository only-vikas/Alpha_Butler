"""Phase 4 tests for OpenRouter guest-request parsing, safe fallbacks, and review resolution."""

import asyncio
from collections.abc import AsyncIterator, Callable
import json

import httpx
import pytest
import pytest_asyncio
from prisma import Prisma
from prisma.enums import GuestActionType, ReviewStatus, TaskKind

from app.config import Settings
from app.deps import get_app_settings, get_http_client
from app.main import create_app


def _make_test_settings() -> Settings:
    """Build deterministic settings with a single mocked OpenRouter target."""
    return Settings(
        _env_file=None,
        OPENROUTER_API_KEY="test-openrouter-key",
        OPENROUTER_MODEL="nvidia/nemotron-3.5-super-vl:free",
        OPENROUTER_FALLBACK_API_KEY="",
        OPENROUTER_FALLBACK_MODEL="",
        OPENROUTER_REASONING_ENABLED=False,
        OPENROUTER_USE_JSON_MODE=False,
        OPENROUTER_TIMEOUT_SECONDS=5.0,
        AI_CONFIDENCE_THRESHOLD=0.75,
    )


def _openrouter_json_reply(payload: dict | str) -> httpx.Response:
    content = payload if isinstance(payload, str) else json.dumps(payload)
    return httpx.Response(
        status_code=200,
        json={"choices": [{"message": {"role": "assistant", "content": content}}]},
    )


@pytest.fixture
def clean_high_confidence_handler() -> Callable[[httpx.Request], httpx.Response]:
    """Fixture returning a valid high-confidence JSON response for room 101."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _openrouter_json_reply(
            {
                "room_number": "101",
                "action_type": "TASK",
                "summary": "Deliver two extra bath towels",
                "confidence": 0.92,
            }
        )

    return handler


@pytest.fixture
def malformed_json_handler() -> Callable[[httpx.Request], httpx.Response]:
    """Fixture returning malformed non-JSON text from OpenRouter."""

    def handler(request: httpx.Request) -> httpx.Response:
        return _openrouter_json_reply("Sure! Here is the request: {room: 101, bad json")

    return handler


@pytest.fixture
def timeout_handler() -> tuple[Callable[[httpx.Request], httpx.Response], list[int]]:
    """Fixture raising ReadTimeout on outbound OpenRouter calls and tracking call count."""
    calls = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        calls[0] += 1
        raise httpx.ReadTimeout("OpenRouter timed out", request=request)

    return handler, calls


@pytest_asyncio.fixture
async def ai_test_env() -> AsyncIterator[tuple[object, Prisma, Callable[[Callable[[httpx.Request], httpx.Response]], None]]]:
    """Provide FastAPI app with Neon DB, isolated cleanup, and swappable OpenRouter mock."""
    app = create_app()
    db = Prisma()
    await db.connect()
    app.state.db = db

    test_settings = _make_test_settings()
    app.dependency_overrides[get_app_settings] = lambda: test_settings

    active_handler: dict[str, Callable[[httpx.Request], httpx.Response]] = {}

    def set_mock_handler(handler: Callable[[httpx.Request], httpx.Response]) -> None:
        active_handler["fn"] = handler

    async def override_http_client() -> AsyncIterator[httpx.AsyncClient]:
        transport = httpx.MockTransport(lambda req: active_handler["fn"](req))
        async with httpx.AsyncClient(transport=transport) as client:
            yield client

    app.dependency_overrides[get_http_client] = override_http_client

    created_request_ids: list[str] = []
    created_task_ids: list[str] = []

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client, db, app.state.event_bus, set_mock_handler, created_request_ids, created_task_ids
    finally:
        if created_task_ids:
            await db.task.delete_many(where={"id": {"in": created_task_ids}})
        if created_request_ids:
            await db.task.delete_many(where={"sourceGuestRequestId": {"in": created_request_ids}})
            await db.guestrequest.delete_many(where={"id": {"in": created_request_ids}})
        await db.disconnect()


@pytest.mark.asyncio
async def test_parse_request_clean_high_confidence_auto_approves_and_creates_task(
    ai_test_env,
    clean_high_confidence_handler,
) -> None:
    client, db, _, set_handler, req_ids, _ = ai_test_env
    set_handler(clean_high_confidence_handler)

    raw_msg = "Room 101 needs two extra bath towels please."
    resp = await client.post("/ai/parse-request", json={"raw_message": raw_msg})
    assert resp.status_code == 200
    body = resp.json()
    req_ids.append(body["id"])

    assert body["status"] == ReviewStatus.AUTO_APPROVED
    assert body["rawMessage"] == raw_msg
    assert body["actionType"] == GuestActionType.TASK
    assert body["confidence"] == pytest.approx(0.92)
    assert body["createdTask"] is not None
    assert body["createdTask"]["kind"] == TaskKind.GUEST_REQUEST
    assert body["createdTask"]["title"] == "Deliver two extra bath towels"

    # Confirm the request and created task are persisted and queryable via GET /rooms/{id}.
    room_101 = await db.room.find_unique(where={"number": "101"})
    assert room_101 is not None
    detail_resp = await client.get(f"/rooms/{room_101.id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert any(gr["id"] == body["id"] for gr in detail["guestRequests"])
    assert any(t["id"] == body["createdTask"]["id"] for t in detail["tasks"])


@pytest.mark.asyncio
async def test_parse_request_malformed_json_falls_back_to_needs_review(
    ai_test_env,
    malformed_json_handler,
) -> None:
    client, db, _, set_handler, req_ids, _ = ai_test_env
    set_handler(malformed_json_handler)

    raw_msg = "Can you send extra pillows to 105?"
    resp = await client.post("/ai/parse-request", json={"raw_message": raw_msg})
    assert resp.status_code == 200
    body = resp.json()
    req_ids.append(body["id"])

    assert body["status"] == ReviewStatus.NEEDS_REVIEW
    assert body["confidence"] == 0.0
    assert body["rawMessage"] == raw_msg
    assert body["createdTask"] is None

    saved = await db.guestrequest.find_unique(where={"id": body["id"]})
    assert saved is not None
    assert saved.status == ReviewStatus.NEEDS_REVIEW
    assert saved.rawMessage == raw_msg
    assert saved.confidence == 0.0


@pytest.mark.asyncio
async def test_parse_request_timeout_falls_back_without_retrying_or_crashing(
    ai_test_env,
    timeout_handler,
) -> None:
    client, db, _, set_handler, req_ids, _ = ai_test_env
    handler, calls = timeout_handler
    set_handler(handler)

    raw_msg = "My room 102 AC is making a clicking noise."
    resp = await client.post("/ai/parse-request", json={"raw_message": raw_msg})
    assert resp.status_code == 200
    body = resp.json()
    req_ids.append(body["id"])

    assert calls[0] == 1
    assert body["status"] == ReviewStatus.NEEDS_REVIEW
    assert body["confidence"] == 0.0
    assert body["rawMessage"] == raw_msg
    assert body["createdTask"] is None

    saved = await db.guestrequest.find_unique(where={"id": body["id"]})
    assert saved is not None
    assert saved.status == ReviewStatus.NEEDS_REVIEW
    assert saved.rawMessage == raw_msg


@pytest.mark.asyncio
async def test_skip_clean_annotates_room_without_clearing_existing_cleaning_tasks(
    ai_test_env,
) -> None:
    client, db, _, set_handler, req_ids, task_ids = ai_test_env
    room_101 = await db.room.find_unique(where={"number": "101"})
    assert room_101 is not None

    existing_clean = await db.task.create(
        data={"roomId": room_101.id, "kind": TaskKind.CLEANING, "title": "Turnover cleaning"}
    )
    task_ids.append(existing_clean.id)

    set_handler(
        lambda req: _openrouter_json_reply(
            {
                "room_number": "101",
                "action_type": "SKIP_CLEAN",
                "summary": "Guest requested no cleaning today",
                "confidence": 0.96,
            }
        )
    )

    raw_msg = "Please skip cleaning room 101 today, we have a call."
    resp = await client.post("/ai/parse-request", json={"raw_message": raw_msg})
    assert resp.status_code == 200
    body = resp.json()
    req_ids.append(body["id"])

    assert body["status"] == ReviewStatus.AUTO_APPROVED
    assert body["actionType"] == GuestActionType.SKIP_CLEAN
    assert body["roomId"] == room_101.id
    assert body["createdTask"] is None

    # Existing CLEANING task must remain untouched and open.
    still_open = await db.task.find_unique(where={"id": existing_clean.id})
    assert still_open is not None
    assert still_open.isComplete is False

    # Room detail shows the SKIP_CLEAN annotation for staff visibility.
    detail_resp = await client.get(f"/rooms/{room_101.id}")
    assert detail_resp.status_code == 200
    assert any(gr["id"] == body["id"] for gr in detail_resp.json()["guestRequests"])


@pytest.mark.asyncio
async def test_review_resolve_approve_and_dismiss_publish_sse(ai_test_env) -> None:
    client, db, event_bus, set_handler, req_ids, _ = ai_test_env

    # 1. Missing required field -> NEEDS_REVIEW with no roomId
    set_handler(
        lambda req: _openrouter_json_reply(
            {
                "action_type": "TASK",
                "summary": "Send dental kit",
                "confidence": 0.85,
            }
        )
    )
    r1 = await client.post("/ai/parse-request", json={"raw_message": "Send a dental kit please"})
    assert r1.status_code == 200
    b1 = r1.json()
    req_ids.append(b1["id"])
    assert b1["status"] == ReviewStatus.NEEDS_REVIEW
    assert b1["roomId"] is None

    # 2. Below confidence threshold -> NEEDS_REVIEW
    set_handler(
        lambda req: _openrouter_json_reply(
            {
                "room_number": "105",
                "action_type": "NOTE",
                "summary": "Maybe late checkout",
                "confidence": 0.50,
            }
        )
    )
    r2 = await client.post("/ai/parse-request", json={"raw_message": "Might leave late from 105"})
    assert r2.status_code == 200
    b2 = r2.json()
    req_ids.append(b2["id"])
    assert b2["status"] == ReviewStatus.NEEDS_REVIEW

    async with event_bus.subscribe() as queue:
        # Approve first item with corrected room_number "105"
        approve_resp = await client.post(
            f"/ai/reviews/{b1['id']}/resolve",
            json={"action": "approve", "room_number": "105", "title": "Deliver dental kit"},
        )
        assert approve_resp.status_code == 200
        app_body = approve_resp.json()
        assert app_body["guestRequest"]["status"] == ReviewStatus.APPROVED
        assert app_body["createdTask"] is not None
        assert app_body["createdTask"]["title"] == "Deliver dental kit"

        sse_app = await asyncio.wait_for(queue.get(), timeout=1.0)
        assert sse_app["type"] == "ai.request_resolved"
        assert sse_app["room_number"] == "105"
        assert sse_app["reason"] == "review.approve"

        # Dismiss second item -> no task created
        dismiss_resp = await client.post(
            f"/ai/reviews/{b2['id']}/resolve",
            json={"action": "dismiss"},
        )
        assert dismiss_resp.status_code == 200
        dis_body = dismiss_resp.json()
        assert dis_body["guestRequest"]["status"] == ReviewStatus.DISMISSED
        assert dis_body["createdTask"] is None

        sse_dis = await asyncio.wait_for(queue.get(), timeout=1.0)
        assert sse_dis["type"] == "ai.request_resolved"
        assert sse_dis["reason"] == "review.dismiss"
