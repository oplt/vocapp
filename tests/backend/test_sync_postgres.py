from __future__ import annotations

import json
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

import pytest
from server.config import get_settings
from server.generation import GenerationInputError, reserve_generation_capacity
from server.job_worker import claim_next_generation_job
from server.main import (
    EventRequest,
    download_events,
    insert_review_events,
    reserve_feed_positions,
)
from server.models import (
    Account,
    Base,
    GenerationJob,
    GenerationQueueCapacity,
    GenerationQuota,
    ReviewEvent,
)
from sqlalchemy import func, select, text
from sqlalchemy.orm import sessionmaker

POSTGRES_URL = os.environ.get("TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not POSTGRES_URL, reason="TEST_POSTGRES_URL is not configured")


@pytest.fixture
def postgres_sessions():
    assert POSTGRES_URL is not None
    from sqlalchemy import create_engine

    admin_engine = create_engine(POSTGRES_URL, pool_pre_ping=True)
    schema = f"sync_it_{uuid.uuid4().hex}"
    with admin_engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        POSTGRES_URL,
        connect_args={"options": f"-c search_path={schema}"},
        pool_size=5,
        max_overflow=5,
    )
    try:
        Base.metadata.create_all(engine)
        yield sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    finally:
        engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin_engine.dispose()


def create_account(sessions: sessionmaker[Any]) -> str:
    account_id = str(uuid.uuid4())
    with sessions.begin() as session:
        session.add(
            Account(
                id=account_id,
                email=f"{account_id}@example.test",
                password_hash="unused",
                created_at=datetime.now(UTC),
            )
        )
    return account_id


def event(event_id: str) -> EventRequest:
    return EventRequest(
        event_id=event_id,
        course_id="course",
        word_id="word",
        rating=4,
        occurred_at=datetime.now(UTC),
        device_id="postgres-integration-test",
    )


def test_delayed_transaction_cannot_hide_an_earlier_sequence_id(
    postgres_sessions,
) -> None:
    account_id = create_account(postgres_sessions)
    delayed = postgres_sessions()
    delayed_id = delayed.scalar(
        text("SELECT nextval(pg_get_serial_sequence('review_events', 'id'))")
    )
    first_committed_event_id = "committed-before-delayed"
    with postgres_sessions.begin() as first:
        result = insert_review_events(first, account_id, [event(first_committed_event_id)])
        assert result == {"accepted": [first_committed_event_id], "duplicates": []}

    with postgres_sessions() as reader:
        committed_first_id = reader.scalar(
            select(ReviewEvent.id).where(ReviewEvent.event_id == first_committed_event_id)
        )
    assert committed_first_id > delayed_id

    delayed_position = reserve_feed_positions(delayed, account_id, 1)
    delayed.add(
        ReviewEvent(
            id=delayed_id,
            account_id=account_id,
            feed_position=delayed_position,
            event_id="delayed-earlier-sequence",
            course_id="course",
            word_id="word",
            rating=5,
            occurred_at=datetime.now(UTC),
            device_id="postgres-integration-test",
            payload=None,
            received_at=datetime.now(UTC),
        )
    )
    delayed.commit()
    delayed.close()

    with postgres_sessions() as reader:
        account = reader.get(Account, account_id)
        assert account is not None
        first_page = download_events(cursor=0, limit=1, account=account, db=reader)
        second_page = download_events(
            cursor=first_page.next_cursor,
            limit=1,
            account=account,
            db=reader,
        )

    assert first_page.events[0].event_id == first_committed_event_id
    assert first_page.has_more
    assert second_page.events[0].event_id == "delayed-earlier-sequence"
    assert second_page.next_cursor > first_page.next_cursor


def test_concurrent_retries_are_idempotent(postgres_sessions) -> None:
    account_id = create_account(postgres_sessions)
    stable_event = event("concurrent-retry")
    ready = threading.Barrier(2)

    def upload() -> dict[str, list[str]]:
        with postgres_sessions.begin() as session:
            ready.wait(timeout=10)
            return insert_review_events(session, account_id, [stable_event])

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _index: upload(), range(2)))

    accepted = [event_id for result in results for event_id in result["accepted"]]
    duplicates = [event_id for result in results for event_id in result["duplicates"]]
    assert accepted == ["concurrent-retry"]
    assert duplicates == ["concurrent-retry"]

    with postgres_sessions() as session:
        count = session.scalar(
            select(func.count())
            .select_from(ReviewEvent)
            .where(ReviewEvent.account_id == account_id)
        )
    assert count == 1


def test_database_workers_claim_a_generation_job_only_once(postgres_sessions) -> None:
    account_id = create_account(postgres_sessions)
    job_id = str(uuid.uuid4())
    with postgres_sessions.begin() as session:
        session.add(
            GenerationJob(
                id=job_id,
                account_id=account_id,
                course_id="course",
                target_language="en",
                explanation_language="de",
                topic="station",
                words=json.dumps(["one", "two", "three", "four", "five"]),
                status="queued",
                attempt_count=0,
                max_attempts=2,
                cost_units=0,
                reserved_cost_units=2,
                created_at=datetime.now(UTC),
            )
        )
        session.add(
            GenerationQuota(
                account_id=account_id,
                spent_cost_units=0,
                reserved_cost_units=2,
                updated_at=datetime.now(UTC),
            )
        )
        session.add(GenerationQueueCapacity(id=1, active_jobs=1))

    ready = threading.Barrier(2)

    def claim(worker_id: str) -> str | None:
        ready.wait(timeout=10)
        return claim_next_generation_job(
            postgres_sessions,
            worker_id,
            lease_seconds=60,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        claimed_ids = list(executor.map(claim, ["worker-one", "worker-two"]))

    assert claimed_ids.count(job_id) == 1
    assert claimed_ids.count(None) == 1
    with postgres_sessions() as session:
        job = session.get(GenerationJob, job_id)
        assert job is not None
        assert job.status == "running"
        assert job.attempt_count == 1
        assert job.cost_units == 1
        assert job.reserved_cost_units == 1


def test_concurrent_generation_requests_reserve_account_quota_atomically(
    postgres_sessions,
    monkeypatch,
    request,
) -> None:
    account_id = create_account(postgres_sessions)
    monkeypatch.setenv("GENERATION_MINUTE_QUOTA", "1")
    monkeypatch.setenv("GENERATION_HOURLY_QUOTA", "10")
    monkeypatch.setenv("GENERATION_MAX_COST_UNITS", "10")
    monkeypatch.setenv("GENERATION_QUEUE_LIMIT", "10")
    request.addfinalizer(get_settings.cache_clear)
    get_settings.cache_clear()
    ready = threading.Barrier(2)

    def reserve(_index: int) -> str:
        with postgres_sessions() as session:
            job = GenerationJob(
                id=str(uuid.uuid4()),
                account_id=account_id,
                course_id="course",
                target_language="en",
                explanation_language="de",
                topic="station",
                words="{}",
                status="queued",
                attempt_count=0,
                max_attempts=2,
                cost_units=0,
                reserved_cost_units=0,
                created_at=datetime.now(UTC),
            )
            ready.wait(timeout=10)
            try:
                reserve_generation_capacity(session, job)
                session.add(job)
                session.commit()
            except GenerationInputError:
                session.rollback()
                return "rejected"
            return "accepted"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(reserve, range(2)))
    get_settings.cache_clear()
    assert outcomes.count("accepted") == 1
    assert outcomes.count("rejected") == 1
    with postgres_sessions() as session:
        quota = session.get(GenerationQuota, account_id)
        assert quota is not None
        assert quota.reserved_cost_units == 2
        assert (
            session.scalar(
                select(func.count())
                .select_from(GenerationJob)
                .where(GenerationJob.account_id == account_id)
            )
            == 1
        )
