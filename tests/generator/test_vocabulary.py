from __future__ import annotations

import json
import unicodedata
from pathlib import Path

import pytest
from vocab_generator.models import VocabularyEntry
from vocab_generator.vocabulary import (
    build_vocabulary,
    dump_json,
    entries_by_id,
    find_translation,
    load_vocabulary_file,
    normalize_unicode,
    ordered_entries,
    save_vocabulary_file,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_CONTENT = REPO_ROOT / "app" / "assets" / "content"


def _entry(
    entry_id: str,
    word: str,
    *,
    source_order: int,
    translations: dict[str, str] | None = None,
    language: str = "de",
) -> VocabularyEntry:
    return VocabularyEntry(
        id=entry_id,
        source_order=source_order,
        word=word,
        language=language,
        translations=translations or {"en": "translation"},
    )


def test_ordered_entries_and_lookup_helpers() -> None:
    vocabulary = load_vocabulary_file(SAMPLE_CONTENT / "courses" / "nl-en-demo" / "vocabulary.json")
    ordered = ordered_entries(vocabulary)
    assert [entry.source_order for entry in ordered] == sorted(
        entry.source_order for entry in vocabulary.entries
    )
    assert ordered[0].word == "café"
    by_id = entries_by_id(vocabulary)
    assert by_id["nl-cafe"].word == "café"
    assert find_translation(by_id["nl-trein"], "en") == "the train"
    assert find_translation(by_id["nl-trein"], "en-GB") == "the train"
    assert find_translation(by_id["nl-trein"], "de") is None


def test_build_vocabulary_assigns_sequential_order() -> None:
    entries = [
        _entry("de-b", "Straße", source_order=99),
        _entry("de-a", "Frühstück", source_order=42),
    ]
    vocabulary = build_vocabulary("de", entries)
    assert [entry.id for entry in vocabulary.entries] == ["de-b", "de-a"]
    assert [entry.source_order for entry in vocabulary.entries] == [0, 1]
    assert [entry.source_order for entry in ordered_entries(vocabulary)] == [0, 1]


def test_find_translation_prefers_exact_tag_over_compatible_tag() -> None:
    entry = _entry(
        "de-test",
        "Test",
        source_order=0,
        translations={"en-GB": "test (UK)", "en": "test"},
    )
    assert find_translation(entry, "en-GB") == "test (UK)"
    assert find_translation(entry, "en") == "test"


def test_unicode_round_trip_preserves_accents_and_scripts(tmp_path: Path) -> None:
    words = [
        "café",
        "Frühstück",
        "Straße",
        "niño",
        "日本語",
        "こんにちは",
        "de trein nemen",
    ]
    entries = [
        _entry(f"x-entry-{index}", word, source_order=index) for index, word in enumerate(words)
    ]
    vocabulary = build_vocabulary("de", entries)
    target = tmp_path / "nested" / "vocabulary.json"
    save_vocabulary_file(target, vocabulary)

    raw = target.read_text(encoding="utf-8")
    assert "café" in raw
    assert "Frühstück" in raw
    assert "日本語" in raw
    assert "\\u" not in raw

    loaded = load_vocabulary_file(target)
    assert [entry.word for entry in loaded.entries] == words
    assert loaded.model_dump() == vocabulary.model_dump()
    assert dump_json(vocabulary.model_dump(mode="json", exclude_none=True)) == raw


def test_unicode_round_trip_preserves_nfc_and_nfd_without_normalizing() -> None:
    nfc = "café"
    nfd = unicodedata.normalize("NFD", nfc)
    assert nfc != nfd

    vocabulary = build_vocabulary(
        "fr",
        [
            _entry("fr-nfc", nfc, source_order=0, language="fr"),
            _entry("fr-nfd", nfd, source_order=1, language="fr"),
        ],
    )
    serialized = dump_json(vocabulary.model_dump(mode="json"))
    data = json.loads(serialized)
    assert data["entries"][0]["word"] == nfc
    assert data["entries"][1]["word"] == nfd
    assert normalize_unicode(nfd) == nfc
    assert normalize_unicode(nfd, form="NFD") == nfd


@pytest.mark.parametrize(
    "bad_text",
    ["bad\ud800text", "bad\x00text", "bad\x07text"],
)
def test_malformed_unicode_is_rejected(bad_text: str) -> None:
    with pytest.raises(ValueError):
        _entry("x-bad", bad_text, source_order=0)


def test_dump_json_is_deterministic_and_utf8() -> None:
    data = {"z": "日本語", "a": "café"}
    assert dump_json(data) == dump_json(data)
    assert "日本語" in dump_json(data)
    assert json.loads(dump_json(data)) == data
