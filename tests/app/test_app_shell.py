import asyncio
from types import SimpleNamespace

import flet as ft

from app.main import (
    _build_progress_page,
    build_lessons_page,
    build_navigation_bar,
    build_review_page,
    build_shell,
    filter_lessons,
    load_home_content,
    load_lesson_catalog,
)
from app.main import main as app_main
from app.services.progress import record_review
from app.storage.database import connect
from app.storage.repositories import get_app_setting


def text_values(control: ft.Control) -> list[str]:
    values = [control.value] if isinstance(control, ft.Text) else []
    children = getattr(control, "controls", None)
    if children:
        for child in children:
            values.extend(text_values(child))
    child = getattr(control, "content", None)
    if child is not None:
        values.extend(text_values(child))
    for name in ("title", "subtitle"):
        child = getattr(control, name, None)
        if isinstance(child, ft.Control):
            values.extend(text_values(child))
    return values


def test_build_shell_contains_home_dashboard_sections() -> None:
    shell = build_shell()

    assert isinstance(shell, ft.SafeArea)
    assert isinstance(shell.content, ft.Container)
    content = shell.content.content
    assert isinstance(content, ft.Column)
    assert len(content.controls) == 5
    assert any(
        greeting in text_values(content)
        for greeting in ("Goedemorgen", "Goedemiddag", "Goedenavond")
    )
    assert "Jouw voortgang" in text_values(content)
    assert f"0 / {load_home_content()['word_count']} woorden" in text_values(content)


def test_home_can_resume_a_lesson_for_the_selected_course() -> None:
    home = load_home_content(course_id="de-tr-demo")

    assert home["course"]["id"] == "de-tr-demo"
    assert home["pack"]["course_id"] == "de-tr-demo"


def test_navigation_bar_matches_home_sections() -> None:
    navigation = build_navigation_bar()

    assert isinstance(navigation, ft.NavigationBar)
    assert [destination.label for destination in navigation.destinations] == [
        "Today",
        "Lessons",
        "Review",
        "Progress",
    ]


def test_lessons_page_lists_bundled_packs_and_filter_chips() -> None:
    page = build_lessons_page()
    values = text_values(page)
    catalog = load_lesson_catalog()

    assert "Lessons" in values
    assert len(catalog) == 2
    for lesson in catalog:
        title = lesson["pack"]["title"].replace(" (demonstration)", "")
        assert title in values
    assert "Beginner" in values


def test_lessons_page_uses_demand_built_list_view(tmp_path) -> None:
    page = build_lessons_page(database_path=tmp_path / "catalog.sqlite3")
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
    assert list_view.build_controls_on_demand is True
    assert len(list_view.controls) == len(load_lesson_catalog())


def test_lessons_page_exposes_course_topic_and_completion_filters(tmp_path) -> None:
    page = build_lessons_page(database_path=tmp_path / "filters.sqlite3")
    stack = [page]
    dropdowns = {}
    list_view = None
    while stack:
        control = stack.pop()
        if isinstance(control, ft.Dropdown):
            dropdowns[control.label] = control
        if isinstance(control, ft.ListView):
            list_view = control
        stack.extend(getattr(control, "controls", []) or [])
        child = getattr(control, "content", None)
        if child is not None:
            stack.append(child)

    assert set(dropdowns) == {"Course", "Topic", "Completion"}
    assert "nl-en-demo" in {option.key for option in dropdowns["Course"].options}
    assert "demonstration" in {option.key for option in dropdowns["Topic"].options}
    assert "completed" in {option.key for option in dropdowns["Completion"].options}

    dropdowns["Course"].value = "de-tr-demo"
    dropdowns["Course"].on_select(SimpleNamespace(control=dropdowns["Course"]))
    assert list_view is not None
    assert len(list_view.controls) == 1
    assert "German basics" in " ".join(text_values(list_view.controls[0]))


def test_lesson_catalog_search_and_level_filter() -> None:
    catalog = load_lesson_catalog()

    assert len(filter_lessons(catalog, query="station")) == 1
    assert len(filter_lessons(catalog, level="Beginner")) == 2
    assert filter_lessons(catalog, query="does-not-exist") == []


def test_review_page_without_due_words_shows_empty_state(tmp_path) -> None:
    database_path = tmp_path / "review.sqlite3"
    page = build_review_page(database_path)
    values = text_values(page)

    assert isinstance(page, ft.SafeArea)
    assert "Er zijn nu geen woorden aan herhaling toe." in values


def test_progress_page_shows_recent_learning_history(tmp_path) -> None:
    database_path = tmp_path / "history.sqlite3"
    connection = connect(database_path)
    record_review(
        connection,
        course_id="nl-en-demo",
        word_id="train",
        rating=4,
        device_id="test",
    )
    connection.close()

    page = _build_progress_page(database_path, course_id="nl-en-demo")

    assert "Learning history" in text_values(page)
    assert "Review rated 4/5" in text_values(page)


def test_bottom_navigation_opens_the_offline_lesson(monkeypatch, tmp_path) -> None:
    class PageStub:
        def __init__(self) -> None:
            self.controls = []
            self.navigation_bar = None
            self.dialogs = []

        def add(self, control) -> None:
            self.controls.append(control)

        def update(self) -> None:
            pass

        def show_dialog(self, dialog) -> None:
            self.dialogs.append(dialog)

        def pop_dialog(self):
            return self.dialogs.pop() if self.dialogs else None

    monkeypatch.setenv("VOCAB_APP_DATA_DIR", str(tmp_path))
    page = PageStub()
    app_main(page)
    menu = page.appbar.actions[0]
    assert menu.tooltip == "Settings"
    assert [text_values(item.content)[0] for item in menu.items] == [
        "Course selection",
        "Offline storage",
        "Account & sync",
    ]

    menu.items[0].on_click(SimpleNamespace())
    course_dialog = page.dialogs[-1]
    course_dialog.content.value = "de-tr-demo"
    course_dialog.actions[1].on_click(SimpleNamespace())
    connection = connect(tmp_path / "vocab-learning-app" / "progress.sqlite3")
    try:
        assert get_app_setting(connection, "selected_course_id") == "de-tr-demo"
    finally:
        connection.close()
    assert "de · tr" in text_values(page.controls[0])

    menu.items[1].on_click(SimpleNamespace())
    assert page.dialogs[-1].title.value == "Offline storage"
    assert page.dialogs[-1].content.controls[0].title.value == "Bundled content"
    page.pop_dialog()
    menu.items[2].on_click(SimpleNamespace())
    assert page.dialogs[-1].title.value == "Account & sync"
    assert "optional" in page.dialogs[-1].content.value.lower()
    page.pop_dialog()

    asyncio.run(
        page.navigation_bar.on_change(SimpleNamespace(control=SimpleNamespace(selected_index=1)))
    )

    lesson = load_lesson_catalog()[0]
    lesson_title = lesson["pack"]["title"].replace(" (demonstration)", "")
    lesson_list_page = page.controls[0].content
    card_stack = [lesson_list_page]
    lesson_card = None
    while card_stack:
        control = card_stack.pop()
        if (
            isinstance(control, ft.Container)
            and control.on_click is not None
            and lesson_title in text_values(control)
        ):
            lesson_card = control
            break
        card_stack.extend(getattr(control, "controls", []) or [])
        child = getattr(control, "content", None)
        if child is not None:
            card_stack.append(child)

    assert lesson_card is not None
    asyncio.run(lesson_card.on_click(SimpleNamespace()))
    lesson_screen = page.controls[0].content
    assert "Lees de tekst" in text_values(lesson_screen)
    assert lesson["pack"]["paragraph"] in text_values(lesson_screen)
