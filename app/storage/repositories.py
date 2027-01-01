from __future__ import annotations

import sqlite3
from typing import Any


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
