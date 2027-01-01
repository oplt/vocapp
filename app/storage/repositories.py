from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Any

from app.services.performance import timed


def initialize_progress(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS learning_progress (
            word_id TEXT PRIMARY KEY,
            repetitions INTEGER NOT NULL DEFAULT 0,
            interval_days INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    connection.commit()


def save_progress(
    connection: sqlite3.Connection,
    word_id: str,
    repetitions: int,
    interval_days: int,
) -> None:
    initialize_progress(connection)
    connection.execute(
        """
        INSERT INTO learning_progress (word_id, repetitions, interval_days)
        VALUES (?, ?, ?)
        ON CONFLICT(word_id) DO UPDATE SET
            repetitions=excluded.repetitions,
            interval_days=excluded.interval_days
        """,
        (word_id, repetitions, interval_days),
    )
    connection.commit()


def load_progress(connection: sqlite3.Connection, word_id: str) -> dict[str, Any] | None:
    initialize_progress(connection)
    row = connection.execute(
        "SELECT word_id, repetitions, interval_days FROM learning_progress WHERE word_id=?",
        (word_id,),
    ).fetchone()
    if row is None:
        return None
    return {"word_id": row[0], "repetitions": row[1], "interval_days": row[2]}


@timed("database.save_lesson_answer")
def save_lesson_answer(
    connection: sqlite3.Connection,
    *,
    course_id: str,
    pack_id: str,
    exercise_id: str,
    word_id: str,
    answer: str,
    is_correct: bool,
    total_exercises: int,
    answered_at: datetime | None = None,
) -> bool:
    if total_exercises < 1:
        raise ValueError("total_exercises must be positive")
    answered_at = _as_utc(answered_at or datetime.now(UTC))
    timestamp = answered_at.isoformat()
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(
            """
            INSERT INTO lesson_answers
                (course_id, pack_id, exercise_id, word_id, answer, is_correct, answered_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(course_id, pack_id, exercise_id) DO UPDATE SET
                word_id=excluded.word_id,
                answer=excluded.answer,
                is_correct=excluded.is_correct,
                answered_at=excluded.answered_at
            """,
            (course_id, pack_id, exercise_id, word_id, answer, int(is_correct), timestamp),
        )
        count = connection.execute(
            """
            SELECT COUNT(*) FROM lesson_answers
            WHERE course_id=? AND pack_id=?
            """,
            (course_id, pack_id),
        ).fetchone()[0]
        complete = count >= total_exercises
        connection.execute(
            """
            INSERT INTO lesson_progress
                (course_id, pack_id, completed_exercises, total_exercises, completed,
                 updated_at, completed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(course_id, pack_id) DO UPDATE SET
                completed_exercises=excluded.completed_exercises,
                total_exercises=excluded.total_exercises,
                completed=excluded.completed,
                updated_at=excluded.updated_at,
                completed_at=CASE
                    WHEN excluded.completed=1
                    THEN COALESCE(lesson_progress.completed_at, excluded.completed_at)
                    ELSE NULL
                END
            """,
            (
                course_id,
                pack_id,
                count,
                total_exercises,
                int(complete),
                timestamp,
                timestamp if complete else None,
            ),
        )
        connection.execute(
            """
            INSERT INTO word_review_state
                (course_id, word_id, due_at, interval_days, repetitions, ease,
                 scheduler_version, last_reviewed_at)
            VALUES (?, ?, ?, 0, 0, 2.5, 1, NULL)
            ON CONFLICT(course_id, word_id) DO NOTHING
            """,
            (course_id, word_id, timestamp),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return complete


def load_lesson_answers(
    connection: sqlite3.Connection,
    *,
    course_id: str,
    pack_id: str,
) -> dict[str, dict[str, Any]]:
    rows = connection.execute(
        """
        SELECT exercise_id, word_id, answer, is_correct, answered_at
        FROM lesson_answers
        WHERE course_id=? AND pack_id=?
        """,
        (course_id, pack_id),
    ).fetchall()
    return {
        row["exercise_id"]: {
            "word_id": row["word_id"],
            "answer": row["answer"],
            "is_correct": bool(row["is_correct"]),
            "answered_at": row["answered_at"],
        }
        for row in rows
    }


def load_lesson_progress(
    connection: sqlite3.Connection,
    *,
    course_id: str,
    pack_id: str,
) -> dict[str, Any] | None:
    row = connection.execute(
        """
        SELECT course_id, pack_id, completed_exercises, total_exercises, completed,
               updated_at, completed_at
        FROM lesson_progress
        WHERE course_id=? AND pack_id=?
        """,
        (course_id, pack_id),
    ).fetchone()
    if row is None:
        return None
    return {
        "course_id": row["course_id"],
        "pack_id": row["pack_id"],
        "completed_exercises": row["completed_exercises"],
        "total_exercises": row["total_exercises"],
        "completed": bool(row["completed"]),
        "updated_at": row["updated_at"],
        "completed_at": row["completed_at"],
    }


@timed("database.load_lesson_progress_page")
def load_lesson_progress_page(
    connection: sqlite3.Connection,
    identities: list[tuple[str, str]],
) -> dict[tuple[str, str], dict[str, Any]]:
    if not identities:
        return {}
    placeholders = ", ".join("(?, ?)" for _ in identities)
    parameters = [value for identity in identities for value in identity]
    rows = connection.execute(
        f"""
        SELECT course_id, pack_id, completed_exercises, total_exercises, completed,
               updated_at, completed_at
        FROM lesson_progress
        WHERE (course_id, pack_id) IN ({placeholders})
        """,
        parameters,
    ).fetchall()
    return {
        (row["course_id"], row["pack_id"]): {
            "course_id": row["course_id"],
            "pack_id": row["pack_id"],
            "completed_exercises": row["completed_exercises"],
            "total_exercises": row["total_exercises"],
            "completed": bool(row["completed"]),
            "updated_at": row["updated_at"],
            "completed_at": row["completed_at"],
        }
        for row in rows
    }


def load_review_state(
    connection: sqlite3.Connection, *, course_id: str, word_id: str
) -> dict[str, Any] | None:
    row = connection.execute(
        """
        SELECT course_id, word_id, due_at, interval_days, repetitions, ease,
               scheduler_version, last_reviewed_at
        FROM word_review_state
        WHERE course_id=? AND word_id=?
        """,
        (course_id, word_id),
    ).fetchone()
    return dict(row) if row is not None else None


@timed("database.list_due_reviews")
def list_due_reviews(
    connection: sqlite3.Connection,
    *,
    now: datetime | None = None,
    course_id: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    if limit < 1:
        raise ValueError("limit must be positive")
    now_text = _as_utc(now or datetime.now(UTC)).isoformat()
    query = """
        SELECT course_id, word_id, due_at, interval_days, repetitions, ease,
               scheduler_version, last_reviewed_at
        FROM word_review_state
        WHERE due_at <= ?
    """
    parameters: list[Any] = [now_text]
    if course_id is not None:
        query += " AND course_id = ?"
        parameters.append(course_id)
    query += " ORDER BY due_at, course_id, word_id LIMIT ?"
    parameters.append(limit)
    return [dict(row) for row in connection.execute(query, parameters).fetchall()]


@timed("database.progress_summary")
def get_progress_summary(connection: sqlite3.Connection, *, course_id: str) -> dict[str, int]:
    learned = connection.execute(
        """
        SELECT COUNT(DISTINCT word_id) FROM lesson_answers
        WHERE course_id=? AND is_correct=1
        """,
        (course_id,),
    ).fetchone()[0]
    due = connection.execute(
        """
        SELECT COUNT(*) FROM word_review_state
        WHERE course_id=? AND due_at <= ?
        """,
        (course_id, datetime.now(UTC).isoformat()),
    ).fetchone()[0]
    completed_lessons = connection.execute(
        """
        SELECT COUNT(*) FROM lesson_progress
        WHERE course_id=? AND completed=1
        """,
        (course_id,),
    ).fetchone()[0]
    return {
        "learned_words": learned,
        "due_words": due,
        "completed_lessons": completed_lessons,
    }


def get_app_setting(
    connection: sqlite3.Connection,
    key: str,
    *,
    default: str | None = None,
) -> str | None:
    row = connection.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row is not None else default


def set_app_setting(connection: sqlite3.Connection, key: str, value: str) -> None:
    connection.execute(
        """
        INSERT INTO app_settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """,
        (key, value),
    )
    connection.commit()


def list_recent_activity(
    connection: sqlite3.Connection,
    *,
    course_id: str,
    limit: int = 10,
) -> list[dict[str, Any]]:
    if limit < 1:
        raise ValueError("activity limit must be positive")
    return [
        dict(row)
        for row in connection.execute(
            """
            SELECT activity_type, course_id, activity_id, rating, occurred_at, title
            FROM (
                SELECT 'review' AS activity_type, course_id, word_id AS activity_id,
                       rating, occurred_at, NULL AS title
                FROM review_events
                WHERE course_id=?
                UNION ALL
                SELECT 'lesson' AS activity_type, progress.course_id, progress.pack_id,
                       NULL AS rating, COALESCE(progress.completed_at, progress.updated_at)
                           AS occurred_at,
                       catalog.title
                FROM lesson_progress AS progress
                LEFT JOIN lesson_catalog AS catalog
                  ON catalog.course_id=progress.course_id
                 AND catalog.pack_id=progress.pack_id
                WHERE progress.course_id=? AND progress.completed=1
            )
            ORDER BY occurred_at DESC
            LIMIT ?
            """,
            (course_id, course_id, limit),
        ).fetchall()
    ]


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
