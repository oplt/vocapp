# Backend

Optional FastAPI and PostgreSQL service for account and synchronization
features. It is an independent uv project and is not part of the mobile app
package.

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

Health check: `GET http://127.0.0.1:8000/health`.

Database migrations:

```bash
uv run --directory backend alembic upgrade head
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

If a deployment platform needs a container, populate `backend/Dockerfile` and
build with:

```bash
docker build -t vocab-learning-backend backend
```
