"""Schema and cross-document validation shared by content consumers."""

from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ValidationError

from vocab_content_contract.models import (
    Course,
    LessonPack,
    Vocabulary,
    ensure_languages_compatible,
    languages_compatible,
    parse_language_tag,
)


class ContentContractError(ValueError):
    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("\n".join(errors))


def _format_location(location: Any) -> str:
    rendered = "$"
    for part in location:
        rendered += f"[{part}]" if isinstance(part, int) else f".{part}"
    return rendered


def parse_content_model(
    data: Any,
    model_type: type[BaseModel],
    schema: dict[str, Any],
) -> Any:
    validator = Draft202012Validator(schema)
    errors = sorted(
        validator.iter_errors(data),
        key=lambda error: ([str(part) for part in error.absolute_path], error.message),
    )
    if errors:
        formatted = []
        for error in errors:
            message = error.message
            description = error.schema.get("description")
            if error.validator == "pattern" and description:
                message = f"{message} ({description})"
            formatted.append(f"{_format_location(error.absolute_path)}: {message}")
        raise ContentContractError(formatted)
    try:
        return model_type.model_validate(data)
    except ValidationError as exc:
        formatted = []
        for error in exc.errors():
            message = error["msg"]
            if message.startswith("Value error, "):
                message = message.removeprefix("Value error, ")
            formatted.append(f"{_format_location(error['loc'])}: {message}")
        raise ContentContractError(formatted) from exc


def validate_course_vocabulary(course: Course, vocabulary: Vocabulary) -> None:
    ensure_languages_compatible(
        course.target_language,
        vocabulary.language,
        context=f"course {course.id!r} vocabulary language",
    )
    for entry in vocabulary.entries:
        has_explanation_translation = any(
            languages_compatible(language, course.explanation_language)
            for language in entry.translations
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
        raise ContentContractError(
            [f"course {course.id!r} vocabulary entry {entry.id!r}: {detail}"]
        )


def validate_pack_for_course(
    pack: LessonPack,
    course: Course,
    vocabulary: Vocabulary,
) -> None:
    if pack.course_id != course.id:
        raise ContentContractError(
            [
                f"lesson pack {pack.id!r}: course_id {pack.course_id!r} does not "
                f"match course {course.id!r}"
            ]
        )
    ensure_languages_compatible(
        course.target_language,
        pack.target_language,
        context=f"lesson pack {pack.id!r} target_language",
    )
    ensure_languages_compatible(
        course.explanation_language,
        pack.explanation_language,
        context=f"lesson pack {pack.id!r} explanation_language",
    )
    vocabulary_ids = {entry.id for entry in vocabulary.entries}
    for target_word in pack.target_words:
        if target_word.vocabulary_id not in vocabulary_ids:
            raise ContentContractError(
                [
                    f"lesson pack {pack.id!r}: target word references unknown "
                    f"vocabulary_id {target_word.vocabulary_id!r}"
                ]
            )
    for exercise in pack.exercises:
        if exercise.vocabulary_id not in vocabulary_ids:
            raise ContentContractError(
                [
                    f"lesson pack {pack.id!r}: exercise {exercise.id!r} references "
                    f"unknown vocabulary_id {exercise.vocabulary_id!r}"
                ]
            )
