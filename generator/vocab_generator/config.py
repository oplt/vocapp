"""Generator configuration loaded from the environment or an uncommitted env file."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PROVIDER = "fake"
SUPPORTED_PROVIDERS = ("fake", "groq")
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"
DEFAULT_TIMEOUT_SECONDS = 60.0
DEFAULT_MAX_RETRIES = 2
MAX_RETRIES_CAP = 5
DEFAULT_RETRY_BACKOFF_SECONDS = 1.0
DEFAULT_BATCH_SIZE = 5
MIN_BATCH_SIZE = 5
MAX_BATCH_SIZE = 10

_GROQ_KEY_RE = re.compile(r"\bgsk_[A-Za-z0-9_-]+\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")


class ConfigError(ValueError):
    """Raised when generator configuration is missing or invalid."""


def sanitize_secrets(text: str, secrets: Iterable[str | None] = ()) -> str:
    """Remove known secret values and common credential shapes from text."""
    sanitized = str(text)
    for secret in secrets:
        if secret:
            sanitized = sanitized.replace(secret, "[REDACTED]")
    sanitized = _GROQ_KEY_RE.sub("[REDACTED]", sanitized)
    sanitized = _BEARER_RE.sub("Bearer [REDACTED]", sanitized)
    return sanitized


@dataclass(frozen=True)
class GeneratorConfig:
    provider: str = DEFAULT_PROVIDER
    groq_api_key: str | None = field(default=None, repr=False)
    groq_model: str = DEFAULT_GROQ_MODEL
    groq_base_url: str | None = None
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_retries: int = DEFAULT_MAX_RETRIES
    retry_backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS
    batch_size: int = DEFAULT_BATCH_SIZE

    def redact(self, text: str) -> str:
        return sanitize_secrets(text, (self.groq_api_key,))

    @property
    def model_identifier(self) -> str:
        if self.provider == "groq":
            return self.groq_model
        return "fake-lesson-writer"

    @property
    def has_provider_key(self) -> bool:
        return bool(self.groq_api_key)


def _parse_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        raw_lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError as exc:
        raise ConfigError(f"env file not found: {path}") from exc
    except OSError as exc:
        raise ConfigError(f"cannot read env file {path}: {exc}") from exc

    for line_number, raw_line in enumerate(raw_lines, start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if "=" not in line:
            raise ConfigError(f"{path}:{line_number}: expected KEY=VALUE")
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            raise ConfigError(f"{path}:{line_number}: missing key name")
        value = value.strip()
        if value[:1] in {'"', "'"}:
            quote = value[0]
            if len(value) < 2 or value[-1] != quote:
                raise ConfigError(f"{path}:{line_number}: unterminated quoted value")
            value = value[1:-1]
            if quote == '"':
                value = (
                    value.replace("\\n", "\n")
                    .replace("\\r", "\r")
                    .replace("\\t", "\t")
                    .replace('\\"', '"')
                    .replace("\\\\", "\\")
                )
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[key] = value
    return values


def _parse_float(name: str, raw: str) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if value <= 0 or value == float("inf") or value != value:
        raise ConfigError(f"{name} must be a positive finite number")
    return value


def _parse_nonnegative_float(name: str, raw: str) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if value < 0 or value == float("inf") or value != value:
        raise ConfigError(f"{name} must be a non-negative finite number")
    return value


def _parse_int(name: str, raw: str) -> int:
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def validate_batch_size(batch_size: int) -> int:
    if not MIN_BATCH_SIZE <= batch_size <= MAX_BATCH_SIZE:
        raise ConfigError(
            f"batch size must be between {MIN_BATCH_SIZE} and {MAX_BATCH_SIZE}, got {batch_size}"
        )
    return batch_size


def validate_max_retries(max_retries: int) -> int:
    if not 0 <= max_retries <= MAX_RETRIES_CAP:
        raise ConfigError(f"max retries must be between 0 and {MAX_RETRIES_CAP}, got {max_retries}")
    return max_retries


def load_config(
    *,
    environ: Mapping[str, str] | None = None,
    env_file: Path | str | None = None,
    provider: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    batch_size: int | None = None,
    timeout_seconds: float | None = None,
    max_retries: int | None = None,
    retry_backoff_seconds: float | None = None,
) -> GeneratorConfig:
    """Load configuration; explicit arguments override OS env, which overrides env_file."""
    dotenv: dict[str, str] = {}
    if env_file is not None:
        dotenv = _parse_dotenv(Path(env_file))
    environment = dict(os.environ if environ is None else environ)

    def get(name: str) -> str | None:
        if name in environment:
            return environment[name]
        return dotenv.get(name)

    raw_provider = provider if provider is not None else get("VOCAB_GENERATOR_PROVIDER")
    resolved_provider = (raw_provider or DEFAULT_PROVIDER).strip().lower()
    if resolved_provider not in SUPPORTED_PROVIDERS:
        raise ConfigError(
            f"unsupported provider {resolved_provider!r}; expected one of "
            f"{', '.join(SUPPORTED_PROVIDERS)}"
        )

    raw_key = get("GROQ_API_KEY")
    api_key = raw_key.strip() if raw_key and raw_key.strip() else None

    raw_model = model if model is not None else get("GROQ_MODEL")
    resolved_model = (raw_model or DEFAULT_GROQ_MODEL).strip()
    if not resolved_model:
        raise ConfigError("model name must not be empty")

    raw_base_url = base_url if base_url is not None else get("GROQ_BASE_URL")
    resolved_base_url = raw_base_url.strip() if raw_base_url and raw_base_url.strip() else None

    if timeout_seconds is not None:
        resolved_timeout = _parse_float("timeout_seconds", str(timeout_seconds))
    else:
        raw_timeout = get("VOCAB_GENERATOR_TIMEOUT_SECONDS")
        resolved_timeout = (
            _parse_float("VOCAB_GENERATOR_TIMEOUT_SECONDS", raw_timeout)
            if raw_timeout is not None and raw_timeout.strip() != ""
            else DEFAULT_TIMEOUT_SECONDS
        )

    if max_retries is not None:
        resolved_retries = max_retries
    else:
        raw_retries = get("VOCAB_GENERATOR_MAX_RETRIES")
        resolved_retries = (
            _parse_int("VOCAB_GENERATOR_MAX_RETRIES", raw_retries)
            if raw_retries is not None and raw_retries.strip() != ""
            else DEFAULT_MAX_RETRIES
        )
    validate_max_retries(resolved_retries)

    if retry_backoff_seconds is not None:
        resolved_backoff = _parse_nonnegative_float(
            "retry_backoff_seconds", str(retry_backoff_seconds)
        )
    else:
        raw_backoff = get("VOCAB_GENERATOR_RETRY_BACKOFF_SECONDS")
        resolved_backoff = (
            _parse_nonnegative_float("VOCAB_GENERATOR_RETRY_BACKOFF_SECONDS", raw_backoff)
            if raw_backoff is not None and raw_backoff.strip() != ""
            else DEFAULT_RETRY_BACKOFF_SECONDS
        )

    if batch_size is not None:
        resolved_batch_size = batch_size
    else:
        raw_batch = get("VOCAB_GENERATOR_BATCH_SIZE")
        resolved_batch_size = (
            _parse_int("VOCAB_GENERATOR_BATCH_SIZE", raw_batch)
            if raw_batch is not None and raw_batch.strip() != ""
            else DEFAULT_BATCH_SIZE
        )
    validate_batch_size(resolved_batch_size)

    return GeneratorConfig(
        provider=resolved_provider,
        groq_api_key=api_key,
        groq_model=resolved_model,
        groq_base_url=resolved_base_url,
        timeout_seconds=resolved_timeout,
        max_retries=resolved_retries,
        retry_backoff_seconds=resolved_backoff,
        batch_size=resolved_batch_size,
    )
