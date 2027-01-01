"""JSON Schema, model, and cross-document validation for content bundles."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from vocab_content_contract.validation import (
    ContentContractError,
    parse_content_model,
)
from vocab_content_contract.validation import (
    validate_course_vocabulary as validate_shared_course_vocabulary,
)
from vocab_content_contract.validation import (
    validate_pack_for_course as validate_shared_pack_for_course,
)

from vocab_generator.models import (
    SCHEMA_VERSION,
    Course,
    LessonPack,
    Manifest,
    ManifestCourseEntry,
    ManifestPackEntry,
    Vocabulary,
    ensure_languages_compatible,
)

DEFAULT_SCHEMA_DIR = Path(__file__).resolve().parents[2] / "content" / "schemas"


class ContentValidationError(ValueError):
    """Raised when one or more content validation rules fail."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("\n".join(errors))


@dataclass(frozen=True)
class ContentBundle:
    root: Path
    manifest: Manifest
    courses: dict[str, Course]
    vocabularies: dict[str, Vocabulary]
    packs: dict[str, LessonPack]


@lru_cache(maxsize=16)
def load_schema(name: str) -> dict[str, Any]:
    """Load a JSON Schema by short name (course, vocabulary, lesson-pack, manifest)."""
    schema_path = DEFAULT_SCHEMA_DIR / f"{name}.schema.json"
    try:
        raw = schema_path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ContentValidationError([f"schema not found: {schema_path}"]) from exc
    schema = json.loads(raw)
    if schema.get("$schema") != "https://json-schema.org/draft/2020-12/schema":
        raise ContentValidationError(
            [f"schema {schema_path} must declare JSON Schema draft 2020-12"]
        )
    return schema


def _parse_content_model(
    model_type: type[BaseModel],
    data: Any,
    schema_name: str,
    *,
    source: str,
) -> Any:
    try:
        return parse_content_model(data, model_type, load_schema(schema_name))
    except ContentContractError as exc:
        raise ContentValidationError([f"{source}: {line}" for line in exc.errors]) from exc


def parse_course(data: Any, *, source: str = "<course>") -> Course:
    return _parse_content_model(Course, data, "course", source=source)


def parse_vocabulary(data: Any, *, source: str = "<vocabulary>") -> Vocabulary:
    return _parse_content_model(Vocabulary, data, "vocabulary", source=source)


def parse_lesson_pack(data: Any, *, source: str = "<lesson-pack>") -> LessonPack:
    return _parse_content_model(LessonPack, data, "lesson-pack", source=source)


def parse_manifest(data: Any, *, source: str = "<manifest>") -> Manifest:
    return _parse_content_model(Manifest, data, "manifest", source=source)


def _read_json(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ContentValidationError([f"{path}: file not found"]) from exc
    except OSError as exc:
        raise ContentValidationError([f"{path}: cannot read file ({exc})"]) from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ContentValidationError(
            [f"{path}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"]
        ) from exc


def load_course_file(path: Path | str) -> Course:
    path = Path(path)
    return parse_course(_read_json(path), source=str(path))


def load_vocabulary_file(path: Path | str) -> Vocabulary:
    path = Path(path)
    return parse_vocabulary(_read_json(path), source=str(path))


def load_lesson_pack_file(path: Path | str) -> LessonPack:
    path = Path(path)
    return parse_lesson_pack(_read_json(path), source=str(path))


def load_manifest_file(path: Path | str) -> Manifest:
    path = Path(path)
    return parse_manifest(_read_json(path), source=str(path))


def _resolve_relative(root: Path, relative_path: str, *, label: str) -> Path:
    candidate = (root / relative_path).resolve()
    root_resolved = root.resolve()
    if not candidate.is_relative_to(root_resolved):
        raise ContentValidationError(
            [f"{label}: path {relative_path!r} escapes the content root {root_resolved}"]
        )
    return candidate


def _require_compatible(expected: str, actual: str, *, context: str) -> None:
    try:
        ensure_languages_compatible(expected, actual, context=context)
    except ValueError as exc:
        raise ContentValidationError([str(exc)]) from exc


def _check_manifest_course(entry: ManifestCourseEntry, course: Course) -> None:
    checks = [
        ("id", entry.id, course.id),
        ("title", entry.title, course.title),
        ("content_version", entry.content_version, course.content_version),
        ("demonstration", entry.demonstration, course.demonstration),
    ]
    for field_name, manifest_value, file_value in checks:
        if manifest_value != file_value:
            raise ContentValidationError(
                [
                    f"manifest course {entry.id!r}: {field_name} {manifest_value!r} "
                    f"does not match course file value {file_value!r}"
                ]
            )
    _require_compatible(
        entry.target_language,
        course.target_language,
        context=f"manifest course {entry.id!r} target_language",
    )
    _require_compatible(
        entry.explanation_language,
        course.explanation_language,
        context=f"manifest course {entry.id!r} explanation_language",
    )


def _check_manifest_pack(entry: ManifestPackEntry, pack: LessonPack) -> None:
    checks = [
        ("id", entry.id, pack.id),
        ("course_id", entry.course_id, pack.course_id),
        ("title", entry.title, pack.title),
        ("content_version", entry.content_version, pack.content_version),
        ("demonstration", entry.demonstration, pack.demonstration),
    ]
    for field_name, manifest_value, file_value in checks:
        if manifest_value != file_value:
            raise ContentValidationError(
                [
                    f"manifest pack {entry.id!r}: {field_name} {manifest_value!r} "
                    f"does not match pack file value {file_value!r}"
                ]
            )
    _require_compatible(
        entry.target_language,
        pack.target_language,
        context=f"manifest pack {entry.id!r} target_language",
    )
    _require_compatible(
        entry.explanation_language,
        pack.explanation_language,
        context=f"manifest pack {entry.id!r} explanation_language",
    )


def _check_vocabulary_matches_course(
    course: Course,
    vocabulary: Vocabulary,
) -> None:
    try:
        validate_shared_course_vocabulary(course, vocabulary)
    except (ContentContractError, ValueError) as exc:
        errors = exc.errors if isinstance(exc, ContentContractError) else [str(exc)]
        raise ContentValidationError(errors) from exc


def validate_course_vocabulary(course: Course, vocabulary: Vocabulary) -> None:
    """Raise ContentValidationError when a vocabulary does not fit its course."""
    _check_vocabulary_matches_course(course, vocabulary)


def validate_pack_for_course(pack: LessonPack, course: Course, vocabulary: Vocabulary) -> None:
    """Raise ContentValidationError when a pack does not fit its course/vocabulary."""
    _check_pack_matches_course(pack, course, vocabulary)


def _check_pack_matches_course(
    pack: LessonPack,
    course: Course,
    vocabulary: Vocabulary,
) -> None:
    try:
        validate_shared_pack_for_course(pack, course, vocabulary)
    except (ContentContractError, ValueError) as exc:
        errors = exc.errors if isinstance(exc, ContentContractError) else [str(exc)]
        raise ContentValidationError(errors) from exc


def validate_bundle(root: Path | str) -> ContentBundle:
    """Validate a content root containing manifest.json and referenced files."""
    root = Path(root)
    manifest = load_manifest_file(root / "manifest.json")

    courses: dict[str, Course] = {}
    vocabularies: dict[str, Vocabulary] = {}
    for entry in manifest.courses:
        course_path = _resolve_relative(root, entry.path, label=f"manifest course {entry.id!r}")
        course = load_course_file(course_path)
        _check_manifest_course(entry, course)
        if course.id in courses:
            raise ContentValidationError(
                [f"duplicate course ID {course.id!r} across manifest entries"]
            )
        vocabulary_path = _resolve_relative(
            course_path.parent,
            course.vocabulary_file,
            label=f"course {course.id!r} vocabulary_file",
        )
        vocabulary = load_vocabulary_file(vocabulary_path)
        _check_vocabulary_matches_course(course, vocabulary)
        courses[course.id] = course
        vocabularies[course.id] = vocabulary

    packs: dict[str, LessonPack] = {}
    for entry in manifest.packs:
        pack_path = _resolve_relative(root, entry.path, label=f"manifest pack {entry.id!r}")
        pack = load_lesson_pack_file(pack_path)
        _check_manifest_pack(entry, pack)
        if pack.course_id not in courses:
            raise ContentValidationError(
                [f"lesson pack {pack.id!r}: references unknown course_id {pack.course_id!r}"]
            )
        _check_pack_matches_course(
            pack,
            courses[pack.course_id],
            vocabularies[pack.course_id],
        )
        if pack.id in packs:
            raise ContentValidationError(
                [f"duplicate lesson pack ID {pack.id!r} across manifest entries"]
            )
        packs[pack.id] = pack

    if manifest.schema_version != SCHEMA_VERSION:
        raise ContentValidationError(
            [f"manifest schema_version {manifest.schema_version!r} is unsupported"]
        )
    return ContentBundle(
        root=root,
        manifest=manifest,
        courses=courses,
        vocabularies=vocabularies,
        packs=packs,
    )
