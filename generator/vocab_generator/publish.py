"""Manifest building and atomic publication of approved lesson packs."""

from __future__ import annotations

import os
import shutil
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vocab_generator.models import (
    SCHEMA_VERSION,
    Course,
    LessonPack,
    Manifest,
    ManifestCourseEntry,
    ManifestPackEntry,
    ReviewMetadata,
    Vocabulary,
)
from vocab_generator.validate import (
    ContentValidationError,
    load_course_file,
    load_lesson_pack_file,
    load_vocabulary_file,
    parse_lesson_pack,
    parse_manifest,
    validate_bundle,
    validate_course_vocabulary,
    validate_pack_for_course,
)
from vocab_generator.vocabulary import write_json_file
from vocab_generator.workspace import (
    WorkspaceError,
    append_audit_event,
    approval_state_problem,
    load_state,
    load_workspace_pack,
    open_workspace,
    pack_content_hash,
    save_workspace_pack,
    update_pack_state_fields,
)


class PublishError(RuntimeError):
    """Raised when manifest building or publication cannot proceed safely."""

    def __init__(self, message: str, *, errors: list[str] | None = None) -> None:
        self.errors = list(errors) if errors else [message]
        super().__init__(message)


@dataclass(frozen=True)
class PublishResult:
    workspace: Path
    bundle: Path
    manifest_path: Path
    pack_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "workspace": str(self.workspace),
            "bundle": str(self.bundle),
            "manifest_path": str(self.manifest_path),
            "pack_ids": list(self.pack_ids),
        }


def _manifest_course_entry(course: Course, relative_path: str) -> ManifestCourseEntry:
    return ManifestCourseEntry(
        id=course.id,
        path=relative_path,
        title=course.title,
        target_language=course.target_language,
        explanation_language=course.explanation_language,
        content_version=course.content_version,
        demonstration=course.demonstration,
    )


def _manifest_pack_entry(pack: LessonPack, relative_path: str) -> ManifestPackEntry:
    return ManifestPackEntry(
        id=pack.id,
        course_id=pack.course_id,
        path=relative_path,
        title=pack.title,
        target_language=pack.target_language,
        explanation_language=pack.explanation_language,
        content_version=pack.content_version,
        demonstration=pack.demonstration,
    )


def build_manifest(bundle_root: Path | str) -> Manifest:
    """Scan a content bundle and atomically write its deterministic manifest."""
    root = Path(bundle_root)
    courses_dir = root / "courses"
    if not courses_dir.is_dir():
        raise PublishError(f"bundle {root} has no courses directory")

    course_entries: list[ManifestCourseEntry] = []
    pack_entries: list[ManifestPackEntry] = []
    seen_course_ids: set[str] = set()
    seen_pack_ids: set[str] = set()

    course_files = sorted(courses_dir.glob("*/course.json"))
    for course_file in course_files:
        course_dir = course_file.parent
        try:
            course = load_course_file(course_file)
            if course_dir.name != course.id:
                raise PublishError(
                    f"course file {course_file} contains course ID {course.id!r}, "
                    f"expected directory name {course_dir.name!r}"
                )
            if course.id in seen_course_ids:
                raise PublishError(f"duplicate course ID {course.id!r} in bundle {root}")
            seen_course_ids.add(course.id)

            vocabulary_path = course_dir / course.vocabulary_file
            vocabulary = load_vocabulary_file(vocabulary_path)
            validate_course_vocabulary(course, vocabulary)
        except ContentValidationError as exc:
            raise PublishError(f"invalid course in bundle {root}: {exc}") from exc
        except OSError as exc:
            raise PublishError(f"cannot read course in bundle {root}: {exc}") from exc

        course_relative = course_file.relative_to(root).as_posix()
        course_entries.append(_manifest_course_entry(course, course_relative))

        packs_dir = course_dir / "packs"
        if not packs_dir.exists():
            continue
        for pack_file in sorted(packs_dir.glob("*.json")):
            try:
                pack = load_lesson_pack_file(pack_file)
                if pack_file.stem != pack.id:
                    raise PublishError(
                        f"pack file {pack_file} contains pack ID {pack.id!r}, "
                        f"expected file name {pack_file.stem!r}.json"
                    )
                if pack.course_id != course.id:
                    raise PublishError(
                        f"pack {pack.id!r} in {pack_file} belongs to course "
                        f"{pack.course_id!r}, expected {course.id!r}"
                    )
                if pack.review.status not in {"published", "demonstration"}:
                    raise PublishError(
                        f"pack {pack.id!r} in {pack_file} has review status "
                        f"{pack.review.status!r}; only explicitly published or demonstration "
                        "packs can be included in a manifest"
                    )
                validate_pack_for_course(pack, course, vocabulary)
            except ContentValidationError as exc:
                raise PublishError(f"invalid pack in bundle {root}: {exc}") from exc
            except OSError as exc:
                raise PublishError(f"cannot read pack in bundle {root}: {exc}") from exc
            if pack.id in seen_pack_ids:
                raise PublishError(f"duplicate lesson pack ID {pack.id!r} in bundle {root}")
            seen_pack_ids.add(pack.id)
            pack_relative = pack_file.relative_to(root).as_posix()
            pack_entries.append(_manifest_pack_entry(pack, pack_relative))

    if not course_entries:
        raise PublishError(f"bundle {root} contains no course.json files under courses/")

    course_entries.sort(key=lambda entry: entry.id)
    pack_entries.sort(key=lambda entry: entry.id)
    manifest_data = {
        "schema_version": SCHEMA_VERSION,
        "courses": [entry.model_dump(mode="json", exclude_none=True) for entry in course_entries],
        "packs": [entry.model_dump(mode="json", exclude_none=True) for entry in pack_entries],
    }
    try:
        manifest = parse_manifest(manifest_data)
    except ContentValidationError as exc:
        raise PublishError(f"generated manifest is invalid: {exc}") from exc
    try:
        write_json_file(root / "manifest.json", manifest_data)
    except OSError as exc:
        raise PublishError(f"cannot write manifest for bundle {root}: {exc}") from exc
    return manifest


def _course_snapshot_data(
    course: Course,
    vocabulary: Vocabulary,
) -> tuple[dict[str, Any], dict[str, Any]]:
    course_data = course.model_dump(mode="json", exclude_none=True)
    vocabulary_data = vocabulary.model_dump(mode="json", exclude_none=True)
    return course_data, vocabulary_data


def _validate_existing_course_snapshot(
    destination: Path,
    course: Course,
    vocabulary: Vocabulary,
) -> bool:
    """Return True when an identical course snapshot already exists, False when absent."""
    if not destination.exists():
        return False
    course_file = destination / "course.json"
    if not course_file.exists():
        raise PublishError(
            f"destination course directory {destination} exists without a course.json file"
        )
    try:
        existing_course = load_course_file(course_file)
        existing_vocabulary = load_vocabulary_file(destination / existing_course.vocabulary_file)
        validate_course_vocabulary(existing_course, existing_vocabulary)
    except (ContentValidationError, OSError) as exc:
        raise PublishError(f"existing destination course {destination} is invalid: {exc}") from exc

    expected_course, expected_vocabulary = _course_snapshot_data(course, vocabulary)
    existing_data = existing_course.model_dump(mode="json", exclude_none=True)
    existing_vocab_data = existing_vocabulary.model_dump(mode="json", exclude_none=True)
    expected_course_data = dict(expected_course)
    expected_course_data["vocabulary_file"] = "vocabulary.json"
    if (
        existing_course.id != course.id
        or existing_data != expected_course_data
        or existing_vocab_data != expected_vocabulary
    ):
        raise PublishError(
            f"bundle already contains a conflicting course snapshot for {course.id!r}; "
            "refusing to overwrite it"
        )
    return True


def _write_course_snapshot(
    destination: Path,
    course: Course,
    vocabulary: Vocabulary,
) -> None:
    if _validate_existing_course_snapshot(destination, course, vocabulary):
        return
    try:
        course_data, vocabulary_data = _course_snapshot_data(course, vocabulary)
        course_data["vocabulary_file"] = "vocabulary.json"
        write_json_file(destination / "course.json", course_data)
        write_json_file(destination / "vocabulary.json", vocabulary_data)
    except OSError as exc:
        raise PublishError(f"cannot write course snapshot {destination}: {exc}") from exc


def _pack_with_status(pack: LessonPack, review: ReviewMetadata) -> LessonPack:
    data = pack.model_dump(mode="json", exclude_none=True)
    data["review"] = review.model_dump(mode="json", exclude_none=True)
    try:
        return parse_lesson_pack(data)
    except ContentValidationError as exc:
        raise PublishError(f"cannot build published pack {pack.id!r}: {exc}") from exc


def _cleanup_path(path: Path) -> None:
    if not path.exists():
        return
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def publish_packs(
    workspace_root: Path | str,
    pack_ids: Sequence[str],
    bundle_root: Path | str,
) -> PublishResult:
    """Publish explicitly approved packs into an existing bundle as one atomic swap."""
    root = Path(workspace_root)
    bundle = Path(bundle_root)
    requested_ids = list(pack_ids)
    if not requested_ids:
        raise PublishError("at least one pack ID is required for publication")
    if len(set(requested_ids)) != len(requested_ids):
        raise PublishError("duplicate pack IDs requested for publication")

    try:
        workspace = open_workspace(root)
    except (WorkspaceError, ContentValidationError) as exc:
        raise PublishError(f"cannot open workspace {root}: {exc}") from exc

    try:
        existing_bundle = validate_bundle(bundle)
    except ContentValidationError as exc:
        raise PublishError(f"target bundle {bundle} is not a valid content bundle: {exc}") from exc

    approved_packs: list[tuple[LessonPack, str]] = []
    for pack_id in requested_ids:
        try:
            pack = load_workspace_pack(root, pack_id)
            validate_pack_for_course(pack, workspace.course, workspace.vocabulary)
        except (WorkspaceError, ContentValidationError) as exc:
            raise PublishError(f"cannot publish pack {pack_id!r}: {exc}") from exc
        if pack.review.status not in {"human_reviewed", "published"}:
            raise PublishError(
                f"pack {pack_id!r} has review status {pack.review.status!r}; "
                "explicit human approval is required before publication"
            )
        problem = approval_state_problem(root, pack)
        if problem is not None:
            raise PublishError(f"pack {pack_id!r} does not have valid human approval: {problem}")
        if pack.id in existing_bundle.packs:
            raise PublishError(
                f"target bundle {bundle} already contains a lesson pack with ID {pack.id!r}"
            )
        approved_packs.append((pack, pack_content_hash(pack)))

    token = uuid.uuid4().hex
    staging = bundle.parent / f".{bundle.name}.staging-{token}"
    backup = bundle.parent / f".{bundle.name}.backup-{token}"
    if staging.exists() or backup.exists():
        raise PublishError(f"temporary publication path already exists next to {bundle}")

    try:
        try:
            shutil.copytree(bundle, staging)
        except OSError as exc:
            raise PublishError(f"cannot stage bundle copy: {exc}") from exc

        for pack, _content_hash in approved_packs:
            course_destination = staging / "courses" / workspace.course.id
            _write_course_snapshot(
                course_destination,
                workspace.course,
                workspace.vocabulary,
            )
            packs_dir = course_destination / "packs"
            pack_destination = packs_dir / f"{pack.id}.json"
            if pack_destination.exists():
                raise PublishError(
                    f"target bundle already contains a file at {pack_destination}; "
                    "refusing to overwrite it"
                )
            published_pack = _pack_with_status(
                pack,
                ReviewMetadata(
                    status="published",
                    reviewer=pack.review.reviewer,
                    reviewed_at=pack.review.reviewed_at,
                ),
            )
            try:
                validate_pack_for_course(
                    published_pack,
                    workspace.course,
                    workspace.vocabulary,
                )
                write_json_file(
                    pack_destination,
                    published_pack.model_dump(mode="json", exclude_none=True),
                )
            except (ContentValidationError, OSError) as exc:
                raise PublishError(
                    f"cannot write published pack {pack.id!r} to staging: {exc}"
                ) from exc

        build_manifest(staging)
        try:
            validate_bundle(staging)
        except ContentValidationError as exc:
            raise PublishError(f"staged bundle failed validation: {exc}") from exc

        try:
            os.rename(bundle, backup)
        except OSError as exc:
            raise PublishError(f"cannot move current bundle aside: {exc}") from exc
        try:
            os.rename(staging, bundle)
        except OSError as exc:
            try:
                os.rename(backup, bundle)
            except OSError as rollback_exc:
                raise PublishError(
                    f"publication failed and rollback of {bundle} also failed: "
                    f"{exc}; rollback error: {rollback_exc}"
                ) from exc
            raise PublishError(f"publication swap failed; original bundle restored: {exc}") from exc
    finally:
        if staging.exists():
            _cleanup_path(staging)

    _cleanup_path(backup)

    for pack, content_hash in approved_packs:
        published_pack = _pack_with_status(
            pack,
            ReviewMetadata(
                status="published",
                reviewer=pack.review.reviewer,
                reviewed_at=pack.review.reviewed_at,
            ),
        )
        try:
            save_workspace_pack(root, published_pack)
            state = load_state(root)
            entry = state["packs"].get(pack.id)
            existing_approval = entry.get("approval") if isinstance(entry, dict) else None
            approval = {
                "content_hash": content_hash,
                "reviewer": pack.review.reviewer,
                "reviewed_at": pack.review.reviewed_at,
            }
            if isinstance(existing_approval, dict):
                approval = {
                    "content_hash": existing_approval.get("content_hash", content_hash),
                    "reviewer": existing_approval.get("reviewer", pack.review.reviewer),
                    "reviewed_at": existing_approval.get("reviewed_at", pack.review.reviewed_at),
                }
            update_pack_state_fields(
                root,
                pack.id,
                status="published",
                content_hash=content_hash,
                approval=approval,
            )
            append_audit_event(
                root,
                "pack_published",
                course_id=workspace.course.id,
                pack_id=pack.id,
                previous_status=pack.review.status,
                status="published",
                content_hash=content_hash,
                reviewer=pack.review.reviewer,
                reviewed_at=pack.review.reviewed_at,
                provider=pack.generation.provider,
                model=pack.generation.model,
                bundle=str(bundle),
            )
        except (WorkspaceError, OSError, ContentValidationError) as exc:
            raise PublishError(
                f"bundle {bundle} was published, but workspace state update for "
                f"{pack.id!r} failed: {exc}"
            ) from exc

    return PublishResult(
        workspace=root,
        bundle=bundle,
        manifest_path=bundle / "manifest.json",
        pack_ids=tuple(requested_ids),
    )


__all__ = [
    "PublishError",
    "PublishResult",
    "build_manifest",
    "publish_packs",
]
