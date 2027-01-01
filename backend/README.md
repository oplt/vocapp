# Backend

Optional FastAPI and PostgreSQL service for account and synchronization
features. It is an independent uv project and is not part of the mobile app
package.

Phase 0 provides a minimal FastAPI app with a `GET /health` endpoint. Account
sync and database migrations are implemented in later roadmap phases.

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
