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

The app never receives provider credentials. The backend receives no secrets
from the app package and may disable generation cleanly.