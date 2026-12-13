"""Application configuration loaded from environment variables via python-dotenv and Pydantic v2.

All secrets (database URLs, OpenRouter keys) are read exclusively from environment
variables or a local `.env` file and are never hardcoded in source code.
"""

from functools import lru_cache
from typing import Literal

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

load_dotenv()


class Settings(BaseSettings):
    """Typed application settings validated by Pydantic v2."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_ENV: Literal["development", "staging", "production", "test"] = "development"

    # Neon PostgreSQL connection strings (pooled for runtime, direct for Prisma migrations)
    DATABASE_URL: str = ""
    DIRECT_URL: str = ""
    NEON_BRANCH_ID: str = ""

    # OpenRouter primary and fallback credentials/models
    OPENROUTER_API_KEY: str = ""
    OPENROUTER_MODEL: str = "nvidia/nemotron-3.5-super-vl:free"
    OPENROUTER_FALLBACK_API_KEY: str = ""
    OPENROUTER_FALLBACK_MODEL: str = "nvidia/nemotron-3-ultra-550b-a55b:free"
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    OPENROUTER_REASONING_ENABLED: bool = True
    OPENROUTER_USE_JSON_MODE: bool = False
    OPENROUTER_TIMEOUT_SECONDS: float = Field(default=15.0, gt=0.0)
    AI_CONFIDENCE_THRESHOLD: float = Field(default=0.75, ge=0.0, le=1.0)

    # Comma-separated CORS origins
    ALLOWED_ORIGINS: str = "http://localhost:5173"

    @property
    def allowed_origins_list(self) -> list[str]:
        """Parse comma-separated ALLOWED_ORIGINS into a clean list of origin strings."""
        return [origin.strip() for origin in self.ALLOWED_ORIGINS.split(",") if origin.strip()]

    @property
    def openrouter_targets(self) -> list[tuple[str, str]]:
        """Return ordered (api_key, model) pairs for primary -> fallback OpenRouter routing."""
        targets: list[tuple[str, str]] = []
        if self.OPENROUTER_API_KEY and self.OPENROUTER_MODEL:
            targets.append((self.OPENROUTER_API_KEY, self.OPENROUTER_MODEL))
        if self.OPENROUTER_FALLBACK_API_KEY and self.OPENROUTER_FALLBACK_MODEL:
            targets.append((self.OPENROUTER_FALLBACK_API_KEY, self.OPENROUTER_FALLBACK_MODEL))
        return targets


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application Settings instance."""
    return Settings()
