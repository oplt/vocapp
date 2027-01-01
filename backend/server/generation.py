from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from server.config import get_settings
from server.models import GenerationJob

STABLE_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
LANGUAGE_TAG = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")
executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="generation")


class GenerationDisabled(RuntimeError):
    pass


class GenerationInputError(ValueError):
    pass


def validate_generation_input(
    course_id: str,
    target_language: str,
    explanation_language: str,
    topic: str,
    words: list[str],
) -> None:
    if not STABLE_ID.fullmatch(course_id):
        raise GenerationInputError("course_id must be a stable lowercase ID")
    if not LANGUAGE_TAG.fullmatch(target_language):
        raise GenerationInputError("target_language must be a language tag")
    if not LANGUAGE_TAG.fullmatch(explanation_language):
        raise GenerationInputError("explanation_language must be a language tag")
    if not topic.strip() or len(topic) > 255:
        raise GenerationInputError("topic must contain 1-255 characters")
    if not 5 <= len(words) <= 10:
        raise GenerationInputError("words must contain 5-10 entries")
    if len(set(words)) != len(words):
        raise GenerationInputError("words must not contain duplicates")
    if any(not word.strip() or len(word) > 100 for word in words):
        raise GenerationInputError("each word must contain 1-100 characters")


def check_limits(db: Session, account_id: str) -> None:
    settings = get_settings()
    now = datetime.now(UTC)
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
        raise GenerationInputError("minute generation quota exceeded")
    if hour_count >= settings.generation_hourly_quota:
        raise GenerationInputError("hourly generation quota exceeded")
    cost_units = (
        db.scalar(
            select(func.coalesce(func.sum(GenerationJob.cost_units), 0)).where(
                GenerationJob.account_id == account_id
            )
        )
        or 0
    )
    if cost_units >= settings.generation_max_cost_units:
        raise GenerationInputError("generation cost limit exceeded")


def fake_lesson(job: GenerationJob) -> dict[str, Any]:
    words = json.loads(job.words)
    exercises = []
    target_words = []
    for index, word in enumerate(words, start=1):
        target_words.append(
            {"vocabulary_id": f"{job.course_id}-word-{index}", "surface_form": word}
        )
        exercises.append(
            {
                "id": f"{job.course_id}-generated-ex-{index}",
                "vocabulary_id": f"{job.course_id}-word-{index}",
                "prompt": f"{job.topic} → {{{{blank}}}}",
                "answers": [word],
                "explanation": f"{word} is used for {job.topic}.",
            }
        )
    pack_id = f"{job.course_id}-{job.id[:8]}"
    return {
        "schema_version": "1.0",
        "id": pack_id,
        "course_id": job.course_id,
        "title": f"{job.topic} (generated)",
        "target_language": job.target_language,
        "explanation_language": job.explanation_language,
        "content_version": "1.0.0",
        "demonstration": False,
        "generation": {
            "method": "llm",
            "provider": "fake",
            "model": "fake-lesson-writer",
            "notes": "Machine-generated draft; not human reviewed.",
        },
        "review": {"status": "draft"},
        "paragraph": " ".join(words),
        "target_words": target_words,
        "exercises": exercises,
    }


def validate_generated_pack(pack: dict[str, Any]) -> None:
    required = {
        "schema_version",
        "id",
        "course_id",
        "title",
        "target_language",
        "explanation_language",
        "content_version",
        "demonstration",
        "generation",
        "review",
        "paragraph",
        "target_words",
        "exercises",
    }
    if set(pack) != required:
        raise ValueError("generated pack has invalid fields")
    if pack["generation"].get("method") != "llm":
        raise ValueError("generated content must be marked as LLM-generated")
    if pack["review"].get("status") not in {"draft", "machine_validated"}:
        raise ValueError("generated content cannot claim editorial review")
    if not 5 <= len(pack["target_words"]) <= 10:
        raise ValueError("generated pack must contain 5-10 target words")
    if len(pack["target_words"]) != len(pack["exercises"]):
        raise ValueError("generated target words and exercises differ")
    if any(exercise["prompt"].count("{{blank}}") != 1 for exercise in pack["exercises"]):
        raise ValueError("generated exercise prompt is invalid")


def generate_payload(job: GenerationJob) -> dict[str, Any]:
    settings = get_settings()
    if settings.generation_provider is None:
        raise GenerationDisabled("generation is disabled")
    if settings.generation_provider == "fake":
        return fake_lesson(job)
    if settings.generation_provider == "groq":
        if not settings.groq_api_key:
            raise GenerationDisabled("provider credentials are not configured")
        prompt = (
            f"Create a JSON lesson pack for course {job.course_id}. "
            f"Topic: {job.topic}. Target language: {job.target_language}. "
            f"Words: {', '.join(json.loads(job.words))}. "
            "Use a draft review status and mark method as llm."
        )
        response = httpx.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {settings.groq_api_key}"},
            json={
                "model": settings.groq_model,
                "messages": [
                    {"role": "system", "content": "Return one valid JSON object only."},
                    {"role": "user", "content": prompt},
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0.2,
            },
            timeout=settings.generation_timeout_seconds,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        return json.loads(content)
    raise GenerationDisabled("unsupported generation provider")
