from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Any

import flet as ft

from app.config import APP_TITLE
from app.services.lessons import load_lesson_bundle, submit_lesson_answer
from app.services.performance import configure_performance_logging, record_performance, timed
from app.services.progress import record_review
from app.storage.database import connect, default_database_path
from app.storage.lesson_catalog import (
    list_catalog_courses,
    list_catalog_levels,
    list_catalog_topics,
    refresh_lesson_catalog,
    search_lesson_catalog,
)
from app.storage.repositories import (
    get_app_setting,
    get_progress_summary,
    list_due_reviews,
    list_recent_activity,
    load_lesson_answers,
    load_lesson_progress_page,
    set_app_setting,
)

CONTENT_ROOT = Path(__file__).parent / "assets" / "content"

INK = "#202044"
MUTED = "#62677C"
PURPLE = "#302A78"
GREEN = "#078F78"
PALE_GREEN = "#E1F4E8"
PAGE_BACKGROUND = "#FAF9F6"
CARD_BACKGROUND = "#FFFFFF"


@timed("app.load_home_content")
def load_home_content(
    content_root: Path = CONTENT_ROOT,
    *,
    course_id: str | None = None,
    database_path: str | Path | None = None,
) -> dict[str, Any]:
    """Read the first bundled course and lesson for the offline home screen."""
    manifest = json.loads((content_root / "manifest.json").read_text(encoding="utf-8"))
    if not manifest["courses"]:
        raise ValueError("The bundled content manifest contains no courses.")

    course_entry = next(
        (entry for entry in manifest["courses"] if entry["id"] == course_id),
        None,
    )
    if course_id is not None and course_entry is None:
        raise ValueError(f"Unknown course ID: {course_id}")
    course_entry = course_entry or manifest["courses"][0]
    course_path = content_root / course_entry["path"]
    course = json.loads(course_path.read_text(encoding="utf-8"))
    vocabulary_path = course_path.parent / course["vocabulary_file"]
    vocabulary = json.loads(vocabulary_path.read_text(encoding="utf-8"))

    course_packs = [entry for entry in manifest["packs"] if entry["course_id"] == course["id"]]
    pack_entry = None
    if database_path is not None and course_packs:
        connection = connect(database_path)
        try:
            rows = connection.execute(
                """
                SELECT pack_id, completed FROM lesson_progress
                WHERE course_id=? AND completed=0
                ORDER BY updated_at DESC, pack_id
                """,
                (course["id"],),
            ).fetchall()
            incomplete_ids = {entry["id"] for entry in course_packs}
            partial_pack_id = next(
                (row["pack_id"] for row in rows if row["pack_id"] in incomplete_ids),
                None,
            )
            completed_ids = {
                row["pack_id"]
                for row in connection.execute(
                    """
                    SELECT pack_id FROM lesson_progress
                    WHERE course_id=? AND completed=1
                    """,
                    (course["id"],),
                )
            }
            next_pack_id = partial_pack_id or next(
                (entry["id"] for entry in course_packs if entry["id"] not in completed_ids),
                course_packs[0]["id"],
            )
            pack_entry = next(
                (entry for entry in course_packs if entry["id"] == next_pack_id),
                None,
            )
        finally:
            connection.close()
    pack_entry = pack_entry or (course_packs[0] if course_packs else None)
    pack = (
        json.loads((content_root / pack_entry["path"]).read_text(encoding="utf-8"))
        if pack_entry is not None
        else None
    )

    return {
        "course": course,
        "pack": pack,
        "word_count": len(vocabulary["entries"]),
    }


@timed("app.load_lesson_catalog")
def load_lesson_catalog(content_root: Path = CONTENT_ROOT) -> list[dict[str, Any]]:
    manifest = json.loads((content_root / "manifest.json").read_text(encoding="utf-8"))
    courses: dict[str, dict[str, Any]] = {}
    for entry in manifest["courses"]:
        course_path = content_root / entry["path"]
        course = json.loads(course_path.read_text(encoding="utf-8"))
        vocabulary = json.loads(
            (course_path.parent / course["vocabulary_file"]).read_text(encoding="utf-8")
        )
        courses[course["id"]] = {"course": course, "vocabulary": vocabulary}

    lessons: list[dict[str, Any]] = []
    for entry in manifest["packs"]:
        pack = json.loads((content_root / entry["path"]).read_text(encoding="utf-8"))
        course_data = courses.get(pack["course_id"])
        if course_data is not None:
            lessons.append(
                {
                    "pack": pack,
                    "course": course_data["course"],
                    "vocabulary": course_data["vocabulary"],
                    "word_count": len(pack["target_words"]),
                }
            )
    return lessons


@timed("app.load_review_queue")
def load_review_queue(
    connection: sqlite3.Connection,
    content_root: Path = CONTENT_ROOT,
    *,
    now: datetime | None = None,
    course_id: str | None = None,
) -> list[dict[str, str]]:
    lessons = load_lesson_catalog(content_root)
    lesson_by_word: dict[tuple[str, str], dict[str, Any]] = {}
    vocabulary_by_word: dict[tuple[str, str], dict[str, Any]] = {}
    surface_by_word: dict[tuple[str, str], str] = {}
    for lesson in lessons:
        lesson_course_id = lesson["course"]["id"]
        for entry in lesson["vocabulary"]["entries"]:
            vocabulary_by_word[(lesson_course_id, entry["id"])] = entry
        for target_word in lesson["pack"]["target_words"]:
            surface_by_word[(lesson_course_id, target_word["vocabulary_id"])] = target_word[
                "surface_form"
            ]
        for exercise in lesson["pack"]["exercises"]:
            lesson_by_word[(lesson_course_id, exercise["vocabulary_id"])] = lesson

    queue = []
    for state in list_due_reviews(connection, now=now, course_id=course_id):
        identity = (state["course_id"], state["word_id"])
        entry = vocabulary_by_word.get(identity)
        lesson = lesson_by_word.get(identity)
        if entry is None or lesson is None:
            continue
        course = lesson["course"]
        queue.append(
            {
                "word": surface_by_word.get(identity, entry["word"]),
                "translation": entry["translations"].get(
                    course["explanation_language"], entry["word"]
                ),
                "level": str(course.get("proficiency_level") or "Beginner").title(),
                "course_id": state["course_id"],
                "word_id": state["word_id"],
            }
        )
    return queue


@timed("app.filter_lessons")
def filter_lessons(
    lessons: list[dict[str, Any]],
    *,
    query: str = "",
    level: str = "Alle",
) -> list[dict[str, Any]]:
    normalized_query = query.strip().casefold()
    result = []
    for lesson in lessons:
        pack = lesson["pack"]
        course = lesson["course"]
        lesson_level = str(course.get("proficiency_level") or "Onbekend").title()
        searchable = " ".join(
            (
                pack.get("title", ""),
                course.get("title", ""),
                course.get("target_language", ""),
                course.get("explanation_language", ""),
            )
        ).casefold()
        if level != "Alle" and lesson_level != level:
            continue
        if normalized_query and normalized_query not in searchable:
            continue
        result.append(lesson)
    return result


def _text(
    value: str,
    *,
    size: int,
    color: str = INK,
    weight: ft.FontWeight | None = None,
) -> ft.Text:
    return ft.Text(value, size=size, color=color, weight=weight)


def _section_card(
    content: ft.Control,
    *,
    bgcolor: str = CARD_BACKGROUND,
    on_click: Any = None,
) -> ft.Container:
    return ft.Container(
        content=content,
        padding=14,
        bgcolor=bgcolor,
        border_radius=18,
        on_click=on_click,
    )


def _header() -> ft.Control:
    hour = datetime.now().hour
    greeting = "Goedemorgen" if hour < 12 else "Goedemiddag" if hour < 18 else "Goedenavond"
    return ft.Row(
        controls=[
            ft.Column(
                controls=[
                    _text(greeting, size=25, weight=ft.FontWeight.BOLD),
                    _text("Klaar om je woordenschat te oefenen?", size=13, color=MUTED),
                ],
                spacing=4,
                expand=True,
            ),
            ft.Container(
                content=ft.Column(
                    controls=[
                        _text("🏙️", size=38),
                        _text("🌷  🚲", size=22),
                    ],
                    spacing=-10,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                width=92,
                height=78,
                alignment=ft.Alignment.CENTER,
                bgcolor="#E4F2EF",
                border_radius=24,
            ),
        ],
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
        spacing=6,
    )


def _daily_lesson(pack: dict[str, Any] | None, on_click: Any = None) -> ft.Control:
    pack_title = (
        pack["title"].replace(" (demonstration)", "") if pack else "Nog geen les beschikbaar"
    )
    pack_size = len(pack["target_words"]) if pack else 0
    lesson_subtitle = f"{pack_size} woorden · offline beschikbaar"
    return _section_card(
        ft.Row(
            controls=[
                ft.Container(
                    content=_text("🛍️", size=34),
                    width=58,
                    height=58,
                    alignment=ft.Alignment.CENTER,
                    bgcolor="#F3E7CE",
                    border_radius=16,
                ),
                ft.Column(
                    controls=[
                        _text(
                            "JOUW DAGELIJKSE LES",
                            size=10,
                            color="#D8D5FF",
                            weight=ft.FontWeight.BOLD,
                        ),
                        _text(pack_title, size=17, color="#FFFFFF", weight=ft.FontWeight.BOLD),
                        _text(lesson_subtitle, size=11, color="#E1DFFC"),
                    ],
                    spacing=3,
                    expand=True,
                ),
                ft.Container(
                    content=ft.Icon(ft.Icons.PLAY_ARROW_ROUNDED, color=PURPLE, size=27),
                    width=42,
                    height=42,
                    alignment=ft.Alignment.CENTER,
                    bgcolor="#B8F1D7",
                    border_radius=14,
                ),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=11,
        ),
        bgcolor=PURPLE,
        on_click=on_click,
    )


def _review_card(due_count: int, on_click: Any = None) -> ft.Control:
    return _section_card(
        ft.Row(
            controls=[
                ft.Container(
                    content=_text("🗂️", size=30),
                    width=48,
                    height=48,
                    alignment=ft.Alignment.CENTER,
                    bgcolor="#C8EEE2",
                    border_radius=13,
                ),
                ft.Column(
                    controls=[
                        _text(
                            f"{due_count} woorden om te herhalen",
                            size=14,
                            weight=ft.FontWeight.BOLD,
                        ),
                        _text(
                            "Start een korte herhaalsessie."
                            if due_count
                            else "Je woorden komen hier zodra ze aan herhaling toe zijn.",
                            size=11,
                            color=MUTED,
                        ),
                    ],
                    spacing=3,
                    expand=True,
                ),
                ft.Icon(ft.Icons.CHEVRON_RIGHT, color=INK, size=22),
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=10,
        ),
        bgcolor=PALE_GREEN,
        on_click=on_click,
    )


def _metric(icon: str, value: str, label: str, *, color: str) -> ft.Container:
    return ft.Container(
        content=ft.Column(
            controls=[
                _text(icon, size=19, color=color),
                _text(value, size=15, weight=ft.FontWeight.BOLD),
                _text(label, size=10, color=MUTED),
            ],
            spacing=3,
        ),
        padding=10,
        expand=True,
        bgcolor="#F7F5F1",
        border_radius=13,
    )


def _progress(course: dict[str, Any], word_count: int, summary: dict[str, int]) -> ft.Control:
    level = str(course.get("proficiency_level") or "beginner").replace("_", " ").title()
    language_pair = f"{course['target_language']} · {course['explanation_language']}"
    learned_words = min(summary["learned_words"], word_count)
    percentage = round(learned_words / word_count * 100) if word_count else 0
    return _section_card(
        ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        _text("Jouw voortgang", size=14, weight=ft.FontWeight.BOLD),
                        ft.Container(
                            content=_text(level, size=10, color=GREEN, weight=ft.FontWeight.BOLD),
                            padding=ft.Padding.symmetric(horizontal=10, vertical=5),
                            bgcolor="#DDF2EC",
                            border_radius=12,
                        ),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                _text(language_pair, size=10, color=MUTED),
                ft.Row(
                    controls=[
                        ft.Container(
                            width=8,
                            height=8,
                            bgcolor=GREEN,
                            border_radius=8,
                        ),
                        _text(f"{learned_words} / {word_count} woorden", size=11, color=MUTED),
                        ft.Container(expand=True),
                        _text(f"{percentage}%", size=11, color=MUTED),
                    ],
                    spacing=6,
                ),
                ft.ProgressBar(
                    value=percentage / 100,
                    color=GREEN,
                    bgcolor="#E8E8E5",
                    bar_height=7,
                    border_radius=8,
                ),
                ft.Row(
                    controls=[
                        _metric(
                            "📚",
                            str(summary["completed_lessons"]),
                            "lessen afgerond",
                            color="#FF7E36",
                        ),
                        _metric("🌱", str(learned_words), "woorden geleerd", color=GREEN),
                        _metric("🎯", str(summary["due_words"]), "te herhalen", color="#6653D9"),
                    ],
                    spacing=8,
                ),
            ],
            spacing=9,
        )
    )


@timed("app.home_screen_open")
def build_shell(
    database_path: str | Path | None = None,
    *,
    course_id: str | None = None,
    on_start: Any = None,
    on_review: Any = None,
) -> ft.SafeArea:
    home = load_home_content(
        course_id=course_id,
        database_path=database_path,
    )
    connection = connect(database_path or ":memory:")
    try:
        summary = get_progress_summary(connection, course_id=home["course"]["id"])
    finally:
        connection.close()
    content = ft.Column(
        controls=[
            _header(),
            _daily_lesson(home["pack"], on_click=on_start),
            _review_card(summary["due_words"], on_click=on_review),
            _progress(home["course"], home["word_count"], summary),
            _text("Demonstratiecontent · werkt offline", size=10, color=MUTED),
        ],
        spacing=12,
        scroll=ft.ScrollMode.AUTO,
        expand=True,
    )
    return ft.SafeArea(
        content=ft.Container(
            content=content,
            padding=ft.Padding.only(left=16, right=16, top=12, bottom=8),
            bgcolor=PAGE_BACKGROUND,
            expand=True,
        ),
        expand=True,
    )


def _lesson_card(
    lesson: dict[str, Any],
    *,
    completed: bool = False,
    progress: dict[str, Any] | None = None,
    on_click: Any = None,
) -> ft.Container:
    pack = lesson["pack"]
    course = lesson["course"]
    progress = progress or {}
    completed_exercises = int(progress.get("completed_exercises") or 0)
    total_exercises = int(progress.get("total_exercises") or 0)
    progress_value = completed_exercises / total_exercises if total_exercises else float(completed)
    completion_label = (
        " · Afgerond"
        if completed
        else (
            f" · {completed_exercises}/{total_exercises} oefeningen" if completed_exercises else ""
        )
    )
    title = pack["title"].replace(" (demonstration)", "")
    course_name = course["title"].replace(" (demonstration)", "")
    return ft.Container(
        content=ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Container(
                            content=ft.Icon(ft.Icons.AUTO_STORIES, color=GREEN, size=23),
                            width=40,
                            height=40,
                            alignment=ft.Alignment.CENTER,
                            bgcolor="#DDF2E9",
                            border_radius=12,
                        ),
                        ft.Column(
                            controls=[
                                _text(title, size=13, weight=ft.FontWeight.BOLD),
                                _text(
                                    f"{lesson['word_count']} woorden · {course_name}"
                                    + completion_label,
                                    size=10,
                                    color=MUTED,
                                ),
                            ],
                            spacing=2,
                            expand=True,
                        ),
                        ft.Icon(ft.Icons.CHEVRON_RIGHT, color=INK, size=20),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=9,
                ),
                ft.Row(
                    controls=[
                        ft.Container(width=40),
                        ft.ProgressBar(
                            value=progress_value,
                            color=GREEN,
                            bgcolor="#E4E5E4",
                            bar_height=5,
                            border_radius=6,
                            expand=True,
                        ),
                        _text(f"{round(progress_value * 100)}%", size=9, color=MUTED),
                    ],
                    spacing=7,
                ),
            ],
            spacing=6,
        ),
        padding=10,
        bgcolor=CARD_BACKGROUND,
        border_radius=14,
        on_click=on_click,
    )


@timed("app.lesson_list_open")
def build_lessons_page(
    content_root: Path = CONTENT_ROOT,
    *,
    database_path: str | Path | None = None,
    on_open_lesson: Any = None,
    refresh_catalog: bool = True,
) -> ft.SafeArea:
    selected_course = "Alle"
    selected_level = "Alle"
    selected_topic = "Alle"
    selected_completion = "all"
    query = ""
    page_size = 40
    loaded_count = 0
    result_count = 0
    debounce_generation = 0
    loading_page = False
    catalog_refreshed = not refresh_catalog
    resolved_database_path = database_path or ":memory:"

    lesson_list = ft.ListView(
        spacing=8,
        expand=True,
        build_controls_on_demand=True,
        scroll_interval=250,
    )
    heading = ft.Text(size=13, color=INK, weight=ft.FontWeight.BOLD)
    filters = ft.Row(spacing=7, scroll=ft.ScrollMode.AUTO)
    filter_controls = ft.Row(spacing=7, scroll=ft.ScrollMode.AUTO)
    course_filter = ft.Dropdown(label="Course", value="Alle", width=175)
    topic_filter = ft.Dropdown(label="Topic", value="Alle", width=150)
    completion_filter = ft.Dropdown(
        label="Completion",
        value="all",
        width=150,
        options=[
            ft.DropdownOption(key="all", text="All status"),
            ft.DropdownOption(key="incomplete", text="Not completed"),
            ft.DropdownOption(key="completed", text="Completed"),
        ],
    )

    def select_level(level: str) -> None:
        nonlocal selected_level, debounce_generation
        debounce_generation += 1
        selected_level = level
        render(reset=True)

    def select_course(event: ft.ControlEvent) -> None:
        nonlocal selected_course, selected_topic, debounce_generation
        debounce_generation += 1
        selected_course = event.control.value or "Alle"
        selected_topic = "Alle"
        render(reset=True)

    def select_topic(event: ft.ControlEvent) -> None:
        nonlocal selected_topic, debounce_generation
        debounce_generation += 1
        selected_topic = event.control.value or "Alle"
        render(reset=True)

    def select_completion(event: ft.ControlEvent) -> None:
        nonlocal selected_completion, debounce_generation
        debounce_generation += 1
        selected_completion = event.control.value or "all"
        render(reset=True)

    course_filter.on_select = select_course
    topic_filter.on_select = select_topic
    completion_filter.on_select = select_completion

    def render(*, reset: bool) -> None:
        nonlocal loaded_count, result_count, loading_page, catalog_refreshed
        nonlocal selected_course, selected_topic
        if loading_page:
            return
        loading_page = True
        offset = 0 if reset else loaded_count
        connection = connect(resolved_database_path)
        try:
            if not catalog_refreshed:
                refresh_lesson_catalog(connection, content_root)
                catalog_refreshed = True
            levels = list_catalog_levels(connection) if reset else []
            courses = list_catalog_courses(connection) if reset else []
            topics = (
                list_catalog_topics(
                    connection,
                    course_id=None if selected_course == "Alle" else selected_course,
                )
                if reset
                else []
            )
            if reset:
                valid_courses = {course["course_id"] for course in courses}
                if selected_course != "Alle" and selected_course not in valid_courses:
                    selected_course = "Alle"
                if selected_topic != "Alle" and selected_topic not in set(topics):
                    selected_topic = "Alle"
            rows, total = search_lesson_catalog(
                connection,
                query=query,
                course_id=selected_course,
                level=selected_level,
                topic=selected_topic,
                completion=selected_completion,
                limit=page_size,
                offset=offset,
            )
            progress = load_lesson_progress_page(
                connection,
                [(row["course_id"], row["pack_id"]) for row in rows],
            )
        except Exception:
            loading_page = False
            raise
        finally:
            connection.close()

        if reset:
            loaded_count = 0
            result_count = total
            lesson_list.controls = []
        heading.value = (
            f"{selected_level}-lessen ({result_count})"
            if selected_level != "Alle"
            else f"Alle lessen ({result_count})"
        )
        for row in rows:
            identity = (row["course_id"], row["pack_id"])

            async def open_lesson(
                _event: ft.ControlEvent,
                course_id: str = row["course_id"],
                pack_id: str = row["pack_id"],
            ) -> None:
                if on_open_lesson is not None:
                    result = on_open_lesson(course_id, pack_id)
                    if asyncio.iscoroutine(result):
                        await result

            lesson_list.controls.append(
                _lesson_card(
                    {
                        "pack": {"id": row["pack_id"], "title": row["title"]},
                        "course": {"id": row["course_id"], "title": row["course_title"]},
                        "word_count": row["word_count"],
                    },
                    completed=bool(progress.get(identity, {}).get("completed")),
                    progress=progress.get(identity),
                    on_click=open_lesson,
                )
            )

        loaded_count += len(rows)
        if reset:
            filters.controls = []
            course_filter.options = [
                ft.DropdownOption(key="Alle", text="All courses"),
                *[
                    ft.DropdownOption(key=course["course_id"], text=course["course_title"])
                    for course in courses
                ],
            ]
            course_filter.value = selected_course
            topic_filter.options = [
                ft.DropdownOption(key="Alle", text="All topics"),
                *[ft.DropdownOption(key=topic, text=topic) for topic in topics],
            ]
            topic_filter.value = selected_topic
            completion_filter.value = selected_completion
            filter_controls.controls = [course_filter, topic_filter, completion_filter]
            for level in ["Alle", *levels]:
                is_selected = level == selected_level
                filters.controls.append(
                    ft.Container(
                        content=_text(
                            level,
                            size=10,
                            color="#FFFFFF" if is_selected else INK,
                            weight=ft.FontWeight.BOLD if is_selected else None,
                        ),
                        padding=ft.Padding.symmetric(horizontal=14, vertical=7),
                        bgcolor=PURPLE if is_selected else CARD_BACKGROUND,
                        border_radius=14,
                        on_click=lambda _event, value=level: select_level(value),
                    )
                )
        if not result_count:
            lesson_list.controls = [
                _section_card(_text("Geen lessen gevonden.", size=13, color=MUTED))
            ]
        loading_page = False

    def on_scroll(event: ft.OnScrollEvent) -> None:
        started = perf_counter()
        pixels = float(getattr(event, "pixels", 0) or 0)
        maximum = float(getattr(event, "max_scroll_extent", 0) or 0)
        if maximum > 0 and pixels >= maximum - 300 and loaded_count < result_count:
            render(reset=False)
        record_performance(
            "lesson_list.scroll",
            duration_ms=round((perf_counter() - started) * 1000, 2),
            pixels=round(pixels, 1),
            max_scroll_extent=round(maximum, 1),
            loaded_items=loaded_count,
            total_items=result_count,
        )

    async def on_search(event: ft.ControlEvent) -> None:
        nonlocal query, debounce_generation
        started = perf_counter()
        debounce_generation += 1
        generation = debounce_generation
        new_query = event.control.value or ""
        await asyncio.sleep(0.25)
        if generation != debounce_generation:
            return
        query = new_query
        render(reset=True)
        record_performance(
            "lesson_search.response",
            duration_ms=round((perf_counter() - started) * 1000, 2),
            result_count=result_count,
        )

    search = ft.TextField(
        hint_text="Zoek een les",
        prefix_icon=ft.Icons.SEARCH,
        text_size=12,
        height=42,
        content_padding=10,
        border_radius=13,
        border_color="#E7E3DB",
        bgcolor=CARD_BACKGROUND,
        on_change=on_search,
    )
    lesson_list.on_scroll = on_scroll
    render(reset=True)

    content = ft.Column(
        controls=[
            _text("Lessons", size=25, weight=ft.FontWeight.BOLD),
            search,
            filter_controls,
            filters,
            heading,
            lesson_list,
        ],
        spacing=10,
        expand=True,
    )
    return ft.SafeArea(
        content=ft.Container(
            content=content,
            padding=ft.Padding.only(left=16, right=16, top=12, bottom=8),
            bgcolor=PAGE_BACKGROUND,
            expand=True,
        ),
        expand=True,
    )


@timed("app.lesson_open")
def build_lesson_page(
    course_id: str,
    pack_id: str,
    *,
    database_path: str | Path,
    content_root: Path = CONTENT_ROOT,
    on_back: Any = None,
    on_review: Any = None,
    bundle: dict[str, Any] | None = None,
) -> ft.SafeArea:
    bundle = bundle or load_lesson_bundle(content_root, course_id=course_id, pack_id=pack_id)
    course = bundle["course"]
    pack = bundle["pack"]
    vocabulary = {entry["id"]: entry for entry in bundle["vocabulary"]["entries"]}
    connection = connect(database_path)
    try:
        saved_answers = load_lesson_answers(connection, course_id=course_id, pack_id=pack_id)
    finally:
        connection.close()

    exercises = pack["exercises"]
    index = next(
        (
            position
            for position, exercise in enumerate(exercises)
            if exercise["id"] not in saved_answers
        ),
        len(exercises),
    )
    lesson_title = pack["title"].replace(" (demonstration)", "")
    course_title = course["title"].replace(" (demonstration)", "")

    title = _text(lesson_title, size=19, weight=ft.FontWeight.BOLD)
    paragraph = _text(pack["paragraph"], size=14, color=INK)
    exercise_number = ft.Text(size=11, color=MUTED)
    exercise_prompt = ft.Text(size=16, color=INK, weight=ft.FontWeight.W_500)
    answer_input = ft.TextField(
        label="Jouw antwoord",
        text_size=14,
        border_radius=12,
        on_submit=lambda _event: check_answer(),
    )
    feedback = ft.Container(visible=False, padding=12, border_radius=12)
    check_button = ft.FilledButton(
        "Controleer", icon=ft.Icons.CHECK, on_click=lambda _event: check_answer()
    )
    next_button = ft.FilledButton("Volgende", icon=ft.Icons.ARROW_FORWARD, visible=False)
    exercise_panel = ft.Container(
        padding=14,
        bgcolor=CARD_BACKGROUND,
        border_radius=18,
        content=ft.Column(
            controls=[
                exercise_number,
                exercise_prompt,
                answer_input,
                feedback,
                ft.Row(controls=[check_button, next_button], alignment=ft.MainAxisAlignment.END),
            ],
            spacing=10,
        ),
    )
    progress_text = ft.Text(size=11, color=MUTED)
    progress_bar = ft.ProgressBar(
        color=GREEN,
        bgcolor="#E4E5E4",
        bar_height=6,
        border_radius=8,
    )
    page_column = ft.Column(spacing=12, scroll=ft.ScrollMode.AUTO, expand=True)

    async def navigate_back(_event: ft.ControlEvent) -> None:
        if on_back is not None:
            result = on_back()
            if asyncio.iscoroutine(result):
                await result

    def finish_lesson() -> None:
        progress_text.value = f"{len(exercises)} van {len(exercises)} oefeningen"
        progress_bar.value = 1
        exercise_panel.content = ft.Column(
            controls=[
                ft.Icon(ft.Icons.CHECK_CIRCLE, size=48, color=GREEN),
                _text("Les afgerond", size=21, weight=ft.FontWeight.BOLD),
                _text(
                    "Je antwoorden en reviewwoorden zijn lokaal opgeslagen.", size=13, color=MUTED
                ),
                ft.FilledButton(
                    "Bekijk reviewwoorden",
                    icon=ft.Icons.REFRESH,
                    on_click=lambda _event: on_review() if on_review is not None else None,
                ),
            ],
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=12,
        )

    def show_exercise() -> None:
        if index >= len(exercises):
            finish_lesson()
            return
        exercise = exercises[index]
        exercise_number.value = f"Oefening {index + 1} van {len(exercises)}"
        exercise_prompt.value = exercise["prompt"].replace("{{blank}}", "______")
        answer_input.value = ""
        answer_input.error_text = None
        answer_input.read_only = False
        answer_input.visible = True
        feedback.visible = False
        check_button.visible = True
        next_button.visible = False
        next_button.on_click = next_exercise
        progress_text.value = f"{index} van {len(exercises)} oefeningen"
        progress_bar.value = index / len(exercises)

    def check_answer() -> None:
        if index >= len(exercises) or not answer_input.value or not answer_input.value.strip():
            answer_input.error_text = "Vul eerst een antwoord in."
            page_column.update()
            return
        exercise = exercises[index]
        connection = connect(database_path)
        try:
            result = submit_lesson_answer(
                connection,
                course_id=course_id,
                pack=pack,
                exercise=exercise,
                answer=answer_input.value,
            )
        finally:
            connection.close()

        answer_input.read_only = True
        answer_input.error_text = None
        feedback.bgcolor = "#E0F4E9" if result.is_correct else "#FBE7E4"
        feedback.content = ft.Column(
            controls=[
                _text(
                    "Goed gedaan!" if result.is_correct else "Nog niet goed",
                    size=14,
                    color=GREEN if result.is_correct else "#A33D35",
                    weight=ft.FontWeight.BOLD,
                ),
                *(
                    []
                    if result.is_correct
                    else [
                        _text(
                            f"Juiste antwoord: {', '.join(result.accepted_answers)}",
                            size=12,
                            color=INK,
                        )
                    ]
                ),
                _text(result.explanation, size=12, color=INK),
            ],
            spacing=5,
        )
        feedback.visible = True
        check_button.visible = False
        next_button.visible = True
        if result.lesson_complete:
            next_button.text = "Afronden"
            next_button.icon = ft.Icons.CHECK
        else:
            next_button.text = "Volgende"
            next_button.icon = ft.Icons.ARROW_FORWARD
        progress_text.value = f"{index + 1} van {len(exercises)} oefeningen"
        progress_bar.value = (index + 1) / len(exercises)
        page_column.update()

    def next_exercise(_event: ft.ControlEvent | None = None) -> None:
        nonlocal index
        index += 1
        if index >= len(exercises):
            finish_lesson()
        else:
            show_exercise()
        page_column.update()

    word_controls = []
    for word in pack["target_words"]:
        entry = vocabulary.get(word["vocabulary_id"], {})
        translation = entry.get("translations", {}).get(course["explanation_language"], "")
        word_controls.append(
            ft.Container(
                content=ft.Column(
                    controls=[
                        _text(word["surface_form"], size=12, weight=ft.FontWeight.BOLD),
                        _text(translation, size=10, color=MUTED) if translation else ft.Container(),
                    ],
                    spacing=2,
                ),
                padding=9,
                bgcolor="#FFFFFF",
                border_radius=12,
            )
        )

    page_column.controls = [
        ft.Row(
            controls=[
                ft.IconButton(
                    icon=ft.Icons.ARROW_BACK,
                    icon_color=INK,
                    on_click=navigate_back,
                ),
                ft.Column(
                    controls=[
                        title,
                        _text(course_title, size=11, color=MUTED),
                    ],
                    spacing=0,
                    expand=True,
                ),
            ]
        ),
        _section_card(
            ft.Column(
                controls=[
                    _text("Lees de tekst", size=15, weight=ft.FontWeight.BOLD),
                    paragraph,
                ],
                spacing=8,
            )
        ),
        _text("Belangrijke woorden", size=15, weight=ft.FontWeight.BOLD),
        ft.Row(controls=word_controls, wrap=True, spacing=7, run_spacing=7),
        ft.Row(controls=[progress_text, ft.Container(expand=True)]),
        progress_bar,
        _text("Vul het ontbrekende woord in", size=15, weight=ft.FontWeight.BOLD),
        exercise_panel,
    ]
    show_exercise()
    return ft.SafeArea(
        content=ft.Container(
            content=page_column,
            padding=ft.Padding.only(left=14, right=14, top=8, bottom=8),
            bgcolor=PAGE_BACKGROUND,
            expand=True,
        ),
        expand=True,
    )


def build_review_page(
    database_path: str | Path | None = None,
    content_root: Path = CONTENT_ROOT,
    *,
    course_id: str | None = None,
    on_lessons: Any = None,
) -> ft.SafeArea:
    connection = connect(database_path or ":memory:")
    try:
        queue = load_review_queue(connection, content_root, course_id=course_id)
    finally:
        connection.close()
    current_index = 0

    title = _text("Review", size=25, weight=ft.FontWeight.BOLD)
    position = ft.Text(size=11, color=MUTED)
    percentage = ft.Text(size=11, color=MUTED)
    progress_bar = ft.ProgressBar(
        color=GREEN,
        bgcolor="#E4E5E4",
        bar_height=7,
        border_radius=8,
    )
    flashcard = ft.Container()
    actions = ft.Row(spacing=8)

    async def navigate_to_lessons(_event: ft.ControlEvent) -> None:
        if on_lessons is not None:
            result = on_lessons()
            if asyncio.iscoroutine(result):
                await result

    def finish_session() -> None:
        flashcard.content = ft.Column(
            controls=[
                ft.Icon(ft.Icons.CHECK_CIRCLE, size=54, color=GREEN),
                _text(
                    "Goed gedaan!" if queue else "Alles bijgewerkt",
                    size=21,
                    weight=ft.FontWeight.BOLD,
                ),
                _text(
                    "Je reviewantwoorden zijn opgeslagen."
                    if queue
                    else "Er zijn nu geen woorden aan herhaling toe.",
                    size=13,
                    color=MUTED,
                ),
            ],
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=12,
        )
        actions.controls = (
            [
                ft.TextButton(
                    "Naar lessen",
                    icon=ft.Icons.MENU_BOOK,
                    on_click=navigate_to_lessons,
                )
            ]
            if not queue
            else []
        )

    def show_card() -> None:
        if not queue:
            position.value = "0 woorden om te herhalen"
            percentage.value = "0%"
            progress_bar.value = 0
            finish_session()
            return
        item = queue[current_index]
        completed = current_index + 1
        percent = round(completed / len(queue) * 100)
        position.value = f"{completed} van {len(queue)}"
        percentage.value = f"{percent}%"
        progress_bar.value = completed / len(queue)
        flashcard.content = ft.Column(
            controls=[
                ft.Row(
                    controls=[
                        ft.Container(
                            content=_text(
                                item["level"], size=10, color=GREEN, weight=ft.FontWeight.BOLD
                            ),
                            padding=ft.Padding.symmetric(horizontal=10, vertical=5),
                            bgcolor="#DDF2EC",
                            border_radius=12,
                        ),
                        ft.Container(expand=True),
                        ft.IconButton(
                            icon=ft.Icons.VOLUME_UP_ROUNDED,
                            icon_color=INK,
                            disabled=True,
                            tooltip="Audio is nog niet beschikbaar",
                        ),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                ft.Container(expand=True),
                _text(item["word"], size=27, weight=ft.FontWeight.BOLD),
                ft.Divider(height=22, color="#D8D9DF"),
                _text(item["translation"], size=16, color=INK),
                ft.Container(
                    content=ft.Row(
                        controls=[
                            ft.Icon(ft.Icons.EVENT_AVAILABLE, size=48, color="#506EBB"),
                            ft.Icon(ft.Icons.CHECK_CIRCLE, size=27, color="#43C5A1"),
                        ],
                        alignment=ft.MainAxisAlignment.CENTER,
                        vertical_alignment=ft.CrossAxisAlignment.END,
                    ),
                    padding=12,
                ),
                ft.Container(expand=True),
            ],
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=8,
            expand=True,
        )
        flashcard.height = 285
        flashcard.padding = 14
        flashcard.bgcolor = CARD_BACKGROUND
        flashcard.border_radius = 18
        flashcard.shadow = ft.BoxShadow(
            blur_radius=8,
            color="#16000000",
            offset=ft.Offset(0, 3),
        )

    def rate_and_continue(rating: int) -> Any:
        nonlocal current_index
        if current_index >= len(queue):
            return None
        item = queue[current_index]
        connection = connect(database_path or ":memory:")
        try:
            record_review(
                connection,
                course_id=item["course_id"],
                word_id=item["word_id"],
                rating=rating,
                device_id="local-device",
                payload={"source": "review"},
            )
        finally:
            connection.close()
        current_index += 1
        if current_index >= len(queue):
            position.value = f"{len(queue)} van {len(queue)}"
            percentage.value = "100%"
            progress_bar.value = 1
            finish_session()
        else:
            show_card()
        page_column.update()

    rating_buttons = [
        ft.Container(
            content=ft.Column(
                controls=[
                    ft.Icon(icon, size=18, color=color),
                    _text(label, size=10, color=color, weight=ft.FontWeight.BOLD),
                ],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=4,
            ),
            padding=ft.Padding.symmetric(horizontal=8, vertical=9),
            bgcolor=background,
            border_radius=12,
            expand=True,
            on_click=lambda _event, score=rating: rate_and_continue(score),
        )
        for label, icon, color, background, rating in [
            ("Again", ft.Icons.REFRESH, "#B44A4A", "#F8DCDC", 0),
            ("Hard", ft.Icons.BAR_CHART, "#B76124", "#F7E0CB", 3),
            ("Good", ft.Icons.CHECK, "#188367", "#D7EFE2", 4),
            ("Easy", ft.Icons.DOUBLE_ARROW_ROUNDED, "#577632", "#E5F0D5", 5),
        ]
    ]
    actions.controls = rating_buttons if queue else []

    show_card()
    page_column = ft.Column(
        controls=[
            ft.Row(
                controls=[
                    title,
                    ft.Container(expand=True),
                ],
            ),
            ft.Row(
                controls=[position, ft.Container(expand=True), percentage],
            ),
            progress_bar,
            flashcard,
            actions,
            _text("Reviewvoortgang wordt lokaal opgeslagen.", size=10, color=MUTED),
        ],
        spacing=10,
        expand=True,
        scroll=ft.ScrollMode.AUTO,
    )
    return ft.SafeArea(
        content=ft.Container(
            content=page_column,
            padding=ft.Padding.only(left=14, right=14, top=10, bottom=8),
            bgcolor=PAGE_BACKGROUND,
            expand=True,
        ),
        expand=True,
    )


def build_navigation_bar(on_change: Any = None) -> ft.NavigationBar:
    return ft.NavigationBar(
        selected_index=0,
        bgcolor=PAGE_BACKGROUND,
        indicator_color="#E7E5FA",
        label_behavior=ft.NavigationBarLabelBehavior.ALWAYS_SHOW,
        on_change=on_change,
        destinations=[
            ft.NavigationBarDestination(
                icon=ft.Icons.HOME_OUTLINED, selected_icon=ft.Icons.HOME, label="Today"
            ),
            ft.NavigationBarDestination(
                icon=ft.Icons.MENU_BOOK_OUTLINED, selected_icon=ft.Icons.MENU_BOOK, label="Lessons"
            ),
            ft.NavigationBarDestination(
                icon=ft.Icons.REFRESH, selected_icon=ft.Icons.REFRESH, label="Review"
            ),
            ft.NavigationBarDestination(
                icon=ft.Icons.BAR_CHART_OUTLINED,
                selected_icon=ft.Icons.BAR_CHART,
                label="Progress",
            ),
        ],
    )


def _build_progress_page(
    database_path: str | Path,
    *,
    course_id: str,
) -> ft.SafeArea:
    home = load_home_content(course_id=course_id, database_path=database_path)
    connection = connect(database_path)
    try:
        summary = get_progress_summary(connection, course_id=home["course"]["id"])
        history = list_recent_activity(connection, course_id=home["course"]["id"])
    finally:
        connection.close()
    history_controls = []
    for item in history:
        if item["activity_type"] == "lesson":
            label = f"Completed {item['title'] or item['activity_id']}"
            icon = ft.Icons.MENU_BOOK
        else:
            label = f"Review rated {item['rating']}/5"
            icon = ft.Icons.REFRESH
        timestamp = (
            datetime.fromisoformat(item["occurred_at"]).astimezone().strftime("%b %d · %H:%M")
        )
        history_controls.append(
            ft.ListTile(
                leading=ft.Icon(icon, color=GREEN),
                title=_text(label, size=12, weight=ft.FontWeight.W_500),
                subtitle=_text(timestamp, size=10, color=MUTED),
                content_padding=ft.Padding.symmetric(horizontal=4, vertical=0),
            )
        )
    if not history_controls:
        history_controls.append(
            _text("Your learning activity will appear here.", size=12, color=MUTED)
        )
    content = ft.Column(
        controls=[
            _text("Progress", size=25, weight=ft.FontWeight.BOLD),
            _text(home["course"]["title"], size=14, color=MUTED),
            _progress(home["course"], home["word_count"], summary),
            _section_card(
                ft.Column(
                    controls=[
                        _text("Afgeronde lessen", size=13, color=MUTED),
                        _text(
                            str(summary["completed_lessons"]), size=24, weight=ft.FontWeight.BOLD
                        ),
                    ],
                    spacing=4,
                )
            ),
            _section_card(
                ft.Column(
                    controls=[
                        _text("Learning history", size=14, weight=ft.FontWeight.BOLD),
                        *history_controls,
                    ],
                    spacing=2,
                )
            ),
        ],
        spacing=12,
        expand=True,
        scroll=ft.ScrollMode.AUTO,
    )
    return ft.SafeArea(
        content=ft.Container(
            content=content,
            padding=16,
            bgcolor=PAGE_BACKGROUND,
            expand=True,
        ),
        expand=True,
    )


def _profile_menu(
    *,
    on_course_selection: Any,
    on_offline_storage: Any,
    on_account_sync: Any,
) -> ft.PopupMenuButton:
    def item(label: str, icon: ft.Icons, callback: Any) -> ft.PopupMenuItem:
        return ft.PopupMenuItem(
            content=ft.Row(
                controls=[
                    ft.Icon(icon, size=18),
                    _text(label, size=13),
                ],
                spacing=10,
            ),
            on_click=lambda _event: callback(),
        )

    return ft.PopupMenuButton(
        icon=ft.Icons.ACCOUNT_CIRCLE_OUTLINED,
        tooltip="Settings",
        items=[
            item("Course selection", ft.Icons.SCHOOL_OUTLINED, on_course_selection),
            item("Offline storage", ft.Icons.DOWNLOAD_OUTLINED, on_offline_storage),
            item("Account & sync", ft.Icons.CLOUD_SYNC_OUTLINED, on_account_sync),
        ],
    )


def _directory_size(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def _format_storage_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{size} B"
        value /= 1024
    return f"{value:.1f} GB"


@timed("app.startup")
def main(page: ft.Page) -> None:
    configure_performance_logging()
    database_path = default_database_path()
    manifest = json.loads((CONTENT_ROOT / "manifest.json").read_text(encoding="utf-8"))
    course_ids = [entry["id"] for entry in manifest["courses"]]
    if not course_ids:
        raise ValueError("The bundled content manifest contains no courses.")
    connection = connect(database_path)
    selected_course_id = get_app_setting(
        connection,
        "selected_course_id",
        default=course_ids[0],
    )
    if selected_course_id not in course_ids:
        selected_course_id = course_ids[0]
        set_app_setting(connection, "selected_course_id", selected_course_id)
    connection.close()
    course_titles = {
        entry["id"]: entry["title"].replace(" (demonstration)", "") for entry in manifest["courses"]
    }

    page.title = APP_TITLE
    page.theme_mode = ft.ThemeMode.LIGHT
    page.bgcolor = PAGE_BACKGROUND
    page_content = ft.Container(expand=True)

    async def open_lesson(course_id: str, pack_id: str) -> None:
        bundle = await asyncio.to_thread(
            load_lesson_bundle,
            CONTENT_ROOT,
            course_id=course_id,
            pack_id=pack_id,
        )
        page.navigation_bar.selected_index = 1
        page_content.content = build_lesson_page(
            course_id,
            pack_id,
            database_path=database_path,
            on_back=show_lessons,
            on_review=show_review,
            bundle=bundle,
        )
        page.update()

    def show_home() -> None:
        page.navigation_bar.selected_index = 0
        home = load_home_content(
            course_id=selected_course_id,
            database_path=database_path,
        )
        first_pack = home["pack"]

        async def start_home_lesson(_event: ft.ControlEvent) -> None:
            if first_pack is not None:
                await open_lesson(home["course"]["id"], first_pack["id"])

        page_content.content = build_shell(
            database_path,
            course_id=selected_course_id,
            on_start=start_home_lesson,
            on_review=show_review,
        )
        page.update()

    async def show_lessons() -> None:
        def refresh_catalog() -> None:
            catalog_connection = connect(database_path)
            try:
                refresh_lesson_catalog(catalog_connection, CONTENT_ROOT)
            finally:
                catalog_connection.close()

        await asyncio.to_thread(refresh_catalog)
        page.navigation_bar.selected_index = 1
        page_content.content = build_lessons_page(
            database_path=database_path,
            on_open_lesson=open_lesson,
            refresh_catalog=False,
        )
        page.update()

    def show_review() -> None:
        page.navigation_bar.selected_index = 2
        page_content.content = build_review_page(
            database_path,
            course_id=selected_course_id,
            on_lessons=show_lessons,
        )
        page.update()

    def show_progress() -> None:
        page.navigation_bar.selected_index = 3
        page_content.content = _build_progress_page(
            database_path,
            course_id=selected_course_id,
        )
        page.update()

    def close_dialog(_event: ft.ControlEvent | None = None) -> None:
        page.pop_dialog()

    def show_course_picker() -> None:
        course_dropdown = ft.Dropdown(
            label="Course",
            value=selected_course_id,
            options=[
                ft.DropdownOption(key=course_id, text=title)
                for course_id, title in course_titles.items()
            ],
            width=320,
        )

        def save_course(_event: ft.ControlEvent) -> None:
            nonlocal selected_course_id
            new_course_id = course_dropdown.value
            if new_course_id not in course_titles:
                raise ValueError("Choose a course from the available courses.")
            connection = connect(database_path)
            try:
                set_app_setting(connection, "selected_course_id", new_course_id)
            finally:
                connection.close()
            selected_course_id = new_course_id
            page.pop_dialog()
            show_home()

        page.show_dialog(
            ft.AlertDialog(
                modal=True,
                title=_text("Course selection", size=18, weight=ft.FontWeight.BOLD),
                content=course_dropdown,
                actions=[
                    ft.TextButton("Cancel", on_click=close_dialog),
                    ft.FilledButton("Save", on_click=save_course),
                ],
                actions_alignment=ft.MainAxisAlignment.END,
            )
        )

    def show_offline_storage() -> None:
        data_directory = Path(database_path).parent
        downloaded_directory = data_directory / "content"
        database_size = Path(database_path).stat().st_size if Path(database_path).exists() else 0
        content_size = _directory_size(CONTENT_ROOT)
        downloaded_size = _directory_size(downloaded_directory)
        page.show_dialog(
            ft.AlertDialog(
                modal=True,
                title=_text("Offline storage", size=18, weight=ft.FontWeight.BOLD),
                content=ft.Column(
                    controls=[
                        ft.ListTile(
                            leading=ft.Icon(ft.Icons.MENU_BOOK, color=GREEN),
                            title=_text("Bundled content", size=13),
                            subtitle=_text(
                                _format_storage_size(content_size), size=11, color=MUTED
                            ),
                        ),
                        ft.ListTile(
                            leading=ft.Icon(ft.Icons.DOWNLOAD, color=GREEN),
                            title=_text("Downloaded content", size=13),
                            subtitle=_text(
                                f"{_format_storage_size(downloaded_size)} · {downloaded_directory}",
                                size=10,
                                color=MUTED,
                            ),
                        ),
                        ft.ListTile(
                            leading=ft.Icon(ft.Icons.STORAGE, color=GREEN),
                            title=_text("Progress database", size=13),
                            subtitle=_text(
                                _format_storage_size(database_size), size=11, color=MUTED
                            ),
                        ),
                    ],
                    tight=True,
                    width=360,
                    height=210,
                ),
                actions=[ft.TextButton("Done", on_click=close_dialog)],
                actions_alignment=ft.MainAxisAlignment.END,
            )
        )

    def show_account_sync() -> None:
        page.show_dialog(
            ft.AlertDialog(
                modal=True,
                title=_text("Account & sync", size=18, weight=ft.FontWeight.BOLD),
                content=_text(
                    "Account sync is optional. No account is connected; lessons and progress "
                    "continue to work offline on this device.",
                    size=13,
                    color=MUTED,
                ),
                actions=[ft.TextButton("Done", on_click=close_dialog)],
                actions_alignment=ft.MainAxisAlignment.END,
            )
        )

    async def navigate(event: ft.ControlEvent) -> None:
        destinations = (show_home, show_lessons, show_review, show_progress)
        result = destinations[event.control.selected_index]()
        if asyncio.iscoroutine(result):
            await result

    page.navigation_bar = build_navigation_bar(on_change=navigate)
    page.appbar = ft.AppBar(
        title=ft.Text(APP_TITLE, size=16, weight=ft.FontWeight.BOLD),
        actions=[
            _profile_menu(
                on_course_selection=show_course_picker,
                on_offline_storage=show_offline_storage,
                on_account_sync=show_account_sync,
            )
        ],
        bgcolor=PAGE_BACKGROUND,
        elevation=0,
    )
    initial_home = load_home_content(
        course_id=selected_course_id,
        database_path=database_path,
    )

    async def start_initial_lesson(_event: ft.ControlEvent) -> None:
        if initial_home["pack"] is not None:
            await open_lesson(selected_course_id, initial_home["pack"]["id"])

    page_content.content = build_shell(
        database_path,
        course_id=selected_course_id,
        on_start=start_initial_lesson,
        on_review=show_review,
    )
    page.add(page_content)


if __name__ == "__main__":
    ft.run(main)
