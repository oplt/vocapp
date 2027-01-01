from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from server.auth import create_access_token
from server.database import get_db
from server.main import app
from server.models import (
    Account,
    AuthEmailToken,
    Base,
    GenerationJob,
    GenerationQueueCapacity,
    GenerationQuota,
    ReviewEvent,
)
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def client(tmp_path, auth_email_outbox):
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
    app.state.auth_email_outbox = auth_email_outbox
    app.state.test_session_factory = session_factory
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    del app.state.auth_email_outbox
    del app.state.test_session_factory


def register(client: TestClient, email: str) -> str:
    response = client.post(
        "/auth/register",
        json={"email": email, "password": "correct-horse"},
    )
    assert response.status_code == 202
    message = client.app.state.auth_email_outbox.pop()
    link = next(line for line in message["body"].splitlines() if "#token=" in line)
    token = parse_qs(urlsplit(link).fragment)["token"][0]
    verified = client.post("/auth/email-verification/confirm", json={"token": token})
    assert verified.status_code == 200
    logged_in = client.post(
        "/auth/login",
        json={"email": email, "password": "correct-horse"},
    )
    assert logged_in.status_code == 200
    return logged_in.json()["access_token"]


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


def test_batch_upload_deduplicates_within_batch_and_uses_cursor_index(
    client: TestClient,
) -> None:
    token = register(client, "batch-sync@example.com")
    repeated = event("repeated-event")
    unique = event("unique-event")
    uploaded = client.post(
        "/sync/events",
        headers=auth(token),
        json={"events": [repeated, repeated, unique]},
    )

    assert uploaded.status_code == 200
    assert uploaded.json() == {
        "accepted": ["repeated-event", "unique-event"],
        "duplicates": ["repeated-event"],
    }
    assert len(client.get("/sync/events", headers=auth(token)).json()["events"]) == 2

    with client.app.state.test_session_factory() as db:
        plan = db.execute(
            text(
                """
                EXPLAIN QUERY PLAN
                SELECT event_id FROM review_events
                WHERE account_id=:account_id AND feed_position > 0
                ORDER BY feed_position LIMIT 20
                """
            ),
            {"account_id": "account-not-used"},
        ).all()
    assert any("account_id=? AND feed_position>?" in row[-1] for row in plan)


def test_account_data_isolated_and_deletion(client: TestClient) -> None:
    token_a = register(client, "a@example.com")
    token_b = register(client, "b@example.com")
    client.post("/sync/events", headers=auth(token_a), json={"events": [event()]})

    with client.app.state.test_session_factory() as db:
        account = db.scalar(select(Account).where(Account.email == "a@example.com"))
        assert account is not None
        deleted_account_id = account.id
        db.add(GenerationQueueCapacity(id=1, active_jobs=1))
        db.add(
            GenerationQuota(
                account_id=account.id,
                spent_cost_units=0,
                reserved_cost_units=1,
                updated_at=datetime.now(UTC),
            )
        )
        db.add(
            GenerationJob(
                id=str(uuid.uuid4()),
                account_id=account.id,
                course_id="course",
                target_language="en",
                explanation_language="en",
                topic="test",
                words="{}",
                status="queued",
                attempt_count=0,
                max_attempts=1,
                cost_units=0,
                reserved_cost_units=1,
                created_at=datetime.now(UTC),
            )
        )
        db.commit()

    page = client.get("/sync/events", headers=auth(token_b))
    assert page.status_code == 200
    assert page.json()["events"] == []

    deleted = client.delete("/account", headers=auth(token_a))
    assert deleted.status_code == 204
    assert client.get("/sync/events", headers=auth(token_a)).status_code == 401
    with client.app.state.test_session_factory() as db:
        assert db.scalar(select(func.count()).select_from(ReviewEvent)) == 0
        assert db.scalar(select(func.count()).select_from(GenerationJob)) == 0
        assert db.scalar(select(func.count()).select_from(GenerationQuota)) == 0
        assert (
            db.scalar(
                select(func.count())
                .select_from(AuthEmailToken)
                .where(AuthEmailToken.account_id == deleted_account_id)
            )
            == 0
        )
        capacity = db.get(GenerationQueueCapacity, 1)
        assert capacity is not None and capacity.active_jobs == 0
    replacement_token = register(client, "a@example.com")
    assert client.get("/sync/events", headers=auth(replacement_token)).json()["events"] == []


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


def test_registration_verification_password_reset_and_token_revocation(
    client: TestClient,
    auth_email_outbox: list[dict[str, str]],
) -> None:
    registered = client.post(
        "/auth/register",
        json={"email": "recover@example.com", "password": "old-password"},
    )
    assert registered.status_code == 202
    assert "access_token" not in registered.json()
    with client.app.state.test_session_factory() as db:
        account = db.scalar(select(Account).where(Account.email == "recover@example.com"))
        assert account is not None
        unverified_token = create_access_token(account.id, account.auth_version)
    assert client.get("/account/export", headers=auth(unverified_token)).status_code == 401
    assert (
        client.post(
            "/auth/login",
            json={"email": "recover@example.com", "password": "old-password"},
        ).status_code
        == 401
    )

    verification_link = next(
        line for line in auth_email_outbox[-1]["body"].splitlines() if "#token=" in line
    )
    verification_token = parse_qs(urlsplit(verification_link).fragment)["token"][0]
    verification_page = client.get("/auth/verify-email#ignored")
    assert verification_page.status_code == 200
    assert "no-store" in verification_page.headers["cache-control"]
    with client.app.state.test_session_factory() as db:
        token_row = db.scalar(
            select(AuthEmailToken).where(AuthEmailToken.purpose == "verify_email")
        )
        assert token_row is not None
        token_row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        db.commit()
    expired = client.post(
        "/auth/email-verification/confirm",
        json={"token": verification_token},
    )
    assert expired.status_code == 400
    resent = client.post(
        "/auth/email-verification/request",
        json={"email": "recover@example.com"},
    )
    assert resent.status_code == 202
    verification_link = next(
        line for line in auth_email_outbox[-1]["body"].splitlines() if "#token=" in line
    )
    verification_token = parse_qs(urlsplit(verification_link).fragment)["token"][0]
    verified = client.post(
        "/auth/email-verification/confirm",
        json={"token": verification_token},
    )
    assert verified.status_code == 200
    assert (
        client.post(
            "/auth/email-verification/confirm",
            json={"token": verification_token},
        ).status_code
        == 400
    )

    old_token = client.post(
        "/auth/login",
        json={"email": "recover@example.com", "password": "old-password"},
    ).json()["access_token"]
    reset_requested = client.post(
        "/auth/password-reset/request",
        json={"email": "recover@example.com"},
    )
    assert reset_requested.status_code == 202
    reset_link = next(
        line for line in auth_email_outbox[-1]["body"].splitlines() if "#token=" in line
    )
    reset_token = parse_qs(urlsplit(reset_link).fragment)["token"][0]
    reset = client.post(
        "/auth/password-reset/confirm",
        json={"token": reset_token, "password": "new-password"},
    )
    assert reset.status_code == 200
    assert client.get("/account/export", headers=auth(old_token)).status_code == 401
    assert (
        client.post(
            "/auth/login",
            json={"email": "recover@example.com", "password": "old-password"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/auth/login",
            json={"email": "recover@example.com", "password": "new-password"},
        ).status_code
        == 200
    )


def test_authentication_requests_are_rate_limited(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from server.config import get_settings

    monkeypatch.setenv("AUTH_RESET_RATE_LIMIT", "1")
    get_settings.cache_clear()
    payload = {"email": "unknown@example.com"}

    first = client.post("/auth/password-reset/request", json=payload)
    second = client.post("/auth/password-reset/request", json=payload)

    assert first.status_code == 202
    assert second.status_code == 429
    assert int(second.headers["retry-after"]) > 0
    get_settings.cache_clear()
