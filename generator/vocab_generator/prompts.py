"""Versioned lesson-generation prompt rendering."""

from __future__ import annotations

import json
from pathlib import Path

from vocab_generator.models import Course, VocabularyEntry
from vocab_generator.vocabulary import find_translation

PROMPT_VERSION = "1.0"
DEFAULT_PROMPT_TEMPLATE = (
    Path(__file__).resolve().parents[2] / "content" / "prompts" / "lesson_generation.txt"
)

SYSTEM_PROMPT = (
    "You write language-learning lesson packs. Return a single JSON object only, "
    "with no surrounding prose or code fences. Follow the requested JSON contract exactly."
)


def load_prompt_template(path: Path | str | None = None) -> str:
    template_path = Path(path) if path is not None else DEFAULT_PROMPT_TEMPLATE
    return template_path.read_text(encoding="utf-8")


def render_lesson_prompt(
    course: Course,
    entries: list[VocabularyEntry] | tuple[VocabularyEntry, ...],
    *,
    pack_id: str,
    template_path: Path | str | None = None,
) -> str:
    """Render the versioned prompt for one batch without losing user content."""
    template = load_prompt_template(template_path)
    course_data = course.model_dump(mode="json", exclude_none=True)
    entry_data = []
    for entry in entries:
        item = entry.model_dump(mode="json", exclude_none=True)
        translation = find_translation(entry, course.explanation_language)
        if translation is not None:
            item["explanation_translation"] = translation
        entry_data.append(item)

    replacements = {
        "{{PROMPT_VERSION}}": PROMPT_VERSION,
        "{{PACK_ID}}": pack_id,
        "{{COURSE_JSON}}": json.dumps(course_data, ensure_ascii=False, indent=2),
        "{{ENTRIES_JSON}}": json.dumps(entry_data, ensure_ascii=False, indent=2),
    }
    rendered = template
    for token, value in replacements.items():
        rendered = rendered.replace(token, value)
    return rendered


__all__ = [
    "DEFAULT_PROMPT_TEMPLATE",
    "PROMPT_VERSION",
    "SYSTEM_PROMPT",
    "load_prompt_template",
    "render_lesson_prompt",
]
