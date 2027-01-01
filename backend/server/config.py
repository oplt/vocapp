from functools import lru_cache

from pydantic import EmailStr, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./vocab-backend.db"
    jwt_secret: str = "development-only-change-me-with-32-chars"
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 60
    auth_email_token_minutes: int = Field(default=30, ge=1, le=1440)
    auth_rate_limit_window_seconds: int = Field(default=900, ge=1)
    auth_login_rate_limit: int = Field(default=10, ge=1)
    auth_register_rate_limit: int = Field(default=5, ge=1)
    auth_reset_rate_limit: int = Field(default=3, ge=1)
    auth_verify_rate_limit: int = Field(default=3, ge=1)
    auth_trusted_proxy_cidrs: list[str] = []
    auth_public_url: str = "http://localhost:8000"
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from_email: EmailStr | None = None
    smtp_starttls: bool = True
    sync_page_size: int = 100
    content_root: str = "../app/assets/content"
    generation_provider: str | None = None
    groq_api_key: str | None = None
    groq_model: str = "llama-3.3-70b-versatile"
    generation_timeout_seconds: float = 60.0
    generation_max_attempts: int = Field(default=2, ge=1)
    generation_hourly_quota: int = Field(default=10, ge=0)
    generation_minute_quota: int = Field(default=3, ge=0)
    generation_max_cost_units: int = Field(default=100, ge=0)
    generation_queue_limit: int = Field(default=100, ge=1)
    generation_max_output_tokens: int = Field(default=4096, ge=1)
    app_env: str = "development"
    cors_origins: list[str] = ["http://localhost:8000"]


@lru_cache
def get_settings() -> Settings:
    return Settings()
