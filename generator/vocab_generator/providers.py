"""Lesson-generation provider interface, fake provider, and Groq implementation."""

from __future__ import annotations

import copy
import json
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from groq import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    Groq,
    GroqError,
    InternalServerError,
    PermissionDeniedError,
    RateLimitError,
)

from vocab_generator.config import GeneratorConfig, sanitize_secrets
from vocab_generator.models import Course, VocabularyEntry
from vocab_generator.vocabulary import find_translation


class ProviderError(RuntimeError):
    """Provider failure with a safe message and retry classification."""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        provider: str | None = None,
        status_code: int | None = None,
    ) -> None:
        self.retryable = retryable
        self.provider = provider
        self.status_code = status_code
        super().__init__(message)


class ProviderConfigurationError(ProviderError):
    """Raised when a provider cannot be constructed safely."""


class ProviderResponseError(ProviderError):
    """Raised when a provider response is missing, malformed, or invalid."""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = True,
        provider: str | None = None,
    ) -> None:
        super().__init__(message, retryable=retryable, provider=provider)


@dataclass(frozen=True)
class GenerationRequest:
    pack_id: str
    course: Course
    entries: tuple[VocabularyEntry, ...]
    prompt: str
    prompt_version: str


class LessonProvider(ABC):
    name: str
    model: str | None = None

    @abstractmethod
    def generate(self, request: GenerationRequest) -> dict[str, Any]:
        """Return a raw provider payload mapping for one lesson pack."""
        raise NotImplementedError


class FakeProvider(LessonProvider):
    """Offline deterministic provider for tests and local development."""

    name = "fake"
    model = "fake-lesson-writer"

    def __init__(
        self,
        *,
        script: Sequence[Any] | None = None,
        responses: Sequence[Any] | None = None,
        failures: Sequence[BaseException | None] | None = None,
        model: str = "fake-lesson-writer",
    ) -> None:
        self.model = model
        self.calls: list[GenerationRequest] = []
        self._script = list(script) if script is not None else None
        self._responses = list(responses) if responses is not None else None
        self._failures = list(failures) if failures is not None else None

    def _deterministic_payload(self, request: GenerationRequest) -> dict[str, Any]:
        course = request.course
        entries = request.entries
        translated: list[tuple[VocabularyEntry, str]] = []
        for entry in entries:
            translation = find_translation(entry, course.explanation_language)
            translated.append((entry, translation or entry.word))

        paragraph = " ".join(f"{entry.word} — {translation}." for entry, translation in translated)
        target_words = [
            {"vocabulary_id": entry.id, "surface_form": entry.word} for entry in entries
        ]
        exercises = []
        for index, (entry, translation) in enumerate(translated, start=1):
            exercises.append(
                {
                    "id": f"{request.pack_id}-ex-{index:02d}",
                    "vocabulary_id": entry.id,
                    "prompt": f"{translation} → {{{{blank}}}}",
                    "answers": [entry.word],
                    "explanation": f"{entry.word} — {translation}.",
                }
            )
        return {
            "title": f"{course.title}: {entries[0].word}",
            "paragraph": paragraph,
            "target_words": target_words,
            "exercises": exercises,
        }

    def generate(self, request: GenerationRequest) -> dict[str, Any]:
        call_index = len(self.calls)
        self.calls.append(request)

        if self._script is not None and call_index < len(self._script):
            item = self._script[call_index]
            if isinstance(item, BaseException):
                raise item
            if isinstance(item, Callable):
                item = item(request)
                if isinstance(item, BaseException):
                    raise item
            if isinstance(item, dict):
                return copy.deepcopy(item)
            return item

        if self._failures is not None and call_index < len(self._failures):
            failure = self._failures[call_index]
            if failure is not None:
                raise failure

        if self._responses is not None and call_index < len(self._responses):
            response = self._responses[call_index]
            if isinstance(response, Callable):
                response = response(request)
            if isinstance(response, dict):
                return copy.deepcopy(response)
            return response

        return self._deterministic_payload(request)


class GroqProvider(LessonProvider):
    """Groq-compatible chat-completions provider using JSON object responses."""

    name = "groq"

    def __init__(
        self,
        *,
        api_key: str | None,
        model: str,
        base_url: str | None = None,
        timeout_seconds: float = 60.0,
        client: Any | None = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ProviderConfigurationError(
                "GROQ_API_KEY is required for the groq provider; "
                "set it in the environment or an uncommitted env file",
                retryable=False,
                provider=self.name,
            )
        self._api_key = api_key.strip()
        self.model = model
        self._base_url = base_url
        self._timeout_seconds = timeout_seconds
        if client is not None:
            self._client = client
        else:
            self._client = Groq(
                api_key=self._api_key,
                base_url=base_url,
                timeout=timeout_seconds,
                max_retries=0,
            )

    def __repr__(self) -> str:
        return (
            f"GroqProvider(model={self.model!r}, base_url={self._base_url!r}, "
            f"timeout_seconds={self._timeout_seconds!r})"
        )

    def _safe_error(self, message: str) -> str:
        return sanitize_secrets(message, (self._api_key,))

    def _map_error(self, exc: BaseException) -> ProviderError:
        if isinstance(exc, ProviderError):
            return exc
        status_code = getattr(exc, "status_code", None)
        if isinstance(
            exc,
            (APITimeoutError, APIConnectionError, RateLimitError, InternalServerError),
        ):
            retryable = True
        elif isinstance(exc, (AuthenticationError, PermissionDeniedError, BadRequestError)):
            retryable = False
        elif isinstance(exc, APIStatusError):
            retryable = status_code is None or status_code >= 500
        else:
            retryable = False
        detail = self._safe_error(str(exc)).strip()
        if len(detail) > 300:
            detail = detail[:297] + "..."
        class_name = type(exc).__name__
        if detail:
            message = f"Groq request failed ({class_name}): {detail}"
        else:
            message = f"Groq request failed ({class_name})"
        return ProviderError(
            message,
            retryable=retryable,
            provider=self.name,
            status_code=status_code if isinstance(status_code, int) else None,
        )

    def generate(self, request: GenerationRequest) -> dict[str, Any]:
        from vocab_generator.prompts import SYSTEM_PROMPT

        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": request.prompt},
        ]
        try:
            completion = self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                response_format={"type": "json_object"},
                temperature=0.2,
            )
        except GroqError as exc:
            raise self._map_error(exc) from exc
        except Exception as exc:  # pragma: no cover - defensive mapping for SDK wrappers
            raise self._map_error(exc) from exc

        try:
            choices = completion.choices
            content = choices[0].message.content
        except (AttributeError, IndexError, TypeError) as exc:
            raise ProviderResponseError(
                "Groq response did not contain a message",
                retryable=True,
                provider=self.name,
            ) from exc
        if not isinstance(content, str) or not content.strip():
            raise ProviderResponseError(
                "Groq response contained empty content",
                retryable=True,
                provider=self.name,
            )
        try:
            payload = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ProviderResponseError(
                "Groq response was not valid JSON",
                retryable=True,
                provider=self.name,
            ) from exc
        if not isinstance(payload, dict):
            raise ProviderResponseError(
                "Groq response must be a JSON object",
                retryable=True,
                provider=self.name,
            )
        return payload


def create_provider(config: GeneratorConfig) -> LessonProvider:
    if config.provider == "fake":
        return FakeProvider(model=config.model_identifier)
    if config.provider == "groq":
        return GroqProvider(
            api_key=config.groq_api_key,
            model=config.groq_model,
            base_url=config.groq_base_url,
            timeout_seconds=config.timeout_seconds,
        )
    raise ProviderConfigurationError(f"unsupported provider: {config.provider!r}")


__all__ = [
    "FakeProvider",
    "GenerationRequest",
    "GroqProvider",
    "LessonProvider",
    "ProviderConfigurationError",
    "ProviderError",
    "ProviderResponseError",
    "create_provider",
]
