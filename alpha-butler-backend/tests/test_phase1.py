"""Phase 1 tests verifying /health and OpenRouter primary-to-fallback failover."""

import json

import httpx
import pytest

from app.config import Settings
from app.main import create_app
from app.services.ai_parser import (
    OpenRouterFailoverError,
    call_openrouter_with_fallback,
)


@pytest.mark.asyncio
async def test_health_endpoint_returns_ok() -> None:
    """FastAPI boots without DB connection and returns {'status': 'ok'} at /health."""
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_openrouter_falls_back_to_secondary_key_on_primary_failure() -> None:
    """When the primary OpenRouter key/model fails, requests immediately fall back to key 2."""
    seen_calls: list[tuple[str, str, bool]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("Authorization", "")
        payload = json.loads(request.content.decode("utf-8"))
        seen_calls.append((auth, payload["model"], payload.get("reasoning", {}).get("enabled", False)))

        if auth == "Bearer primary-key":
            return httpx.Response(status_code=429, json={"error": {"message": "Rate limited"}})

        return httpx.Response(
            status_code=200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "3",
                            "reasoning_details": [{"type": "reasoning.text", "text": "s-t-r..."}],
                        }
                    }
                ]
            },
        )

    settings = Settings(
        _env_file=None,
        OPENROUTER_API_KEY="primary-key",
        OPENROUTER_MODEL="nvidia/nemotron-3.5-super-vl:free",
        OPENROUTER_FALLBACK_API_KEY="fallback-key",
        OPENROUTER_FALLBACK_MODEL="nvidia/nemotron-3-ultra-550b-a55b:free",
        OPENROUTER_REASONING_ENABLED=True,
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await call_openrouter_with_fallback(
            messages=[{"role": "user", "content": "How many r's are in 'strawberry'?"}],
            settings=settings,
            client=client,
        )

    assert len(seen_calls) == 2
    assert seen_calls[0] == ("Bearer primary-key", "nvidia/nemotron-3.5-super-vl:free", True)
    assert seen_calls[1] == ("Bearer fallback-key", "nvidia/nemotron-3-ultra-550b-a55b:free", True)
    assert result.target_index == 1
    assert result.model == "nvidia/nemotron-3-ultra-550b-a55b:free"
    assert result.message["content"] == "3"
    assert "reasoning_details" in result.message


@pytest.mark.asyncio
async def test_openrouter_raises_when_all_keys_fail() -> None:
    """If both primary and fallback OpenRouter targets fail, raise OpenRouterFailoverError."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code=503, json={"error": {"message": "Unavailable"}})

    settings = Settings(
        _env_file=None,
        OPENROUTER_API_KEY="primary-key",
        OPENROUTER_MODEL="model-1",
        OPENROUTER_FALLBACK_API_KEY="fallback-key",
        OPENROUTER_FALLBACK_MODEL="model-2",
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OpenRouterFailoverError):
            await call_openrouter_with_fallback(
                messages=[{"role": "user", "content": "ping"}],
                settings=settings,
                client=client,
            )
