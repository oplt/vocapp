# ruff: noqa: B008
from __future__ import annotations

import ipaddress
import json
import logging
import secrets
import smtplib
import time
import uuid
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.requests import Request
from starlette.responses import Response

from server.auth import (
    create_access_token,
    get_current_account,
    hash_password,
    verify_password,
)
from server.auth.email import send_auth_email
from server.auth.rate_limit import enforce_auth_rate_limit
from server.auth.tokens import consume_email_token, issue_email_token
from server.config import get_settings
from server.content import load_manifest, safe_content_file
from server.database import SessionLocal, get_db
from server.generation import (
    GenerationContentError,
    GenerationInputError,
    GenerationLimitError,
    generate_payload,
    reserve_generation_capacity,
    resolve_generation_context,
    validate_generation_input,
)
from server.job_worker import DatabaseGenerationWorker
from server.job_worker import cancel_generation_job as cancel_job_record
from server.models import (
    Account,
    AuthEmailToken,
    GenerationJob,
    GenerationQueueCapacity,
    GenerationQuota,
    ReviewEvent,
)

app = FastAPI(title="Vocabulary Learning Backend", version="1.0.0")
logger = logging.getLogger("vocab_backend")
logging.basicConfig(level=logging.INFO)
_DUMMY_PASSWORD_HASH = hash_password(uuid.uuid4().hex)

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


class EmailRequest(BaseModel):
    email: EmailStr


class EmailTokenRequest(BaseModel):
    token: str = Field(min_length=32, max_length=128)


class PasswordResetRequest(EmailTokenRequest):
    password: str = Field(min_length=8, max_length=128)


class MessageResponse(BaseModel):
    message: str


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
    model_config = ConfigDict(extra="forbid")

    course_id: str = Field(min_length=1, max_length=255)
    target_language: str = Field(min_length=2, max_length=32)
    explanation_language: str = Field(min_length=2, max_length=32)
    topic: str = Field(min_length=1, max_length=255)
    vocabulary_ids: list[str] = Field(min_length=5, max_length=10)


class GenerationJobResponse(BaseModel):
    id: str
    course_id: str
    status: str
    attempt_count: int
    cost_units: int
    reserved_cost_units: int
    provider_prompt_tokens: int
    provider_completion_tokens: int
    provider_total_tokens: int
    result: dict[str, object] | None = None
    error: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


def _client_ip(request: Request) -> str:
    remote_ip = request.client.host if request.client is not None else "unknown"
    trusted_networks = [
        ipaddress.ip_network(cidr, strict=False) for cidr in get_settings().auth_trusted_proxy_cidrs
    ]
    if not trusted_networks:
        return remote_ip
    try:
        remote_address = ipaddress.ip_address(remote_ip)
    except ValueError:
        return remote_ip
    if not any(remote_address in network for network in trusted_networks):
        return remote_address.compressed

    forwarded_for = request.headers.get("x-forwarded-for")
    if not forwarded_for:
        return remote_address.compressed
    try:
        forwarded_addresses = [
            ipaddress.ip_address(address.strip()) for address in forwarded_for.split(",")
        ]
    except ValueError as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Invalid forwarded client address"
        ) from exc
    for address in reversed([*forwarded_addresses, remote_address]):
        if not any(address in network for network in trusted_networks):
            return address.compressed
    return remote_address.compressed


def _limit_token_action(db: Session, request: Request, action: str, token: str) -> None:
    settings = get_settings()
    limit = (
        settings.auth_reset_rate_limit
        if action.startswith("password")
        else settings.auth_verify_rate_limit
    )
    enforce_auth_rate_limit(
        db,
        action=action,
        client_ip=_client_ip(request),
        identifier=token,
        limit=limit,
    )


def _send_account_email(
    recipient: str,
    subject: str,
    action: Literal["verify-email", "reset-password"],
    token: str,
    *,
    purpose: str,
) -> None:
    settings = get_settings()
    link = f"{settings.auth_public_url.rstrip('/')}/auth/{action}#token={quote(token, safe='')}"
    body = (
        f"Use this one-time link to {purpose.replace('_', ' ')} your account:\n\n"
        f"{link}\n\n"
        f"The link expires in {settings.auth_email_token_minutes} minutes. "
        "If you did not request this, ignore this email."
    )
    try:
        send_auth_email(recipient, subject=subject, body=body)
    except (OSError, RuntimeError, smtplib.SMTPException) as exc:
        logger.error(
            json.dumps(
                {
                    "event": "auth_email_delivery_failed",
                    "purpose": purpose,
                    "error": type(exc).__name__,
                }
            )
        )
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Account email could not be delivered; retry the request later",
        ) from exc


def _auth_action_page(
    title: str,
    *,
    endpoint: str,
    button: str,
    success: str,
    include_password: bool = False,
) -> HTMLResponse:
    nonce = secrets.token_urlsafe(18)
    password_field = (
        '<label>New password <input id="password" type="password" '
        'minlength="8" maxlength="128" required autocomplete="new-password"></label>'
        if include_password
        else ""
    )
    script = """
const endpoint = __ENDPOINT__;
const token = new URLSearchParams(location.hash.slice(1)).get("token");
history.replaceState(null, "", location.pathname);
const message = document.getElementById("message");
const form = document.getElementById("action-form");
if (!token) {
  message.textContent = "This link is missing or invalid.";
  form.hidden = true;
}
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const payload = {token};
  const password = document.getElementById("password");
  if (password) payload.password = password.value;
  try {
    const response = await fetch(endpoint, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload)
    });
    const result = await response.json();
    message.textContent = response.ok ? __SUCCESS__ : (result.detail || "Request failed.");
    if (response.ok) form.hidden = true;
  } catch {
    message.textContent = "Could not reach the service. Please try again.";
  }
});
""".replace("__ENDPOINT__", json.dumps(endpoint)).replace("__SUCCESS__", json.dumps(success))
    content = (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        f"<title>{title}</title><body><main><h1>{title}</h1>"
        f'<p id="message">Confirm this action to continue.</p>'
        f'<form id="action-form">{password_field}<button type="submit">{button}</button></form>'
        f'<script nonce="{nonce}">{script}</script></main></body></html>'
    )
    return HTMLResponse(
        content,
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": (
                "default-src 'none'; "
                f"script-src 'nonce-{nonce}'; "
                "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
            ),
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.on_event("startup")
def validate_startup_configuration() -> None:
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
        if not settings.smtp_host or not settings.smtp_from_email:
            raise RuntimeError("production requires SMTP_HOST and SMTP_FROM_EMAIL")
        if not settings.smtp_starttls:
            raise RuntimeError("production SMTP must use STARTTLS")
        if bool(settings.smtp_username) != bool(settings.smtp_password):
            raise RuntimeError("SMTP_USERNAME and SMTP_PASSWORD must be configured together")
        if not settings.auth_public_url.startswith("https://"):
            raise RuntimeError("production AUTH_PUBLIC_URL must use HTTPS")
        try:
            for cidr in settings.auth_trusted_proxy_cidrs:
                ipaddress.ip_network(cidr, strict=False)
        except ValueError as exc:
            raise RuntimeError("AUTH_TRUSTED_PROXY_CIDRS contains an invalid network") from exc


@app.on_event("startup")
def start_generation_worker() -> None:
    if getattr(app.state, "disable_generation_worker", False):
        return
    if get_settings().generation_provider is None:
        return
    worker = DatabaseGenerationWorker(SessionLocal, provider=generate_payload)
    app.state.generation_worker = worker
    worker.start()


@app.on_event("shutdown")
def stop_generation_worker() -> None:
    worker = getattr(app.state, "generation_worker", None)
    if worker is not None:
        worker.stop()
        del app.state.generation_worker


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
        reserved_cost_units=job.reserved_cost_units,
        provider_prompt_tokens=job.provider_prompt_tokens,
        provider_completion_tokens=job.provider_completion_tokens,
        provider_total_tokens=job.provider_total_tokens,
        result=result,
        error=job.error,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
    )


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
            request.vocabulary_ids,
        )
        context = resolve_generation_context(
            request.course_id,
            request.target_language,
            request.explanation_language,
            request.vocabulary_ids,
        )
    except GenerationInputError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    except GenerationContentError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Configured course content is invalid",
        ) from exc

    settings = get_settings()
    if settings.generation_provider is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "generation is disabled")
    job = GenerationJob(
        id=str(uuid.uuid4()),
        account_id=account.id,
        course_id=request.course_id,
        target_language=context["course"]["target_language"],
        explanation_language=context["course"]["explanation_language"],
        topic=request.topic.strip(),
        words=json.dumps(context, ensure_ascii=False),
        status="queued",
        attempt_count=0,
        max_attempts=settings.generation_max_attempts,
        cost_units=0,
        reserved_cost_units=0,
        created_at=datetime.now(UTC),
    )
    try:
        reserve_generation_capacity(db, job)
        db.add(job)
        db.commit()
    except GenerationLimitError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(exc)) from exc
    except GenerationInputError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    db.refresh(job)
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
    job = cancel_job_record(db, job_id=job_id, account_id=account.id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Generation job not found")
    return _job_response(job)


@app.post("/auth/register", response_model=MessageResponse, status_code=status.HTTP_202_ACCEPTED)
def register(
    payload: AccountRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> MessageResponse:
    email = str(payload.email).lower()
    settings = get_settings()
    enforce_auth_rate_limit(
        db,
        action="register",
        client_ip=_client_ip(request),
        identifier=email,
        limit=settings.auth_register_rate_limit,
    )
    try:
        password_hash = hash_password(payload.password)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc

    account = db.scalar(select(Account).where(Account.email == email))
    if account is None:
        account = Account(
            id=str(uuid.uuid4()),
            email=email,
            password_hash=password_hash,
            created_at=datetime.now(UTC),
        )
        db.add(account)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            account = db.scalar(select(Account).where(Account.email == email))
            if account is None:
                raise
    if not account.email_verified:
        token = issue_email_token(db, account, "verify_email")
        _send_account_email(
            email,
            "Verify your Vocabulary Learning account",
            "verify-email",
            token,
            purpose="email_verification",
        )
    return MessageResponse(
        message="If this address can be registered, a verification email was sent."
    )


@app.post("/auth/login", response_model=TokenResponse)
def login(
    payload: AccountRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> TokenResponse:
    email = str(payload.email).lower()
    settings = get_settings()
    enforce_auth_rate_limit(
        db,
        action="login",
        client_ip=_client_ip(request),
        identifier=email,
        limit=settings.auth_login_rate_limit,
    )
    account = db.scalar(select(Account).where(Account.email == email))
    password_hash = account.password_hash if account is not None else _DUMMY_PASSWORD_HASH
    password_matches = verify_password(payload.password, password_hash)
    if account is None or not account.email_verified or not password_matches:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    return TokenResponse(access_token=create_access_token(account.id, account.auth_version))


@app.post(
    "/auth/email-verification/request",
    response_model=MessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def request_email_verification(
    payload: EmailRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> MessageResponse:
    email = str(payload.email).lower()
    settings = get_settings()
    enforce_auth_rate_limit(
        db,
        action="email-verification",
        client_ip=_client_ip(request),
        identifier=email,
        limit=settings.auth_verify_rate_limit,
    )
    account = db.scalar(select(Account).where(Account.email == email))
    if account is not None and not account.email_verified:
        token = issue_email_token(db, account, "verify_email")
        _send_account_email(
            email,
            "Verify your Vocabulary Learning account",
            "verify-email",
            token,
            purpose="email_verification",
        )
    return MessageResponse(message="If verification is available, an email was sent.")


@app.get("/auth/verify-email", response_class=HTMLResponse)
def verify_email_page() -> HTMLResponse:
    return _auth_action_page(
        "Verify email",
        endpoint="/auth/email-verification/confirm",
        button="Verify email",
        success="Your email is verified. You can now sign in.",
    )


@app.post("/auth/email-verification/confirm", response_model=MessageResponse)
def confirm_email_verification(
    payload: EmailTokenRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> MessageResponse:
    _limit_token_action(db, request, "email-verification-confirm", payload.token)
    account = consume_email_token(db, payload.token, "verify_email")
    if account is None:
        db.rollback()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid or expired verification link")
    account.email_verified = True
    db.commit()
    return MessageResponse(message="Email verified")


@app.post(
    "/auth/password-reset/request",
    response_model=MessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def request_password_reset(
    payload: EmailRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> MessageResponse:
    email = str(payload.email).lower()
    settings = get_settings()
    enforce_auth_rate_limit(
        db,
        action="password-reset",
        client_ip=_client_ip(request),
        identifier=email,
        limit=settings.auth_reset_rate_limit,
    )
    account = db.scalar(select(Account).where(Account.email == email))
    if account is not None and account.email_verified:
        token = issue_email_token(db, account, "password_reset")
        _send_account_email(
            email,
            "Reset your Vocabulary Learning password",
            "reset-password",
            token,
            purpose="password_reset",
        )
    return MessageResponse(message="If this account exists, a password reset email was sent.")


@app.get("/auth/reset-password", response_class=HTMLResponse)
def reset_password_page() -> HTMLResponse:
    return _auth_action_page(
        "Reset password",
        endpoint="/auth/password-reset/confirm",
        button="Reset password",
        success="Your password was reset. You can now sign in.",
        include_password=True,
    )


@app.post("/auth/password-reset/confirm", response_model=MessageResponse)
def confirm_password_reset(
    payload: PasswordResetRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> MessageResponse:
    _limit_token_action(db, request, "password-reset-confirm", payload.token)
    try:
        password_hash = hash_password(payload.password)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    account = consume_email_token(db, payload.token, "password_reset")
    if account is None:
        db.rollback()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid or expired password reset link")
    account.password_hash = password_hash
    account.auth_version += 1
    db.execute(delete(AuthEmailToken).where(AuthEmailToken.account_id == account.id))
    db.commit()
    return MessageResponse(message="Password reset")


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
    deleted_active_jobs = db.scalars(
        delete(GenerationJob)
        .where(
            GenerationJob.account_id == account.id,
            GenerationJob.status.in_(("queued", "running")),
        )
        .returning(GenerationJob.id)
    ).all()
    db.execute(delete(GenerationJob).where(GenerationJob.account_id == account.id))
    if deleted_active_jobs:
        updated_capacity = db.execute(
            update(GenerationQueueCapacity)
            .where(
                GenerationQueueCapacity.id == 1,
                GenerationQueueCapacity.active_jobs >= len(deleted_active_jobs),
            )
            .values(active_jobs=GenerationQueueCapacity.active_jobs - len(deleted_active_jobs))
            .returning(GenerationQueueCapacity.id)
        ).scalar_one_or_none()
        if updated_capacity is None:
            raise RuntimeError("generation queue capacity counter is inconsistent")
    db.execute(delete(ReviewEvent).where(ReviewEvent.account_id == account.id))
    db.execute(delete(AuthEmailToken).where(AuthEmailToken.account_id == account.id))
    db.execute(delete(GenerationQuota).where(GenerationQuota.account_id == account.id))
    db.delete(account)
    db.commit()


@app.post("/sync/events")
def upload_events(
    batch: EventBatch,
    account: Account = Depends(get_current_account),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    result = insert_review_events(db, account.id, batch.events)
    db.commit()
    return result


def insert_review_events(
    db: Session,
    account_id: str,
    requests: list[EventRequest],
) -> dict[str, list[str]]:
    accepted: list[str] = []
    duplicates: list[str] = []
    now = datetime.now(UTC)
    if not requests:
        return {"accepted": accepted, "duplicates": duplicates}
    next_position = reserve_feed_positions(db, account_id, len(requests))

    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        insert_statement = postgresql_insert
    elif dialect == "sqlite":
        insert_statement = sqlite_insert
    else:
        raise RuntimeError(f"sync uploads are unsupported for database dialect {dialect!r}")

    unique_requests: dict[str, EventRequest] = {}
    rows = []
    for request in requests:
        if request.event_id in unique_requests:
            continue
        unique_requests[request.event_id] = request
        rows.append(
            dict(
                account_id=account_id,
                feed_position=next_position + len(rows),
                event_id=request.event_id,
                course_id=request.course_id,
                word_id=request.word_id,
                rating=request.rating,
                occurred_at=request.occurred_at.astimezone(UTC),
                device_id=request.device_id,
                payload=(
                    json.dumps(request.payload, sort_keys=True)
                    if request.payload is not None
                    else None
                ),
                received_at=now,
            )
        )

    inserted_ids: set[str] = set()
    for start in range(0, len(rows), 200):
        statement = (
            insert_statement(ReviewEvent)
            .values(rows[start : start + 200])
            .on_conflict_do_nothing(index_elements=[ReviewEvent.account_id, ReviewEvent.event_id])
            .returning(ReviewEvent.event_id)
        )
        inserted_ids.update(db.scalars(statement).all())

    seen_accepted: set[str] = set()
    for request in requests:
        if request.event_id in inserted_ids:
            if request.event_id not in seen_accepted:
                accepted.append(request.event_id)
                seen_accepted.add(request.event_id)
            else:
                duplicates.append(request.event_id)
        else:
            duplicates.append(request.event_id)
    return {"accepted": accepted, "duplicates": duplicates}


def reserve_feed_positions(db: Session, account_id: str, count: int) -> int:
    last_position = db.execute(
        update(Account)
        .where(Account.id == account_id)
        .values(sync_feed_position=Account.sync_feed_position + count)
        .returning(Account.sync_feed_position)
    ).scalar_one_or_none()
    if last_position is None:
        raise ValueError(f"account {account_id!r} does not exist")
    return last_position - count + 1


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
        .where(ReviewEvent.account_id == account.id, ReviewEvent.feed_position > cursor)
        .order_by(ReviewEvent.feed_position)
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
            cursor=event.feed_position,
        )
        for event in page
    ]
    next_cursor = page[-1].feed_position if page else cursor
    return SyncResponse(events=response_events, next_cursor=next_cursor, has_more=has_more)


def get_settings_limit() -> int:
    from server.config import get_settings

    return get_settings().sync_page_size
