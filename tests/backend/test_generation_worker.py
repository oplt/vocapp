from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
import server.job_worker as worker_module
from server.config import get_settings
from server.generation import (
    GenerationInputError,
    GenerationOutput,
    ProviderUsage,
    fake_lesson,
    generate_payload,
    reserve_generation_capacity,
    validate_generated_pack,
)
from server.job_worker import (
    DatabaseGenerationWorker,
    cancel_generation_job,
    claim_next_generation_job,
)
from server.models import (
    Account,
    Base,
    GenerationJob,
    GenerationQueueCapacity,
    GenerationQuota,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def sessions(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'generation.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    yield session_factory
    engine.dispose()


def create_queued_job(sessions, *, max_attempts: int = 2) -> tuple[str, str]:
    account_id = "account-id"
    job_id = "job-id"
    course = {
        "schema_version": "1.0",
        "id": "test-course",
        "title": "Test course",
        "target_language": "nl",
        "explanation_language": "en",
        "content_version": "1.0.0",
        "source": {"name": "Test", "license": "CC0-1.0"},
        "demonstration": False,
        "vocabulary_file": "vocabulary.json",
    }
    entries = [
        {
            "id": f"test-word-{index}",
            "source_order": index - 1,
            "word": f"woord{index}",
            "language": "nl",
            "translations": {"en": f"word{index}"},
        }
        for index in range(1, 6)
    ]
    context = {
        "course": course,
        "vocabulary": {
            "schema_version": "1.0",
            "language": "nl",
            "entries": entries,
        },
        "selected_ids": [entry["id"] for entry in entries],
    }
    with sessions.begin() as db:
        db.add(
            Account(
                id=account_id,
                email="worker@example.test",
                password_hash="unused",
                created_at=datetime.now(UTC),
            )
        )
        db.add(
            GenerationJob(
                id=job_id,
                account_id=account_id,
                course_id="test-course",
                target_language="nl",
                explanation_language="en",
                topic="station",
                words=json.dumps(context, ensure_ascii=False),
                status="queued",
                attempt_count=0,
                max_attempts=max_attempts,
                cost_units=0,
                reserved_cost_units=max_attempts,
                created_at=datetime.now(UTC),
            )
        )
        db.add(
            GenerationQuota(
                account_id=account_id,
                spent_cost_units=0,
                reserved_cost_units=max_attempts,
                updated_at=datetime.now(UTC),
            )
        )
        db.add(GenerationQueueCapacity(id=1, active_jobs=1))
    return account_id, job_id


def load_job(sessions, job_id: str) -> GenerationJob:
    with sessions() as db:
        job = db.scalar(select(GenerationJob).where(GenerationJob.id == job_id))
        assert job is not None
        return job


def test_worker_retries_failures_and_persists_success(sessions) -> None:
    _, job_id = create_queued_job(sessions)
    attempts = 0

    def flaky_provider(job: GenerationJob) -> dict[str, Any] | GenerationOutput:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("temporary provider failure")
        return GenerationOutput(
            fake_lesson(job),
            ProviderUsage(prompt_tokens=11, completion_tokens=17, total_tokens=28),
        )

    worker = DatabaseGenerationWorker(
        sessions,
        provider=flaky_provider,
        worker_id="worker-one",
        lease_seconds=60,
        retry_base_seconds=0,
    )

    assert worker.run_once()
    retried = load_job(sessions, job_id)
    assert retried.status == "queued"
    assert retried.attempt_count == 1
    assert retried.cost_units == 1
    assert retried.reserved_cost_units == 1
    assert "temporary provider failure" in retried.error
    assert retried.worker_id is None
    assert retried.lease_expires_at is None

    assert worker.run_once()
    succeeded = load_job(sessions, job_id)
    assert succeeded.status == "succeeded"
    assert succeeded.attempt_count == 2
    assert succeeded.cost_units == 2
    assert succeeded.reserved_cost_units == 0
    assert succeeded.result_json is not None
    assert succeeded.provider_prompt_tokens == 11
    assert succeeded.provider_completion_tokens == 17
    assert succeeded.provider_total_tokens == 28
    assert succeeded.finished_at is not None
    with sessions() as db:
        quota = db.get(GenerationQuota, "account-id")
        assert quota is not None
        assert quota.spent_cost_units == 2
        assert quota.reserved_cost_units == 0
        queue = db.get(GenerationQueueCapacity, 1)
        assert queue is not None
        assert queue.active_jobs == 0


def test_cancel_during_provider_call_cannot_be_overwritten(sessions) -> None:
    account_id, job_id = create_queued_job(sessions)

    def cancel_while_generating(job: GenerationJob) -> GenerationOutput:
        with sessions() as db:
            cancelled = cancel_generation_job(db, job_id=job.id, account_id=account_id)
        assert cancelled is not None
        assert cancelled.status == "cancelled"
        return GenerationOutput(
            fake_lesson(job),
            ProviderUsage(prompt_tokens=3, completion_tokens=5, total_tokens=8),
        )

    worker = DatabaseGenerationWorker(
        sessions,
        provider=cancel_while_generating,
        worker_id="worker-one",
        lease_seconds=60,
    )

    assert worker.run_once()
    cancelled = load_job(sessions, job_id)
    assert cancelled.status == "cancelled"
    assert cancelled.result_json is None
    assert cancelled.cost_units == 1
    assert cancelled.reserved_cost_units == 0
    assert cancelled.provider_total_tokens == 8
    assert cancelled.worker_id is None
    assert cancelled.lease_expires_at is None
    with sessions() as db:
        quota = db.get(GenerationQuota, account_id)
        assert quota is not None
        assert quota.spent_cost_units == 1
        assert quota.reserved_cost_units == 0
        assert db.get(GenerationQueueCapacity, 1).active_jobs == 0


def test_failed_validation_records_provider_usage_and_attempt_cost(sessions) -> None:
    _, job_id = create_queued_job(sessions)
    worker = DatabaseGenerationWorker(
        sessions,
        provider=lambda _job: GenerationOutput(
            {"invalid": True},
            ProviderUsage(prompt_tokens=7, completion_tokens=2, total_tokens=9),
        ),
        worker_id="worker-one",
        lease_seconds=60,
    )

    assert worker.run_once()
    failed_attempt = load_job(sessions, job_id)
    assert failed_attempt.status == "failed"
    assert failed_attempt.cost_units == 1
    assert failed_attempt.reserved_cost_units == 0
    assert failed_attempt.provider_total_tokens == 9


def test_worker_does_not_retry_permanent_provider_failures(sessions) -> None:
    _, job_id = create_queued_job(sessions)
    response = httpx.Response(400, request=httpx.Request("POST", "https://provider.test"))
    permanent_error = httpx.HTTPStatusError(
        "invalid provider request",
        request=response.request,
        response=response,
    )
    worker = DatabaseGenerationWorker(
        sessions,
        provider=lambda _job: (_ for _ in ()).throw(permanent_error),
        worker_id="worker-one",
        lease_seconds=60,
    )

    assert worker.run_once()
    failed = load_job(sessions, job_id)
    assert failed.status == "failed"
    assert failed.attempt_count == 1
    assert failed.reserved_cost_units == 0


def test_worker_schedules_retryable_failures_with_backoff(sessions) -> None:
    _, job_id = create_queued_job(sessions)
    worker = DatabaseGenerationWorker(
        sessions,
        provider=lambda _job: (_ for _ in ()).throw(httpx.ConnectError("temporary")),
        worker_id="worker-one",
        lease_seconds=60,
        retry_base_seconds=30,
    )

    assert worker.run_once()
    queued = load_job(sessions, job_id)
    assert queued.status == "queued"
    assert queued.next_attempt_at is not None
    next_attempt_at = queued.next_attempt_at
    assert next_attempt_at.tzinfo is None or next_attempt_at.tzinfo == UTC
    assert next_attempt_at.replace(tzinfo=UTC) > datetime.now(UTC)
    assert not worker.run_once()


def test_worker_reuses_and_closes_provider_http_client(sessions, monkeypatch) -> None:
    _, job_id = create_queued_job(sessions)
    attempts = 0
    client_instances: list[httpx.Client] = []

    def provider(job: GenerationJob, *, http_client: httpx.Client) -> dict[str, Any]:
        nonlocal attempts
        client_instances.append(http_client)
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("temporary")
        return fake_lesson(job)

    monkeypatch.setattr(worker_module, "generate_payload", provider)
    worker = DatabaseGenerationWorker(
        sessions,
        provider=provider,
        worker_id="worker-one",
        retry_base_seconds=0,
    )

    assert worker.run_once()
    assert worker.run_once()
    worker.stop()

    assert load_job(sessions, job_id).status == "succeeded"
    assert len(client_instances) == 2
    assert client_instances[0] is client_instances[1]
    assert client_instances[0].is_closed


def test_queue_limit_and_reservation_rollback_are_atomic(sessions, monkeypatch, request) -> None:
    account_id, _ = create_queued_job(sessions)
    monkeypatch.setenv("GENERATION_QUEUE_LIMIT", "1")
    monkeypatch.setenv("GENERATION_MAX_COST_UNITS", "10")
    request.addfinalizer(get_settings.cache_clear)
    get_settings.cache_clear()

    second_job = GenerationJob(
        id="job-two",
        account_id=account_id,
        course_id="test-course",
        target_language="nl",
        explanation_language="en",
        topic="station",
        words="{}",
        status="queued",
        attempt_count=0,
        max_attempts=2,
        cost_units=0,
        reserved_cost_units=0,
        created_at=datetime.now(UTC),
    )
    with sessions() as db:
        with pytest.raises(GenerationInputError, match="queue capacity"):
            reserve_generation_capacity(db, second_job)
        db.rollback()

    with sessions() as db:
        quota = db.get(GenerationQuota, account_id)
        queue = db.get(GenerationQueueCapacity, 1)
        assert quota is not None and quota.reserved_cost_units == 2
        assert queue is not None and queue.active_jobs == 1
        cancelled = cancel_generation_job(
            db,
            job_id="job-id",
            account_id=account_id,
        )
        assert cancelled is not None and cancelled.status == "cancelled"
        quota = db.get(GenerationQuota, account_id)
        queue = db.get(GenerationQueueCapacity, 1)
        if queue is not None:
            db.refresh(queue)
        assert quota is not None and quota.reserved_cost_units == 0
        assert queue is not None and queue.active_jobs == 0

    with sessions.begin() as db:
        reserve_generation_capacity(db, second_job)
        db.add(second_job)
    assert load_job(sessions, "job-two").reserved_cost_units == 2


def test_generated_pack_must_match_schema_and_selected_content(sessions) -> None:
    _, job_id = create_queued_job(sessions)
    job = load_job(sessions, job_id)
    valid_pack = fake_lesson(job)
    validate_generated_pack(valid_pack, job)

    invalid_schema = deepcopy(valid_pack)
    del invalid_schema["generation"]
    with pytest.raises(ValueError, match="content contract"):
        validate_generated_pack(invalid_schema, job)

    wrong_vocabulary = deepcopy(valid_pack)
    wrong_vocabulary["target_words"][0]["vocabulary_id"] = "test-word-99"
    with pytest.raises(ValueError, match="unknown vocabulary_id"):
        validate_generated_pack(wrong_vocabulary, job)

    wrong_course = deepcopy(valid_pack)
    wrong_course["course_id"] = "other-course"
    with pytest.raises(ValueError, match="course_id"):
        validate_generated_pack(wrong_course, job)

    wrong_language = deepcopy(valid_pack)
    wrong_language["target_language"] = "de"
    with pytest.raises(ValueError, match="incompatible language metadata"):
        validate_generated_pack(wrong_language, job)

    wrong_surface_form = deepcopy(valid_pack)
    wrong_surface_form["target_words"][0]["surface_form"] = "not the assigned word"
    with pytest.raises(ValueError, match="surface form"):
        validate_generated_pack(wrong_surface_form, job)

    omitted_paragraph_word = deepcopy(valid_pack)
    omitted_paragraph_word["paragraph"] = "some unrelated text"
    with pytest.raises(ValueError, match="paragraph does not include"):
        validate_generated_pack(omitted_paragraph_word, job)

    wrong_answer = deepcopy(valid_pack)
    wrong_answer["exercises"][0]["answers"] = ["unrelated answer"]
    with pytest.raises(ValueError, match="canonical forms"):
        validate_generated_pack(wrong_answer, job)

    reviewed = deepcopy(valid_pack)
    reviewed["review"] = {"status": "human_reviewed", "reviewer": "Model"}
    with pytest.raises(ValueError, match="unreviewed draft"):
        validate_generated_pack(reviewed, job)


def test_selected_order_is_preserved_when_vocabulary_is_canonicalized(sessions) -> None:
    _, job_id = create_queued_job(sessions)
    job = load_job(sessions, job_id)
    context = json.loads(job.words)
    context["selected_ids"].reverse()
    with sessions.begin() as db:
        stored_job = db.get(GenerationJob, job_id)
        assert stored_job is not None
        stored_job.words = json.dumps(context, ensure_ascii=False)
    job = load_job(sessions, job_id)

    pack = fake_lesson(job)
    assert [word["vocabulary_id"] for word in pack["target_words"]] == context["selected_ids"]
    validate_generated_pack(pack, job)


def test_provider_prompt_includes_schema_and_selected_vocabulary(sessions, monkeypatch) -> None:
    _, job_id = create_queued_job(sessions)
    job = load_job(sessions, job_id)
    monkeypatch.setenv("GENERATION_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    get_settings.cache_clear()

    response = Mock()
    response.json.return_value = {
        "choices": [{"message": {"content": json.dumps(fake_lesson(job))}}],
        "usage": {"prompt_tokens": 13, "completion_tokens": 21, "total_tokens": 34},
    }
    response.raise_for_status.return_value = None
    provider_request = Mock(return_value=response)
    monkeypatch.setattr("server.generation.httpx.post", provider_request)
    try:
        output = generate_payload(job)
    finally:
        get_settings.cache_clear()

    request_payload = provider_request.call_args.kwargs["json"]
    prompt = request_payload["messages"][1]["content"]
    assert isinstance(output, GenerationOutput)
    assert output.usage == ProviderUsage(13, 21, 34)
    assert '"$schema": "https://json-schema.org/draft/2020-12/schema"' in prompt
    assert "test-word-1" in prompt
    assert "woord1" in prompt
    assert request_payload["max_tokens"] == 4096


def test_expired_lease_is_reclaimed_and_exhausted_job_fails(sessions) -> None:
    _, job_id = create_queued_job(sessions)
    start = datetime(2027, 1, 1, tzinfo=UTC)

    claimed = claim_next_generation_job(
        sessions,
        "worker-one",
        lease_seconds=10,
        now=start,
    )
    assert claimed == job_id
    first_attempt = load_job(sessions, job_id)
    assert first_attempt.status == "running"
    assert first_attempt.attempt_count == 1
    assert first_attempt.cost_units == 1
    assert first_attempt.reserved_cost_units == 1
    assert first_attempt.worker_id == "worker-one"
    assert first_attempt.lease_expires_at == (start + timedelta(seconds=10)).replace(tzinfo=None)

    reclaimed = claim_next_generation_job(
        sessions,
        "worker-two",
        lease_seconds=10,
        now=start + timedelta(seconds=11),
    )
    assert reclaimed == job_id
    second_attempt = load_job(sessions, job_id)
    assert second_attempt.attempt_count == 2
    assert second_attempt.cost_units == 2
    assert second_attempt.reserved_cost_units == 0
    assert second_attempt.worker_id == "worker-two"

    assert (
        claim_next_generation_job(
            sessions,
            "worker-three",
            lease_seconds=10,
            now=start + timedelta(seconds=22),
        )
        is None
    )
    failed = load_job(sessions, job_id)
    assert failed.status == "failed"
    assert failed.error == "Worker lease expired after the final attempt"
    assert failed.finished_at is not None
    with sessions() as db:
        quota = db.get(GenerationQuota, "account-id")
        queue = db.get(GenerationQueueCapacity, 1)
        assert quota is not None and quota.spent_cost_units == 2
        assert quota.reserved_cost_units == 0
        assert queue is not None and queue.active_jobs == 0
