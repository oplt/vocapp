# Content authoring guide

This directory defines the versioned content contracts and stores original
source vocabulary lists. The mobile app ships offline content from
`app/assets/content/`.

## Repository layout

| Path | Purpose |
| --- | --- |
| `content/schemas/*.schema.json` | JSON Schema (draft 2020-12) contracts for courses, vocabularies, lesson packs, and the manifest. |
| `content/sources/*.json` | Source vocabulary lists collected by authors. Keep these original or properly licensed. |
| `app/assets/content/manifest.json` | Index of all courses and lesson packs bundled with the app. |
| `app/assets/content/courses/<course-id>/course.json` | Course metadata and language pair. |
| `app/assets/content/courses/<course-id>/vocabulary.json` | Ordered vocabulary for the course. |
| `app/assets/content/courses/<course-id>/packs/<pack-id>.json` | Lesson packs for the course. |
| `docs/content-format.md` | Full field reference and cross-document invariants. |
| `docs/content-review.md` | Content review states and promotion rules. |

## Demonstration content

All bundled sample content is demonstration content and must not be treated as
a reviewed or complete course. It is marked in every place the app can read:

- IDs and titles use `-demo` / `(demonstration)`.
- `course.json` and every pack have `"demonstration": true`.
- Every demonstration pack has `"review": {"status": "demonstration"}`.

The validation layer enforces that the `demonstration` boolean and the review
status agree. Tests and UI should display demonstration content as a sample,
not as human-reviewed material.

## Adding a vocabulary list or a new language pair

No app code change is required. Language pairs are data: `target_language` and
`explanation_language` are BCP 47-style tags and the app treats them generically.

1. Choose a stable course ID, for example `es-fr-basics`, using lowercase ASCII
   letters, digits, and hyphens only.
2. Create an original vocabulary list at `content/sources/<course-id>.json`:

   ```json
   {
     "schema_version": "1.0",
     "language": "es",
     "entries": [
       {
         "id": "es-nino",
         "source_order": 0,
         "word": "niño",
         "language": "es",
         "translations": {"fr": "enfant"}
       }
     ]
   }
   ```

   - Use stable ASCII slug IDs for entries.
   - Assign `source_order` starting at `0` in ascending order; entries in the
     file must already be sorted by it.
   - Preserve accents, scripts, and phrases exactly; text is UTF-8 end to end.
   - Provide translations for the course explanation language (extra language
     keys are allowed). Use `"kind": "phrase"` for phrases if helpful.
   - Do not invent or silently download copyrighted datasets. Record the
     original source and license in the course metadata.
3. Create `app/assets/content/courses/<course-id>/course.json` with matching
   `target_language`, `explanation_language`, `content_version`, `source`, and
   `demonstration` flag. Set `vocabulary_file` to `"vocabulary.json"` and copy
   the source list into that course directory.
4. Add one or more lesson packs under
   `app/assets/content/courses/<course-id>/packs/<pack-id>.json`. Each pack
   needs 5–10 target words and 5–10 fill-in-the-blank exercises, each prompt
   with exactly one `{{blank}}` placeholder and at least one accepted answer.
   Every `vocabulary_id` reference must exist in that course's vocabulary.
   Keep pack language metadata identical/compatible with the course.
5. Register the course and packs in `app/assets/content/manifest.json`. The
   manifest metadata must match the referenced files (`id`, `title`,
   `content_version`, `demonstration`, language tags, paths).
6. Validate the whole bundle:

   ```bash
   uv run --directory generator python -c \
     "from vocab_generator.validate import validate_bundle; validate_bundle('app/assets/content')"
   uv run --directory generator pytest
   ```

For automated tests, put complete small bundles under `tests/fixtures/` and
invalid example documents under `tests/fixtures/invalid/`.

## Validation rules at a glance

- IDs must match `^[a-z0-9]+(?:-[a-z0-9]+)*$`.
- Text must be valid UTF-8 and must not contain unpaired surrogates or
  disallowed control characters; Unicode is preserved without ASCII escaping.
- Language metadata must be compatible: the primary language must match, and
  explicit script or region subtags must not conflict (`nl` and `nl-NL` are
  compatible; `en-US` and `en-GB` are not).
- Vocabulary entries need unique IDs, unique ascending `source_order`, and a
  translation for the course explanation language.
- Lesson packs fail when an answer list is missing/empty, a prompt does not
  contain exactly one `{{blank}}`, or a vocabulary/course reference is
  malformed or unknown.
- Manifest entries are cross-checked against the course and pack files.
- Human-reviewed/published packs require reviewer metadata; demonstration packs
  must have both `demonstration: true` and review status `demonstration`.
