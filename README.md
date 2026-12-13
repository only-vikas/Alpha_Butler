# Alpha_Butler

`alpha-butler-backend` is the standalone Python 3.11+ FastAPI and Uvicorn backend for Alpha Butler, backed by Prisma (`prisma-client-py`) on Neon PostgreSQL, OpenRouter via `httpx` with primary/fallback key routing, Server-Sent Events via `sse-starlette`, and Pydantic v2 validation; to run it locally, activate `.venv`, configure `.env` from `.env.example`, run `prisma db seed` if needed, and start `uvicorn app.main:app --reload` (with no frontend dependency yet).
