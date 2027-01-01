"""JSON Schema, model, and cross-document validation for content bundles."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ValidationError

from vocab_generator.models import (
    SCHEMA_VERSION,
    Course,
    LessonPack,
    Manifest,
    ManifestCourseEntry,
    ManifestPackEntry,
    Vocabulary,
    ensure_languages_compatible,
    languages_compatible,
    parse_language_tag,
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


def _format_location(location: Any) -> str:
    rendered = "$"
    for part in location:
        if isinstance(part, int):
            rendered += f"[{part}]"
        else:
            rendered += f".{part}"
    return rendered


def _format_model_errors(exc: ValidationError) -> list[str]:
    formatted: list[str] = []
    for error in exc.errors():
        message = error["msg"]
        if message.startswith("Value error, "):
            message = message.removeprefix("Value error, ")
        formatted.append(f"{_format_location(error['loc'])}: {message}")
    return formatted


def _validate_shape(data: Any, schema_name: str, *, source: str) -> None:
    validator = Draft202012Validator(load_schema(schema_name))
    errors = sorted(
        validator.iter_errors(data),
        key=lambda error: ([str(part) for part in error.absolute_path], error.message),
    )
    if errors:
        formatted: list[str] = []
        for error in errors:
            message = error.message
            description = error.schema.get("description")
            if error.validator == "pattern" and description:
                message = f"{message} ({description})"
            formatted.append(f"{_format_location(error.absolute_path)}: {message}")
        raise ContentValidationError([f"{source}: {line}" for line in formatted])


def _validate_model(model_type: type[BaseModel], data: Any, *, source: str) -> Any:
    try:
        return model_type.model_validate(data)
    except ValidationError as exc:
        raise ContentValidationError(
            [f"{source}: {line}" for line in _format_model_errors(exc)]
        ) from exc


def parse_course(data: Any, *, source: str = "<course>") -> Course:
    _validate_shape(data, "course", source=source)
    return _validate_model(Course, data, source=source)


def parse_vocabulary(data: Any, *, source: str = "<vocabulary>") -> Vocabulary:
    _validate_shape(data, "vocabulary", source=source)
    return _validate_model(Vocabulary, data, source=source)


def parse_lesson_pack(data: Any, *, source: str = "<lesson-pack>") -> LessonPack:
    _validate_shape(data, "lesson-pack", source=source)
    return _validate_model(LessonPack, data, source=source)


def parse_manifest(data: Any, *, source: str = "<manifest>") -> Manifest:
    _validate_shape(data, "manifest", source=source)
    return _validate_model(Manifest, data, source=source)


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
    _require_compatible(
        course.target_language,
        vocabulary.language,
        context=f"course {course.id!r} vocabulary language",
    )
    for entry in vocabulary.entries:
        has_explanation_translation = any(
            languages_compatible(translation_language, course.explanation_language)
            for translation_language in entry.translations
        )
        if has_explanation_translation:
            continue
        explanation_primary = parse_language_tag(course.explanation_language)[0]
        conflicting = [
            tag for tag in entry.translations if parse_language_tag(tag)[0] == explanation_primary
        ]
        if conflicting:
            detail = (
                f"translation language metadata {conflicting!r} is incompatible "
                f"with explanation_language {course.explanation_language!r}"
            )
        else:
            detail = f"missing translation for explanation_language {course.explanation_language!r}"
        raise ContentValidationError(
            [f"course {course.id!r} vocabulary entry {entry.id!r}: {detail}"]
        )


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
    if pack.course_id != course.id:
        raise ContentValidationError(
            [
                f"lesson pack {pack.id!r}: course_id {pack.course_id!r} does not "
                f"match course {course.id!r}"
            ]
        )
    _require_compatible(
        course.target_language,
        pack.target_language,
        context=f"lesson pack {pack.id!r} target_language",
    )
    _require_compatible(
        course.explanation_language,
        pack.explanation_language,
        context=f"lesson pack {pack.id!r} explanation_language",
    )
    vocabulary_ids = {entry.id for entry in vocabulary.entries}
    for target_word in pack.target_words:
        if target_word.vocabulary_id not in vocabulary_ids:
            raise ContentValidationError(
                [
                    f"lesson pack {pack.id!r}: target word references unknown "
                    f"vocabulary_id {target_word.vocabulary_id!r}"
                ]
            )
    for exercise in pack.exercises:
        if exercise.vocabulary_id not in vocabulary_ids:
            raise ContentValidationError(
                [
                    f"lesson pack {pack.id!r}: exercise {exercise.id!r} references "
                    f"unknown vocabulary_id {exercise.vocabulary_id!r}"
                ]
            )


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
