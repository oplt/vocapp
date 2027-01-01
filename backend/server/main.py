# ruff: noqa: B008
from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from starlette.requests import Request
from starlette.responses import Response

from server.auth import (
    create_access_token,
    get_current_account,
    hash_password,
    verify_password,
)
from server.config import get_settings
from server.content import load_manifest, safe_content_file
from server.database import SessionLocal, engine, get_db
from server.generation import (
    GenerationInputError,
    check_limits,
    executor,
    generate_payload,
    validate_generated_pack,
    validate_generation_input,
)
from server.models import Account, Base, GenerationJob, ReviewEvent

app = FastAPI(title="Vocabulary Learning Backend", version="1.0.0")
logger = logging.getLogger("vocab_backend")
logging.basicConfig(level=logging.INFO)

settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.middleware("http")
async def privacy_conscious_request_log(request: Request, call_next):
    started = time.monotonic()
    response: Response
    try:
        response = await call_next(request)
    except Exception:
        logger.error(
            json.dumps(
                {"event": "request_failed", "method": request.method, "path": request.url.path}
            )
        )
        raise
    logger.info(
        json.dumps(
            {
                "event": "request_completed",
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": round((time.monotonic() - started) * 1000, 2),
            }
        )
    )
    return response


class AccountRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"


class EventRequest(BaseModel):
    event_id: str = Field(min_length=1, max_length=36)
    course_id: str = Field(min_length=1, max_length=255)
    word_id: str = Field(min_length=1, max_length=255)
    rating: int = Field(ge=0, le=5)
    occurred_at: datetime
    device_id: str = Field(min_length=1, max_length=255)
    payload: dict[str, object] | None = None


class EventBatch(BaseModel):
    events: list[EventRequest] = Field(max_length=1000)


class EventResponse(BaseModel):
    event_id: str
    course_id: str
    word_id: str
    rating: int
    occurred_at: datetime
    device_id: str
    payload: dict[str, object] | None
    received_at: datetime
    cursor: int


class SyncResponse(BaseModel):
    events: list[EventResponse]
    next_cursor: int
    has_more: bool


class GenerationRequest(BaseModel):
    course_id: str = Field(min_length=1, max_length=255)
    target_language: str = Field(min_length=2, max_length=32)
    explanation_language: str = Field(min_length=2, max_length=32)
    topic: str = Field(min_length=1, max_length=255)
    words: list[str] = Field(min_length=5, max_length=10)


class GenerationJobResponse(BaseModel):
    id: str
    course_id: str
    status: str
    attempt_count: int
    cost_units: int
    result: dict[str, object] | None = None
    error: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


@app.on_event("startup")
def create_tables() -> None:
    settings = get_settings()
    if settings.app_env.lower() == "production":
        insecure = {
            "development-only-change-me",
            "development-only-change-me-with-32-chars",
        }
        if settings.jwt_secret in insecure or len(settings.jwt_secret) < 32:
            raise RuntimeError("JWT_SECRET must be set to a strong secret in production")
        if settings.database_url.startswith("sqlite"):
            raise RuntimeError("production requires a PostgreSQL DATABASE_URL")
        if not settings.cors_origins or "*" in settings.cors_origins:
            raise RuntimeError("production CORS origins must be explicit")
    Base.metadata.create_all(engine)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/content/manifest")
def content_manifest() -> dict[str, object]:
    return load_manifest()


@app.get("/content/files/{relative_path:path}")
def content_file(relative_path: str) -> FileResponse:
    return FileResponse(safe_content_file(relative_path), filename=relative_path.rsplit("/", 1)[-1])


@app.get("/content/packs/{pack_id}")
def content_pack(pack_id: str) -> dict[str, object]:
    manifest = load_manifest()
    for entry in manifest["packs"]:
        if entry["id"] == pack_id:
            path = safe_content_file(entry["path"])
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as exc:
                raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Invalid pack") from exc
            if not isinstance(data, dict):
                raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Invalid pack")
            return data
    raise HTTPException(status.HTTP_404_NOT_FOUND, "Pack not found")


def _job_response(job: GenerationJob) -> GenerationJobResponse:
    result = json.loads(job.result_json) if job.result_json else None
    return GenerationJobResponse(
        id=job.id,
        course_id=job.course_id,
        status=job.status,
        attempt_count=job.attempt_count,
        cost_units=job.cost_units,
        result=result,
        error=job.error,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
    )


def _run_generation(job_id: str) -> None:
    settings = get_settings()
    with SessionLocal() as db:
        job = db.scalar(select(GenerationJob).where(GenerationJob.id == job_id))
        if job is None or job.status == "cancelled":
            return
        job.status = "running"
        job.started_at = datetime.now(UTC)
        job.attempt_count = 1
        db.commit()

        try:
            for attempt in range(1, settings.generation_max_attempts + 1):
                if (
                    db.scalar(select(GenerationJob.status).where(GenerationJob.id == job_id))
                    == "cancelled"
                ):
                    db.commit()
                    return
                job.attempt_count = attempt
                db.commit()
                try:
                    result = generate_payload(job)
                    validate_generated_pack(result)
                    break
                except Exception:
                    if attempt >= settings.generation_max_attempts:
                        raise
            job.result_json = json.dumps(result, sort_keys=True)
            job.status = "succeeded"
            job.cost_units = 1
            job.error = None
        except Exception as exc:
            job.status = "failed"
            message = str(exc).strip() or type(exc).__name__
            if len(message) > 500:
                message = message[:497] + "..."
            job.error = message
        job.finished_at = datetime.now(UTC)
        db.commit()


@app.post(
    "/generation/jobs",
    response_model=GenerationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_generation_job(
    request: GenerationRequest,
    account: Account = Depends(get_current_account),
    db: Session = Depends(get_db),
) -> GenerationJobResponse:
    try:
        validate_generation_input(
            request.course_id,
            request.target_language,
            request.explanation_language,
            request.topic,
            request.words,
        )
        check_limits(db, account.id)
    except GenerationInputError as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS
            if "quota" in str(exc)
            else status.HTTP_422_UNPROCESSABLE_ENTITY,
            str(exc),
        ) from exc

    settings = get_settings()
    if settings.generation_provider is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "generation is disabled")
    job = GenerationJob(
        id=str(uuid.uuid4()),
        account_id=account.id,
        course_id=request.course_id,
        target_language=request.target_language,
        explanation_language=request.explanation_language,
        topic=request.topic.strip(),
        words=json.dumps(request.words),
        status="queued",
        attempt_count=0,
        max_attempts=settings.generation_max_attempts,
        cost_units=0,
        created_at=datetime.now(UTC),
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    executor.submit(_run_generation, job.id)
    return _job_response(job)


@app.get("/generation/jobs/{job_id}", response_model=GenerationJobResponse)
def get_generation_job(
    job_id: str,
    account: Account = Depends(get_current_account),
    db: Session = Depends(get_db),
) -> GenerationJobResponse:
    job = db.scalar(
        select(GenerationJob).where(
            GenerationJob.id == job_id,
            GenerationJob.account_id == account.id,
        )
    )
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Generation job not found")
    return _job_response(job)


@app.post("/generation/jobs/{job_id}/cancel", response_model=GenerationJobResponse)
def cancel_generation_job(
    job_id: str,
    account: Account = Depends(get_current_account),
    db: Session = Depends(get_db),
) -> GenerationJobResponse:
    job = db.scalar(
        select(GenerationJob).where(
            GenerationJob.id == job_id,
            GenerationJob.account_id == account.id,
        )
    )
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Generation job not found")
    if job.status in {"queued", "running"}:
        job.status = "cancelled"
        job.finished_at = datetime.now(UTC)
        db.commit()
        db.refresh(job)
    return _job_response(job)


@app.post("/auth/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(request: AccountRequest, db: Session = Depends(get_db)) -> TokenResponse:
    email = str(request.email).lower()
    if db.scalar(select(Account).where(Account.email == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Account already exists")
    try:
        password_hash = hash_password(request.password)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    account = Account(
        id=str(uuid.uuid4()),
        email=email,
        password_hash=password_hash,
        created_at=datetime.now(UTC),
    )
    db.add(account)
    db.commit()
    return TokenResponse(access_token=create_access_token(account.id))


@app.post("/auth/login", response_model=TokenResponse)
def login(request: AccountRequest, db: Session = Depends(get_db)) -> TokenResponse:
    account = db.scalar(select(Account).where(Account.email == str(request.email).lower()))
    if account is None or not verify_password(request.password, account.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    return TokenResponse(access_token=create_access_token(account.id))


@app.get("/account/export")
def export_account(
    account: Account = Depends(get_current_account),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    events = db.scalars(
        select(ReviewEvent).where(ReviewEvent.account_id == account.id).order_by(ReviewEvent.id)
    ).all()
    return {
        "account": {"id": account.id, "email": account.email, "created_at": account.created_at},
        "review_events": [
            {
                "event_id": event.event_id,
                "course_id": event.course_id,
                "word_id": event.word_id,
                "rating": event.rating,
                "occurred_at": event.occurred_at,
                "device_id": event.device_id,
                "payload": json.loads(event.payload) if event.payload else None,
                "received_at": event.received_at,
            }
            for event in events
        ],
    }


@app.delete("/account", status_code=status.HTTP_204_NO_CONTENT)
def delete_account(
    account: Account = Depends(get_current_account),
    db: Session = Depends(get_db),
) -> None:
    db.execute(delete(GenerationJob).where(GenerationJob.account_id == account.id))
    db.execute(delete(ReviewEvent).where(ReviewEvent.account_id == account.id))
    db.delete(account)
    db.commit()


@app.post("/sync/events")
def upload_events(
    batch: EventBatch,
    account: Account = Depends(get_current_account),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    accepted: list[str] = []
    duplicates: list[str] = []
    now = datetime.now(UTC)

    for request in batch.events:
        existing = db.scalar(
            select(ReviewEvent).where(
                ReviewEvent.account_id == account.id,
                ReviewEvent.event_id == request.event_id,
            )
        )
        if existing is not None:
            duplicates.append(request.event_id)
            continue
        event = ReviewEvent(
            account_id=account.id,
            event_id=request.event_id,
            course_id=request.course_id,
            word_id=request.word_id,
            rating=request.rating,
            occurred_at=request.occurred_at.astimezone(UTC),
            device_id=request.device_id,
            payload=(
                json.dumps(request.payload, sort_keys=True) if request.payload is not None else None
            ),
            received_at=now,
        )
        db.add(event)
        accepted.append(request.event_id)
    db.commit()
    return {"accepted": accepted, "duplicates": duplicates}


@app.get("/sync/events", response_model=SyncResponse)
def download_events(
    cursor: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=1000),
    account: Account = Depends(get_current_account),
    db: Session = Depends(get_db),
) -> SyncResponse:
    limit = min(limit, get_settings_limit())
    events = db.scalars(
        select(ReviewEvent)
        .where(ReviewEvent.account_id == account.id, ReviewEvent.id > cursor)
        .order_by(ReviewEvent.id)
        .limit(limit + 1)
    ).all()
    has_more = len(events) > limit
    page = events[:limit]
    response_events = [
        EventResponse(
            event_id=event.event_id,
            course_id=event.course_id,
            word_id=event.word_id,
            rating=event.rating,
            occurred_at=event.occurred_at,
            device_id=event.device_id,
            payload=json.loads(event.payload) if event.payload else None,
            received_at=event.received_at,
            cursor=event.id,
        )
        for event in page
    ]
    next_cursor = page[-1].id if page else cursor
    return SyncResponse(events=response_events, next_cursor=next_cursor, has_more=has_more)


def get_settings_limit() -> int:
    from server.config import get_settings

    return get_settings().sync_page_size
