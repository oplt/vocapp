from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime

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
) -> ReviewEvent:
    occurred_at = occurred_at or datetime.now(UTC)
    received_at = datetime.now(UTC)
    event_id = str(uuid.uuid4())
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS review_events (
            event_id TEXT PRIMARY KEY,
            course_id TEXT NOT NULL,
            word_id TEXT NOT NULL,
            rating INTEGER NOT NULL,
            occurred_at TEXT NOT NULL,
            device_id TEXT NOT NULL,
            received_at TEXT NOT NULL,
            payload TEXT,
            uploaded INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    connection.execute(
        """
        INSERT OR IGNORE INTO review_events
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
            json.dumps(payload, sort_keys=True) if payload is not None else None,
        ),
    )
    connection.commit()
    return ReviewEvent(
        event_id,
        course_id,
        word_id,
        rating,
        occurred_at,
        device_id,
        received_at,
    )
