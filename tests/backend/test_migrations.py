from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text


def test_migration_schema_contains_sync_and_generation(tmp_path, monkeypatch) -> None:
    database = tmp_path / "migration.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database}")
    from server.config import get_settings

    get_settings.cache_clear()

    backend = Path(__file__).resolve().parents[2] / "backend"
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "migrations"))
    command.upgrade(config, "head")

    migration_engine = engine_from_database_url(f"sqlite:///{database}")
    tables = set(inspect(migration_engine).get_table_names())
    assert {
        "accounts",
        "review_events",
        "generation_jobs",
        "generation_quotas",
        "generation_queue_capacity",
        "auth_email_tokens",
        "auth_rate_limits",
    } <= tables
    account_columns = {
        column["name"]: column for column in inspect(migration_engine).get_columns("accounts")
    }
    assert account_columns["email_verified"]["nullable"] is False
    assert account_columns["auth_version"]["nullable"] is False
    review_columns = {
        column["name"]: column for column in inspect(migration_engine).get_columns("review_events")
    }
    assert review_columns["feed_position"]["nullable"] is False
    assert any(
        constraint["name"] == "uq_account_feed_position"
        for constraint in inspect(migration_engine).get_unique_constraints("review_events")
    )
    job_columns = {
        column["name"]: column
        for column in inspect(migration_engine).get_columns("generation_jobs")
    }
    assert job_columns["worker_id"]["nullable"] is True
    assert job_columns["lease_expires_at"]["nullable"] is True
    assert job_columns["reserved_cost_units"]["nullable"] is False
    assert job_columns["provider_total_tokens"]["nullable"] is False
    assert job_columns["next_attempt_at"]["nullable"] is True
    with migration_engine.connect() as connection:
        assert (
            connection.scalar(text("SELECT active_jobs FROM generation_queue_capacity WHERE id=1"))
            == 0
        )
    migration_engine.dispose()


def test_sync_cursor_migration_backfills_existing_event_ids(tmp_path, monkeypatch) -> None:
    database = tmp_path / "migration-backfill.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database}")
    from server.config import get_settings

    get_settings.cache_clear()
    backend = Path(__file__).resolve().parents[2] / "backend"
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "migrations"))
    command.upgrade(config, "20270101_01")

    migration_engine = engine_from_database_url(f"sqlite:///{database}")
    with migration_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO accounts (id, email, password_hash, created_at)
                VALUES ('account', 'migration@example.com', 'hash', '2027-01-01T00:00:00')
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO generation_jobs
                    (id, account_id, course_id, target_language, explanation_language, topic,
                     words, status, attempt_count, max_attempts, cost_units, result_json,
                     error, created_at, started_at, finished_at)
                VALUES
                    ('job', 'account', 'course', 'en', 'de', 'topic',
                     '[]', 'running', 1, 2, 0, NULL, NULL,
                     '2027-01-01T00:00:00', '2027-01-01T00:00:00', NULL)
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO review_events
                    (id, account_id, event_id, course_id, word_id, rating, occurred_at,
                     device_id, payload, received_at)
                VALUES
                    (42, 'account', 'event', 'course', 'word', 4,
                     '2027-01-01T00:00:00', 'device', NULL, '2027-01-01T00:00:00')
                """
            )
        )
    command.upgrade(config, "head")

    with migration_engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT feed_position FROM review_events WHERE event_id='event'")
            )
            == 42
        )
        assert (
            connection.scalar(text("SELECT sync_feed_position FROM accounts WHERE id='account'"))
            == 42
        )
        hardened_account = connection.execute(
            text("SELECT email_verified, auth_version FROM accounts WHERE id='account'")
        ).one()
        assert hardened_account == (False, 1)
        recovered = connection.execute(
            text(
                "SELECT status, attempt_count, worker_id, reserved_cost_units "
                "FROM generation_jobs WHERE id='job'"
            )
        ).one()
        assert recovered == ("queued", 0, None, 2)
        quota = connection.execute(
            text(
                "SELECT spent_cost_units, reserved_cost_units FROM generation_quotas "
                "WHERE account_id='account'"
            )
        ).one()
        assert quota == (0, 2)
        assert (
            connection.scalar(text("SELECT active_jobs FROM generation_queue_capacity WHERE id=1"))
            == 1
        )
    migration_engine.dispose()


def engine_from_database_url(url: str):
    from sqlalchemy import create_engine

    return create_engine(url)
