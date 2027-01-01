# Vocabulary Learning App

Offline-first multilingual vocabulary learning app built with Python and Flet,
with a separate content-generation CLI and an optional FastAPI backend.

## Projects and dependency boundaries

This repository contains three independent uv projects. Each has its own
`pyproject.toml`, `uv.lock`, and existing virtual environment directory.

| Project | Manifest | Lockfile | Environment | Purpose |
| --- | --- | --- | --- | --- |
| Mobile app (root) | `pyproject.toml` | `uv.lock` | `.venv` | Flet app and app development tools |
| Generator | `generator/pyproject.toml` | `generator/uv.lock` | `generator/.venv` | Vocabulary validation and lesson-pack generation |
| Backend | `backend/pyproject.toml` | `backend/uv.lock` | `backend/.venv` | Optional FastAPI/PostgreSQL service |

The mobile app runtime dependency is only `flet`. Flet build/run tooling
(`flet[all]`) is in the root dev dependency group and is not part of the app's
runtime requirements. Generator providers (`groq`) and backend/database
packages (`fastapi`, `sqlalchemy`, `psycopg`, `alembic`) are not dependencies
of the mobile app package. Do not add `requirements.txt` files; use the
project-local `pyproject.toml` and `uv.lock`.

## Prerequisites

- [uv](https://docs.astral.sh/uv/) (this repository was configured with
  uv 0.14.0)
- Python 3.14 available to uv (the existing `.venv` directories use Python
  3.14)
- Flutter and Android SDK/toolchain for Android builds (Flet can assist with
  SDK setup; builds are not possible without them)

`uv sync` reuses the existing `.venv` in each project directory. Do not create
additional virtual environments. If your shell has `VIRTUAL_ENV` pointing at
another environment, uv prints a warning and continues to use the project
`.venv`; you can `unset VIRTUAL_ENV` to silence it.

## Setup

From the repository root:

```bash
# Mobile app + root dev dependencies -> .venv
uv sync

# Generator + generator dev dependencies -> generator/.venv
uv sync --directory generator

# Backend + backend dev dependencies -> backend/.venv
uv sync --directory backend
```

Install a lockfile exactly as committed (CI or reproducible setup):

```bash
uv sync --locked
uv sync --directory generator --locked
uv sync --directory backend --locked
```

Install the backend without development dependencies (production/container):

```bash
uv sync --directory backend --no-dev
```

Regenerate the locks after changing a `pyproject.toml` and commit all three
lockfiles:

```bash
uv lock
uv lock --directory generator
uv lock --directory backend
```

To verify lockfiles are current without modifying them:

```bash
uv lock --check
uv lock --directory generator --check
uv lock --directory backend --check
```

## Execution

### Mobile app (root project, `.venv`)

Run on desktop for development:

```bash
uv run flet run app/main.py
```

Run in a web browser:

```bash
uv run flet run --web app/main.py
```

### Content generator (`generator/.venv`)

The console script is `vocab-generator`:

```bash
uv run --directory generator vocab-generator --help
```

You can also invoke the module directly:

```bash
uv run --directory generator python -m vocab_generator.cli --help
```

Provider credentials are read from the environment (see `.env.example`). Never
commit real keys or expose them in the app.

### Backend (`backend/.venv`)

Run the API locally:

```bash
uv run --directory backend uvicorn server.main:app --reload --port 8000
```

The health endpoint is intended at `http://127.0.0.1:8000/health`. Database
migrations use Alembic:

```bash
uv run --directory backend alembic upgrade head
```

## Testing and quality checks

Run each project's checks inside its own environment so dependencies stay
isolated:

```bash
# App
uv run pytest
uv run ruff check app tests/app
uv run ruff format --check app tests/app

# Generator
uv run --directory generator pytest
uv run --directory generator ruff check vocab_generator ../tests/generator
uv run --directory generator ruff format --check vocab_generator ../tests/generator

# Backend
uv run --directory backend pytest
uv run --directory backend ruff check server ../tests/backend
uv run --directory backend ruff format --check server ../tests/backend
```

The same commands are available through `make`:

```bash
make sync          # sync all three projects
make test          # run all three test suites
make lint          # lint all three projects
make format-check  # check formatting in all three projects
```

## Builds

### Android app (from repository root)

```bash
# APK for device testing
uv run flet build apk

# AAB for Play Store distribution
uv run flet build aab

# Split APKs per ABI
uv run flet build apk --split-per-abi
```

Android builds require a configured Flutter/Android SDK and signing
configuration for release artifacts. Signing keys must not be committed.
See `docs/android-build.md` for packaging details and preconditions.

### Other Flet targets

```bash
# Desktop bundle for the current OS (run on that OS)
uv run flet build linux

# iOS (macOS with Xcode required)
uv run flet build ipa
```

### Python packages and backend container

Build the project wheels with uv:

```bash
uv build
uv build --directory generator
uv build --directory backend
```

If a deployment platform requires a container, build the backend image after
populating `backend/Dockerfile`:

```bash
docker build -t vocab-learning-backend backend
```

## Repository layout

```
app/                  Flet mobile application code
content/              Versioned content schemas, sources, drafts, published packs
generator/            Independent content-generation uv project
backend/              Independent optional backend uv project
tests/                Tests grouped by component
docs/                 Architecture, content, build, and deployment documentation
```

## Secrets and generated data

`.env` files, real API keys, local databases, generated drafts, virtual
environments, build outputs, and signing files are excluded by `.gitignore`.
Only `.env.example` is committed.
