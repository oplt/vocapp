import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import flet as ft

from app.main import build_lesson_page, build_review_page, load_lesson_catalog, load_review_queue
from app.services.lessons import clear_lesson_cache, load_lesson_bundle, submit_lesson_answer
from app.storage.database import connect
from app.storage.repositories import (
    get_progress_summary,
    list_due_reviews,
    load_lesson_progress,
    load_review_state,
)

CONTENT_ROOT = Path(__file__).parents[2] / "app" / "assets" / "content"


def test_lesson_bundle_cache_is_bounded_by_manifest_version(tmp_path) -> None:
    content_root = tmp_path / "content"
    shutil.copytree(CONTENT_ROOT, content_root)
    lesson = load_lesson_catalog(content_root)[0]
    course_id = lesson["course"]["id"]
    pack_id = lesson["pack"]["id"]

    first = load_lesson_bundle(content_root, course_id=course_id, pack_id=pack_id)
    first["pack"]["title"] = "caller mutation"
    unchanged = load_lesson_bundle(content_root, course_id=course_id, pack_id=pack_id)
    assert unchanged["pack"]["title"] != "caller mutation"

    manifest_path = content_root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    pack_path = None
    for entry in manifest["packs"]:
        if entry["id"] == pack_id:
            entry["content_version"] = "1.0.1"
            pack_path = content_root / entry["path"]
    assert pack_path is not None
    pack = json.loads(pack_path.read_text(encoding="utf-8"))
    pack["title"] = "Updated lesson"
    pack_path.write_text(json.dumps(pack), encoding="utf-8")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    updated = load_lesson_bundle(content_root, course_id=course_id, pack_id=pack_id)
    assert updated["pack"]["title"] == "Updated lesson"
    clear_lesson_cache()


def test_offline_lesson_completion_persists_and_reviews_a_due_word(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(ft.Column, "update", lambda _self: None)
    database_path = tmp_path / "learner.sqlite3"
    lesson = load_lesson_catalog(CONTENT_ROOT)[0]
    course_id = lesson["course"]["id"]
    pack_id = lesson["pack"]["id"]
    bundle = load_lesson_bundle(CONTENT_ROOT, course_id=course_id, pack_id=pack_id)
    pack = bundle["pack"]
    now = datetime.now(UTC)
    as_of = now + timedelta(minutes=1)

    assert pack["paragraph"]
    assert pack["target_words"]

    first_connection = connect(database_path)
    for index, exercise in enumerate(pack["exercises"]):
        feedback = submit_lesson_answer(
            first_connection,
            course_id=course_id,
            pack=pack,
            exercise=exercise,
            answer=exercise["answers"][0],
            answered_at=now + timedelta(seconds=index),
        )
        assert feedback.is_correct
        assert feedback.explanation == exercise["explanation"]
        assert feedback.lesson_complete is (index == len(pack["exercises"]) - 1)
    first_connection.close()

    reopened_connection = connect(database_path)
    saved_progress = load_lesson_progress(
        reopened_connection,
        course_id=course_id,
        pack_id=pack_id,
    )
    assert saved_progress is not None
    assert saved_progress["completed"] is True
    assert saved_progress["completed_exercises"] == len(pack["exercises"])

    due_queue = load_review_queue(reopened_connection, CONTENT_ROOT, now=as_of)
    assert len(due_queue) == len(pack["exercises"])
    review_page = build_review_page(database_path, CONTENT_ROOT)
    assert "Again" in _text_values(review_page)
    assert due_queue[0]["word"]

    review_item = due_queue[0]
    good_button = _find_clickable_with_text(review_page, "Good")
    assert good_button is not None
    good_button.on_click(None)

    state = load_review_state(
        reopened_connection,
        course_id=review_item["course_id"],
        word_id=review_item["word_id"],
    )
    assert state is not None
    assert state["repetitions"] == 1
    assert state["interval_days"] == 1
    assert state["scheduler_version"] == 1
    review_event = reopened_connection.execute(
        """
        SELECT rating, course_id, word_id FROM review_events
        WHERE course_id=? AND word_id=?
        """,
        (review_item["course_id"], review_item["word_id"]),
    ).fetchone()
    assert review_event is not None
    assert review_event["rating"] == 4

    summary = get_progress_summary(reopened_connection, course_id=course_id)
    assert summary["learned_words"] == len(pack["exercises"])
    reopened_connection.close()

    final_connection = connect(database_path)
    assert len(list_due_reviews(final_connection, now=as_of)) == len(pack["exercises"]) - 1
    due_at = datetime.fromisoformat(state["due_at"])
    assert len(list_due_reviews(final_connection, now=due_at + timedelta(minutes=1))) == len(
        pack["exercises"]
    )
    resumed_lesson = build_lesson_page(
        course_id,
        pack_id,
        database_path=database_path,
        content_root=CONTENT_ROOT,
    )
    assert "Les afgerond" in _text_values(resumed_lesson)
    assert "Lees de tekst" in _text_values(resumed_lesson)
    final_connection.close()


def _text_values(control) -> list[str]:
    import flet as ft

    values = [control.value] if isinstance(control, ft.Text) else []
    for child in getattr(control, "controls", []) or []:
        values.extend(_text_values(child))
    child = getattr(control, "content", None)
    if child is not None:
        values.extend(_text_values(child))
    return values


def _find_clickable_with_text(control, text: str):
    pending = [control]
    while pending:
        current = pending.pop()
        if getattr(current, "on_click", None) is not None and text in _text_values(current):
            return current
        pending.extend(getattr(current, "controls", []) or [])
        child = getattr(current, "content", None)
        if child is not None:
            pending.append(child)
    return None
