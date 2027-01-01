# Architecture

The project is three independent uv packages:

- `app/`: offline-first Flet application and SQLite learner state.
- `generator/`: trusted content authoring, validation, and provider tooling.
- `backend/`: optional FastAPI/PostgreSQL accounts, sync, downloads, and jobs.

Bundled content ships in `app/assets/content`. Optional server content is served
from a configured content root. Generated packs remain `draft` or
`machine_validated` and are never promoted by the provider.

Review events are append-only, deduplicated by stable event ID, and recomputed
deterministically by occurrence time, server arrival time, and event ID.

Lesson answers and review state are stored locally in SQLite. The due-state key
is `(course_id, word_id)`; this keeps identical word IDs in separate courses
independent. New words become due after their lesson is answered. A review
rating and its event are committed together. Ratings use the four-button
schedule: Again (0), Hard (3), Good (4), and Easy (5), with scheduler version 1.
The app uses the platform user data directory for its database; set
`VOCAB_APP_DATA_DIR` to override it for development or testing.

Optional content downloads require a manifest SHA-256 and store state per
`(course_id, relative_path, sha256)`. A partial is resumed only when its recorded
length matches the file and the server returns a matching `206 Content-Range`;
otherwise the transfer restarts from zero. JSON lesson packs are validated before
atomic installation. Previous course-only download records are retained as legacy
metadata and are not trusted for resuming.

The lesson browser keeps searchable metadata and Unicode word-prefix terms in
SQLite, reads completion state in one page query, and constructs at most 40
lesson cards at a time in an on-demand `ListView`. Search waits 250 ms after the
last keystroke. Parsed lesson bundles are kept in a bounded eight-pack cache and
are invalidated when content is installed or its manifest version changes.
Asynchronous downloads use a bounded HTTPX connection pool, request timeouts,
cancellation, and retries for transient failures; persisted progress is throttled
by byte count or elapsed time and flushed on interruption.
The optional account sync client sends review events in bounded batches and
downloads cursor pages incrementally over the same asynchronous, retry-aware
transport; its token provider is called for each request so callers can retrieve
credentials from the secure token store without retaining them in the client.

The `vocab_app.performance` logger emits JSON timing records for startup, screen
construction, lesson loading, catalog search, database operations, and downloads.
Scroll records include loaded and total item counts plus scroll position to make
device profiling observable without logging learner content.

The app never receives provider credentials. The backend receives no secrets
from the app package and may disable generation cleanly.

Generation jobs are persisted and claimed atomically by database-backed workers.
Each claim records an owner and lease; expired leases are recovered up to the
job's attempt limit. Completion, failure, and cancellation are conditional on the
job still being owned and active, so a late provider response cannot overwrite a
cancelled job. A provider call already in progress may still incur cost after
cancellation.