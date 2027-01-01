from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    auth_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    sync_feed_position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    events: Mapped[list[ReviewEvent]] = relationship(
        back_populates="account", cascade="all, delete-orphan"
    )
    generation_jobs: Mapped[list[GenerationJob]] = relationship(
        back_populates="account", cascade="all, delete-orphan"
    )
    auth_email_tokens: Mapped[list[AuthEmailToken]] = relationship(
        back_populates="account", cascade="all, delete-orphan"
    )


class AuthEmailToken(Base):
    __tablename__ = "auth_email_tokens"
    __table_args__ = (Index("ix_auth_email_tokens_account_purpose", "account_id", "purpose"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("accounts.id", ondelete="CASCADE"), index=True
    )
    purpose: Mapped[str] = mapped_column(String(32))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    account: Mapped[Account] = relationship(back_populates="auth_email_tokens")


class AuthRateLimit(Base):
    __tablename__ = "auth_rate_limits"

    bucket_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_id: Mapped[int] = mapped_column(Integer)
    hits: Mapped[int] = mapped_column(Integer)


class ReviewEvent(Base):
    __tablename__ = "review_events"
    __table_args__ = (
        UniqueConstraint("account_id", "event_id", name="uq_account_event"),
        UniqueConstraint("account_id", "feed_position", name="uq_account_feed_position"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("accounts.id", ondelete="CASCADE"), index=True
    )
    feed_position: Mapped[int] = mapped_column(Integer)
    event_id: Mapped[str] = mapped_column(String(36), index=True)
    course_id: Mapped[str] = mapped_column(String(255))
    word_id: Mapped[str] = mapped_column(String(255), index=True)
    rating: Mapped[int] = mapped_column(Integer)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    device_id: Mapped[str] = mapped_column(String(255))
    payload: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

    account: Mapped[Account] = relationship(back_populates="events")


class GenerationQuota(Base):
    __tablename__ = "generation_quotas"

    account_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True
    )
    spent_cost_units: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    reserved_cost_units: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class GenerationQueueCapacity(Base):
    __tablename__ = "generation_queue_capacity"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    active_jobs: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class GenerationJob(Base):
    __tablename__ = "generation_jobs"
    __table_args__ = (
        Index("ix_generation_jobs_claim", "status", "lease_expires_at", "created_at"),
        Index("ix_generation_jobs_retry", "status", "next_attempt_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("accounts.id", ondelete="CASCADE"), index=True
    )
    course_id: Mapped[str] = mapped_column(String(255), index=True)
    target_language: Mapped[str] = mapped_column(String(32))
    explanation_language: Mapped[str] = mapped_column(String(32))
    topic: Mapped[str] = mapped_column(String(255))
    words: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), index=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer)
    cost_units: Mapped[int] = mapped_column(Integer, default=0)
    reserved_cost_units: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    provider_prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    provider_completion_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    provider_total_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    account: Mapped[Account] = relationship(back_populates="generation_jobs")
