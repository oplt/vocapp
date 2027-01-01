# Content Generator

Standalone uv project for validating vocabulary lists and generating,
reviewing, and publishing lesson packs. It is never packaged with the mobile
app.

## Setup

From the repository root:

```bash
uv sync --directory generator
```

This uses `generator/.venv` and `generator/uv.lock`. Install exactly the
committed lockfile with:

```bash
uv sync --directory generator --locked
```

Refresh and commit the lock after changing `pyproject.toml`:

```bash
uv lock --directory generator
uv lock --directory generator --check
```

## Run

```bash
uv run --directory generator vocab-generator --help
# or
uv run --directory generator python -m vocab_generator.cli --help
```

The provider reads credentials from the environment; tests use a fake
provider and never require a paid API key.

## Tests and lint

```bash
uv run --directory generator pytest
uv run --directory generator ruff check vocab_generator ../tests/generator
uv run --directory generator ruff format --check vocab_generator ../tests/generator
```

## Build

```bash
uv build --directory generator
```
