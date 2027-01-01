from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from app.services.performance import timed

_TOKEN_PATTERN = re.compile(r"[^\W_]+", re.UNICODE)


@timed("catalog.refresh")
def refresh_lesson_catalog(
    connection: sqlite3.Connection,
    content_root: Path,
) -> None:
    root = content_root.resolve()
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    course_entries = {
        entry["id"]: entry
        for entry in manifest["courses"]
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    }
    existing = {
        (row["course_id"], row["pack_id"]): row
        for row in connection.execute(
            """
            SELECT course_id, pack_id, pack_path, pack_mtime_ns, pack_size_bytes,
                   course_path, course_mtime_ns, course_size_bytes, content_version,
                   topics_indexed
            FROM lesson_catalog
            """
        )
    }
    course_cache: dict[str, tuple[dict[str, Any], Path, int, int]] = {}
    retained: set[tuple[str, str]] = set()
    updates: list[tuple[tuple[Any, ...], tuple[str, str], set[str], set[str]]] = []
    for pack_entry in manifest["packs"]:
        if not isinstance(pack_entry, dict):
            continue
        course_id = pack_entry.get("course_id")
        pack_id = pack_entry.get("id")
        if not isinstance(course_id, str):
            continue
        course_entry = course_entries.get(course_id)
        pack_relative_path = pack_entry.get("path")
        if (
            course_entry is None
            or not isinstance(pack_id, str)
            or not isinstance(pack_relative_path, str)
            or not isinstance(course_entry.get("path"), str)
        ):
            continue

        pack_path = (root / pack_relative_path).resolve()
        course_path = (root / course_entry["path"]).resolve()
        pack_stat = pack_path.stat()
        course_stat = course_path.stat()
        identity = (course_id, pack_id)
        retained.add(identity)
        previous = existing.get(identity)
        content_version = str(
            pack_entry.get("content_version") or course_entry.get("content_version") or ""
        )
        source_unchanged = (
            previous is not None
            and previous["pack_path"] == pack_relative_path
            and previous["pack_mtime_ns"] == pack_stat.st_mtime_ns
            and previous["pack_size_bytes"] == pack_stat.st_size
            and previous["course_path"] == course_entry["path"]
            and previous["course_mtime_ns"] == course_stat.st_mtime_ns
            and previous["course_size_bytes"] == course_stat.st_size
            and previous["content_version"] == content_version
            and previous["topics_indexed"]
        )
        if source_unchanged:
            continue

        if course_id not in course_cache:
            course = json.loads(course_path.read_text(encoding="utf-8"))
            course_cache[course_id] = (
                course,
                course_path,
                course_stat.st_mtime_ns,
                course_stat.st_size,
            )
        course, _, course_mtime_ns, course_size_bytes = course_cache[course_id]
        pack = json.loads(pack_path.read_text(encoding="utf-8"))
        level = str(course.get("proficiency_level") or "Onbekend").title()
        values = (
            course_id,
            pack_id,
            str(pack.get("title") or ""),
            str(course.get("title") or ""),
            level,
            len(pack.get("target_words", [])),
            pack_relative_path,
            pack_stat.st_mtime_ns,
            pack_stat.st_size,
            course_entry["path"],
            course_mtime_ns,
            course_size_bytes,
            content_version,
        )
        terms = {
            token.casefold()
            for value in (
                pack.get("title", ""),
                course.get("title", ""),
                course.get("target_language", ""),
                course.get("explanation_language", ""),
                level,
                *(pack.get("topics") or []),
                *(course.get("tags") or []),
            )
            if isinstance(value, str)
            for token in _TOKEN_PATTERN.findall(value)
        }
        topic_labels = {
            value.casefold(): value
            for value in [*(pack.get("topics") or []), *(course.get("tags") or [])]
            if isinstance(value, str) and value.strip()
        }
        updates.append((values, identity, terms, set(topic_labels.values())))

    connection.execute("BEGIN IMMEDIATE")
    try:
        for values, identity, terms, topics in updates:
            connection.execute(
                """
                INSERT INTO lesson_catalog (
                    course_id, pack_id, title, course_title, proficiency_level, word_count,
                    pack_path, pack_mtime_ns, pack_size_bytes, course_path, course_mtime_ns,
                    course_size_bytes, content_version, topics_indexed
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(course_id, pack_id) DO UPDATE SET
                    title=excluded.title,
                    course_title=excluded.course_title,
                    proficiency_level=excluded.proficiency_level,
                    word_count=excluded.word_count,
                    pack_path=excluded.pack_path,
                    pack_mtime_ns=excluded.pack_mtime_ns,
                    pack_size_bytes=excluded.pack_size_bytes,
                    course_path=excluded.course_path,
                    course_mtime_ns=excluded.course_mtime_ns,
                    course_size_bytes=excluded.course_size_bytes,
                    content_version=excluded.content_version,
                    topics_indexed=1
                """,
                values,
            )
            connection.execute(
                "DELETE FROM lesson_catalog_terms WHERE course_id=? AND pack_id=?",
                identity,
            )
            connection.executemany(
                """
                INSERT INTO lesson_catalog_terms (course_id, pack_id, term)
                VALUES (?, ?, ?)
                """,
                [(*identity, term) for term in terms],
            )
            connection.execute(
                "DELETE FROM lesson_catalog_topics WHERE course_id=? AND pack_id=?",
                identity,
            )
            connection.executemany(
                """
                INSERT INTO lesson_catalog_topics (course_id, pack_id, topic)
                VALUES (?, ?, ?)
                """,
                [(*identity, topic) for topic in topics],
            )
        if retained:
            connection.execute(
                """
                CREATE TEMP TABLE IF NOT EXISTS active_lesson_catalog_ids (
                    course_id, pack_id, PRIMARY KEY(course_id, pack_id)
                )
                """
            )
            connection.execute("DELETE FROM active_lesson_catalog_ids")
            connection.executemany(
                "INSERT INTO active_lesson_catalog_ids (course_id, pack_id) VALUES (?, ?)",
                retained,
            )
            connection.execute(
                """
                DELETE FROM lesson_catalog
                WHERE NOT EXISTS (
                    SELECT 1 FROM active_lesson_catalog_ids active
                    WHERE active.course_id=lesson_catalog.course_id
                      AND active.pack_id=lesson_catalog.pack_id
                )
                """
            )
        else:
            connection.execute("DELETE FROM lesson_catalog")
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def list_catalog_levels(connection: sqlite3.Connection) -> list[str]:
    return [
        row[0]
        for row in connection.execute(
            "SELECT DISTINCT proficiency_level FROM lesson_catalog ORDER BY proficiency_level"
        )
    ]


def list_catalog_courses(connection: sqlite3.Connection) -> list[dict[str, str]]:
    return [
        dict(row)
        for row in connection.execute(
            """
            SELECT DISTINCT course_id, course_title
            FROM lesson_catalog
            ORDER BY course_title, course_id
            """
        )
    ]


def list_catalog_topics(
    connection: sqlite3.Connection,
    *,
    course_id: str | None = None,
) -> list[str]:
    if course_id is None:
        query = "SELECT DISTINCT topic FROM lesson_catalog_topics ORDER BY topic COLLATE NOCASE"
        parameters: tuple[str, ...] = ()
    else:
        query = """
            SELECT DISTINCT topic FROM lesson_catalog_topics
            WHERE course_id=? ORDER BY topic COLLATE NOCASE
        """
        parameters = (course_id,)
    return [row[0] for row in connection.execute(query, parameters)]


@timed("catalog.search")
def search_lesson_catalog(
    connection: sqlite3.Connection,
    *,
    query: str = "",
    course_id: str = "Alle",
    level: str = "Alle",
    topic: str = "Alle",
    completion: str = "all",
    limit: int = 40,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    if limit < 1 or offset < 0:
        raise ValueError("catalog page limit must be positive and offset non-negative")
    if completion not in {"all", "incomplete", "completed"}:
        raise ValueError("completion must be all, incomplete, or completed")
    tokens = _TOKEN_PATTERN.findall(query.casefold())
    clauses = []
    search_parameters = [f"{token}%" for token in tokens]
    if course_id != "Alle":
        clauses.append("catalog.course_id = ?")
    if level != "Alle":
        clauses.append("catalog.proficiency_level = ?")
    if topic != "Alle":
        clauses.append(
            """
            EXISTS (
                SELECT 1 FROM lesson_catalog_topics selected_topic
                WHERE selected_topic.course_id=catalog.course_id
                  AND selected_topic.pack_id=catalog.pack_id
                  AND selected_topic.topic=? COLLATE NOCASE
            )
            """
        )
    if completion == "completed":
        clauses.append(
            """
            EXISTS (
                SELECT 1 FROM lesson_progress progress
                WHERE progress.course_id=catalog.course_id
                  AND progress.pack_id=catalog.pack_id
                  AND progress.completed=1
            )
            """
        )
    elif completion == "incomplete":
        clauses.append(
            """
            NOT EXISTS (
                SELECT 1 FROM lesson_progress progress
                WHERE progress.course_id=catalog.course_id
                  AND progress.pack_id=catalog.pack_id
                  AND progress.completed=1
            )
            """
        )
    if tokens:
        first_match = """
            (
                SELECT DISTINCT course_id, pack_id
                FROM lesson_catalog_terms INDEXED BY ix_lesson_catalog_terms_prefix
                WHERE term LIKE ? COLLATE NOCASE
            ) AS match_0
        """
        from_clause = f" FROM {first_match}"
        for index in range(1, len(tokens)):
            from_clause += f"""
                JOIN (
                    SELECT DISTINCT course_id, pack_id
                    FROM lesson_catalog_terms INDEXED BY ix_lesson_catalog_terms_prefix
                    WHERE term LIKE ?
                ) AS match_{index}
                USING (course_id, pack_id)
            """
        from_clause += """
            JOIN lesson_catalog AS catalog USING (course_id, pack_id)
        """
    else:
        from_clause = " FROM lesson_catalog AS catalog"
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    parameters: list[Any] = [*search_parameters]
    if course_id != "Alle":
        parameters.append(course_id)
    if level != "Alle":
        parameters.append(level)
    if topic != "Alle":
        parameters.append(topic)
    total = connection.execute(
        f"SELECT COUNT(*){from_clause}{where}",
        parameters,
    ).fetchone()[0]
    rows = connection.execute(
        """
        SELECT catalog.course_id, catalog.pack_id, catalog.title, catalog.course_title,
               catalog.proficiency_level, catalog.word_count
        """
        + from_clause
        + where
        + " ORDER BY catalog.title, catalog.course_title, catalog.course_id, catalog.pack_id "
        "LIMIT ? OFFSET ?",
        [*parameters, limit, offset],
    ).fetchall()
    return [dict(row) for row in rows], total
