# Repository agent instructions

## Overview

This repository is an offline-first multilingual vocabulary learning app:

- `app/` — Flet mobile application. Only this package and its assets ship in the mobile app.
- `generator/` — Separate content-generation CLI and validation tooling. Never packaged with the app.
- `backend/` — Optional FastAPI/PostgreSQL service. Never packaged with the app.
- `content/` — Versioned schemas, source lists, drafts, and published packs.
- `tests/` — Tests grouped by component.

Keep language and course metadata generic. Do not hard-code a specific language,
CEFR, vocabulary size, or Latin-script assumptions in core behavior.

## Environment and commands

Python 3.14, Flet 1.2.3, and uv are used with three independent uv projects and
their existing environments:

| Project | Environment | Manifest | Lockfile |
| --- | --- | --- | --- |
| Mobile app | `.venv` | `pyproject.toml` | `uv.lock` |
| Generator | `generator/.venv` | `generator/pyproject.toml` | `generator/uv.lock` |
| Backend | `backend/.venv` | `backend/pyproject.toml` | `backend/uv.lock` |

Do not add `requirements.txt` or merge the three dependency sets. Keep mobile app
runtime dependencies to what the app actually needs; generator providers and backend
packages must stay out of the app package. Update the corresponding `uv.lock` after
changing a `pyproject.toml`.

Common commands from the repository root:

```bash
uv sync
uv sync --directory generator
uv sync --directory backend

uv run flet run app/main.py          # desktop development
uv run flet run --web app/main.py    # browser development
uv run pytest
uv run ruff check app tests/app
uv run ruff format --check app tests/app

uv run --directory generator pytest
uv run --directory generator ruff check vocab_generator ../tests/generator
uv run --directory generator ruff format --check vocab_generator ../tests/generator

uv run --directory backend pytest
uv run --directory backend ruff check server ../tests/backend
uv run --directory backend ruff format --check server ../tests/backend

uv run --directory backend uvicorn server.main:app --reload --port 8000
```

`make sync`, `make test`, `make lint`, and `make format-check` wrap these checks.

## Rules

- Preserve user-provided vocabulary lists and existing progress data. Never invent or
  silently download copyrighted datasets.
- Keep content drafts (`content/drafts/`), real credentials/API keys, databases,
  virtual environments, build outputs, and signing files out of Git. Only
  `.env.example` is committed.
- LLM credentials belong only in the separate generator/CLI (or future backend), never
  in the mobile app, app assets, or client configuration.
- The app must work offline; optional sync must not become a requirement for learning
  or progress tracking.
- Keep answer checking and spaced repetition pure/testable without Flet or network access.
- Do not mark generated content as human-reviewed automatically. Follow
  draft → machine validated → human reviewed → published.
- Support Unicode end to end and preserve meaningful accents and script distinctions.
- Report checks actually run. Do not claim builds, device tests, deployments, or store
  releases without real execution.
