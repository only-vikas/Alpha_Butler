"""OpenRouter LLM client with primary-to-fallback failover and safe guest-request parsing."""

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import re
from typing import Any

import httpx
from prisma import Prisma
from prisma.enums import GuestActionType, ReviewStatus, TaskKind
from prisma.models import GuestRequest, Task
from pydantic import ValidationError

from app.config import Settings
from app.schemas.guest_request import ParsedGuestRequestPayload
from app.services.room_persistence import TX_MAX_WAIT, TX_TIMEOUT

GUEST_REQUEST_SYSTEM_PROMPT = (
    "You are a hotel butler operations parser. Classify a guest message into a single "
    "strict JSON object matching this exact schema and nothing else (no markdown, no prose):\n"
    '{"room_number": string | null, "action_type": "TASK" | "NOTE" | "SKIP_CLEAN", '
    '"summary": string, "confidence": number between 0 and 1}\n'
    "Rules:\n"
    '- Use "TASK" when the guest requests an actionable item or housekeeping/maintenance service.\n'
    '- Use "SKIP_CLEAN" when the guest asks to skip, delay, or decline room cleaning/housekeeping.\n'
    '- Use "NOTE" for informational preferences or feedback without creating an action item.\n'
    '- Set "room_number" to the room string (e.g. "101") if clearly stated, otherwise null.\n'
    '- Set "confidence" between 0.0 and 1.0 reflecting certainty in room_number and action_type.'
)

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


class OpenRouterFailoverError(RuntimeError):
    """Raised when every configured OpenRouter API key/model target fails."""


@dataclass(frozen=True)
class OpenRouterCompletionResult:
    """Normalized result returned from the winning OpenRouter target."""

    model: str
    target_index: int
    message: dict[str, Any]
    raw_response: dict[str, Any]


@dataclass(frozen=True)
class GuestRequestParseResult:
    """Persisted outcome of parsing a raw guest message."""

    guest_request: GuestRequest
    created_task: Task | None
    summary: str | None
    model_used: str | None


def _extract_parsed_payload(raw_content: Any) -> ParsedGuestRequestPayload | None:
    """Defensively parse and validate strict JSON output from a model response."""
    if not isinstance(raw_content, str):
        return None

    cleaned = raw_content.strip()
    if not cleaned:
        return None

    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        decoded = json.loads(cleaned)
    except json.JSONDecodeError:
        return None

    if not isinstance(decoded, dict):
        return None

    try:
        parsed = ParsedGuestRequestPayload.model_validate(decoded)
    except ValidationError:
        return None

    if math.isnan(parsed.confidence) or math.isinf(parsed.confidence):
        return None

    return parsed


async def call_openrouter_with_fallback(
    messages: list[dict[str, Any]],
    settings: Settings,
    *,
    client: httpx.AsyncClient | None = None,
    response_format: dict[str, Any] | None = None,
) -> OpenRouterCompletionResult:
    """Call OpenRouter chat completions with immediate failover from primary to fallback key/model.

    Makes at most one request per configured target (never retries the same key) and
    preserves `reasoning_details` inside `result.message` when reasoning is enabled.
    """
    targets = settings.openrouter_targets
    if not targets:
        raise OpenRouterFailoverError("No OpenRouter API keys/models configured.")

    url = f"{settings.OPENROUTER_BASE_URL.rstrip('/')}/chat/completions"
    errors: list[str] = []

    owns_client = client is None
    active_client = client or httpx.AsyncClient(timeout=settings.OPENROUTER_TIMEOUT_SECONDS)

    try:
        for index, (api_key, model) in enumerate(targets):
            payload: dict[str, Any] = {
                "model": model,
                "messages": messages,
            }
            if settings.OPENROUTER_REASONING_ENABLED:
                payload["reasoning"] = {"enabled": True}
            if response_format is not None:
                payload["response_format"] = response_format
            elif settings.OPENROUTER_USE_JSON_MODE:
                payload["response_format"] = {"type": "json_object"}

            try:
                response = await active_client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                    timeout=settings.OPENROUTER_TIMEOUT_SECONDS,
                )
                response.raise_for_status()
                body = response.json()
                choices = body.get("choices") or []
                if not choices or not isinstance(choices[0], dict) or "message" not in choices[0]:
                    raise ValueError("OpenRouter response missing choices[0].message")

                return OpenRouterCompletionResult(
                    model=model,
                    target_index=index,
                    message=choices[0]["message"],
                    raw_response=body,
                )
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                errors.append(f"target[{index}] ({model}): {type(exc).__name__}: {exc}")
                continue
    finally:
        if owns_client:
            await active_client.aclose()

    raise OpenRouterFailoverError(
        "All OpenRouter API key/model targets failed: " + " | ".join(errors)
    )


async def parse_guest_request(
    raw_message: str,
    db: Prisma,
    settings: Settings,
    *,
    room_number_hint: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> GuestRequestParseResult:
    """Parse a raw guest message via OpenRouter and safely persist GuestRequest (and optional Task).

    Every OpenRouter transport, HTTP, JSON, or validation failure falls back cleanly to
    creating a `NEEDS_REVIEW` GuestRequest row with `confidence = 0.0` and `raw_message`
    preserved verbatim. Never raises unhandled outbound/parsing errors.
    """
    user_prompt = raw_message
    if room_number_hint:
        user_prompt = f"Reported room context: {room_number_hint}\nGuest message: {raw_message}"

    messages = [
        {"role": "system", "content": GUEST_REQUEST_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]

    parsed: ParsedGuestRequestPayload | None = None
    model_used: str | None = None

    try:
        completion = await call_openrouter_with_fallback(
            messages=messages,
            settings=settings,
            client=client,
        )
        model_used = completion.model
        parsed = _extract_parsed_payload(completion.message.get("content"))
    except OpenRouterFailoverError:
        parsed = None

    # Safe fallback defaults when transport or JSON validation fails.
    room_id: str | None = None
    action_type = GuestActionType.NOTE
    confidence = 0.0
    review_status = ReviewStatus.NEEDS_REVIEW
    resolved_at: datetime | None = None
    summary: str | None = None

    if parsed is not None:
        action_type = parsed.action_type
        confidence = parsed.confidence
        summary = parsed.summary

        candidate_room_number = (
            parsed.room_number.strip() if isinstance(parsed.room_number, str) else None
        )
        resolved_room = (
            await db.room.find_unique(where={"number": candidate_room_number})
            if candidate_room_number
            else None
        )
        if resolved_room is not None:
            room_id = resolved_room.id

        if confidence >= settings.AI_CONFIDENCE_THRESHOLD and resolved_room is not None:
            review_status = ReviewStatus.AUTO_APPROVED
            resolved_at = datetime.now(timezone.utc)

    async with db.tx(max_wait=TX_MAX_WAIT, timeout=TX_TIMEOUT) as tx:
        guest_request = await tx.guestrequest.create(
            data={
                "roomId": room_id,
                "rawMessage": raw_message,
                "actionType": action_type,
                "confidence": confidence,
                "status": review_status,
                "resolvedAt": resolved_at,
            }
        )

        created_task: Task | None = None
        if (
            review_status == ReviewStatus.AUTO_APPROVED
            and room_id is not None
            and action_type != GuestActionType.SKIP_CLEAN
            and summary is not None
        ):
            created_task = await tx.task.create(
                data={
                    "roomId": room_id,
                    "kind": TaskKind.GUEST_REQUEST,
                    "title": summary,
                    "isComplete": False,
                    "sourceGuestRequestId": guest_request.id,
                }
            )

    return GuestRequestParseResult(
        guest_request=guest_request,
        created_task=created_task,
        summary=summary,
        model_used=model_used,
    )
