"""Application configuration loaded from environment variables and .env."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed runtime settings for Hindsight, Groq, and Band AI."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Hindsight
    hindsight_base_url: str = "http://localhost:8888"
    hindsight_api_key: str = ""

    # Groq
    groq_api_key: str = ""
    groq_model: str = "qwen/qwen3-32b"

    # Band AI
    band_api_key: str = ""
    band_agent_id: str = ""
    band_base_url: str = "https://app.band.ai/api"
    band_dry_run: bool = True

    # Memory Banks
    service_bank_id: str = "svc-payments-api"
    public_corpus_bank_id: str = "k8s-public-postmortems"


@lru_cache
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()
