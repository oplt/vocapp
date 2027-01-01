"""Lesson-pack generation, draft validation, approval, and coverage workflows."""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from vocab_generator.config import GeneratorConfig, load_config
from vocab_generator.models import (
    SCHEMA_VERSION,
    Course,
    GenerationMetadata,
    LessonPack,
    ReviewMetadata,
    Vocabulary,
    VocabularyEntry,
)
from vocab_generator.prompts import PROMPT_VERSION, render_lesson_prompt
from vocab_generator.providers import (
    GenerationRequest,
    LessonProvider,
    ProviderError,
    ProviderResponseError,
    create_provider,
)
from vocab_generator.validate import (
    ContentValidationError,
    parse_lesson_pack,
    validate_pack_for_course,
)
from vocab_generator.vocabulary import ordered_entries
from vocab_generator.workspace import (
    Workspace,
    WorkspaceError,
    append_audit_event,
    approval_state_problem,
    initialize_workspace,
    list_workspace_pack_ids,
    load_state,
    load_validated_workspace_packs,
    load_workspace_pack,
    open_workspace,
    pack_content_hash,
    save_workspace_pack,
    update_pack_state_fields,
    utc_now,
    workspace_pack_path,
)

PROVIDER_PAYLOAD_KEYS = frozenset({"title", "paragraph", "target_words", "exercises"})


class GenerationError(RuntimeError):
    """Raised when generation, validation, approval, or coverage cannot proceed."""

    def __init__(self, message: str, *, errors: list[str] | None = None) -> None:
        self.errors = list(errors) if errors else [message]
        super().__init__(message)


@dataclass(frozen=True)
class Batch:
    index: int
    pack_id: str
    entries: tuple[VocabularyEntry, ...]


@dataclass(frozen=True)
class GeneratePackResult:
    pack_id: str
    status: str
    path: Path
    content_hash: str
    attempts: int = 0
    provider: str | None = None
    model: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "pack_id": self.pack_id,
            "status": self.status,
            "path": str(self.path),
            "content_hash": self.content_hash,
            "attempts": self.attempts,
            "provider": self.provider,
            "model": self.model,
        }


@dataclass(frozen=True)
class GenerationRun:
    workspace: Path
    course_id: str
    batch_count: int
    packs: tuple[GeneratePackResult, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "workspace": str(self.workspace),
            "course_id": self.course_id,
            "batch_count": self.batch_count,
            "packs": [result.to_dict() for result in self.packs],
        }


@dataclass(frozen=True)
class DraftPackResult:
    pack_id: str
    status: str
    previous_status: str
    content_hash: str
    changed: bool
    approval_invalidated: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "pack_id": self.pack_id,
            "status": self.status,
            "previous_status": self.previous_status,
            "content_hash": self.content_hash,
            "changed": self.changed,
            "approval_invalidated": self.approval_invalidated,
        }


@dataclass(frozen=True)
class DraftValidationRun:
    workspace: Path
    course_id: str
    packs: tuple[DraftPackResult, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "workspace": str(self.workspace),
            "course_id": self.course_id,
            "packs": [result.to_dict() for result in self.packs],
        }


@dataclass(frozen=True)
class ApprovalResult:
    workspace: Path
    course_id: str
    pack_id: str
    reviewer: str
    reviewed_at: str
    content_hash: str
    path: Path

    def to_dict(self) -> dict[str, Any]:
        return {
            "workspace": str(self.workspace),
            "course_id": self.course_id,
            "pack_id": self.pack_id,
            "reviewer": self.reviewer,
            "reviewed_at": self.reviewed_at,
            "content_hash": self.content_hash,
            "path": str(self.path),
        }


def plan_batches(
    course: Course,
    vocabulary: Vocabulary,
    *,
    batch_size: int,
) -> list[Batch]:
    """Partition ordered vocabulary entries into balanced 5-10 word batches."""
    entries = ordered_entries(vocabulary)
    total = len(entries)
    if total < 5:
        raise GenerationError(
            f"course {course.id!r} vocabulary has {total} entries; at least 5 are "
            "required for a valid lesson pack; all entries are unassigned"
        )
    batch_count = min(
        max(math.ceil(total / batch_size), math.ceil(total / 10)),
        total // 5,
    )
    base_size, remainder = divmod(total, batch_count)
    batches: list[Batch] = []
    offset = 0
    for index in range(batch_count):
        size = base_size + (1 if index < remainder else 0)
        batch_entries = tuple(entries[offset : offset + size])
        offset += size
        batches.append(
            Batch(
                index=index,
                pack_id=f"{course.id}-pack-{index + 1:02d}",
                entries=batch_entries,
            )
        )
    return batches


def build_pack_from_payload(
    payload: Any,
    *,
    request: GenerationRequest,
    vocabulary: Vocabulary,
    config: GeneratorConfig,
    provider_name: str,
    provider_model: str | None,
) -> LessonPack:
    """Validate a provider payload and wrap it in a complete draft lesson pack."""
    if not isinstance(payload, dict):
        raise ProviderResponseError(
            "provider response must be a JSON object",
            retryable=True,
            provider=provider_name,
        )
    keys = set(payload)
    if keys != PROVIDER_PAYLOAD_KEYS:
        missing = sorted(PROVIDER_PAYLOAD_KEYS - keys)
        unexpected = sorted(keys - PROVIDER_PAYLOAD_KEYS)
        details: list[str] = []
        if missing:
            details.append(f"missing keys {missing}")
        if unexpected:
            details.append(f"unexpected keys {unexpected}")
        raise ProviderResponseError(
            "provider response keys must be exactly "
            f"{sorted(PROVIDER_PAYLOAD_KEYS)} ({'; '.join(details)})",
            retryable=True,
            provider=provider_name,
        )

    expected_ids = [entry.id for entry in request.entries]
    target_words = payload["target_words"]
    if not isinstance(target_words, list):
        raise ProviderResponseError(
            "provider response target_words must be an array",
            retryable=True,
            provider=provider_name,
        )
    actual_ids: list[Any] = []
    for item in target_words:
        if not isinstance(item, dict):
            actual_ids.append(None)
            continue
        actual_ids.append(item.get("vocabulary_id"))
    if actual_ids != expected_ids:
        raise ProviderResponseError(
            "provider response target_words must match the assigned vocabulary IDs "
            f"in order: expected {expected_ids}, got {actual_ids}",
            retryable=True,
            provider=provider_name,
        )

    exercises = payload["exercises"]
    if isinstance(exercises, list):
        assigned_ids = set(expected_ids)
        for index, exercise in enumerate(exercises):
            if not isinstance(exercise, dict):
                continue
            vocabulary_id = exercise.get("vocabulary_id")
            if vocabulary_id not in assigned_ids:
                raise ProviderResponseError(
                    f"provider response exercises[{index}] references vocabulary_id "
                    f"{vocabulary_id!r}, which is not in the assigned batch",
                    retryable=True,
                    provider=provider_name,
                )

    generation = GenerationMetadata(
        method="llm",
        provider=provider_name,
        model=provider_model or config.model_identifier,
        prompt_version=request.prompt_version,
    )
    pack_data = {
        "schema_version": SCHEMA_VERSION,
        "id": request.pack_id,
        "course_id": request.course.id,
        "title": payload["title"],
        "target_language": request.course.target_language,
        "explanation_language": request.course.explanation_language,
        "content_version": request.course.content_version,
        "demonstration": False,
        "generation": generation.model_dump(mode="json", exclude_none=True),
        "review": {"status": "draft"},
        "paragraph": payload["paragraph"],
        "target_words": target_words,
        "exercises": exercises,
    }
    try:
        pack = parse_lesson_pack(pack_data)
        validate_pack_for_course(pack, request.course, vocabulary)
    except ContentValidationError as exc:
        raise ProviderResponseError(
            f"provider response produced an invalid lesson pack: {exc}",
            retryable=True,
            provider=provider_name,
        ) from exc
    return pack


def _generate_with_retries(
    provider: LessonProvider,
    request: GenerationRequest,
    *,
    vocabulary: Vocabulary,
    config: GeneratorConfig,
    sleep: Callable[[float], None],
) -> tuple[LessonPack, int]:
    max_attempts = config.max_retries + 1
    last_error: ProviderError | None = None
    attempt = 0
    for attempt in range(1, max_attempts + 1):
        try:
            payload = provider.generate(request)
            pack = build_pack_from_payload(
                payload,
                request=request,
                vocabulary=vocabulary,
                config=config,
                provider_name=provider.name,
                provider_model=provider.model,
            )
            return pack, attempt
        except ProviderError as exc:
            last_error = exc
            if not exc.retryable or attempt >= max_attempts:
                break
            delay = config.retry_backoff_seconds * (2 ** (attempt - 1))
            if delay > 0:
                sleep(delay)
        except Exception as exc:  # defensive: never expose an unexpected secret-bearing error
            raise GenerationError(
                f"provider failed for pack {request.pack_id!r}: {config.redact(str(exc))}"
            ) from exc

    assert last_error is not None
    retry_note = f" after {attempt} attempt(s)" if attempt > 1 else ""
    raise GenerationError(
        f"provider failed for pack {request.pack_id!r}{retry_note}: "
        f"{config.redact(str(last_error))}"
    ) from last_error


def _existing_pack_matches_batch(
    pack: LessonPack,
    batch: Batch,
    workspace: Workspace,
) -> str | None:
    if pack.id != batch.pack_id:
        return f"contains pack ID {pack.id!r}"
    if pack.course_id != workspace.course.id:
        return f"contains course_id {pack.course_id!r}"
    if pack.demonstration:
        return "is marked as demonstration content"
    actual_ids = [word.vocabulary_id for word in pack.target_words]
    expected_ids = [entry.id for entry in batch.entries]
    if actual_ids != expected_ids:
        return (
            f"covers vocabulary IDs {actual_ids}, expected {expected_ids} "
            "for the current batch plan"
        )
    validate_pack_for_course(pack, workspace.course, workspace.vocabulary)
    return None


def generate_packs(
    workspace_root: Path | str,
    course_path: Path | str,
    vocabulary_path: Path | str | None = None,
    *,
    config: GeneratorConfig | None = None,
    provider: LessonProvider | None = None,
    env_file: Path | str | None = None,
    template_path: Path | str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> GenerationRun:
    """Generate draft lesson packs, resuming safely over valid existing packs."""
    resolved_config = config if config is not None else load_config(env_file=env_file)
    active_provider = provider if provider is not None else create_provider(resolved_config)
    root = Path(workspace_root)
    workspace = initialize_workspace(root, course_path, vocabulary_path)
    batches = plan_batches(
        workspace.course,
        workspace.vocabulary,
        batch_size=resolved_config.batch_size,
    )

    results: list[GeneratePackResult] = []
    for batch in batches:
        pack_path = workspace_pack_path(root, batch.pack_id)
        if pack_path.exists():
            try:
                existing = load_workspace_pack(root, batch.pack_id)
                problem = _existing_pack_matches_batch(existing, batch, workspace)
            except (WorkspaceError, ContentValidationError) as exc:
                raise GenerationError(
                    f"existing workspace pack {batch.pack_id!r} is invalid: {exc}"
                ) from exc
            if problem is not None:
                raise GenerationError(
                    f"existing workspace pack {batch.pack_id!r} does not match the "
                    f"current generation plan ({problem}); refusing to overwrite it"
                )
            content_hash = pack_content_hash(existing)
            state = load_state(root)
            entry = state["packs"].get(batch.pack_id)
            if existing.review.status in {"draft", "machine_validated"} and (
                not isinstance(entry, dict)
                or entry.get("status") != existing.review.status
                or entry.get("content_hash") != content_hash
                or entry.get("approval") is not None
            ):
                update_pack_state_fields(
                    root,
                    batch.pack_id,
                    status=existing.review.status,
                    content_hash=content_hash,
                    approval=None,
                    generation=existing.generation.model_dump(mode="json", exclude_none=True),
                )
            results.append(
                GeneratePackResult(
                    pack_id=batch.pack_id,
                    status="skipped",
                    path=pack_path,
                    content_hash=content_hash,
                    attempts=0,
                    provider=existing.generation.provider,
                    model=existing.generation.model,
                )
            )
            continue

        prompt = render_lesson_prompt(
            workspace.course,
            batch.entries,
            pack_id=batch.pack_id,
            template_path=template_path,
        )
        request = GenerationRequest(
            pack_id=batch.pack_id,
            course=workspace.course,
            entries=batch.entries,
            prompt=prompt,
            prompt_version=PROMPT_VERSION,
        )
        pack, attempts = _generate_with_retries(
            active_provider,
            request,
            vocabulary=workspace.vocabulary,
            config=resolved_config,
            sleep=sleep,
        )
        content_hash = pack_content_hash(pack)
        save_workspace_pack(root, pack)
        generation_info = pack.generation.model_dump(mode="json", exclude_none=True)
        update_pack_state_fields(
            root,
            batch.pack_id,
            status="draft",
            content_hash=content_hash,
            approval=None,
            generation=generation_info,
        )
        append_audit_event(
            root,
            "pack_generated",
            course_id=workspace.course.id,
            pack_id=batch.pack_id,
            status="draft",
            content_hash=content_hash,
            provider=pack.generation.provider,
            model=pack.generation.model,
            prompt_version=pack.generation.prompt_version,
        )
        results.append(
            GeneratePackResult(
                pack_id=batch.pack_id,
                status="generated",
                path=pack_path,
                content_hash=content_hash,
                attempts=attempts,
                provider=pack.generation.provider,
                model=pack.generation.model,
            )
        )

    return GenerationRun(
        workspace=root,
        course_id=workspace.course.id,
        batch_count=len(batches),
        packs=tuple(results),
    )


def _pack_with_review(pack: LessonPack, review: ReviewMetadata) -> LessonPack:
    data = pack.model_dump(mode="json", exclude_none=True)
    data["review"] = review.model_dump(mode="json", exclude_none=True)
    return parse_lesson_pack(data)


def validate_drafts(
    workspace_root: Path | str,
    *,
    pack_ids: Sequence[str] | None = None,
) -> DraftValidationRun:
    """Validate workspace drafts and synchronize review/approval state."""
    root = Path(workspace_root)
    workspace = open_workspace(root)
    available_ids = list_workspace_pack_ids(root)
    if pack_ids is None:
        selected_ids = available_ids
    else:
        requested = list(pack_ids)
        if not requested:
            raise GenerationError("at least one pack ID is required")
        missing = [pack_id for pack_id in requested if pack_id not in available_ids]
        if missing:
            raise GenerationError(f"unknown workspace pack IDs: {', '.join(missing)}")
        selected_ids = requested

    results: list[DraftPackResult] = []
    errors: list[str] = []
    for pack_id in selected_ids:
        try:
            pack = load_workspace_pack(root, pack_id)
            validate_pack_for_course(pack, workspace.course, workspace.vocabulary)
        except (WorkspaceError, ContentValidationError) as exc:
            errors.append(f"{pack_id}: {exc}")
            continue

        content_hash = pack_content_hash(pack)
        previous_status = pack.review.status
        state = load_state(root)
        entry = state["packs"].get(pack_id)
        if not isinstance(entry, dict):
            entry = {}
        state_status = entry.get("status")
        state_hash = entry.get("content_hash")
        had_approval = entry.get("approval") is not None

        if previous_status in {"human_reviewed", "published"}:
            problem = approval_state_problem(root, pack, content_hash=content_hash)
            if problem is None:
                if state_status != previous_status or state_hash != content_hash:
                    update_pack_state_fields(
                        root,
                        pack_id,
                        status=previous_status,
                        content_hash=content_hash,
                    )
                results.append(
                    DraftPackResult(
                        pack_id=pack_id,
                        status=previous_status,
                        previous_status=previous_status,
                        content_hash=content_hash,
                        changed=False,
                        approval_invalidated=False,
                    )
                )
                continue

            updated_pack = _pack_with_review(
                pack,
                ReviewMetadata(status="machine_validated"),
            )
            save_workspace_pack(root, updated_pack)
            update_pack_state_fields(
                root,
                pack_id,
                status="machine_validated",
                content_hash=content_hash,
                approval=None,
            )
            append_audit_event(
                root,
                "approval_invalidated",
                course_id=workspace.course.id,
                pack_id=pack_id,
                previous_status=previous_status,
                status="machine_validated",
                content_hash=content_hash,
                previous_content_hash=state_hash,
                previous_reviewer=entry.get("approval", {}).get("reviewer")
                if isinstance(entry.get("approval"), dict)
                else None,
                reason=problem,
            )
            results.append(
                DraftPackResult(
                    pack_id=pack_id,
                    status="machine_validated",
                    previous_status=previous_status,
                    content_hash=content_hash,
                    changed=True,
                    approval_invalidated=True,
                )
            )
            continue

        if previous_status == "draft":
            updated_pack = _pack_with_review(
                pack,
                ReviewMetadata(status="machine_validated"),
            )
            save_workspace_pack(root, updated_pack)
            update_pack_state_fields(
                root,
                pack_id,
                status="machine_validated",
                content_hash=content_hash,
                approval=None,
            )
            append_audit_event(
                root,
                "pack_validated",
                course_id=workspace.course.id,
                pack_id=pack_id,
                previous_status="draft",
                status="machine_validated",
                content_hash=content_hash,
            )
            results.append(
                DraftPackResult(
                    pack_id=pack_id,
                    status="machine_validated",
                    previous_status="draft",
                    content_hash=content_hash,
                    changed=True,
                    approval_invalidated=False,
                )
            )
            continue

        if previous_status == "machine_validated":
            if (
                state_status != "machine_validated"
                or state_hash != content_hash
                or not isinstance(entry.get("status"), str)
                or had_approval
            ):
                update_pack_state_fields(
                    root,
                    pack_id,
                    status="machine_validated",
                    content_hash=content_hash,
                    approval=None,
                )
                append_audit_event(
                    root,
                    "pack_validated",
                    course_id=workspace.course.id,
                    pack_id=pack_id,
                    previous_status="draft" if state_status is None else state_status,
                    status="machine_validated",
                    content_hash=content_hash,
                )
                results.append(
                    DraftPackResult(
                        pack_id=pack_id,
                        status="machine_validated",
                        previous_status="machine_validated",
                        content_hash=content_hash,
                        changed=True,
                        approval_invalidated=False,
                    )
                )
            else:
                results.append(
                    DraftPackResult(
                        pack_id=pack_id,
                        status="machine_validated",
                        previous_status="machine_validated",
                        content_hash=content_hash,
                        changed=False,
                        approval_invalidated=False,
                    )
                )
            continue

        # Demonstration packs are not part of the generated approval workflow.
        results.append(
            DraftPackResult(
                pack_id=pack_id,
                status=previous_status,
                previous_status=previous_status,
                content_hash=content_hash,
                changed=False,
                approval_invalidated=False,
            )
        )

    if errors:
        raise GenerationError(
            "draft validation failed:\n" + "\n".join(errors),
            errors=errors,
        )
    return DraftValidationRun(
        workspace=root,
        course_id=workspace.course.id,
        packs=tuple(results),
    )


def approve_pack(
    workspace_root: Path | str,
    pack_id: str,
    *,
    reviewer: str,
    reviewed_at: str | None = None,
) -> ApprovalResult:
    """Record explicit human approval for a machine-validated pack."""
    root = Path(workspace_root)
    workspace = open_workspace(root)
    try:
        pack = load_workspace_pack(root, pack_id)
        validate_pack_for_course(pack, workspace.course, workspace.vocabulary)
    except (WorkspaceError, ContentValidationError) as exc:
        raise GenerationError(f"cannot approve pack {pack_id!r}: {exc}") from exc

    if pack.review.status != "machine_validated":
        raise GenerationError(
            f"pack {pack_id!r} must be machine_validated before approval "
            f"(current status: {pack.review.status!r})"
        )

    try:
        review = ReviewMetadata(
            status="human_reviewed",
            reviewer=reviewer.strip(),
            reviewed_at=reviewed_at or utc_now(),
        )
    except ValidationError as exc:
        messages = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        )
        raise GenerationError(f"invalid approval metadata: {messages}") from exc

    content_hash = pack_content_hash(pack)
    updated_pack = _pack_with_review(pack, review)
    path = save_workspace_pack(root, updated_pack)
    update_pack_state_fields(
        root,
        pack_id,
        status="human_reviewed",
        content_hash=content_hash,
        approval={
            "content_hash": content_hash,
            "reviewer": review.reviewer,
            "reviewed_at": review.reviewed_at,
        },
    )
    append_audit_event(
        root,
        "pack_approved",
        course_id=workspace.course.id,
        pack_id=pack_id,
        status="human_reviewed",
        content_hash=content_hash,
        reviewer=review.reviewer,
        reviewed_at=review.reviewed_at,
    )
    return ApprovalResult(
        workspace=root,
        course_id=workspace.course.id,
        pack_id=pack_id,
        reviewer=review.reviewer,
        reviewed_at=review.reviewed_at or "",
        content_hash=content_hash,
        path=path,
    )


def coverage_report(workspace_root: Path | str) -> dict[str, Any]:
    """Report assigned, unassigned, and duplicated vocabulary entries."""
    root = Path(workspace_root)
    workspace = open_workspace(root)
    try:
        packs = load_validated_workspace_packs(workspace)
    except (WorkspaceError, ContentValidationError) as exc:
        raise GenerationError(f"cannot compute coverage: {exc}") from exc

    entries = ordered_entries(workspace.vocabulary)
    pack_refs: dict[str, list[str]] = {entry.id: [] for entry in entries}
    for pack in sorted(packs, key=lambda item: item.id):
        for target_word in pack.target_words:
            pack_refs.setdefault(target_word.vocabulary_id, []).append(pack.id)

    assigned: list[dict[str, Any]] = []
    unassigned: list[dict[str, Any]] = []
    duplicated: list[dict[str, Any]] = []
    for entry in entries:
        refs = pack_refs.get(entry.id, [])
        count = len(refs)
        if count == 0:
            unassigned.append(
                {
                    "vocabulary_id": entry.id,
                    "word": entry.word,
                    "source_order": entry.source_order,
                }
            )
            continue
        assigned_item = {
            "vocabulary_id": entry.id,
            "word": entry.word,
            "source_order": entry.source_order,
            "packs": refs,
            "count": count,
        }
        assigned.append(assigned_item)
        if count > 1:
            duplicated.append(dict(assigned_item))

    return {
        "course_id": workspace.course.id,
        "total_count": len(entries),
        "assigned_count": len(assigned),
        "unassigned_count": len(unassigned),
        "duplicated_count": len(duplicated),
        "assigned": assigned,
        "unassigned": unassigned,
        "duplicated": duplicated,
    }


__all__ = [
    "ApprovalResult",
    "Batch",
    "DraftPackResult",
    "DraftValidationRun",
    "GeneratePackResult",
    "GenerationError",
    "GenerationRun",
    "PROVIDER_PAYLOAD_KEYS",
    "approve_pack",
    "build_pack_from_payload",
    "coverage_report",
    "generate_packs",
    "plan_batches",
    "validate_drafts",
]
