"""Shared versioned content contract for the generator and backend."""

from vocab_content_contract.models import (
    Course,
    LessonPack,
    Vocabulary,
    ensure_languages_compatible,
    languages_compatible,
    parse_language_tag,
    validate_stable_id,
)
from vocab_content_contract.validation import (
    ContentContractError,
    parse_content_model,
    validate_course_vocabulary,
    validate_pack_for_course,
)

__all__ = [
    "ContentContractError",
    "Course",
    "LessonPack",
    "Vocabulary",
    "ensure_languages_compatible",
    "languages_compatible",
    "parse_language_tag",
    "parse_content_model",
    "validate_stable_id",
    "validate_course_vocabulary",
    "validate_pack_for_course",
]
