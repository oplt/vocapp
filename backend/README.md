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
docker compose run --rm backend uv run alembic upgrade head
curl http://127.0.0.1:8000/health
```

Set `DATABASE_URL` and `JWT_SECRET` outside development. Replace the Compose
password and development secret; do not commit real secrets.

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

## Tests and lint

```bash
uv run --directory backend pytest
uv run --directory backend ruff check server ../tests/backend
uv run --directory backend ruff format --check server ../tests/backend
```

## Build

```bash
uv build --directory backend
```
