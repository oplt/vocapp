from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./vocab-backend.db"
    jwt_secret: str = "development-only-change-me-with-32-chars"
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 60
    sync_page_size: int = 100
    content_root: str = "../app/assets/content"
    generation_provider: str | None = None
    groq_api_key: str | None = None
    groq_model: str = "llama-3.3-70b-versatile"
    generation_timeout_seconds: float = 60.0
    generation_max_attempts: int = 2
    generation_hourly_quota: int = 10
    generation_minute_quota: int = 3
    generation_max_cost_units: int = 100
    app_env: str = "development"
    cors_origins: list[str] = ["http://localhost:8000"]


@lru_cache
def get_settings() -> Settings:
    return Settings()
