from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect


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
    assert {"accounts", "review_events", "generation_jobs"} <= tables
    migration_engine.dispose()


def engine_from_database_url(url: str):
    from sqlalchemy import create_engine

    return create_engine(url)
