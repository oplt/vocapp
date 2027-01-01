import pytest
from fastapi.testclient import TestClient
from server.config import get_settings
from server.main import _client_ip, app
from starlette.requests import Request


def test_health_endpoint() -> None:
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_production_startup_requires_secure_email_configuration(monkeypatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://user:pass@localhost/vocab")
    monkeypatch.setenv("JWT_SECRET", "production-secret-that-is-long-enough-for-startup")
    monkeypatch.setenv("CORS_ORIGINS", '["https://app.example"]')
    monkeypatch.delenv("SMTP_HOST", raising=False)
    monkeypatch.delenv("SMTP_FROM_EMAIL", raising=False)
    get_settings.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="SMTP_HOST and SMTP_FROM_EMAIL"):
            with TestClient(app):
                pass
    finally:
        get_settings.cache_clear()


def test_client_ip_uses_forwarded_address_only_from_trusted_proxy(monkeypatch) -> None:
    monkeypatch.setenv("AUTH_TRUSTED_PROXY_CIDRS", '["10.0.0.0/8"]')
    get_settings.cache_clear()
    try:
        trusted_proxy_request = Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/",
                "headers": [(b"x-forwarded-for", b"203.0.113.9, 10.0.0.4")],
                "client": ("10.0.0.5", 1234),
            }
        )
        untrusted_client_request = Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/",
                "headers": [(b"x-forwarded-for", b"203.0.113.9")],
                "client": ("198.51.100.7", 1234),
            }
        )

        assert _client_ip(trusted_proxy_request) == "203.0.113.9"
        assert _client_ip(untrusted_client_request) == "198.51.100.7"
    finally:
        get_settings.cache_clear()
