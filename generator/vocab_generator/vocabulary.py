"""Vocabulary loading, ordering, and Unicode helpers."""

from __future__ import annotations

import json
import os
import tempfile
import unicodedata
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from vocab_generator.models import (
    Vocabulary,
    VocabularyEntry,
    languages_compatible,
)
from vocab_generator.validate import (
    ContentValidationError,
    load_vocabulary_file,
    parse_vocabulary,
)


def ordered_entries(vocabulary: Vocabulary) -> list[VocabularyEntry]:
    """Return entries in explicit source order."""
    return sorted(vocabulary.entries, key=lambda entry: entry.source_order)


def entries_by_id(vocabulary: Vocabulary) -> dict[str, VocabularyEntry]:
    return {entry.id: entry for entry in vocabulary.entries}


def find_translation(entry: VocabularyEntry, explanation_language: str) -> str | None:
    """Find a translation whose language tag is compatible with the requested one."""
    normalized = explanation_language.casefold()
    for language_tag, translation in entry.translations.items():
        if language_tag.casefold() == normalized:
            return translation
    for language_tag, translation in entry.translations.items():
        if languages_compatible(language_tag, explanation_language):
            return translation
    return None


def build_vocabulary(
    language: str,
    entries: Iterable[VocabularyEntry],
) -> Vocabulary:
    """Create a vocabulary list with sequential source_order from entries order."""
    ordered = [
        entry.model_copy(update={"source_order": index}) for index, entry in enumerate(entries)
    ]
    return Vocabulary(language=language, entries=ordered)


def normalize_unicode(text: str, *, form: str = "NFC") -> str:
    """Normalize text for comparisons without changing stored content."""
    return unicodedata.normalize(form, text)


def dump_json(data: Any) -> str:
    """Serialize content deterministically while preserving Unicode characters."""
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


def atomic_write_text(path: Path | str, text: str) -> Path:
    """Write UTF-8 text to a sibling temporary file and atomically replace the target."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_name = handle.name
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
        temporary_name = None
    finally:
        if temporary_name is not None:
            Path(temporary_name).unlink(missing_ok=True)
    return path


def write_json_file(path: Path | str, data: Any) -> Path:
    return atomic_write_text(path, dump_json(data))


def save_vocabulary_file(path: Path | str, vocabulary: Vocabulary) -> Path:
    return write_json_file(
        path,
        vocabulary.model_dump(mode="json", exclude_none=True),
    )


__all__ = [
    "ContentValidationError",
    "atomic_write_text",
    "build_vocabulary",
    "dump_json",
    "entries_by_id",
    "find_translation",
    "load_vocabulary_file",
    "normalize_unicode",
    "ordered_entries",
    "parse_vocabulary",
    "save_vocabulary_file",
    "write_json_file",
]
