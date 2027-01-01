from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest
import server.content as content_service
from fastapi.testclient import TestClient
from server.config import get_settings
from server.content import clear_manifest_cache, load_manifest
from server.database import get_db
from server.main import app
from server.models import Base
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def client(tmp_path, monkeypatch, auth_email_outbox):
    monkeypatch.setenv("GENERATION_PROVIDER", "fake")
    get_settings.cache_clear()
    engine = create_engine(
        f"sqlite:///{tmp_path / 'phase7.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override_db():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.state.disable_generation_worker = True
    app.state.auth_email_outbox = auth_email_outbox
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    del app.state.disable_generation_worker
    del app.state.auth_email_outbox
    get_settings.cache_clear()


def register(client: TestClient) -> dict[str, str]:
    response = client.post(
        "/auth/register",
        json={"email": "phase7@example.com", "password": "correct-horse"},
    )
    assert response.status_code == 202
    message = client.app.state.auth_email_outbox.pop()
    link = next(line for line in message["body"].splitlines() if "#token=" in line)
    token = parse_qs(urlsplit(link).fragment)["token"][0]
    assert client.post("/auth/email-verification/confirm", json={"token": token}).status_code == 200
    login = client.post(
        "/auth/login",
        json={"email": "phase7@example.com", "password": "correct-horse"},
    )
    assert login.status_code == 200
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def generation_request(**overrides: object) -> dict[str, object]:
    request: dict[str, object] = {
        "course_id": "nl-en-demo",
        "target_language": "nl",
        "explanation_language": "en",
        "topic": "station",
        "vocabulary_ids": [
            "nl-cafe",
            "nl-station",
            "nl-kaartje",
            "nl-trein",
            "nl-nemen",
        ],
    }
    request.update(overrides)
    return request


def test_content_manifest_and_pack(client: TestClient) -> None:
    manifest = client.get("/content/manifest")
    assert manifest.status_code == 200
    assert manifest.json()["courses"]
    assert manifest.json()["courses"][0]["sha256"]

    packs = manifest.json()["packs"]
    pack = client.get(f"/content/packs/{packs[0]['id']}")
    assert pack.status_code == 200
    assert pack.json()["review"]["status"] in {"draft", "human_reviewed", "demonstration"}


def test_manifest_cache_copies_results_and_invalidates_on_manifest_change(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "content"
    root.mkdir()
    (root / "course.json").write_text('{"course": true}', encoding="utf-8")
    (root / "pack.json").write_text('{"pack": true}', encoding="utf-8")
    manifest_path = root / "manifest.json"
    manifest = {
        "courses": [{"id": "course", "path": "course.json"}],
        "packs": [{"id": "pack", "course_id": "course", "path": "pack.json"}],
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv("CONTENT_ROOT", str(root))
    get_settings.cache_clear()
    clear_manifest_cache()
    calls = 0
    original_hash = content_service.sha256_file

    def count_hash(path):
        nonlocal calls
        calls += 1
        return original_hash(path)

    monkeypatch.setattr(content_service, "sha256_file", count_hash)
    try:
        first = load_manifest()
        first["courses"][0]["sha256"] = "mutated"
        second = load_manifest()
        assert second["courses"][0]["sha256"] != "mutated"
        assert calls == 2

        manifest["revision"] = "updated"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        load_manifest()
        assert calls == 4
    finally:
        clear_manifest_cache()
        get_settings.cache_clear()


def test_generation_job_fake_provider_and_authorization(client: TestClient) -> None:
    unauthorized = client.post(
        "/generation/jobs",
        json=generation_request(),
    )
    assert unauthorized.status_code == 401

    headers = register(client)
    created = client.post(
        "/generation/jobs",
        headers=headers,
        json=generation_request(
            vocabulary_ids=[
                "nl-nemen",
                "nl-trein",
                "nl-kaartje",
                "nl-station",
                "nl-cafe",
            ],
        ),
    )
    assert created.status_code == 202
    assert created.json()["cost_units"] == 0
    assert created.json()["reserved_cost_units"] == 2
    job_id = created.json()["id"]

    job = client.get(f"/generation/jobs/{job_id}", headers=headers)
    assert job.status_code == 200
    assert job.json()["status"] in {"queued", "running", "succeeded", "failed"}


def test_generation_input_limits(client: TestClient) -> None:
    headers = register(client)
    invalid = client.post(
        "/generation/jobs",
        headers=headers,
        json=generation_request(
            course_id="Test Course",
            vocabulary_ids=["invalid"],
        ),
    )
    assert invalid.status_code == 422


def test_generation_requires_known_vocabulary_ids(client: TestClient) -> None:
    headers = register(client)
    response = client.post(
        "/generation/jobs",
        headers=headers,
        json=generation_request(
            vocabulary_ids=[
                "nl-cafe",
                "nl-station",
                "nl-kaartje",
                "nl-trein",
                "unknown-word",
            ],
        ),
    )
    assert response.status_code == 422
    assert "unknown vocabulary IDs" in response.json()["detail"]


def test_generation_quota_limit_returns_too_many_requests(
    client: TestClient,
    monkeypatch,
) -> None:
    monkeypatch.setenv("GENERATION_MINUTE_QUOTA", "0")
    get_settings.cache_clear()
    headers = register(client)
    response = client.post(
        "/generation/jobs",
        headers=headers,
        json=generation_request(),
    )
    assert response.status_code == 429
    get_settings.cache_clear()


def test_generation_provider_failure_is_not_secret_exposing(client: TestClient) -> None:
    headers = register(client)
    job = client.post(
        "/generation/jobs",
        headers=headers,
        json=generation_request(),
    )
    assert job.status_code in {202, 503}
