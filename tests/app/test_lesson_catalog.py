import json

import flet as ft

from app.main import build_lessons_page
from app.storage.database import connect
from app.storage.lesson_catalog import (
    list_catalog_courses,
    list_catalog_topics,
    refresh_lesson_catalog,
    search_lesson_catalog,
)


def test_five_thousand_lesson_catalog_is_indexed_and_paged(tmp_path) -> None:
    database_path = tmp_path / "catalog.sqlite3"
    connection = connect(database_path)
    try:
        lessons = [
            (
                "course",
                f"pack-{index}",
                f"Station lesson {index}",
                "Course",
                "Beginner",
                10,
            )
            for index in range(5000)
        ]
        connection.executemany(
            """
            INSERT INTO lesson_catalog
                (course_id, pack_id, title, course_title, proficiency_level, word_count,
                 pack_path, pack_mtime_ns, pack_size_bytes, course_path, course_mtime_ns,
                 course_size_bytes)
            VALUES (?, ?, ?, ?, ?, ?, 'packs/sample.json', 1, 1, 'course.json', 1, 1)
            """,
            lessons,
        )
        connection.executemany(
            """
            INSERT INTO lesson_catalog_terms (course_id, pack_id, term)
            VALUES (?, ?, 'station')
            """,
            [(lesson[0], lesson[1]) for lesson in lessons],
        )
        connection.commit()

        first_page, total = search_lesson_catalog(connection, query="station", limit=40)
        second_page, _ = search_lesson_catalog(
            connection,
            query="station",
            limit=40,
            offset=40,
        )
        query_plan = connection.execute(
            """
            EXPLAIN QUERY PLAN
            SELECT DISTINCT course_id, pack_id
            FROM lesson_catalog_terms INDEXED BY ix_lesson_catalog_terms_prefix
            WHERE term LIKE 'station%' COLLATE NOCASE
            """
        ).fetchall()
    finally:
        connection.close()

    assert total == 5000
    assert len(first_page) == len(second_page) == 40
    assert {item["pack_id"] for item in first_page}.isdisjoint(
        item["pack_id"] for item in second_page
    )
    assert any("ix_lesson_catalog_terms_prefix" in row[3] for row in query_plan)

    page = build_lessons_page(
        database_path=database_path,
        refresh_catalog=False,
    )
    stack = [page]
    list_view = None
    while stack:
        control = stack.pop()
        if isinstance(control, ft.ListView):
            list_view = control
            break
        stack.extend(getattr(control, "controls", []) or [])
        child = getattr(control, "content", None)
        if child is not None:
            stack.append(child)
    assert list_view is not None
    assert len(list_view.controls) == 40


def test_lesson_catalog_filters_course_topic_and_completion(tmp_path) -> None:
    connection = connect(tmp_path / "filters.sqlite3")
    try:
        connection.executemany(
            """
            INSERT INTO lesson_catalog
                (course_id, pack_id, title, course_title, proficiency_level, word_count,
                 pack_path, pack_mtime_ns, pack_size_bytes, course_path, course_mtime_ns,
                 course_size_bytes)
            VALUES (?, ?, ?, ?, 'Beginner', 5, 'packs/sample.json', 1, 1, 'course.json', 1, 1)
            """,
            [
                ("course-a", "travel", "Travel", "Course A"),
                ("course-a", "food", "Food", "Course A"),
                ("course-b", "travel", "Travel", "Course B"),
            ],
        )
        connection.executemany(
            "INSERT INTO lesson_catalog_topics (course_id, pack_id, topic) VALUES (?, ?, ?)",
            [
                ("course-a", "travel", "Travel"),
                ("course-a", "food", "Food"),
                ("course-b", "travel", "Travel"),
            ],
        )
        connection.execute(
            """
            INSERT INTO lesson_progress
                (course_id, pack_id, completed_exercises, total_exercises, completed, updated_at)
            VALUES ('course-a', 'travel', 5, 5, 1, '2027-01-01T00:00:00+00:00')
            """
        )
        connection.commit()

        completed, completed_count = search_lesson_catalog(
            connection,
            course_id="course-a",
            topic="travel",
            completion="completed",
        )
        incomplete, incomplete_count = search_lesson_catalog(
            connection,
            course_id="course-a",
            topic="Food",
            completion="incomplete",
        )
        courses = list_catalog_courses(connection)
        topics = list_catalog_topics(connection, course_id="course-a")
    finally:
        connection.close()

    assert completed_count == 1
    assert completed[0]["pack_id"] == "travel"
    assert incomplete_count == 1
    assert incomplete[0]["pack_id"] == "food"
    assert [course["course_id"] for course in courses] == ["course-a", "course-b"]
    assert topics == ["Food", "Travel"]


def test_catalog_refresh_indexes_pack_topics_and_course_tags(tmp_path) -> None:
    content_root = tmp_path / "content"
    course_directory = content_root / "courses/course-a"
    pack_directory = course_directory / "packs"
    pack_directory.mkdir(parents=True)
    (content_root / "manifest.json").write_text(
        json.dumps(
            {
                "courses": [
                    {
                        "id": "course-a",
                        "path": "courses/course-a/course.json",
                        "title": "Course A",
                        "content_version": "1.0.0",
                    }
                ],
                "packs": [
                    {
                        "id": "pack-a",
                        "course_id": "course-a",
                        "path": "courses/course-a/packs/pack-a.json",
                        "title": "Lesson A",
                        "content_version": "1.0.0",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (course_directory / "course.json").write_text(
        json.dumps({"title": "Course A", "tags": ["Course topic"]}),
        encoding="utf-8",
    )
    (pack_directory / "pack-a.json").write_text(
        json.dumps({"title": "Lesson A", "topics": ["Pack topic"], "target_words": []}),
        encoding="utf-8",
    )
    connection = connect(tmp_path / "topics.sqlite3")
    try:
        refresh_lesson_catalog(connection, content_root)
        topics = list_catalog_topics(connection, course_id="course-a")
        rows, count = search_lesson_catalog(connection, topic="Pack topic")
    finally:
        connection.close()

    assert topics == ["Course topic", "Pack topic"]
    assert count == 1
    assert rows[0]["pack_id"] == "pack-a"
