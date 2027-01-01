import sqlite3
from pathlib import Path

import pytest

import app.storage.database as database
from app.services.progress import record_review
from app.storage.database import connect
from app.storage.repositories import load_progress, load_review_state, save_progress


def test_progress_persists_across_connections(tmp_path) -> None:
    path = tmp_path / "app.db"
    first = connect(path)
    save_progress(first, "hello", repetitions=3, interval_days=7)
    first.close()

    second = connect(path)
    assert load_progress(second, "hello") == {
        "word_id": "hello",
        "repetitions": 3,
        "interval_days": 7,
    }
    second.close()


def test_review_event_and_scheduler_state_commit_together(tmp_path) -> None:
    connection = connect(tmp_path / "atomic.db")
    connection.execute(
        """
        CREATE TRIGGER fail_review_state
        BEFORE INSERT ON word_review_state
        BEGIN
            SELECT RAISE(ABORT, 'forced state write failure');
        END
        """
    )

    with pytest.raises(sqlite3.IntegrityError, match="forced state write failure"):
        record_review(
            connection,
            course_id="course-a",
            word_id="same-word",
            rating=4,
            device_id="test",
            event_id="will-rollback",
        )

    assert (
        connection.execute(
            "SELECT COUNT(*) FROM review_events WHERE event_id='will-rollback'"
        ).fetchone()[0]
        == 0
    )
    assert load_review_state(connection, course_id="course-a", word_id="same-word") is None
    connection.close()


def test_review_retries_are_idempotent_and_course_scoped(tmp_path) -> None:
    connection = connect(tmp_path / "review.db")
    first = record_review(
        connection,
        course_id="course-a",
        word_id="same-word",
        rating=4,
        device_id="test",
        event_id="stable-event",
    )
    repeated = record_review(
        connection,
        course_id="course-a",
        word_id="same-word",
        rating=4,
        device_id="test",
        event_id="stable-event",
    )
    record_review(
        connection,
        course_id="course-b",
        word_id="same-word",
        rating=5,
        device_id="test",
        event_id="other-course-event",
    )

    first_state = load_review_state(connection, course_id="course-a", word_id="same-word")
    second_state = load_review_state(connection, course_id="course-b", word_id="same-word")
    assert first.event_id == repeated.event_id
    assert first_state is not None and first_state["repetitions"] == 1
    assert second_state is not None and second_state["interval_days"] == 4
    assert connection.execute("SELECT COUNT(*) FROM review_events").fetchone()[0] == 2
    connection.close()


def test_database_migration_preserves_legacy_progress(tmp_path) -> None:
    database_path = tmp_path / "legacy.db"
    legacy = sqlite3.connect(database_path)
    legacy.execute(
        """
        CREATE TABLE learning_progress (
            word_id TEXT PRIMARY KEY,
            repetitions INTEGER NOT NULL,
            interval_days INTEGER NOT NULL
        )
        """
    )
    legacy.execute(
        "INSERT INTO learning_progress (word_id, repetitions, interval_days) VALUES (?, ?, ?)",
        ("existing-word", 3, 8),
    )
    legacy.commit()
    legacy.close()

    migrated = connect(database_path)
    state = load_review_state(
        migrated,
        course_id="legacy",
        word_id="existing-word",
    )
    assert state is not None
    assert state["repetitions"] == 3
    assert state["interval_days"] == 8
    migrated.close()


def test_file_database_initializes_schema_once_per_process(tmp_path, monkeypatch) -> None:
    original_initialize = database.initialize_database
    calls = 0

    def count_initialization(connection: sqlite3.Connection) -> None:
        nonlocal calls
        calls += 1
        original_initialize(connection)

    monkeypatch.setattr(database, "initialize_database", count_initialization)
    path = tmp_path / "initialize-once.db"
    connect(path).close()
    connect(path).close()

    assert calls == 1


def test_existing_catalog_database_migrates_to_settings_and_topics(tmp_path) -> None:
    database_path = tmp_path / "catalog-v2.sqlite3"
    migrations = Path(database.__file__).parent / "migrations"
    legacy = sqlite3.connect(database_path)
    legacy.executescript((migrations / "001_initial.sql").read_text(encoding="utf-8"))
    legacy.executescript((migrations / "002_lesson_catalog.sql").read_text(encoding="utf-8"))
    legacy.execute("PRAGMA user_version = 2")
    legacy.commit()
    legacy.close()

    migrated = connect(database_path)
    try:
        version = migrated.execute("PRAGMA user_version").fetchone()[0]
        columns = {row["name"] for row in migrated.execute("PRAGMA table_info(lesson_catalog)")}
        assert version == database.MIGRATION_VERSION
        assert "topics_indexed" in columns
        assert migrated.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_settings'"
        ).fetchone()
        assert migrated.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lesson_catalog_topics'"
        ).fetchone()
    finally:
        migrated.close()
