# Content Generator

Standalone uv project for validating vocabulary lists and generating,
reviewing, and publishing lesson packs. It is never packaged with the mobile
app.

Phase 0 provides the independent environment, locked dependencies, packaging
metadata, and an import smoke test. The generator's content formats and CLI
are implemented in later roadmap phases.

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

## Tests and lint

```bash
uv run --directory generator pytest
uv run --directory generator ruff check vocab_generator ../tests/generator
uv run --directory generator ruff format --check vocab_generator ../tests/generator
```

Tests never require a paid API key or network access.

## Build

```bash
uv build --directory generator
```
