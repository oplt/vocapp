"""Workspace persistence, audit log, and content-hashing helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vocab_generator.models import (
    ID_PATTERN,
    SCHEMA_VERSION,
    Course,
    LessonPack,
    Vocabulary,
)
from vocab_generator.validate import (
    load_course_file,
    load_lesson_pack_file,
    load_vocabulary_file,
    parse_lesson_pack,
    validate_course_vocabulary,
    validate_pack_for_course,
)
from vocab_generator.vocabulary import write_json_file

_ID_RE = re.compile(ID_PATTERN)


class WorkspaceError(RuntimeError):
    """Raised when a generation workspace is invalid or conflicts with input."""


@dataclass(frozen=True)
class Workspace:
    root: Path
    course: Course
    vocabulary: Vocabulary


def utc_now() -> str:
    """Return a UTC timestamp accepted by review metadata (whole seconds)."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _state_path(root: Path) -> Path:
    return root / "state.json"


def _audit_path(root: Path) -> Path:
    return root / "audit.jsonl"


def _course_path(root: Path) -> Path:
    return root / "course" / "course.json"


def _vocabulary_path(root: Path) -> Path:
    return root / "course" / "vocabulary.json"


def _packs_dir(root: Path) -> Path:
    return root / "packs"


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise WorkspaceError(f"workspace file not found: {path}") from exc
    except OSError as exc:
        raise WorkspaceError(f"cannot read workspace file {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise WorkspaceError(
            f"workspace file {path} contains invalid JSON at line "
            f"{exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc


def _normalized_course(course: Course) -> Course:
    data = course.model_dump(mode="json", exclude_none=True)
    data["vocabulary_file"] = "vocabulary.json"
    return Course.model_validate(data)


def _course_data(course: Course) -> dict[str, Any]:
    return course.model_dump(mode="json", exclude_none=True)


def _vocabulary_data(vocabulary: Vocabulary) -> dict[str, Any]:
    return vocabulary.model_dump(mode="json", exclude_none=True)


def load_state(root: Path | str) -> dict[str, Any]:
    root = Path(root)
    path = _state_path(root)
    state = _read_json(path)
    if not isinstance(state, dict):
        raise WorkspaceError(f"workspace state {path} must be a JSON object")
    if state.get("schema_version") != SCHEMA_VERSION:
        raise WorkspaceError(
            f"workspace state {path} has unsupported schema_version {state.get('schema_version')!r}"
        )
    if not isinstance(state.get("course_id"), str):
        raise WorkspaceError(f"workspace state {path} is missing course_id")
    if not isinstance(state.get("packs"), dict):
        raise WorkspaceError(f"workspace state {path} is missing packs mapping")
    return state


def save_state(root: Path | str, state: dict[str, Any]) -> None:
    root = Path(root)
    state["updated_at"] = utc_now()
    write_json_file(_state_path(root), state)


def initialize_workspace(
    root: Path | str,
    course_path: Path | str,
    vocabulary_path: Path | str | None = None,
) -> Workspace:
    """Initialize snapshots once, or reopen an identical existing workspace."""
    root = Path(root)
    course_path = Path(course_path)
    course = load_course_file(course_path)
    if vocabulary_path is None:
        vocabulary_source = course_path.parent / course.vocabulary_file
    else:
        vocabulary_source = Path(vocabulary_path)
    vocabulary = load_vocabulary_file(vocabulary_source)
    validate_course_vocabulary(course, vocabulary)
    normalized_course = _normalized_course(course)

    snapshot_paths = (_state_path(root), _course_path(root), _vocabulary_path(root))
    existing = [path.exists() for path in snapshot_paths]
    if any(existing):
        if not all(existing):
            raise WorkspaceError(
                f"workspace {root} is partially initialized; refusing to overwrite existing files"
            )
        existing_course = load_course_file(_course_path(root))
        existing_vocabulary = load_vocabulary_file(_vocabulary_path(root))
        if _course_data(existing_course) != _course_data(normalized_course):
            raise WorkspaceError(
                f"workspace {root} already contains a different course snapshot; "
                "use a different workspace or remove the old workspace"
            )
        if _vocabulary_data(existing_vocabulary) != _vocabulary_data(vocabulary):
            raise WorkspaceError(
                f"workspace {root} already contains a different vocabulary snapshot; "
                "use a different workspace or remove the old workspace"
            )
        state = load_state(root)
        if state["course_id"] != existing_course.id:
            raise WorkspaceError(
                f"workspace {root} state course_id {state['course_id']!r} does not "
                f"match course snapshot {existing_course.id!r}"
            )
        return Workspace(root=root, course=existing_course, vocabulary=existing_vocabulary)

    root.mkdir(parents=True, exist_ok=True)
    write_json_file(_course_path(root), _course_data(normalized_course))
    write_json_file(_vocabulary_path(root), _vocabulary_data(vocabulary))
    created_at = utc_now()
    state = {
        "schema_version": SCHEMA_VERSION,
        "course_id": normalized_course.id,
        "created_at": created_at,
        "updated_at": created_at,
        "packs": {},
    }
    save_state(root, state)
    append_audit_event(
        root,
        "workspace_initialized",
        course_id=normalized_course.id,
        vocabulary_count=len(vocabulary.entries),
    )
    return Workspace(root=root, course=normalized_course, vocabulary=vocabulary)


def open_workspace(root: Path | str) -> Workspace:
    root = Path(root)
    state_path = _state_path(root)
    course_path = _course_path(root)
    vocabulary_path = _vocabulary_path(root)
    missing = [
        str(path) for path in (state_path, course_path, vocabulary_path) if not path.exists()
    ]
    if missing:
        raise WorkspaceError(
            f"workspace {root} is not initialized (missing {', '.join(missing)}); "
            "run generate first"
        )
    course = load_course_file(course_path)
    vocabulary = load_vocabulary_file(vocabulary_path)
    validate_course_vocabulary(course, vocabulary)
    state = load_state(root)
    if state["course_id"] != course.id:
        raise WorkspaceError(
            f"workspace {root} state course_id {state['course_id']!r} does not "
            f"match course snapshot {course.id!r}"
        )
    return Workspace(root=root, course=course, vocabulary=vocabulary)


def append_audit_event(root: Path | str, event: str, **fields: Any) -> dict[str, Any]:
    root = Path(root)
    record = {"timestamp": utc_now(), "event": event, **fields}
    path = _audit_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())
    return record


def read_audit_events(root: Path | str) -> list[dict[str, Any]]:
    path = _audit_path(Path(root))
    if not path.exists():
        return []
    events: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise WorkspaceError(f"cannot read audit log {path}: {exc}") from exc
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise WorkspaceError(
                f"audit log {path}:{line_number} contains invalid JSON: {exc.msg}"
            ) from exc
        if not isinstance(record, dict):
            raise WorkspaceError(f"audit log {path}:{line_number} must be a JSON object")
        events.append(record)
    return events


def latest_pack_event(
    events: list[dict[str, Any]],
    pack_id: str,
    event_types: set[str] | frozenset[str] | None = None,
) -> dict[str, Any] | None:
    for record in reversed(events):
        if record.get("pack_id") != pack_id:
            continue
        if event_types is not None and record.get("event") not in event_types:
            continue
        return record
    return None


def pack_content_hash(pack: LessonPack) -> str:
    """Hash canonical pack content while excluding top-level review metadata."""
    data = pack.model_dump(mode="json", exclude_none=True)
    data.pop("review", None)
    canonical = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_pack_id(pack_id: str) -> str:
    if not isinstance(pack_id, str) or not _ID_RE.fullmatch(pack_id):
        raise WorkspaceError(f"invalid pack ID {pack_id!r}")
    return pack_id


def workspace_pack_path(root: Path | str, pack_id: str) -> Path:
    _validate_pack_id(pack_id)
    return _packs_dir(Path(root)) / f"{pack_id}.json"


def save_workspace_pack(root: Path | str, pack: LessonPack) -> Path:
    path = workspace_pack_path(root, pack.id)
    write_json_file(path, pack.model_dump(mode="json", exclude_none=True))
    return path


def load_workspace_pack(root: Path | str, pack_id: str) -> LessonPack:
    path = workspace_pack_path(root, pack_id)
    pack = load_lesson_pack_file(path)
    if pack.id != pack_id:
        raise WorkspaceError(
            f"workspace pack file {path} contains pack ID {pack.id!r}, expected {pack_id!r}"
        )
    return pack


def parse_workspace_pack_data(data: Any, *, pack_id: str) -> LessonPack:
    pack = parse_lesson_pack(data)
    if pack.id != pack_id:
        raise WorkspaceError(f"workspace pack {pack_id!r} contains mismatched pack ID {pack.id!r}")
    return pack


def list_workspace_pack_ids(root: Path | str) -> list[str]:
    directory = _packs_dir(Path(root))
    if not directory.exists():
        return []
    ids: list[str] = []
    for path in sorted(directory.glob("*.json")):
        ids.append(path.stem)
    return ids


def load_validated_workspace_packs(workspace: Workspace) -> list[LessonPack]:
    packs: list[LessonPack] = []
    for pack_id in list_workspace_pack_ids(workspace.root):
        pack = load_workspace_pack(workspace.root, pack_id)
        validate_pack_for_course(pack, workspace.course, workspace.vocabulary)
        packs.append(pack)
    return packs


def set_pack_state(
    root: Path | str,
    pack_id: str,
    *,
    status: str,
    content_hash: str,
    approval: dict[str, str] | None = None,
    generation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    _validate_pack_id(pack_id)
    state = load_state(root)
    existing = state["packs"].get(pack_id)
    if existing is None:
        existing = {}
    if approval is None and "approval" in existing:
        approval = existing.get("approval")
    if generation is None and "generation" in existing:
        generation = existing.get("generation")
    entry: dict[str, Any] = {
        "pack_id": pack_id,
        "status": status,
        "content_hash": content_hash,
        "approval": approval,
        "updated_at": utc_now(),
    }
    if generation is not None:
        entry["generation"] = generation
    state["packs"][pack_id] = entry
    save_state(root, state)
    return entry


def update_pack_state_fields(
    root: Path | str,
    pack_id: str,
    **fields: Any,
) -> dict[str, Any]:
    _validate_pack_id(pack_id)
    state = load_state(root)
    entry = state["packs"].get(pack_id)
    if not isinstance(entry, dict):
        entry = {"pack_id": pack_id}
    entry.update(fields)
    entry["updated_at"] = utc_now()
    state["packs"][pack_id] = entry
    save_state(root, state)
    return entry


def approval_state_problem(
    root: Path | str,
    pack: LessonPack,
    *,
    content_hash: str | None = None,
) -> str | None:
    """Return why a pack's human approval is not current, or None when valid."""
    state = load_state(root)
    entry = state["packs"].get(pack.id)
    if not isinstance(entry, dict):
        return "no recorded approval state"
    approval = entry.get("approval")
    if not isinstance(approval, dict):
        return "no recorded approval"
    expected_hash = pack_content_hash(pack) if content_hash is None else content_hash
    if approval.get("content_hash") != expected_hash:
        return "content changed after approval"
    if pack.review.status not in {"human_reviewed", "published"}:
        return f"pack review status is {pack.review.status!r}, not human_reviewed"
    if approval.get("reviewer") != pack.review.reviewer:
        return "reviewer does not match the recorded approval"
    if approval.get("reviewed_at") != pack.review.reviewed_at:
        return "review time does not match the recorded approval"

    events = read_audit_events(root)
    latest = latest_pack_event(
        events,
        pack.id,
        {"pack_approved", "approval_invalidated"},
    )
    if latest is None or latest.get("event") != "pack_approved":
        return "no current approval audit event"
    if latest.get("content_hash") != expected_hash:
        return "approval audit content hash does not match pack content"
    if latest.get("reviewer") != pack.review.reviewer:
        return "approval audit reviewer does not match pack review metadata"
    if latest.get("reviewed_at") != pack.review.reviewed_at:
        return "approval audit timestamp does not match pack review metadata"
    if latest.get("course_id") != state.get("course_id"):
        return "approval audit course does not match workspace course"
    return None


__all__ = [
    "Workspace",
    "WorkspaceError",
    "append_audit_event",
    "approval_state_problem",
    "initialize_workspace",
    "latest_pack_event",
    "list_workspace_pack_ids",
    "load_state",
    "load_validated_workspace_packs",
    "load_workspace_pack",
    "open_workspace",
    "pack_content_hash",
    "parse_workspace_pack_data",
    "read_audit_events",
    "save_state",
    "save_workspace_pack",
    "set_pack_state",
    "update_pack_state_fields",
    "utc_now",
    "workspace_pack_path",
]
