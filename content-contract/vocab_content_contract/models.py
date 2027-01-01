"""Typed content models and semantic validation for the vocabulary app.

The JSON Schemas in ``content/schemas`` validate document shape. These models
apply the same constraints for Python callers and add the cross-field and
cross-document invariants that JSON Schema cannot express cleanly.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = "1.0"

ID_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
LANGUAGE_TAG_PATTERN = r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$"
CONTENT_VERSION_PATTERN = r"^[0-9]+\.[0-9]+\.[0-9]+$"
RELATIVE_PATH_PATTERN = r"^(?!\.)(?!.*(?:^|/)\.\.(?:/|$))(?:[A-Za-z0-9._-]+/)*[A-Za-z0-9._-]+$"
URL_PATTERN = r"^https?://"
REVIEWED_AT_PATTERN = (
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(?:T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+-][0-9]{2}:[0-9]{2}))?$"
)

_ID_RE = re.compile(ID_PATTERN)
_LANGUAGE_TAG_RE = re.compile(LANGUAGE_TAG_PATTERN)
_CONTENT_VERSION_RE = re.compile(CONTENT_VERSION_PATTERN)
_RELATIVE_PATH_RE = re.compile(RELATIVE_PATH_PATTERN)
_REVIEWED_AT_RE = re.compile(REVIEWED_AT_PATTERN)

REVIEW_STATUSES = (
    "draft",
    "machine_validated",
    "human_reviewed",
    "published",
    "demonstration",
)
REVIEW_STATUSES_REQUIRING_REVIEWER = frozenset({"human_reviewed", "published"})


def check_unicode(value: str) -> str:
    """Reject text that cannot round-trip through UTF-8 or contains controls."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("contains an unpaired Unicode surrogate") from exc
    for character in value:
        code_point = ord(character)
        if code_point == 0:
            raise ValueError("contains a NUL character")
        if character not in "\n\r\t" and unicodedata.category(character) == "Cc":
            raise ValueError(f"contains a disallowed control character U+{code_point:04X}")
    return value


def validate_text(value: str) -> str:
    if not value or not value.strip():
        raise ValueError("must not be empty or whitespace-only")
    return check_unicode(value)


def validate_stable_id(value: str) -> str:
    check_unicode(value)
    if not _ID_RE.fullmatch(value):
        raise ValueError(
            "must be a stable ID such as 'nl-en-demo' "
            "(lowercase ASCII letters and digits separated by hyphens)"
        )
    return value


def validate_language_tag(value: str) -> str:
    check_unicode(value)
    if not _LANGUAGE_TAG_RE.fullmatch(value):
        raise ValueError("must be a BCP 47-style language tag such as 'nl' or 'zh-Hans-CN'")
    return value


def validate_content_version(value: str) -> str:
    check_unicode(value)
    if not _CONTENT_VERSION_RE.fullmatch(value):
        raise ValueError("must be a semantic version like '1.0.0'")
    return value


def validate_relative_path(value: str) -> str:
    check_unicode(value)
    if not _RELATIVE_PATH_RE.fullmatch(value):
        raise ValueError("must be a safe relative path without a leading slash or '..' segments")
    return value


def validate_reviewed_at(value: str) -> str:
    check_unicode(value)
    if not _REVIEWED_AT_RE.fullmatch(value):
        raise ValueError("must be an ISO 8601 date (YYYY-MM-DD) or UTC/offset date-time")
    try:
        if "T" in value:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        else:
            date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("must be a valid calendar date or date-time") from exc
    return value


def validate_url(value: str) -> str:
    check_unicode(value)
    if not re.match(URL_PATTERN, value):
        raise ValueError("must start with http:// or https://")
    return value


def parse_language_tag(tag: str) -> tuple[str, str | None, str | None]:
    """Return (primary language, script, region), all lower-case where present."""
    subtags = tag.split("-")
    primary = subtags[0].lower()
    script: str | None = None
    region: str | None = None
    for subtag in subtags[1:]:
        if script is None and len(subtag) == 4 and subtag.isalpha():
            script = subtag.lower()
        elif region is None and (
            (len(subtag) == 2 and subtag.isalpha()) or (len(subtag) == 3 and subtag.isdigit())
        ):
            region = subtag.lower()
    return primary, script, region


def languages_compatible(left: str, right: str) -> bool:
    """Compare language metadata without discarding script/region conflicts."""
    left_primary, left_script, left_region = parse_language_tag(left)
    right_primary, right_script, right_region = parse_language_tag(right)
    if left_primary != right_primary:
        return False
    if left_script and right_script and left_script != right_script:
        return False
    if left_region and right_region and left_region != right_region:
        return False
    return True


def ensure_languages_compatible(expected: str, actual: str, *, context: str) -> None:
    if not languages_compatible(expected, actual):
        raise ValueError(f"{context}: incompatible language metadata ({expected!r} vs {actual!r})")


def _check_unique_texts(values: list[str], *, field_name: str) -> list[str]:
    if len(values) != len(set(values)):
        raise ValueError(f"{field_name} must not contain duplicates")
    return values


StableId = Annotated[str, AfterValidator(validate_stable_id)]
Text = Annotated[str, AfterValidator(validate_text)]
LanguageTag = Annotated[str, AfterValidator(validate_language_tag)]
ContentVersion = Annotated[str, AfterValidator(validate_content_version)]
RelativePath = Annotated[str, AfterValidator(validate_relative_path)]
ReviewedAt = Annotated[str, AfterValidator(validate_reviewed_at)]
HttpUrl = Annotated[str, AfterValidator(validate_url)]
ReviewStatus = Literal[
    "draft",
    "machine_validated",
    "human_reviewed",
    "published",
    "demonstration",
]
GenerationMethod = Literal["human", "llm", "hybrid"]


class ContentModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class Source(ContentModel):
    name: Text
    license: Text
    url: HttpUrl | None = None
    attribution: Text | None = None


class Course(ContentModel):
    schema_version: Literal["1.0"] = SCHEMA_VERSION
    id: StableId
    title: Text
    description: Text | None = None
    target_language: LanguageTag
    explanation_language: LanguageTag
    proficiency_level: Text | None = None
    content_version: ContentVersion
    source: Source
    demonstration: bool
    vocabulary_file: RelativePath
    tags: list[Text] | None = None

    @model_validator(mode="after")
    def _validate_course_fields(self) -> Course:
        if self.tags is not None:
            _check_unique_texts(self.tags, field_name="tags")
        return self


class Example(ContentModel):
    text: Text
    translation: Text | None = None


class VocabularyEntry(ContentModel):
    id: StableId
    source_order: int = Field(ge=0)
    word: Text
    language: LanguageTag
    kind: Literal["word", "phrase"] = "word"
    translations: dict[str, Text] = Field(min_length=1)
    part_of_speech: Text | None = None
    level: Text | None = None
    example: Example | None = None
    notes: Text | None = None
    inflected_forms: list[Text] | None = None
    regional_usage: Text | None = None

    @model_validator(mode="after")
    def _validate_entry(self) -> VocabularyEntry:
        for language_tag in self.translations:
            validate_language_tag(language_tag)
        if self.inflected_forms is not None:
            _check_unique_texts(self.inflected_forms, field_name="inflected_forms")
        return self


class Vocabulary(ContentModel):
    schema_version: Literal["1.0"] = SCHEMA_VERSION
    language: LanguageTag
    entries: list[VocabularyEntry] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_vocabulary(self) -> Vocabulary:
        seen_ids: set[str] = set()
        seen_orders: set[int] = set()
        previous_order = -1
        for entry in self.entries:
            ensure_languages_compatible(
                self.language,
                entry.language,
                context=f"vocabulary entry {entry.id!r} language",
            )
            if entry.id in seen_ids:
                raise ValueError(f"duplicate vocabulary entry ID {entry.id!r}")
            seen_ids.add(entry.id)
            if entry.source_order in seen_orders:
                raise ValueError(
                    f"duplicate source_order {entry.source_order} in vocabulary entries"
                )
            seen_orders.add(entry.source_order)
            if entry.source_order < previous_order:
                raise ValueError("vocabulary entries must be sorted by ascending source_order")
            previous_order = entry.source_order
        return self


class GenerationMetadata(ContentModel):
    method: GenerationMethod
    provider: Text | None = None
    model: Text | None = None
    prompt_version: Text | None = None
    notes: Text | None = None


class ReviewMetadata(ContentModel):
    status: ReviewStatus
    reviewer: Text | None = None
    reviewed_at: ReviewedAt | None = None

    @model_validator(mode="after")
    def _validate_review(self) -> ReviewMetadata:
        if self.status in REVIEW_STATUSES_REQUIRING_REVIEWER and not self.reviewer:
            raise ValueError(f"review status {self.status!r} requires a reviewer name")
        return self


class TargetWord(ContentModel):
    vocabulary_id: StableId
    surface_form: Text
    notes: Text | None = None


class Exercise(ContentModel):
    id: StableId
    vocabulary_id: StableId
    prompt: Text
    answers: list[Text] = Field(min_length=1)
    explanation: Text

    @model_validator(mode="after")
    def _validate_exercise(self) -> Exercise:
        blank_count = self.prompt.count("{{blank}}")
        if blank_count != 1:
            raise ValueError("prompt must contain exactly one {{blank}} placeholder")
        _check_unique_texts(self.answers, field_name="answers")
        return self


class LessonPack(ContentModel):
    schema_version: Literal["1.0"] = SCHEMA_VERSION
    id: StableId
    course_id: StableId
    title: Text
    target_language: LanguageTag
    explanation_language: LanguageTag
    content_version: ContentVersion
    demonstration: bool
    generation: GenerationMetadata
    review: ReviewMetadata
    paragraph: Text
    topics: list[Text] | None = None
    target_words: list[TargetWord] = Field(min_length=5, max_length=10)
    exercises: list[Exercise] = Field(min_length=5, max_length=10)

    @model_validator(mode="after")
    def _validate_pack(self) -> LessonPack:
        if self.topics is not None and len({topic.casefold() for topic in self.topics}) != len(
            self.topics
        ):
            raise ValueError("topics must not contain duplicates")
        if self.demonstration != (self.review.status == "demonstration"):
            raise ValueError("demonstration flag and review status 'demonstration' must agree")
        seen_word_ids: set[str] = set()
        for target_word in self.target_words:
            if target_word.vocabulary_id in seen_word_ids:
                raise ValueError(
                    f"duplicate target word vocabulary_id {target_word.vocabulary_id!r}"
                )
            seen_word_ids.add(target_word.vocabulary_id)
        seen_exercise_ids: set[str] = set()
        for exercise in self.exercises:
            if exercise.id in seen_exercise_ids:
                raise ValueError(f"duplicate exercise ID {exercise.id!r}")
            seen_exercise_ids.add(exercise.id)
        return self


class ManifestCourseEntry(ContentModel):
    id: StableId
    path: RelativePath
    title: Text
    target_language: LanguageTag
    explanation_language: LanguageTag
    content_version: ContentVersion
    demonstration: bool


class ManifestPackEntry(ContentModel):
    id: StableId
    course_id: StableId
    path: RelativePath
    title: Text
    target_language: LanguageTag
    explanation_language: LanguageTag
    content_version: ContentVersion
    demonstration: bool


class Manifest(ContentModel):
    schema_version: Literal["1.0"] = SCHEMA_VERSION
    courses: list[ManifestCourseEntry]
    packs: list[ManifestPackEntry]

    @model_validator(mode="after")
    def _validate_manifest(self) -> Manifest:
        course_ids: set[str] = set()
        course_paths: set[str] = set()
        for course in self.courses:
            if course.id in course_ids:
                raise ValueError(f"duplicate manifest course ID {course.id!r}")
            if course.path in course_paths:
                raise ValueError(f"duplicate manifest course path {course.path!r}")
            course_ids.add(course.id)
            course_paths.add(course.path)
        pack_ids: set[str] = set()
        pack_paths: set[str] = set()
        for pack in self.packs:
            if pack.id in pack_ids:
                raise ValueError(f"duplicate manifest pack ID {pack.id!r}")
            if pack.path in pack_paths:
                raise ValueError(f"duplicate manifest pack path {pack.path!r}")
            if pack.course_id not in course_ids:
                raise ValueError(
                    f"manifest pack {pack.id!r} references unknown course_id {pack.course_id!r}"
                )
            pack_ids.add(pack.id)
            pack_paths.add(pack.path)
        return self
