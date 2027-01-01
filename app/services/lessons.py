from __future__ import annotations

import json
import sqlite3
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.domain.answer_checking import any_answer_matches
from app.services.performance import timed
from app.storage.repositories import save_lesson_answer


@dataclass(frozen=True, slots=True)
class AnswerFeedback:
    is_correct: bool
    explanation: str
    accepted_answers: tuple[str, ...]
    lesson_complete: bool


@lru_cache(maxsize=4)
def _read_manifest(root: str, modified_ns: int, size: int) -> dict[str, Any]:
    del modified_ns, size
    return json.loads((Path(root) / "manifest.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=8)
def _load_lesson_bundle_cached(
    root: str,
    course_id: str,
    pack_id: str,
    content_version: str,
    manifest_modified_ns: int,
    manifest_size: int,
) -> dict[str, Any]:
    del content_version
    content_root = Path(root)
    manifest = _read_manifest(root, manifest_modified_ns, manifest_size)
    course_entry = next(
        (entry for entry in manifest["courses"] if entry["id"] == course_id),
        None,
    )
    pack_entry = next(
        (
            entry
            for entry in manifest["packs"]
            if entry["id"] == pack_id and entry["course_id"] == course_id
        ),
        None,
    )
    if course_entry is None or pack_entry is None:
        raise ValueError(f"lesson pack {pack_id!r} was not found for course {course_id!r}")

    course_path = content_root / course_entry["path"]
    course = json.loads(course_path.read_text(encoding="utf-8"))
    pack = json.loads((content_root / pack_entry["path"]).read_text(encoding="utf-8"))
    vocabulary_path = course_path.parent / course["vocabulary_file"]
    vocabulary = json.loads(vocabulary_path.read_text(encoding="utf-8"))
    return {
        "course": course,
        "pack": pack,
        "vocabulary": vocabulary,
    }


@timed("lesson.load_bundle")
def load_lesson_bundle(
    content_root: Path,
    *,
    course_id: str,
    pack_id: str,
) -> dict[str, Any]:
    root = content_root.resolve()
    manifest_path = root / "manifest.json"
    stat = manifest_path.stat()
    manifest = _read_manifest(str(root), stat.st_mtime_ns, stat.st_size)
    pack_entry = next(
        (
            entry
            for entry in manifest["packs"]
            if entry["id"] == pack_id and entry["course_id"] == course_id
        ),
        None,
    )
    course_entry = next(
        (entry for entry in manifest["courses"] if entry["id"] == course_id),
        None,
    )
    if pack_entry is None or course_entry is None:
        raise ValueError(f"lesson pack {pack_id!r} was not found for course {course_id!r}")
    version = str(pack_entry.get("content_version") or course_entry.get("content_version") or "")
    return deepcopy(
        _load_lesson_bundle_cached(
            str(root),
            course_id,
            pack_id,
            version,
            stat.st_mtime_ns,
            stat.st_size,
        )
    )


def clear_lesson_cache() -> None:
    _load_lesson_bundle_cached.cache_clear()
    _read_manifest.cache_clear()


@timed("lesson.submit_answer")
def submit_lesson_answer(
    connection: sqlite3.Connection,
    *,
    course_id: str,
    pack: dict[str, Any],
    exercise: dict[str, Any],
    answer: str,
    answered_at: datetime | None = None,
) -> AnswerFeedback:
    is_correct = any_answer_matches(answer, exercise["answers"])
    complete = save_lesson_answer(
        connection,
        course_id=course_id,
        pack_id=pack["id"],
        exercise_id=exercise["id"],
        word_id=exercise["vocabulary_id"],
        answer=answer,
        is_correct=is_correct,
        total_exercises=len(pack["exercises"]),
        answered_at=answered_at,
    )
    return AnswerFeedback(
        is_correct=is_correct,
        explanation=exercise["explanation"],
        accepted_answers=tuple(exercise["answers"]),
        lesson_complete=complete,
    )
