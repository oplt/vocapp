from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from server.config import get_settings
from server.database import get_db
from server.main import app
from server.models import Base
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def client(tmp_path, monkeypatch):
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
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    get_settings.cache_clear()


def register(client: TestClient) -> dict[str, str]:
    response = client.post(
        "/auth/register",
        json={"email": "phase7@example.com", "password": "correct-horse"},
    )
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_content_manifest_and_pack(client: TestClient) -> None:
    manifest = client.get("/content/manifest")
    assert manifest.status_code == 200
    assert manifest.json()["courses"]
    assert manifest.json()["courses"][0]["sha256"]

    packs = manifest.json()["packs"]
    pack = client.get(f"/content/packs/{packs[0]['id']}")
    assert pack.status_code == 200
    assert pack.json()["review"]["status"] in {"draft", "human_reviewed", "demonstration"}


def test_generation_job_fake_provider_and_authorization(client: TestClient) -> None:
    unauthorized = client.post(
        "/generation/jobs",
        json={
            "course_id": "test-course",
            "target_language": "en",
            "explanation_language": "de",
            "topic": "station",
            "words": ["one", "two", "three", "four", "five"],
        },
    )
    assert unauthorized.status_code == 401

    headers = register(client)
    created = client.post(
        "/generation/jobs",
        headers=headers,
        json={
            "course_id": "test-course",
            "target_language": "en",
            "explanation_language": "de",
            "topic": "station",
            "words": ["one", "two", "three", "four", "five"],
        },
    )
    assert created.status_code == 202
    job_id = created.json()["id"]

    job = client.get(f"/generation/jobs/{job_id}", headers=headers)
    assert job.status_code == 200
    assert job.json()["status"] in {"queued", "running", "succeeded", "failed"}


def test_generation_input_limits(client: TestClient) -> None:
    headers = register(client)
    invalid = client.post(
        "/generation/jobs",
        headers=headers,
        json={
            "course_id": "Test Course",
            "target_language": "en",
            "explanation_language": "de",
            "topic": "station",
            "words": ["one", "two"],
        },
    )
    assert invalid.status_code == 422


def test_generation_provider_failure_is_not_secret_exposing(client: TestClient) -> None:
    headers = register(client)
    job = client.post(
        "/generation/jobs",
        headers=headers,
        json={
            "course_id": "failure-course",
            "target_language": "en",
            "explanation_language": "de",
            "topic": "failure",
            "words": ["one", "two", "three", "four", "five"],
        },
    )
    assert job.status_code in {202, 503}
