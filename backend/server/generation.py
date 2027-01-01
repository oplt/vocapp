from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session
from vocab_content_contract import (
    ContentContractError,
    Course,
    LessonPack,
    Vocabulary,
    ensure_languages_compatible,
    parse_content_model,
    validate_course_vocabulary,
    validate_pack_for_course,
    validate_stable_id,
)

from server.config import get_settings
from server.content import content_root, load_manifest, safe_content_file
from server.models import GenerationJob, GenerationQueueCapacity, GenerationQuota

STABLE_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
LANGUAGE_TAG = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")
SCHEMA_ROOTS = (
    Path(__file__).resolve().parents[2],
    Path(__file__).resolve().parents[1],
)


class GenerationDisabled(RuntimeError):
    pass


class GenerationInputError(ValueError):
    pass


class GenerationLimitError(GenerationInputError):
    pass


class GenerationContentError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProviderUsage:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


@dataclass(frozen=True)
class GenerationOutput:
    pack: dict[str, Any]
    usage: ProviderUsage | None = None


def validate_generation_input(
    course_id: str,
    target_language: str,
    explanation_language: str,
    topic: str,
    vocabulary_ids: list[str],
) -> None:
    if not STABLE_ID.fullmatch(course_id):
        raise GenerationInputError("course_id must be a stable lowercase ID")
    if not LANGUAGE_TAG.fullmatch(target_language):
        raise GenerationInputError("target_language must be a language tag")
    if not LANGUAGE_TAG.fullmatch(explanation_language):
        raise GenerationInputError("explanation_language must be a language tag")
    if not topic.strip() or len(topic) > 255:
        raise GenerationInputError("topic must contain 1-255 characters")
    if not 5 <= len(vocabulary_ids) <= 10:
        raise GenerationInputError("vocabulary_ids must contain 5-10 entries")
    try:
        for vocabulary_id in vocabulary_ids:
            validate_stable_id(vocabulary_id)
    except ValueError as exc:
        raise GenerationInputError(f"invalid vocabulary ID: {exc}") from exc
    if len(set(vocabulary_ids)) != len(vocabulary_ids):
        raise GenerationInputError("vocabulary_ids must not contain duplicates")


def _load_schema(name: str) -> dict[str, Any]:
    path = next(
        (
            root / "content" / "schemas" / f"{name}.schema.json"
            for root in SCHEMA_ROOTS
            if (root / "content" / "schemas" / f"{name}.schema.json").is_file()
        ),
        SCHEMA_ROOTS[0] / "content" / "schemas" / f"{name}.schema.json",
    )
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GenerationContentError(f"content schema unavailable: {path.name}") from exc
    if schema.get("$schema") != "https://json-schema.org/draft/2020-12/schema":
        raise GenerationContentError(f"content schema has an unsupported draft: {path.name}")
    return schema


def resolve_generation_context(
    course_id: str,
    target_language: str,
    explanation_language: str,
    vocabulary_ids: list[str],
) -> dict[str, Any]:
    manifest = load_manifest()
    course_entry = next(
        (entry for entry in manifest["courses"] if entry.get("id") == course_id),
        None,
    )
    if course_entry is None:
        raise GenerationInputError("course_id does not identify an available course")
    course_path = safe_content_file(course_entry["path"])
    try:
        course_data = json.loads(course_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GenerationContentError("configured course content is invalid") from exc
    try:
        course = parse_content_model(course_data, Course, _load_schema("course"))
    except ContentContractError as exc:
        raise GenerationContentError("configured course content is invalid") from exc
    try:
        if course.id != course_id or course_entry.get("id") != course.id:
            raise ContentContractError(["course manifest ID does not match its course file"])
        ensure_languages_compatible(
            course_entry["target_language"],
            course.target_language,
            context=f"course {course.id!r} manifest target_language",
        )
        ensure_languages_compatible(
            course_entry["explanation_language"],
            course.explanation_language,
            context=f"course {course.id!r} manifest explanation_language",
        )
    except (ContentContractError, ValueError, KeyError) as exc:
        raise GenerationContentError("configured course metadata is inconsistent") from exc
    try:
        ensure_languages_compatible(
            course.target_language,
            target_language,
            context="requested target_language",
        )
        ensure_languages_compatible(
            course.explanation_language,
            explanation_language,
            context="requested explanation_language",
        )
    except ValueError as exc:
        raise GenerationInputError(str(exc)) from exc

    root = content_root()
    vocabulary_path = (course_path.parent / course.vocabulary_file).resolve()
    if not vocabulary_path.is_relative_to(root):
        raise GenerationContentError("configured vocabulary path escapes the content root")
    try:
        vocabulary_data = json.loads(vocabulary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GenerationContentError("configured vocabulary content is invalid") from exc
    try:
        vocabulary = parse_content_model(
            vocabulary_data,
            Vocabulary,
            _load_schema("vocabulary"),
        )
        validate_course_vocabulary(course, vocabulary)
    except (ContentContractError, ValueError) as exc:
        raise GenerationContentError("configured course vocabulary is invalid") from exc

    entries_by_id = {entry.id: entry for entry in vocabulary.entries}
    missing_ids = [entry_id for entry_id in vocabulary_ids if entry_id not in entries_by_id]
    if missing_ids:
        raise GenerationInputError(f"unknown vocabulary IDs: {', '.join(missing_ids)}")
    selected_vocabulary = Vocabulary(
        schema_version=vocabulary.schema_version,
        language=vocabulary.language,
        entries=sorted(
            (entries_by_id[entry_id] for entry_id in vocabulary_ids),
            key=lambda entry: entry.source_order,
        ),
    )
    return {
        "course": course.model_dump(mode="json", exclude_none=True),
        "vocabulary": selected_vocabulary.model_dump(mode="json", exclude_none=True),
        "selected_ids": vocabulary_ids,
    }


def _job_context(job: GenerationJob) -> dict[str, Any]:
    try:
        context = json.loads(job.words)
    except json.JSONDecodeError as exc:
        raise ValueError("generation job has invalid persisted vocabulary context") from exc
    if (
        not isinstance(context, dict)
        or not isinstance(context.get("course"), dict)
        or not isinstance(context.get("vocabulary"), dict)
        or not isinstance(context.get("selected_ids"), list)
    ):
        raise ValueError(
            "generation job has no validated vocabulary selection; submit a new request"
        )
    return context


def _selected_entries(context: dict[str, Any]) -> list[dict[str, Any]]:
    entries_by_id = {entry["id"]: entry for entry in context["vocabulary"]["entries"]}
    return [entries_by_id[entry_id] for entry_id in context["selected_ids"]]


def _insert_on_conflict_do_nothing(db: Session, model: Any, values: dict[str, Any]) -> None:
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        statement = postgresql_insert(model).values(**values)
    elif dialect == "sqlite":
        statement = sqlite_insert(model).values(**values)
    else:
        raise RuntimeError(f"generation quota reservations do not support {dialect}")
    key = "account_id" if model is GenerationQuota else "id"
    db.execute(statement.on_conflict_do_nothing(index_elements=[getattr(model, key)]))


def reserve_generation_capacity(db: Session, job: GenerationJob) -> None:
    settings = get_settings()
    now = datetime.now(UTC)
    account_id = job.account_id

    if job.max_attempts < 1:
        raise GenerationInputError("generation_max_attempts must be at least one")
    _insert_on_conflict_do_nothing(
        db,
        GenerationQuota,
        {
            "account_id": account_id,
            "spent_cost_units": 0,
            "reserved_cost_units": 0,
            "updated_at": now,
        },
    )
    db.execute(
        update(GenerationQuota)
        .where(GenerationQuota.account_id == account_id)
        .values(updated_at=now)
    )

    minute_count = (
        db.scalar(
            select(func.count(GenerationJob.id)).where(
                GenerationJob.account_id == account_id,
                GenerationJob.created_at >= now - timedelta(minutes=1),
            )
        )
        or 0
    )
    hour_count = (
        db.scalar(
            select(func.count(GenerationJob.id)).where(
                GenerationJob.account_id == account_id,
                GenerationJob.created_at >= now - timedelta(hours=1),
            )
        )
        or 0
    )
    if minute_count >= settings.generation_minute_quota:
        raise GenerationLimitError("minute generation quota exceeded")
    if hour_count >= settings.generation_hourly_quota:
        raise GenerationLimitError("hourly generation quota exceeded")
    reserved = db.execute(
        update(GenerationQuota)
        .where(
            GenerationQuota.account_id == account_id,
            GenerationQuota.spent_cost_units
            + GenerationQuota.reserved_cost_units
            + job.max_attempts
            <= settings.generation_max_cost_units,
        )
        .values(
            reserved_cost_units=GenerationQuota.reserved_cost_units + job.max_attempts,
            updated_at=now,
        )
        .returning(GenerationQuota.account_id)
    ).scalar_one_or_none()
    if reserved is None:
        raise GenerationLimitError("generation cost reservation limit exceeded")

    _insert_on_conflict_do_nothing(
        db,
        GenerationQueueCapacity,
        {"id": 1, "active_jobs": 0},
    )
    queue_slot = db.execute(
        update(GenerationQueueCapacity)
        .where(
            GenerationQueueCapacity.id == 1,
            GenerationQueueCapacity.active_jobs < settings.generation_queue_limit,
        )
        .values(active_jobs=GenerationQueueCapacity.active_jobs + 1)
        .returning(GenerationQueueCapacity.id)
    ).scalar_one_or_none()
    if queue_slot is None:
        raise GenerationLimitError("generation queue capacity exceeded")

    job.reserved_cost_units = job.max_attempts


def consume_cost_reservation(db: Session, account_id: str, amount: int = 1) -> None:
    if amount <= 0:
        return
    consumed = db.execute(
        update(GenerationQuota)
        .where(
            GenerationQuota.account_id == account_id,
            GenerationQuota.reserved_cost_units >= amount,
        )
        .values(
            reserved_cost_units=GenerationQuota.reserved_cost_units - amount,
            spent_cost_units=GenerationQuota.spent_cost_units + amount,
            updated_at=datetime.now(UTC),
        )
        .returning(GenerationQuota.account_id)
    ).scalar_one_or_none()
    if consumed is None:
        raise RuntimeError("generation job has no matching reserved cost units")


def release_cost_reservation(db: Session, account_id: str, amount: int) -> None:
    if amount <= 0:
        return
    released = db.execute(
        update(GenerationQuota)
        .where(
            GenerationQuota.account_id == account_id,
            GenerationQuota.reserved_cost_units >= amount,
        )
        .values(
            reserved_cost_units=GenerationQuota.reserved_cost_units - amount,
            updated_at=datetime.now(UTC),
        )
        .returning(GenerationQuota.account_id)
    ).scalar_one_or_none()
    if released is None:
        raise RuntimeError("generation job has no matching reserved cost units")


def release_queue_slot(db: Session) -> None:
    released = db.execute(
        update(GenerationQueueCapacity)
        .where(
            GenerationQueueCapacity.id == 1,
            GenerationQueueCapacity.active_jobs > 0,
        )
        .values(active_jobs=GenerationQueueCapacity.active_jobs - 1)
        .returning(GenerationQueueCapacity.id)
    ).scalar_one_or_none()
    if released is None:
        raise RuntimeError("generation queue capacity counter is inconsistent")


def fake_lesson(job: GenerationJob) -> dict[str, Any]:
    context = _job_context(job)
    course = context["course"]
    entries = _selected_entries(context)
    pack_id = f"{job.course_id}-generated-{job.id[:8]}"
    exercises = []
    target_words = []
    for index, entry in enumerate(entries, start=1):
        word = entry["word"]
        target_words.append({"vocabulary_id": entry["id"], "surface_form": word})
        exercises.append(
            {
                "id": f"{pack_id}-ex-{index}",
                "vocabulary_id": entry["id"],
                "prompt": f"{job.topic} → {{{{blank}}}}",
                "answers": [word],
                "explanation": f"{word} is used for {job.topic}.",
            }
        )
    return {
        "schema_version": "1.0",
        "id": pack_id,
        "course_id": job.course_id,
        "title": f"{job.topic} (generated)",
        "target_language": course["target_language"],
        "explanation_language": course["explanation_language"],
        "content_version": course["content_version"],
        "demonstration": False,
        "generation": {
            "method": "llm",
            "provider": "fake",
            "model": "fake-lesson-writer",
            "notes": "Machine-generated draft; not human reviewed.",
        },
        "review": {"status": "draft"},
        "paragraph": " ".join(entry["word"] for entry in entries),
        "target_words": target_words,
        "exercises": exercises,
    }


def validate_generated_pack(pack: dict[str, Any], job: GenerationJob) -> None:
    try:
        context = _job_context(job)
        course = Course.model_validate(context["course"])
        vocabulary = Vocabulary.model_validate(context["vocabulary"])
        parsed_pack = parse_content_model(pack, LessonPack, _load_schema("lesson-pack"))
        validate_pack_for_course(parsed_pack, course, vocabulary)
    except (ContentContractError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f"generated pack violates the content contract: {exc}") from exc

    if parsed_pack.course_id != job.course_id:
        raise ValueError("generated pack course_id does not match the requested course")
    if parsed_pack.target_language != job.target_language:
        raise ValueError("generated pack target_language does not match the request")
    if parsed_pack.explanation_language != job.explanation_language:
        raise ValueError("generated pack explanation_language does not match the request")
    if parsed_pack.content_version != course.content_version:
        raise ValueError("generated pack content_version does not match the course")
    if parsed_pack.demonstration:
        raise ValueError("generated pack cannot be demonstration content")
    if parsed_pack.generation.method != "llm":
        raise ValueError("generated content must be marked as LLM-generated")
    if (
        parsed_pack.review.status != "draft"
        or parsed_pack.review.reviewer is not None
        or parsed_pack.review.reviewed_at is not None
    ):
        raise ValueError("generated content must remain an unreviewed draft")

    selected_ids = context["selected_ids"]
    entries_by_id = {entry.id: entry for entry in vocabulary.entries}
    target_words = parsed_pack.target_words
    if [word.vocabulary_id for word in target_words] != selected_ids:
        raise ValueError("generated target words must match the selected vocabulary IDs in order")
    for target_word in target_words:
        entry_word = entries_by_id[target_word.vocabulary_id].word
        if target_word.surface_form != entry_word:
            raise ValueError(
                f"generated surface form does not match vocabulary {target_word.vocabulary_id!r}"
            )
        if target_word.surface_form not in parsed_pack.paragraph:
            raise ValueError(
                f"generated paragraph does not include vocabulary {target_word.vocabulary_id!r}"
            )

    exercised_ids = set()
    for exercise in parsed_pack.exercises:
        entry = entries_by_id.get(exercise.vocabulary_id)
        if entry is None:
            raise ValueError(
                f"exercise references unselected vocabulary {exercise.vocabulary_id!r}"
            )
        accepted_answers = {entry.word, *(entry.inflected_forms or [])}
        if any(answer not in accepted_answers for answer in exercise.answers):
            raise ValueError(
                f"exercise answers must be canonical forms for {exercise.vocabulary_id!r}"
            )
        exercised_ids.add(exercise.vocabulary_id)
    if exercised_ids != set(selected_ids):
        raise ValueError("generated exercises must cover every selected vocabulary ID")


def _parse_provider_usage(raw_usage: Any) -> ProviderUsage | None:
    if raw_usage is None:
        return None
    if not isinstance(raw_usage, dict):
        raise ValueError("provider returned malformed usage data")
    prompt_tokens = raw_usage.get("prompt_tokens")
    completion_tokens = raw_usage.get("completion_tokens")
    total_tokens = raw_usage.get("total_tokens")
    for name, value in (
        ("prompt_tokens", prompt_tokens),
        ("completion_tokens", completion_tokens),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"provider returned invalid {name}")
    if total_tokens is None:
        total_tokens = prompt_tokens + completion_tokens
    if isinstance(total_tokens, bool) or not isinstance(total_tokens, int) or total_tokens < 0:
        raise ValueError("provider returned invalid total_tokens")
    if total_tokens != prompt_tokens + completion_tokens:
        raise ValueError("provider returned inconsistent token usage totals")
    return ProviderUsage(prompt_tokens, completion_tokens, total_tokens)


def generate_payload(
    job: GenerationJob,
    *,
    http_client: httpx.Client | None = None,
) -> GenerationOutput:
    settings = get_settings()
    if settings.generation_provider is None:
        raise GenerationDisabled("generation is disabled")
    if settings.generation_provider == "fake":
        return GenerationOutput(fake_lesson(job))
    if settings.generation_provider == "groq":
        if not settings.groq_api_key:
            raise GenerationDisabled("provider credentials are not configured")
        context = _job_context(job)
        course = context["course"]
        entries = _selected_entries(context)
        pack_id = f"{job.course_id}-generated-{job.id[:8]}"
        requested_metadata = {
            "id": pack_id,
            "course_id": job.course_id,
            "target_language": course["target_language"],
            "explanation_language": course["explanation_language"],
            "content_version": course["content_version"],
            "demonstration": False,
            "generation": {
                "method": "llm",
                "provider": "groq",
                "model": settings.groq_model,
            },
            "review": {"status": "draft"},
        }
        prompt = (
            "Return one lesson pack draft as JSON that validates against the full schema below. "
            "Use the requested metadata exactly, preserve Unicode text, include every selected "
            "word or phrase in the paragraph and exactly once and in order in target_words, "
            "and use only selected "
            "IDs in exercises. Each exercise answer must be exactly the entry word or one of its "
            "listed inflected_forms. Provide at least one exercise per selected entry. "
            "Never mark content as reviewed or published.\n\n"
            f"JSON Schema:\n{json.dumps(_load_schema('lesson-pack'), ensure_ascii=False)}\n\n"
            f"Requested metadata:\n{json.dumps(requested_metadata, ensure_ascii=False)}\n\n"
            f"Topic: {job.topic}\n"
            f"Selected vocabulary entries in required order:\n"
            f"{json.dumps(entries, ensure_ascii=False)}"
        )
        post = http_client.post if http_client is not None else httpx.post
        response = post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {settings.groq_api_key}"},
            json={
                "model": settings.groq_model,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "Return exactly one JSON object. Follow the supplied JSON Schema and "
                            "do not add Markdown or prose."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0.2,
                "max_tokens": settings.generation_max_output_tokens,
            },
            timeout=settings.generation_timeout_seconds,
        )
        response.raise_for_status()
        response_data = response.json()
        content = response_data["choices"][0]["message"]["content"]
        return GenerationOutput(
            pack=json.loads(content),
            usage=_parse_provider_usage(response_data.get("usage")),
        )
    raise GenerationDisabled("unsupported generation provider")
