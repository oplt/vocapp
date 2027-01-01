from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from server.database import get_db
from server.main import app
from server.models import Base
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def client(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'test.db'}",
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


def register(client: TestClient, email: str) -> str:
    response = client.post(
        "/auth/register",
        json={"email": email, "password": "correct-horse"},
    )
    assert response.status_code == 201
    return response.json()["access_token"]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def event(event_id: str | None = None) -> dict[str, object]:
    return {
        "event_id": event_id or str(uuid.uuid4()),
        "course_id": "course",
        "word_id": "word",
        "rating": 4,
        "occurred_at": "2027-01-01T12:00:00Z",
        "device_id": "device-a",
    }


def test_register_login_and_upload_deduplicates(client: TestClient) -> None:
    token = register(client, "learner@example.com")
    stable_event = event("stable-event")

    uploaded = client.post("/sync/events", headers=auth(token), json={"events": [stable_event]})
    repeated = client.post("/sync/events", headers=auth(token), json={"events": [stable_event]})

    assert uploaded.status_code == 200
    assert repeated.json()["duplicates"] == ["stable-event"]
    downloaded = client.get("/sync/events", headers=auth(token))
    assert downloaded.status_code == 200
    assert len(downloaded.json()["events"]) == 1


def test_account_data_isolated_and_deletion(client: TestClient) -> None:
    token_a = register(client, "a@example.com")
    token_b = register(client, "b@example.com")
    client.post("/sync/events", headers=auth(token_a), json={"events": [event()]})

    page = client.get("/sync/events", headers=auth(token_b))
    assert page.status_code == 200
    assert page.json()["events"] == []

    deleted = client.delete("/account", headers=auth(token_a))
    assert deleted.status_code == 204
    assert client.get("/sync/events", headers=auth(token_a)).status_code == 401


def test_pagination_and_export(client: TestClient) -> None:
    token = register(client, "pagination@example.com")
    events = [event() for _ in range(3)]
    client.post("/sync/events", headers=auth(token), json={"events": events})

    first = client.get("/sync/events?limit=1", headers=auth(token)).json()
    second = client.get(
        f"/sync/events?limit=1&cursor={first['next_cursor']}", headers=auth(token)
    ).json()
    assert first["has_more"] is True
    assert second["has_more"] is True

    exported = client.get("/account/export", headers=auth(token))
    assert exported.status_code == 200
    assert len(exported.json()["review_events"]) == 3
