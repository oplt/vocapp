from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from vocab_generator.models import (
    Exercise,
    ensure_languages_compatible,
    languages_compatible,
    validate_language_tag,
)
from vocab_generator.validate import (
    ContentValidationError,
    load_course_file,
    load_lesson_pack_file,
    load_schema,
    load_vocabulary_file,
    parse_course,
    parse_lesson_pack,
    parse_manifest,
    parse_vocabulary,
    validate_bundle,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_CONTENT = REPO_ROOT / "app" / "assets" / "content"
FIXTURES = REPO_ROOT / "tests" / "fixtures"
VALID_BUNDLE = FIXTURES / "valid-bundle"
INVALID_FIXTURES = FIXTURES / "invalid"


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: Any) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _valid_pack_data() -> dict[str, Any]:
    return _read_json(VALID_BUNDLE / "courses" / "es-fr-demo" / "packs" / "es-fr-demo-morning.json")


def _copy_valid_bundle(tmp_path: Path) -> Path:
    bundle = tmp_path / "bundle"
    shutil.copytree(VALID_BUNDLE, bundle)
    return bundle


def _expect_error(callable_: Any, *fragments: str) -> ContentValidationError:
    with pytest.raises(ContentValidationError) as excinfo:
        callable_()
    message = str(excinfo.value)
    assert excinfo.value.errors
    for fragment in fragments:
        assert fragment in message, f"expected {fragment!r} in error:\n{message}"
    return excinfo.value


def test_all_schemas_are_valid_draft_2020_12() -> None:
    for name in ("course", "vocabulary", "lesson-pack", "manifest"):
        Draft202012Validator.check_schema(load_schema(name))


def test_bundled_demonstration_content_validates() -> None:
    bundle = validate_bundle(SAMPLE_CONTENT)
    assert set(bundle.courses) == {"nl-en-demo", "de-tr-demo"}
    assert set(bundle.packs) == {"nl-en-demo-train", "de-tr-demo-breakfast"}
    for course in bundle.courses.values():
        assert course.demonstration is True
    for pack in bundle.packs.values():
        assert pack.demonstration is True
        assert pack.review.status == "demonstration"
    assert bundle.vocabularies["nl-en-demo"].entries[0].word == "café"
    assert any(
        entry.word == "de trein nemen" for entry in bundle.vocabularies["nl-en-demo"].entries
    )
    assert bundle.vocabularies["de-tr-demo"].entries[0].word == "Frühstück"
    assert bundle.courses["de-tr-demo"].explanation_language == "tr"


def test_valid_fixture_bundle_validates() -> None:
    bundle = validate_bundle(VALID_BUNDLE)
    assert list(bundle.packs) == ["es-fr-demo-morning"]
    assert bundle.courses["es-fr-demo"].target_language == "es"
    assert bundle.courses["es-fr-demo"].explanation_language == "fr"


def test_source_vocabulary_lists_match_bundled_samples() -> None:
    source_dir = REPO_ROOT / "content" / "sources"
    for course_id in ("nl-en-demo", "de-tr-demo"):
        source = load_vocabulary_file(source_dir / f"{course_id}.json")
        bundled = load_vocabulary_file(SAMPLE_CONTENT / "courses" / course_id / "vocabulary.json")
        assert source.model_dump() == bundled.model_dump()


def test_invalid_id_fails_with_location() -> None:
    _expect_error(
        lambda: load_lesson_pack_file(INVALID_FIXTURES / "invalid-id-pack.json"),
        "$.id",
        "Invalid ID",
        "stable ID",
    )


@pytest.mark.parametrize(
    "bad_id",
    ["Bad_ID", "Upper", "two--hyphens", "-leading", "trailing-", "has space", "café"],
)
def test_invalid_stable_ids_fail(bad_id: str) -> None:
    pack_data = _valid_pack_data()
    pack_data["id"] = bad_id
    _expect_error(lambda: parse_lesson_pack(pack_data), "$.id", "stable ID")


def test_missing_answers_fail() -> None:
    _expect_error(
        lambda: load_lesson_pack_file(INVALID_FIXTURES / "missing-answers-pack.json"),
        "$.exercises[0].answers",
        "non-empty",
    )


def test_exercise_requires_exactly_one_blank() -> None:
    pack_data = _valid_pack_data()
    pack_data["exercises"][0]["prompt"] = "El niño lee un libro."
    _expect_error(
        lambda: parse_lesson_pack(pack_data),
        "$.exercises[0].prompt",
    )

    pack_data = _valid_pack_data()
    pack_data["exercises"][0]["prompt"] = "El {{blank}} lee un {{blank}}."
    _expect_error(
        lambda: parse_lesson_pack(pack_data),
        "exactly one {{blank}} placeholder",
    )


def test_lesson_pack_topics_must_be_unique() -> None:
    pack_data = _valid_pack_data()
    pack_data["topics"] = ["Travel", "travel"]
    _expect_error(
        lambda: parse_lesson_pack(pack_data),
        "topics must not contain duplicates",
    )


def test_malformed_vocabulary_reference_fails_cross_document_check(tmp_path: Path) -> None:
    bundle = _copy_valid_bundle(tmp_path)
    pack_path = bundle / "courses" / "es-fr-demo" / "packs" / "es-fr-demo-morning.json"
    _write_json(pack_path, _read_json(INVALID_FIXTURES / "malformed-reference-pack.json"))

    _expect_error(
        lambda: validate_bundle(bundle),
        "es-fr-demo-morning",
        "unknown vocabulary_id",
        "es-unknown",
    )


def test_malformed_course_reference_in_pack_fails(tmp_path: Path) -> None:
    bundle = _copy_valid_bundle(tmp_path)
    pack_path = bundle / "courses" / "es-fr-demo" / "packs" / "es-fr-demo-morning.json"
    pack_data = _read_json(pack_path)
    pack_data["course_id"] = "es-unknown-demo"
    _write_json(pack_path, pack_data)

    _expect_error(
        lambda: validate_bundle(bundle),
        "manifest pack 'es-fr-demo-morning'",
        "course_id 'es-fr-demo' does not match pack file value 'es-unknown-demo'",
    )


def test_manifest_rejects_unknown_course_reference() -> None:
    manifest = _read_json(VALID_BUNDLE / "manifest.json")
    manifest["packs"][0]["course_id"] = "unknown-course"
    _expect_error(
        lambda: parse_manifest(manifest),
        "unknown course_id",
        "unknown-course",
    )


def test_manifest_rejects_duplicate_ids_and_paths() -> None:
    manifest = _read_json(VALID_BUNDLE / "manifest.json")
    manifest["courses"].append(dict(manifest["courses"][0]))
    _expect_error(lambda: parse_manifest(manifest), "duplicate manifest course ID")

    manifest = _read_json(VALID_BUNDLE / "manifest.json")
    manifest["packs"].append(dict(manifest["packs"][0]))
    _expect_error(lambda: parse_manifest(manifest), "duplicate manifest pack ID")


def test_manifest_file_mismatch_fails(tmp_path: Path) -> None:
    bundle = _copy_valid_bundle(tmp_path)
    manifest_path = bundle / "manifest.json"
    manifest = _read_json(manifest_path)
    manifest["courses"][0]["title"] = "Different title"
    _write_json(manifest_path, manifest)

    _expect_error(
        lambda: validate_bundle(bundle),
        "manifest course 'es-fr-demo'",
        "title",
        "Different title",
    )


def test_pack_language_mismatch_fails_cross_document_check(tmp_path: Path) -> None:
    bundle = _copy_valid_bundle(tmp_path)
    pack_path = bundle / "courses" / "es-fr-demo" / "packs" / "es-fr-demo-morning.json"
    _write_json(pack_path, _read_json(INVALID_FIXTURES / "language-mismatch-pack.json"))
    manifest_path = bundle / "manifest.json"
    manifest = _read_json(manifest_path)
    manifest["packs"][0]["target_language"] = "fr"
    _write_json(manifest_path, manifest)

    _expect_error(
        lambda: validate_bundle(bundle),
        "lesson pack 'es-fr-demo-morning' target_language",
        "incompatible language metadata",
        "'es'",
        "'fr'",
    )


def test_manifest_language_mismatch_fails(tmp_path: Path) -> None:
    bundle = _copy_valid_bundle(tmp_path)
    manifest_path = bundle / "manifest.json"
    manifest = _read_json(manifest_path)
    manifest["courses"][0]["target_language"] = "de"
    _write_json(manifest_path, manifest)

    _expect_error(
        lambda: validate_bundle(bundle),
        "manifest course 'es-fr-demo' target_language",
        "incompatible language metadata",
    )


def test_vocabulary_missing_explanation_translation_fails(tmp_path: Path) -> None:
    bundle = _copy_valid_bundle(tmp_path)
    vocab_path = bundle / "courses" / "es-fr-demo" / "vocabulary.json"
    vocab = _read_json(vocab_path)
    vocab["entries"][0]["translations"] = {"de": "Kind"}
    _write_json(vocab_path, vocab)

    _expect_error(
        lambda: validate_bundle(bundle),
        "vocabulary entry 'es-nino'",
        "missing translation for explanation_language 'fr'",
    )


def test_vocabulary_region_conflict_fails_with_helpful_error(tmp_path: Path) -> None:
    bundle = _copy_valid_bundle(tmp_path)
    course_path = bundle / "courses" / "es-fr-demo" / "course.json"
    course = _read_json(course_path)
    course["explanation_language"] = "fr-FR"
    _write_json(course_path, course)
    manifest_path = bundle / "manifest.json"
    manifest = _read_json(manifest_path)
    manifest["courses"][0]["explanation_language"] = "fr-FR"
    manifest["packs"][0]["explanation_language"] = "fr-FR"
    _write_json(manifest_path, manifest)
    pack_path = bundle / "courses" / "es-fr-demo" / "packs" / "es-fr-demo-morning.json"
    pack = _read_json(pack_path)
    pack["explanation_language"] = "fr-FR"
    _write_json(pack_path, pack)
    vocab_path = bundle / "courses" / "es-fr-demo" / "vocabulary.json"
    vocab = _read_json(vocab_path)
    vocab["entries"][0]["translations"] = {"fr-CA": "enfant"}
    _write_json(vocab_path, vocab)

    _expect_error(
        lambda: validate_bundle(bundle),
        "translation language metadata ['fr-CA']",
        "incompatible with explanation_language 'fr-FR'",
    )


def test_vocabulary_language_mismatch_fails(tmp_path: Path) -> None:
    bundle = _copy_valid_bundle(tmp_path)
    vocab_path = bundle / "courses" / "es-fr-demo" / "vocabulary.json"
    vocab = _read_json(vocab_path)
    vocab["language"] = "fr"
    for entry in vocab["entries"]:
        entry["language"] = "fr"
    _write_json(vocab_path, vocab)

    _expect_error(
        lambda: validate_bundle(bundle),
        "course 'es-fr-demo' vocabulary language",
        "incompatible language metadata",
    )


def test_language_compatibility_rules() -> None:
    assert languages_compatible("nl", "nl-NL")
    assert languages_compatible("zh-Hans", "zh-Hans-CN")
    assert languages_compatible("pt-BR", "pt-BR")
    assert not languages_compatible("nl", "en")
    assert not languages_compatible("en-US", "en-GB")
    assert not languages_compatible("zh-Hans", "zh-Hant")

    with pytest.raises(ValueError, match="incompatible language metadata"):
        ensure_languages_compatible("en-US", "en-GB", context="test context")
    assert "test context" in str(
        pytest.raises(
            ValueError,
            ensure_languages_compatible,
            "en-US",
            "en-GB",
            context="test context",
        ).value
    )


def test_duplicate_and_unsorted_vocabulary_entries_fail() -> None:
    _expect_error(
        lambda: load_vocabulary_file(INVALID_FIXTURES / "duplicate-order-vocabulary.json"),
        "duplicate source_order 0",
    )

    vocab_data = _read_json(VALID_BUNDLE / "courses" / "es-fr-demo" / "vocabulary.json")
    vocab_data["entries"][1]["source_order"] = 9
    _expect_error(
        lambda: parse_vocabulary(vocab_data),
        "sorted by ascending source_order",
    )

    vocab_data = _read_json(VALID_BUNDLE / "courses" / "es-fr-demo" / "vocabulary.json")
    vocab_data["entries"][1]["id"] = "es-nino"
    _expect_error(lambda: parse_vocabulary(vocab_data), "duplicate vocabulary entry ID")


def test_demonstration_and_review_status_must_agree() -> None:
    _expect_error(
        lambda: load_lesson_pack_file(INVALID_FIXTURES / "demo-status-mismatch-pack.json"),
        "demonstration flag and review status 'demonstration' must agree",
    )

    pack_data = _valid_pack_data()
    pack_data["demonstration"] = False
    pack_data["review"] = {"status": "human_reviewed"}
    _expect_error(lambda: parse_lesson_pack(pack_data), "requires a reviewer")

    pack_data["review"]["reviewer"] = "A. Reviewer"
    pack_data["review"]["reviewed_at"] = "2026-02-29"
    _expect_error(lambda: parse_lesson_pack(pack_data), "valid calendar date")

    pack_data["review"]["reviewed_at"] = "2026-01-01"
    pack = parse_lesson_pack(pack_data)
    assert pack.review.status == "human_reviewed"
    assert pack.generation.method == "human"


def test_duplicate_target_words_and_exercise_ids_fail() -> None:
    pack_data = _valid_pack_data()
    pack_data["target_words"][1]["vocabulary_id"] = pack_data["target_words"][0]["vocabulary_id"]
    _expect_error(
        lambda: parse_lesson_pack(pack_data),
        "duplicate target word vocabulary_id",
    )

    pack_data = _valid_pack_data()
    pack_data["exercises"][1]["id"] = pack_data["exercises"][0]["id"]
    _expect_error(lambda: parse_lesson_pack(pack_data), "duplicate exercise ID")


def test_missing_course_fields_and_bad_unicode_fail() -> None:
    course_data = _read_json(VALID_BUNDLE / "courses" / "es-fr-demo" / "course.json")
    del course_data["source"]
    _expect_error(lambda: parse_course(course_data), "$", "'source' is a required property")

    vocab_data = _read_json(VALID_BUNDLE / "courses" / "es-fr-demo" / "vocabulary.json")
    vocab_data["entries"][0]["word"] = "ni\u00f1o"
    assert parse_vocabulary(vocab_data).entries[0].word == "niño"

    vocab_data["entries"][0]["word"] = "ni\ud800o"
    _expect_error(lambda: parse_vocabulary(vocab_data), "unpaired Unicode surrogate")

    vocab_data["entries"][0]["word"] = "ni\x00o"
    _expect_error(lambda: parse_vocabulary(vocab_data), "NUL")


def test_invalid_path_traversal_fails() -> None:
    course_data = _read_json(VALID_BUNDLE / "courses" / "es-fr-demo" / "course.json")
    course_data["vocabulary_file"] = "../outside.json"
    _expect_error(lambda: parse_course(course_data), "$.vocabulary_file")


def test_missing_translation_and_empty_text_fail() -> None:
    vocab_data = _read_json(VALID_BUNDLE / "courses" / "es-fr-demo" / "vocabulary.json")
    vocab_data["entries"][0]["translations"] = {}
    _expect_error(
        lambda: parse_vocabulary(vocab_data),
        "$.entries[0].translations",
        "non-empty",
    )

    vocab_data = _read_json(VALID_BUNDLE / "courses" / "es-fr-demo" / "vocabulary.json")
    vocab_data["entries"][0]["word"] = "   "
    _expect_error(lambda: parse_vocabulary(vocab_data), "whitespace-only")


def test_adding_new_language_pair_requires_content_only(tmp_path: Path) -> None:
    course_dir = tmp_path / "courses" / "ja-en-demo"
    pack_dir = course_dir / "packs"
    pack_dir.mkdir(parents=True)
    entries = [
        {
            "id": "ja-konnichiwa",
            "source_order": 0,
            "word": "こんにちは",
            "language": "ja",
            "kind": "phrase",
            "translations": {"en": "hello"},
        },
        {
            "id": "ja-arigatou",
            "source_order": 1,
            "word": "ありがとう",
            "language": "ja",
            "translations": {"en": "thank you"},
        },
        {
            "id": "ja-hon",
            "source_order": 2,
            "word": "本",
            "language": "ja",
            "translations": {"en": "book"},
        },
        {
            "id": "ja-yomu",
            "source_order": 3,
            "word": "読む",
            "language": "ja",
            "translations": {"en": "to read"},
        },
        {
            "id": "ja-hon-o-yomu",
            "source_order": 4,
            "word": "本を読む",
            "language": "ja",
            "kind": "phrase",
            "translations": {"en": "to read a book"},
        },
    ]
    course = {
        "schema_version": "1.0",
        "id": "ja-en-demo",
        "title": "Japanese basics (demonstration)",
        "target_language": "ja",
        "explanation_language": "en",
        "content_version": "1.0.0",
        "source": {"name": "Original demonstration vocabulary", "license": "CC0-1.0"},
        "demonstration": True,
        "vocabulary_file": "vocabulary.json",
    }
    vocabulary = {"schema_version": "1.0", "language": "ja", "entries": entries}
    target_ids = [entry["id"] for entry in entries]
    exercises = [
        {
            "id": f"ja-demo-ex-{index}",
            "vocabulary_id": entry["id"],
            "prompt": "文脈 {index}: {{blank}}",
            "answers": [entry["word"]],
            "explanation": f"{entry['word']} means {entry['translations']['en']}.",
        }
        for index, entry in enumerate(entries, start=1)
    ]
    pack = {
        "schema_version": "1.0",
        "id": "ja-en-demo-reading",
        "course_id": "ja-en-demo",
        "title": "Reading (demonstration)",
        "target_language": "ja",
        "explanation_language": "en",
        "content_version": "1.0.0",
        "demonstration": True,
        "generation": {"method": "human"},
        "review": {"status": "demonstration"},
        "paragraph": "こんにちは。ありがとう。本を読む。",
        "target_words": [
            {"vocabulary_id": vocabulary_id, "surface_form": entry["word"]}
            for vocabulary_id, entry in zip(target_ids, entries, strict=True)
        ],
        "exercises": exercises,
    }
    manifest = {
        "schema_version": "1.0",
        "courses": [
            {
                "id": "ja-en-demo",
                "path": "courses/ja-en-demo/course.json",
                "title": course["title"],
                "target_language": "ja",
                "explanation_language": "en",
                "content_version": "1.0.0",
                "demonstration": True,
            }
        ],
        "packs": [
            {
                "id": "ja-en-demo-reading",
                "course_id": "ja-en-demo",
                "path": "courses/ja-en-demo/packs/ja-en-demo-reading.json",
                "title": pack["title"],
                "target_language": "ja",
                "explanation_language": "en",
                "content_version": "1.0.0",
                "demonstration": True,
            }
        ],
    }
    _write_json(tmp_path / "manifest.json", manifest)
    _write_json(course_dir / "course.json", course)
    _write_json(course_dir / "vocabulary.json", vocabulary)
    _write_json(pack_dir / "ja-en-demo-reading.json", pack)

    bundle = validate_bundle(tmp_path)
    loaded_course = load_course_file(course_dir / "course.json")
    assert loaded_course.target_language == "ja"
    assert bundle.packs["ja-en-demo-reading"].paragraph == "こんにちは。ありがとう。本を読む。"
    assert bundle.vocabularies["ja-en-demo"].entries[4].word == "本を読む"


def test_exercise_model_rejects_duplicate_answers() -> None:
    with pytest.raises(ValueError, match="must not contain duplicates"):
        Exercise(
            id="ex-1",
            vocabulary_id="es-nino",
            prompt="El {{blank}} lee.",
            answers=["niño", "niño"],
            explanation="duplicate test",
        )


def test_language_tag_validator_rejects_malformed_tag() -> None:
    for bad_tag in ("not a language tag", "123", "nl--NL", "nl-", ""):
        with pytest.raises(ValueError, match="BCP 47"):
            validate_language_tag(bad_tag)

    vocab_data = _read_json(VALID_BUNDLE / "courses" / "es-fr-demo" / "vocabulary.json")
    vocab_data["entries"][0]["language"] = "not a language tag"
    _expect_error(lambda: parse_vocabulary(vocab_data), "$.entries[0].language")
