"""In-memory asyncio.Queue event bus broadcasting typed SSE envelopes to subscribers."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from prisma.enums import RoomStatus

from app.schemas.event import StreamEventEnvelope, StreamEventType


class EventBus:
    """Single-process in-memory pub/sub broadcaster feeding the SSE stream."""

    def __init__(self, max_queue_size: int = 256) -> None:
        self._max_queue_size = max_queue_size
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    @property
    def subscriber_count(self) -> int:
        """Return current number of active SSE subscribers."""
        return len(self._subscribers)

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        """Register a subscriber queue for the duration of an SSE stream connection."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)

    async def publish_envelope(self, envelope: StreamEventEnvelope) -> dict[str, Any]:
        """Broadcast a validated StreamEventEnvelope dict to all active subscribers."""
        payload = envelope.model_dump(mode="json")

        stale_queues: list[asyncio.Queue[dict[str, Any]]] = []
        for queue in tuple(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                stale_queues.append(queue)

        for queue in stale_queues:
            self._subscribers.discard(queue)

        return payload

    async def publish(
        self,
        event_type: StreamEventType | str,
        *,
        reason: str,
        rail_message: str,
        room_number: str | None = None,
        previous_status: RoomStatus | str | None = None,
        new_status: RoomStatus | str | None = None,
        occurred_at: datetime | None = None,
        rail_only: bool = False,
        event_id: str | None = None,
    ) -> dict[str, Any]:
        """Construct and broadcast a typed StreamEventEnvelope to active SSE clients."""
        envelope = StreamEventEnvelope(
            event_id=event_id or f"evt_{uuid4().hex[:12]}",
            type=StreamEventType(event_type),
            room_number=room_number,
            previous_status=(
                RoomStatus(previous_status) if previous_status is not None else None
            ),
            new_status=RoomStatus(new_status) if new_status is not None else None,
            reason=reason,
            occurred_at=occurred_at or datetime.now(timezone.utc),
            rail_message=rail_message,
            rail_only=rail_only,
        )
        return await self.publish_envelope(envelope)
