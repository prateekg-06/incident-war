"""Smoke tests for application configuration."""

from src.config import Settings, get_settings


def test_default_settings_load_without_api_keys(monkeypatch, tmp_path):
    """Verify Settings loads clean defaults without requiring live API keys."""
    monkeypatch.chdir(tmp_path)
    for var in (
        "HINDSIGHT_BASE_URL",
        "HINDSIGHT_API_KEY",
        "GROQ_API_KEY",
        "GROQ_MODEL",
        "BAND_API_KEY",
        "BAND_AGENT_ID",
        "BAND_BASE_URL",
        "BAND_DRY_RUN",
        "SERVICE_BANK_ID",
        "PUBLIC_CORPUS_BANK_ID",
    ):
        monkeypatch.delenv(var, raising=False)

    get_settings.cache_clear()
    settings = Settings()

    assert settings.hindsight_base_url == "http://localhost:8888"
    assert settings.hindsight_api_key == ""
    assert settings.groq_model == "qwen/qwen3-32b"
    assert settings.band_dry_run is True
    assert settings.service_bank_id == "svc-payments-api"
    assert settings.public_corpus_bank_id == "k8s-public-postmortems"


def test_settings_override_from_env(monkeypatch):
    """Verify environment variables override defaults."""
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setenv("BAND_DRY_RUN", "false")
    monkeypatch.setenv("SERVICE_BANK_ID", "svc-checkout-api")

    settings = Settings()

    assert settings.groq_model == "openai/gpt-oss-120b"
    assert settings.band_dry_run is False
    assert settings.service_bank_id == "svc-checkout-api"
