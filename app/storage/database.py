from __future__ import annotations

import os
import sqlite3
import sys
import threading
from pathlib import Path

from app.config import APP_NAME
from app.services.performance import timed

MIGRATION_VERSION = 3
_initialized_paths: set[Path] = set()
_initialization_lock = threading.Lock()


def default_database_path() -> Path:
    configured_directory = os.environ.get("VOCAB_APP_DATA_DIR")
    if configured_directory:
        data_directory = Path(configured_directory).expanduser()
    elif sys.platform == "darwin":
        data_directory = Path.home() / "Library" / "Application Support"
    elif os.name == "nt":
        data_directory = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    else:
        data_directory = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    return data_directory / APP_NAME / "progress.sqlite3"


@timed("database.connect")
def connect(database_path: str | Path) -> sqlite3.Connection:
    if str(database_path) == ":memory:":
        path: str | Path = ":memory:"
        initialize = True
    else:
        path = Path(database_path).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        initialized_path = path.resolve()
        initialize = initialized_path not in _initialized_paths
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 10000")
    if initialize:
        if path == ":memory:":
            initialize_database(connection)
        else:
            with _initialization_lock:
                if initialized_path not in _initialized_paths:
                    initialize_database(connection)
                    _initialized_paths.add(initialized_path)
    return connection


@timed("database.initialize")
def initialize_database(connection: sqlite3.Connection) -> None:
    version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    if version > MIGRATION_VERSION:
        raise RuntimeError(f"database schema version {version} is newer than supported")
    if version == MIGRATION_VERSION:
        return

    migrations = Path(__file__).parent / "migrations"
    migration_names = {
        1: "001_initial.sql",
        2: "002_lesson_catalog.sql",
        3: "003_app_settings_topics.sql",
    }
    for target_version in range(version + 1, MIGRATION_VERSION + 1):
        migration_path = migrations / migration_names[target_version]
        connection.executescript(migration_path.read_text(encoding="utf-8"))

        if target_version == 1:
            legacy_table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='learning_progress'"
            ).fetchone()
            if legacy_table is not None:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO word_review_state
                        (course_id, word_id, due_at, interval_days, repetitions, ease,
                         scheduler_version)
                    SELECT 'legacy', word_id,
                           strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'),
                           interval_days, repetitions, 2.5, 1
                    FROM learning_progress
                    """
                )
        connection.execute(f"PRAGMA user_version = {target_version}")
        connection.commit()
