from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime

from app.domain.scheduler import ScheduleState, schedule_review
from app.services.sync import ReviewEvent


def record_review(
    connection: sqlite3.Connection,
    *,
    course_id: str,
    word_id: str,
    rating: int,
    device_id: str,
    payload: dict[str, object] | None = None,
    occurred_at: datetime | None = None,
    event_id: str | None = None,
    reviewed_at: datetime | None = None,
) -> ReviewEvent:
    if rating not in range(6):
        raise ValueError("review rating must be between 0 and 5")
    occurred_at = _as_utc(occurred_at or datetime.now(UTC))
    received_at = datetime.now(UTC)
    reviewed_at = _as_utc(reviewed_at or received_at)
    event_id = event_id or str(uuid.uuid4())
    event_payload = json.dumps(payload, sort_keys=True) if payload is not None else None

    connection.execute("BEGIN IMMEDIATE")
    try:
        previous_event = connection.execute(
            """
            SELECT course_id, word_id, rating, occurred_at, device_id, received_at, payload
            FROM review_events WHERE event_id=?
            """,
            (event_id,),
        ).fetchone()
        if previous_event is not None:
            connection.commit()
            return ReviewEvent(
                event_id,
                previous_event["course_id"],
                previous_event["word_id"],
                previous_event["rating"],
                datetime.fromisoformat(previous_event["occurred_at"]),
                previous_event["device_id"],
                datetime.fromisoformat(previous_event["received_at"]),
                json.loads(previous_event["payload"]) if previous_event["payload"] else None,
            )

        row = connection.execute(
            """
            SELECT interval_days, repetitions, ease
            FROM word_review_state
            WHERE course_id=? AND word_id=?
            """,
            (course_id, word_id),
        ).fetchone()
        state = (
            ScheduleState(row["interval_days"], row["repetitions"], row["ease"])
            if row is not None
            else ScheduleState()
        )
        next_state, due_at = schedule_review(state, rating, reviewed_at=reviewed_at)
        connection.execute(
            """
            INSERT INTO review_events
                (event_id, course_id, word_id, rating, occurred_at, device_id, received_at, payload)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                course_id,
                word_id,
                rating,
                occurred_at.isoformat(),
                device_id,
                received_at.isoformat(),
                event_payload,
            ),
        )
        connection.execute(
            """
            INSERT INTO word_review_state
                (course_id, word_id, due_at, interval_days, repetitions, ease,
                 scheduler_version, last_reviewed_at)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT(course_id, word_id) DO UPDATE SET
                due_at=excluded.due_at,
                interval_days=excluded.interval_days,
                repetitions=excluded.repetitions,
                ease=excluded.ease,
                scheduler_version=excluded.scheduler_version,
                last_reviewed_at=excluded.last_reviewed_at
            """,
            (
                course_id,
                word_id,
                due_at.isoformat(),
                next_state.interval_days,
                next_state.repetitions,
                next_state.ease,
                reviewed_at.isoformat(),
            ),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise

    return ReviewEvent(
        event_id,
        course_id,
        word_id,
        rating,
        occurred_at,
        device_id,
        received_at,
        payload,
    )


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
