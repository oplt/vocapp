from __future__ import annotations

import json
import logging
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from server.config import get_settings
from server.generation import (
    GenerationOutput,
    ProviderUsage,
    consume_cost_reservation,
    generate_payload,
    release_cost_reservation,
    release_queue_slot,
    validate_generated_pack,
)
from server.models import GenerationJob

logger = logging.getLogger("vocab_backend.generation_worker")


def claim_next_generation_job(
    session_factory: Callable[[], Session],
    worker_id: str,
    *,
    lease_seconds: float,
    now: datetime | None = None,
) -> str | None:
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive")
    now = now or datetime.now(UTC)
    lease_expires_at = now + timedelta(seconds=lease_seconds)

    with session_factory() as db:
        expired_final = select(
            GenerationJob.id,
            GenerationJob.account_id,
            GenerationJob.reserved_cost_units,
        ).where(
            GenerationJob.status == "running",
            GenerationJob.lease_expires_at <= now,
            GenerationJob.attempt_count >= GenerationJob.max_attempts,
        )
        expired_cancelled = select(
            GenerationJob.id,
            GenerationJob.account_id,
        ).where(
            GenerationJob.status == "cancelled",
            GenerationJob.worker_id.is_not(None),
            GenerationJob.lease_expires_at <= now,
        )
        if db.get_bind().dialect.name == "postgresql":
            expired_final = expired_final.with_for_update(skip_locked=True)
            expired_cancelled = expired_cancelled.with_for_update(skip_locked=True)
        for job_id, account_id, reserved_cost_units in db.execute(expired_final).all():
            recovered = db.execute(
                update(GenerationJob)
                .where(
                    GenerationJob.id == job_id,
                    GenerationJob.status == "running",
                    GenerationJob.lease_expires_at <= now,
                    GenerationJob.attempt_count >= GenerationJob.max_attempts,
                )
                .values(
                    status="failed",
                    error="Worker lease expired after the final attempt",
                    finished_at=now,
                    reserved_cost_units=0,
                    worker_id=None,
                    next_attempt_at=None,
                    lease_expires_at=None,
                )
                .returning(GenerationJob.id)
            ).scalar_one_or_none()
            if recovered is not None:
                release_cost_reservation(db, account_id, reserved_cost_units)
                release_queue_slot(db)
        for job_id, _account_id in db.execute(expired_cancelled).all():
            released = db.execute(
                update(GenerationJob)
                .where(
                    GenerationJob.id == job_id,
                    GenerationJob.status == "cancelled",
                    GenerationJob.worker_id.is_not(None),
                    GenerationJob.lease_expires_at <= now,
                )
                .values(worker_id=None, lease_expires_at=None)
                .returning(GenerationJob.id)
            ).scalar_one_or_none()
            if released is not None:
                release_queue_slot(db)

        queued_ready = and_(
            GenerationJob.status == "queued",
            or_(
                GenerationJob.next_attempt_at.is_(None),
                GenerationJob.next_attempt_at <= now,
            ),
        )
        available = or_(
            queued_ready,
            and_(
                GenerationJob.status == "running",
                GenerationJob.lease_expires_at.is_not(None),
                GenerationJob.lease_expires_at <= now,
            ),
        )
        candidate_query = (
            select(GenerationJob.id, GenerationJob.account_id)
            .where(available, GenerationJob.attempt_count < GenerationJob.max_attempts)
            .where(GenerationJob.reserved_cost_units > 0)
            .order_by(GenerationJob.created_at, GenerationJob.id)
            .limit(1)
        )
        if db.get_bind().dialect.name == "postgresql":
            candidate_query = candidate_query.with_for_update(skip_locked=True)
        candidate = db.execute(candidate_query).first()
        if candidate is None:
            db.commit()
            return None
        candidate_id, account_id = candidate

        claimed = db.execute(
            update(GenerationJob)
            .where(
                GenerationJob.id == candidate_id,
                available,
                GenerationJob.attempt_count < GenerationJob.max_attempts,
                GenerationJob.reserved_cost_units > 0,
            )
            .values(
                status="running",
                worker_id=worker_id,
                lease_expires_at=lease_expires_at,
                started_at=func.coalesce(GenerationJob.started_at, now),
                finished_at=None,
                attempt_count=GenerationJob.attempt_count + 1,
                cost_units=GenerationJob.cost_units + 1,
                reserved_cost_units=GenerationJob.reserved_cost_units - 1,
                error=None,
                next_attempt_at=None,
            )
            .returning(GenerationJob.id, GenerationJob.account_id)
        ).first()
        if claimed is not None:
            consume_cost_reservation(db, claimed.account_id)
        db.commit()
        return claimed.id if claimed is not None else None


def cancel_generation_job(
    db: Session,
    *,
    job_id: str,
    account_id: str,
) -> GenerationJob | None:
    for _attempt in range(2):
        query = select(GenerationJob).where(
            GenerationJob.id == job_id,
            GenerationJob.account_id == account_id,
        )
        if db.get_bind().dialect.name == "postgresql":
            query = query.with_for_update()
        job = db.scalar(query)
        if job is None or job.status not in {"queued", "running"}:
            return job

        was_queued = job.status == "queued"
        reserved_cost_units = job.reserved_cost_units
        cancellation_values = {
            "status": "cancelled",
            "finished_at": datetime.now(UTC),
            "reserved_cost_units": 0,
            "next_attempt_at": None,
        }
        if was_queued:
            cancellation_values.update(worker_id=None, lease_expires_at=None)
        cancelled = db.execute(
            update(GenerationJob)
            .where(
                GenerationJob.id == job_id,
                GenerationJob.account_id == account_id,
                GenerationJob.status == job.status,
            )
            .values(**cancellation_values)
            .returning(GenerationJob.status)
        ).scalar_one_or_none()
        if cancelled is None:
            db.expire_all()
            continue
        release_cost_reservation(db, account_id, reserved_cost_units)
        if was_queued:
            release_queue_slot(db)
        db.commit()
        db.expire_all()
        return db.scalar(
            select(GenerationJob).where(
                GenerationJob.id == job_id,
                GenerationJob.account_id == account_id,
            )
        )

    db.commit()
    return db.scalar(
        select(GenerationJob).where(
            GenerationJob.id == job_id,
            GenerationJob.account_id == account_id,
        )
    )


class DatabaseGenerationWorker:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        provider: Callable[[GenerationJob], dict[str, Any] | GenerationOutput],
        validator: Callable[[dict[str, Any], GenerationJob], None] = validate_generated_pack,
        poll_interval_seconds: float = 1.0,
        lease_seconds: float | None = None,
        retry_base_seconds: float = 1.0,
        worker_id: str | None = None,
    ) -> None:
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive")
        if lease_seconds is not None and lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        if retry_base_seconds < 0:
            raise ValueError("retry_base_seconds cannot be negative")
        settings = get_settings()
        self.session_factory = session_factory
        self.provider = provider
        self.validator = validator
        self.poll_interval_seconds = poll_interval_seconds
        self.lease_seconds = (
            lease_seconds
            if lease_seconds is not None
            else max(settings.generation_timeout_seconds + 30, 30)
        )
        self.retry_base_seconds = retry_base_seconds
        self.worker_id = worker_id or str(uuid.uuid4())
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._http_client = (
            httpx.Client(
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            )
            if provider is generate_payload
            else None
        )
        self._http_client_closed = False

    def run_once(self) -> bool:
        job_id = claim_next_generation_job(
            self.session_factory,
            self.worker_id,
            lease_seconds=self.lease_seconds,
        )
        if job_id is None:
            return False
        job = self._load_owned_job(job_id)
        if job is None:
            return True

        usage: ProviderUsage | None = None
        try:
            output = (
                generate_payload(job, http_client=self._http_client)
                if self.provider is generate_payload
                else self.provider(job)
            )
            if isinstance(output, GenerationOutput):
                result = output.pack
                usage = output.usage
            else:
                result = output
            self.validator(result, job)
        except Exception as exc:
            self._record_failure(
                job_id,
                exc,
                usage,
                retryable=self._is_retryable_error(exc),
            )
        else:
            self._record_success(job_id, result, usage)
        return True

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name=f"generation-worker-{self.worker_id[:8]}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, *, timeout: float = 1.0) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=max(timeout, 0))
        if self._thread is None or not self._thread.is_alive():
            self._close_http_client()

    def _run(self) -> None:
        try:
            while not self._stop_event.is_set():
                try:
                    did_work = self.run_once()
                except Exception:
                    logger.exception("generation worker iteration failed")
                    did_work = False
                if not did_work:
                    self._stop_event.wait(self.poll_interval_seconds)
        finally:
            self._close_http_client()

    def _close_http_client(self) -> None:
        if self._http_client is not None and not self._http_client_closed:
            self._http_client.close()
            self._http_client_closed = True

    @staticmethod
    def _is_retryable_error(error: Exception) -> bool:
        if isinstance(error, httpx.HTTPStatusError):
            return (
                error.response.status_code in {408, 429} or 500 <= error.response.status_code < 600
            )
        return isinstance(error, (httpx.TimeoutException, httpx.NetworkError))

    def _retry_at(self, error: Exception, attempt_count: int) -> datetime:
        delay = min(self.retry_base_seconds * (2 ** max(attempt_count - 1, 0)), 60.0)
        if isinstance(error, httpx.HTTPStatusError):
            retry_after = error.response.headers.get("Retry-After")
            if retry_after:
                try:
                    delay = min(max(float(retry_after), 0.0), 60.0)
                except ValueError:
                    try:
                        retry_at = parsedate_to_datetime(retry_after)
                    except TypeError, ValueError, OverflowError:
                        pass
                    else:
                        if retry_at.tzinfo is None:
                            retry_at = retry_at.replace(tzinfo=UTC)
                        delay = min(max((retry_at - datetime.now(UTC)).total_seconds(), 0), 60)
        return datetime.now(UTC) + timedelta(seconds=delay)

    def _load_owned_job(self, job_id: str) -> GenerationJob | None:
        with self.session_factory() as db:
            job = db.scalar(
                select(GenerationJob).where(
                    GenerationJob.id == job_id,
                    GenerationJob.status == "running",
                    GenerationJob.worker_id == self.worker_id,
                )
            )
            if job is not None:
                db.expunge(job)
            return job

    @staticmethod
    def _usage_values(usage: ProviderUsage | None) -> dict[str, Any]:
        if usage is None:
            return {}
        return {
            "provider_prompt_tokens": GenerationJob.provider_prompt_tokens + usage.prompt_tokens,
            "provider_completion_tokens": GenerationJob.provider_completion_tokens
            + usage.completion_tokens,
            "provider_total_tokens": GenerationJob.provider_total_tokens + usage.total_tokens,
        }

    def _record_success(
        self,
        job_id: str,
        result: dict[str, Any],
        usage: ProviderUsage | None,
    ) -> None:
        with self.session_factory() as db:
            usage_values = self._usage_values(usage)
            if usage_values:
                db.execute(
                    update(GenerationJob).where(GenerationJob.id == job_id).values(**usage_values)
                )
            job = db.scalar(
                select(GenerationJob)
                .where(
                    GenerationJob.id == job_id,
                    GenerationJob.worker_id == self.worker_id,
                    GenerationJob.status.in_(("running", "cancelled")),
                )
                .with_for_update()
            )
            if job is None:
                db.commit()
                return
            if job.status == "running":
                reserved_cost_units = job.reserved_cost_units
                succeeded = db.execute(
                    update(GenerationJob)
                    .where(
                        GenerationJob.id == job_id,
                        GenerationJob.status == "running",
                        GenerationJob.worker_id == self.worker_id,
                    )
                    .values(
                        status="succeeded",
                        result_json=json.dumps(result, sort_keys=True),
                        error=None,
                        finished_at=datetime.now(UTC),
                        worker_id=None,
                        next_attempt_at=None,
                        lease_expires_at=None,
                        reserved_cost_units=0,
                    )
                    .returning(GenerationJob.id)
                ).scalar_one_or_none()
                if succeeded is not None:
                    release_cost_reservation(db, job.account_id, reserved_cost_units)
                    release_queue_slot(db)
                    db.commit()
                    return
            cancelled = db.execute(
                update(GenerationJob)
                .where(
                    GenerationJob.id == job_id,
                    GenerationJob.status == "cancelled",
                    GenerationJob.worker_id == self.worker_id,
                )
                .values(
                    worker_id=None,
                    lease_expires_at=None,
                )
                .returning(GenerationJob.id)
            ).scalar_one_or_none()
            if cancelled is not None:
                release_queue_slot(db)
            db.commit()

    def _record_failure(
        self,
        job_id: str,
        error: Exception,
        usage: ProviderUsage | None,
        *,
        retryable: bool,
    ) -> None:
        message = str(error).strip() or type(error).__name__
        if len(message) > 500:
            message = message[:497] + "..."
        with self.session_factory() as db:
            usage_values = self._usage_values(usage)
            if usage_values:
                db.execute(
                    update(GenerationJob).where(GenerationJob.id == job_id).values(**usage_values)
                )
            job = db.scalar(
                select(GenerationJob)
                .where(
                    GenerationJob.id == job_id,
                    GenerationJob.worker_id == self.worker_id,
                    GenerationJob.status.in_(("running", "cancelled")),
                )
                .with_for_update()
            )
            if job is None:
                db.commit()
                return
            if job.status == "cancelled":
                cancelled = db.execute(
                    update(GenerationJob)
                    .where(
                        GenerationJob.id == job_id,
                        GenerationJob.status == "cancelled",
                        GenerationJob.worker_id == self.worker_id,
                    )
                    .values(worker_id=None, lease_expires_at=None)
                    .returning(GenerationJob.id)
                ).scalar_one_or_none()
                if cancelled is not None:
                    release_queue_slot(db)
                db.commit()
                return

            exhausted = not retryable or job.attempt_count >= job.max_attempts
            reserved_cost_units = job.reserved_cost_units
            now = datetime.now(UTC)
            failed = db.execute(
                update(GenerationJob)
                .where(
                    GenerationJob.id == job_id,
                    GenerationJob.status == "running",
                    GenerationJob.worker_id == self.worker_id,
                )
                .values(
                    status="failed" if exhausted else "queued",
                    error=message,
                    finished_at=now if exhausted else None,
                    worker_id=None,
                    lease_expires_at=None,
                    reserved_cost_units=0 if exhausted else reserved_cost_units,
                    next_attempt_at=(
                        None if exhausted else self._retry_at(error, job.attempt_count)
                    ),
                )
                .returning(GenerationJob.id)
            ).scalar_one_or_none()
            if failed is not None and exhausted:
                release_cost_reservation(db, job.account_id, reserved_cost_units)
                release_queue_slot(db)
            db.commit()
