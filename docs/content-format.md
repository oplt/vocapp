# Content format reference

Content documents are UTF-8 JSON validated against JSON Schema draft 2020-12
schemas in `content/schemas/` and against typed/semantic models in
`generator/vocab_generator/models.py`.

## Shared conventions

- `schema_version`: currently `"1.0"`.
- Stable IDs: `^[a-z0-9]+(?:-[a-z0-9]+)*$` (lowercase ASCII words separated by
  single hyphens). Examples: `nl-en-demo`, `nl-cafe`, `nl-en-demo-train`.
- Language tags: BCP 47-style `^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$`
  (for example `nl`, `de`, `tr`, `es`, `zh-Hans-CN`).
- Content versions: semantic `MAJOR.MINOR.PATCH` strings.
- Relative paths: forward-slash, no leading `/` or `..` segments; resolved
  inside the content root.
- Text fields: non-empty, valid UTF-8, no unpaired surrogates, and no control
  characters except newline, carriage return, and tab. Accents, non-Latin
  scripts, and phrases are preserved exactly.

### Language compatibility

Cross-document checks compare BCP 47 primary language plus explicit script and
region subtags:

- Primary languages must match (`nl` and `en` conflict).
- If both tags specify a script, scripts must match (`zh-Hans` and `zh-Hant`
  conflict).
- If both tags specify a region, regions must match (`en-US` and `en-GB`
  conflict; `nl` and `nl-NL` are compatible because the broader tag does not
  declare a conflicting region).

This rule applies to manifest vs. files, pack vs. course, course vs.
vocabulary language, entry vs. vocabulary language, and vocabulary translations
vs. course explanation language.

## Course (`content/schemas/course.schema.json`)

Required fields:

- `schema_version`, `id`, `title`
- `target_language` (language being learned)
- `explanation_language` (language of translations and explanations)
- `content_version`
- `source`: `{ "name", "license", optional "url" (http/https), optional "attribution" }`
- `demonstration`: boolean
- `vocabulary_file`: relative path from the course directory

Optional fields: `description`, `proficiency_level`, `tags` (unique strings).

## Vocabulary (`content/schemas/vocabulary.schema.json`)

Document fields: `schema_version`, `language`, `entries` (at least one).

Each entry requires:

- `id` (stable ID, unique in the list)
- `source_order` (non-negative integer, unique; entries must be sorted
  ascending by this value)
- `word` (single word or phrase)
- `language` (must be compatible with the document language)
- `translations`: non-empty object mapping language tags to non-empty text;
  at least one key must be compatible with the course `explanation_language`

Optional entry fields: `kind` (`"word"` or `"phrase"`, default `"word"`),
`part_of_speech`, `level`, `example` (`{ "text", optional "translation" }`),
`notes`, `inflected_forms` (unique strings), `regional_usage`.

`content/sources/` stores source lists in this format; bundled courses keep a
copy at `vocabulary.json` referenced by the course file.

## Lesson pack (`content/schemas/lesson-pack.schema.json`)

Required fields:

- `schema_version`, `id`, `course_id`, `title`
- `target_language`, `explanation_language` (must be compatible with the
  referenced course)
- `content_version`
- `demonstration`: boolean
- `generation`: `{ "method": "human" | "llm" | "hybrid", optional "model", "prompt_version", "notes" }`
- `review`: `{ "status", optional "reviewer", optional "reviewed_at" }`
- `paragraph`: short reading text
- `target_words`: 5–10 entries, each with `vocabulary_id` and `surface_form`
  (optional `notes`); vocabulary IDs must be unique within the pack
- `exercises`: 5–10 entries, each with `id`, `vocabulary_id`, `prompt`,
  `answers` (at least one unique accepted answer), and `explanation`

Exercise `prompt` must contain exactly one `{{blank}}` placeholder. Every
`vocabulary_id` in `target_words` and `exercises` must exist in the course
vocabulary. Exercise IDs must be unique within the pack.

Review statuses: `draft`, `machine_validated`, `human_reviewed`, `published`,
`demonstration`. `human_reviewed` and `published` require `reviewer`;
`demonstration` must match `demonstration: true`, and any non-demonstration
pack must not use `"demonstration"` status.

## Manifest (`content/schemas/manifest.schema.json`)

`manifest.json` lives at the content root:

- `courses`: entries with `id`, `path`, `title`, `target_language`,
  `explanation_language`, `content_version`, `demonstration`
- `packs`: entries with `id`, `course_id`, `path`, `title`,
  `target_language`, `explanation_language`, `content_version`,
  `demonstration`

Course and pack IDs/paths must be unique. Every pack `course_id` must refer to
a manifest course. When validating a bundle, referenced files are loaded and
their IDs, titles, versions, demonstration flags, and language tags are
cross-checked against the manifest entries; vocabulary and pack references are
resolved under the content root.

## Validation API

`generator/vocab_generator/validate.py` exposes:

- `parse_course`, `parse_vocabulary`, `parse_lesson_pack`, `parse_manifest`
- `load_course_file`, `load_vocabulary_file`, `load_lesson_pack_file`,
  `load_manifest_file`
- `validate_bundle(root) -> ContentBundle` (loads and cross-checks everything)
- `ContentValidationError` with `.errors` and newline-joined messages that
  include document paths and JSON locations such as `$.exercises[0].answers`.

`generator/vocab_generator/vocabulary.py` adds ordering/translation/Unicode
helpers and deterministic UTF-8 JSON serialization.
