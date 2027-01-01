"""Application configuration loaded from environment variables / .env file."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # --- LLM (any OpenAI-compatible API) ---
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_timeout: float = 90.0
    llm_temperature: float = 0.0
    llm_max_iterations: int = 5

    # --- Web search ---
    # Comma-delimited ddgs backends to use, tried in order. "yandex" works
    # reliably; DuckDuckGo/Startpage/Yahoo time out from this network.
    search_backends: str = "yandex"
    search_max_results: int = 5

    # --- isbnlib ---
    isbnlib_timeout: float = 10.0

    # --- Resilience: retry + circuit breaker (isbnlib and LLM) ---
    retry_max_attempts: int = 3  # total tries per call (1 initial + retries)
    retry_base_delay: float = 0.5  # seconds before the first retry
    retry_max_delay: float = 8.0  # cap for a single backoff delay
    cb_failure_threshold: int = 5  # consecutive failures before opening
    cb_recovery_timeout: float = 30.0  # seconds to wait before probing again
    cb_success_threshold: int = 2  # probe successes needed to close again

    # --- Response cache ---
    cache_ttl_seconds: int = 24 * 3600
    cache_max_size: int = 1024

    # --- Langfuse (LLM observability). Tracing is enabled only when both
    # public and secret keys are set; otherwise it stays a no-op. ---
    langfuse_host: str = "http://chuk:3000"
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()