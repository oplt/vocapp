# Backend

Optional FastAPI and PostgreSQL service for account and synchronization
features. It is an independent uv project and is not part of the mobile app
package.

This optional service provides account-scoped review-event synchronization.
The mobile app remains fully usable without it.

## Setup

From the repository root:

```bash
uv sync --directory backend
```

This uses `backend/.venv` and `backend/uv.lock`. Install exactly the committed
lockfile with:

```bash
uv sync --directory backend --locked
```

For deployment without development dependencies:

```bash
uv sync --directory backend --no-dev
```

Refresh and commit the lock after changing `pyproject.toml`:

```bash
uv lock --directory backend
uv lock --directory backend --check
```

## Run

```bash
uv run --directory backend alembic upgrade head
uv run --directory backend uvicorn server.main:app --reload --port 8000
```

Health check (no database or credentials required):

```bash
curl http://127.0.0.1:8000/health
# {"status":"ok"}
```

## PostgreSQL development

Docker Compose starts PostgreSQL and the backend:

```bash
docker compose up --build
curl http://127.0.0.1:8000/health
```

Compose runs a one-shot Alembic migration service before starting the backend.
For production, run `alembic upgrade head` once as a deployment job before
rolling out application replicas; do not have every replica migrate concurrently.
Set `DATABASE_URL` and `JWT_SECRET` outside development. Replace the Compose
password and development secret; do not commit real secrets.

## Accounts

Registration creates an unverified account and sends a one-time email link.
Login is disabled until email verification. Password-reset links are also
single-use and expire; resetting a password revokes existing access tokens.
Configure `SMTP_HOST`, `SMTP_FROM_EMAIL`, `AUTH_PUBLIC_URL`, and (when required)
`SMTP_USERNAME`/`SMTP_PASSWORD`. Production requires HTTPS for `AUTH_PUBLIC_URL`
and SMTP STARTTLS. Authentication routes use persistent database-backed limits
for both the client IP and the account identifier.

`DELETE /account` permanently removes the account, its synchronized review events,
generation jobs, and quota state. This does not erase anonymous learning data on
the device. The client must clear its secure access-token entry after deletion or
sign-out. `GET /account/export` exports the server-held account and review data.

## Downloadable content

The backend serves the versioned files from `app/assets/content`:

```bash
curl http://127.0.0.1:8000/content/manifest
curl http://127.0.0.1:8000/content/packs/nl-en-demo-train
```

Manifest entries include SHA-256 checksums and byte sizes. Set `CONTENT_ROOT`
to another validated content bundle when deploying.

## On-demand generation

Generation requires authentication and is disabled unless a provider is configured:

```bash
GENERATION_PROVIDER=fake uv run --directory backend uvicorn server.main:app --port 8000
```

Use `fake` only for development and automated tests. Configure `GROQ_API_KEY`
and `GENERATION_PROVIDER=groq` on the trusted server for a real provider.
Generation requests are quota-limited and produce machine-generated draft output;
provider credentials are never served to the app.

Generation requests select 5–10 vocabulary entries by their IDs from the
configured course bundle. The backend sends the versioned lesson-pack schema and
canonical selected entries to the provider, then validates the result against
that schema, the course metadata, selected IDs/forms, and allowed answer forms.
Results remain drafts; successful parsing never publishes generated content.

Accepted jobs remain in the database until a worker claims them. Workers record
leases and attempt counts, reclaim jobs after an expired lease, and stop at the
job's maximum attempts. Cancelling a running job prevents a late worker result from
changing its status; a provider request already in progress may still complete and
incur provider cost.
The worker reuses a bounded HTTP client. Only transient network errors and HTTP
408/429/5xx responses are retried; retries honor `Retry-After` and use capped
exponential backoff, while invalid requests and generated-content validation
failures terminate without another provider call.

The worker-lease migration requeues jobs left `running` by the previous in-process
executor. Their provider call may have completed before the process stopped, so a
retry can incur another provider charge.

Admission atomically reserves one development cost unit per possible attempt and
one slot in the bounded `GENERATION_QUEUE_LIMIT` (default 100) queue. Each claimed
attempt consumes a unit even if it fails; unused retry reservations are released
when the job terminates or is cancelled. `cost_units` counts claimed provider
attempts, not dollars; `reserved_cost_units` covers possible retries. Prompt,
completion, and total tokens are accumulated from provider responses when present.
`GENERATION_MAX_OUTPUT_TOKENS` caps Groq's per-request output tokens.

These controls are safeguards, not production billing guarantees: estimates do
not represent provider prices, and provider-side monthly spend caps must also be
configured in the provider account where available. Failed requests without
provider usage are charged one conservative attempt unit.

## Tests and lint

```bash
uv run --directory backend pytest
uv run --directory backend ruff check server ../tests/backend
uv run --directory backend ruff format --check server ../tests/backend
```

Concurrent sync and generation-reservation integration tests require PostgreSQL
and are skipped when `TEST_POSTGRES_URL` is unset. For a local Compose database, run:

```bash
TEST_POSTGRES_URL=postgresql+psycopg://vocab:vocab@localhost:5432/vocab \
  uv run --directory backend pytest ../tests/backend/test_sync_postgres.py
```

## Build

```bash
uv build --directory backend
```
