"""Command-line interface for vocabulary validation and lesson-pack generation."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from vocab_generator.config import (
    DEFAULT_BATCH_SIZE,
    ConfigError,
    GeneratorConfig,
    load_config,
    sanitize_secrets,
    validate_batch_size,
)
from vocab_generator.generate import (
    GenerationError,
    approve_pack,
    coverage_report,
    generate_packs,
    plan_batches,
    validate_drafts,
)
from vocab_generator.providers import ProviderError
from vocab_generator.publish import PublishError, build_manifest, publish_packs
from vocab_generator.validate import (
    ContentValidationError,
    load_course_file,
    load_vocabulary_file,
    validate_course_vocabulary,
)
from vocab_generator.vocabulary import ordered_entries
from vocab_generator.workspace import WorkspaceError


class CliError(RuntimeError):
    """Raised for command-level failures that should be reported without a traceback."""


def _add_json_flag(parser: argparse.ArgumentParser, *, root: bool = False) -> None:
    if root:
        parser.add_argument(
            "--json",
            dest="json_output",
            action="store_true",
            default=False,
            help="print machine-readable JSON output",
        )
    else:
        parser.add_argument(
            "--json",
            dest="json_output",
            action="store_true",
            default=argparse.SUPPRESS,
            help="print machine-readable JSON output",
        )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vocab-generator",
        description="Validate vocabulary lists and generate, review, and publish lesson packs.",
    )
    _add_json_flag(parser, root=True)
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate = subparsers.add_parser(
        "validate-vocabulary",
        help="validate a vocabulary document and optionally check course compatibility",
    )
    validate.add_argument("vocabulary", type=Path, help="path to the vocabulary JSON file")
    validate.add_argument(
        "--course",
        type=Path,
        default=None,
        help="optional course.json to check language and translation compatibility against",
    )
    _add_json_flag(validate)

    select = subparsers.add_parser(
        "select-vocabulary",
        aliases=["select"],
        help="select vocabulary entries in source order and show the batch plan",
    )
    select.add_argument("--course", type=Path, required=True, help="path to course.json")
    select.add_argument(
        "--vocabulary",
        type=Path,
        default=None,
        help="path to vocabulary JSON (defaults to the course vocabulary_file)",
    )
    select.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help="target batch size between 5 and 10 (default: 5)",
    )
    _add_json_flag(select)

    generate = subparsers.add_parser(
        "generate",
        help="generate draft lesson packs into a workspace using the configured provider",
    )
    generate.add_argument("--course", type=Path, required=True, help="path to course.json")
    generate.add_argument(
        "--vocabulary",
        type=Path,
        default=None,
        help="path to vocabulary JSON (defaults to the course vocabulary_file)",
    )
    generate.add_argument(
        "--workspace",
        type=Path,
        required=True,
        help="explicit workspace directory for snapshots, packs, state, and audit log",
    )
    generate.add_argument("--batch-size", type=int, default=None)
    generate.add_argument("--provider", default=None, help="provider override: fake or groq")
    generate.add_argument("--model", default=None, help="provider model override")
    generate.add_argument("--base-url", default=None, help="optional Groq-compatible base URL")
    generate.add_argument("--timeout-seconds", type=float, default=None)
    generate.add_argument("--max-retries", type=int, default=None)
    generate.add_argument("--retry-backoff-seconds", type=float, default=None)
    generate.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="optional uncommitted env file for provider configuration",
    )
    generate.add_argument(
        "--prompt-template",
        type=Path,
        default=None,
        help="optional alternate lesson generation prompt template",
    )
    _add_json_flag(generate)

    validate_drafts_parser = subparsers.add_parser(
        "validate-drafts",
        help="validate workspace drafts and move valid ones to machine_validated",
    )
    validate_drafts_parser.add_argument("--workspace", type=Path, required=True)
    validate_drafts_parser.add_argument(
        "--pack",
        dest="packs",
        action="append",
        default=None,
        help="validate only this pack ID (repeatable)",
    )
    _add_json_flag(validate_drafts_parser)

    coverage = subparsers.add_parser(
        "coverage",
        help="report assigned, unassigned, and duplicated vocabulary entries",
    )
    coverage.add_argument("--workspace", type=Path, required=True)
    _add_json_flag(coverage)

    approve = subparsers.add_parser(
        "approve",
        help="record explicit human approval for a machine-validated pack",
    )
    approve.add_argument("--workspace", type=Path, required=True)
    approve.add_argument("--pack", dest="pack_id", required=True, help="pack ID to approve")
    approve.add_argument("--reviewer", required=True, help="name of the human reviewer")
    approve.add_argument(
        "--reviewed-at",
        default=None,
        help="ISO 8601 date or date-time (default: current UTC time)",
    )
    _add_json_flag(approve)

    manifest = subparsers.add_parser(
        "build-manifest",
        help="scan a content bundle and write its deterministic manifest.json",
    )
    manifest.add_argument("--bundle", type=Path, required=True, help="content bundle root")
    _add_json_flag(manifest)

    publish = subparsers.add_parser(
        "publish",
        help="atomically publish explicitly approved packs into a content bundle",
    )
    publish.add_argument("--workspace", type=Path, required=True)
    publish.add_argument("--bundle", type=Path, required=True, help="target content bundle root")
    publish.add_argument(
        "--pack",
        dest="pack_ids",
        action="append",
        required=True,
        help="pack ID to publish (repeatable)",
    )
    _add_json_flag(publish)

    return parser


def _emit(data: Any, *, json_output: bool, text: str) -> None:
    if json_output:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(text)


def _command_validate_vocabulary(args: argparse.Namespace) -> dict[str, Any]:
    vocabulary = load_vocabulary_file(args.vocabulary)
    entries = ordered_entries(vocabulary)
    result: dict[str, Any] = {
        "vocabulary": str(args.vocabulary),
        "language": vocabulary.language,
        "entry_count": len(entries),
        "entries": [
            {
                "id": entry.id,
                "source_order": entry.source_order,
                "word": entry.word,
            }
            for entry in entries
        ],
    }
    if args.course is not None:
        course = load_course_file(args.course)
        try:
            validate_course_vocabulary(course, vocabulary)
        except ContentValidationError as exc:
            raise CliError(
                f"vocabulary {args.vocabulary} is not compatible with course {args.course}: {exc}"
            ) from exc
        result["course_id"] = course.id
        result["course"] = str(args.course)
    return result


def _command_select_vocabulary(args: argparse.Namespace) -> dict[str, Any]:
    course = load_course_file(args.course)
    vocabulary_path = (
        args.vocabulary
        if args.vocabulary is not None
        else args.course.parent / course.vocabulary_file
    )
    vocabulary = load_vocabulary_file(vocabulary_path)
    validate_course_vocabulary(course, vocabulary)
    batch_size = args.batch_size if args.batch_size is not None else DEFAULT_BATCH_SIZE
    try:
        validate_batch_size(batch_size)
    except ConfigError as exc:
        raise CliError(str(exc)) from exc
    batches = plan_batches(course, vocabulary, batch_size=batch_size)
    return {
        "course_id": course.id,
        "batch_size": batch_size,
        "total_count": len(ordered_entries(vocabulary)),
        "entries": [
            {
                "id": entry.id,
                "source_order": entry.source_order,
                "word": entry.word,
                "translations": dict(entry.translations),
            }
            for entry in ordered_entries(vocabulary)
        ],
        "batches": [
            {
                "index": batch.index,
                "pack_id": batch.pack_id,
                "vocabulary_ids": [entry.id for entry in batch.entries],
                "words": [entry.word for entry in batch.entries],
            }
            for batch in batches
        ],
    }


def _command_generate(args: argparse.Namespace) -> tuple[dict[str, Any], GeneratorConfig]:
    config = load_config(
        env_file=args.env_file,
        provider=args.provider,
        model=args.model,
        base_url=args.base_url,
        batch_size=args.batch_size,
        timeout_seconds=args.timeout_seconds,
        max_retries=args.max_retries,
        retry_backoff_seconds=args.retry_backoff_seconds,
    )
    run = generate_packs(
        args.workspace,
        args.course,
        args.vocabulary,
        config=config,
        template_path=args.prompt_template,
    )
    return run.to_dict(), config


def _command_validate_drafts(args: argparse.Namespace) -> dict[str, Any]:
    run = validate_drafts(args.workspace, pack_ids=args.packs)
    return run.to_dict()


def _command_coverage(args: argparse.Namespace) -> dict[str, Any]:
    return coverage_report(args.workspace)


def _command_approve(args: argparse.Namespace) -> dict[str, Any]:
    if not args.reviewer.strip():
        raise CliError("reviewer must not be empty")
    result = approve_pack(
        args.workspace,
        args.pack_id,
        reviewer=args.reviewer,
        reviewed_at=args.reviewed_at,
    )
    return result.to_dict()


def _command_build_manifest(args: argparse.Namespace) -> dict[str, Any]:
    manifest = build_manifest(args.bundle)
    return {
        "bundle": str(args.bundle),
        "manifest_path": str(args.bundle / "manifest.json"),
        "course_count": len(manifest.courses),
        "pack_count": len(manifest.packs),
        "course_ids": [entry.id for entry in manifest.courses],
        "pack_ids": [entry.id for entry in manifest.packs],
    }


def _command_publish(args: argparse.Namespace) -> dict[str, Any]:
    result = publish_packs(args.workspace, args.pack_ids, args.bundle)
    return result.to_dict()


def _format_validation(result: dict[str, Any]) -> str:
    lines = [
        f"Vocabulary valid: {result['vocabulary']}",
        f"  language: {result['language']}",
        f"  entries: {result['entry_count']}",
    ]
    if "course_id" in result:
        lines.append(f"  course: {result['course_id']} ({result['course']})")
    return "\n".join(lines)


def _format_selection(result: dict[str, Any]) -> str:
    lines = [
        f"Course {result['course_id']}: {result['total_count']} ordered entries",
        f"Batch size target: {result['batch_size']}",
        "Selected order:",
    ]
    for entry in result["entries"]:
        lines.append(f"  {entry['source_order']:>4}  {entry['id']}  {entry['word']}")
    lines.append("Batches:")
    for batch in result["batches"]:
        lines.append(f"  {batch['pack_id']}: {', '.join(batch['vocabulary_ids'])}")
    return "\n".join(lines)


def _format_generate(result: dict[str, Any]) -> str:
    lines = [
        f"Workspace: {result['workspace']}",
        f"Course: {result['course_id']} ({result['batch_count']} batch(es))",
    ]
    for pack in result["packs"]:
        lines.append(
            f"  {pack['pack_id']}: {pack['status']} ({pack['path']}, "
            f"provider={pack['provider']}, model={pack['model']}, attempts={pack['attempts']})"
        )
    return "\n".join(lines)


def _format_validate_drafts(result: dict[str, Any]) -> str:
    lines = [f"Workspace: {result['workspace']}", f"Course: {result['course_id']}"]
    for pack in result["packs"]:
        note = ""
        if pack["approval_invalidated"]:
            note = " (approval invalidated)"
        lines.append(f"  {pack['pack_id']}: {pack['previous_status']} -> {pack['status']}{note}")
    return "\n".join(lines)


def _format_coverage(result: dict[str, Any]) -> str:
    lines = [
        f"Coverage for {result['course_id']}: {result['total_count']} entries",
        f"  assigned: {result['assigned_count']}",
        f"  unassigned: {result['unassigned_count']}",
        f"  duplicated: {result['duplicated_count']}",
    ]
    if result["unassigned"]:
        lines.append("Unassigned:")
        for entry in result["unassigned"]:
            lines.append(f"  {entry['vocabulary_id']}: {entry['word']}")
    if result["duplicated"]:
        lines.append("Duplicated:")
        for entry in result["duplicated"]:
            lines.append(
                f"  {entry['vocabulary_id']}: {entry['word']} in {', '.join(entry['packs'])}"
            )
    return "\n".join(lines)


def _format_approve(result: dict[str, Any]) -> str:
    return (
        f"Approved {result['pack_id']} by {result['reviewer']} at "
        f"{result['reviewed_at']} (content_hash={result['content_hash']})\n"
        f"Path: {result['path']}"
    )


def _format_manifest(result: dict[str, Any]) -> str:
    return (
        f"Manifest written: {result['manifest_path']}\n"
        f"  courses: {result['course_count']}\n"
        f"  packs: {result['pack_count']}"
    )


def _format_publish(result: dict[str, Any]) -> str:
    return (
        f"Published {', '.join(result['pack_ids'])} into {result['bundle']}\n"
        f"Manifest: {result['manifest_path']}"
    )


_COMMANDS = {
    "validate-vocabulary": (_command_validate_vocabulary, _format_validation),
    "select-vocabulary": (_command_select_vocabulary, _format_selection),
    "select": (_command_select_vocabulary, _format_selection),
    "generate": (_command_generate, _format_generate),
    "validate-drafts": (_command_validate_drafts, _format_validate_drafts),
    "coverage": (_command_coverage, _format_coverage),
    "approve": (_command_approve, _format_approve),
    "build-manifest": (_command_build_manifest, _format_manifest),
    "publish": (_command_publish, _format_publish),
}


def _collect_secrets() -> list[str]:
    secret = os.environ.get("GROQ_API_KEY")
    return [secret] if secret else []


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    command, formatter = _COMMANDS[args.command]
    secrets = _collect_secrets()
    config: GeneratorConfig | None = None
    try:
        outcome = command(args)
        if isinstance(outcome, tuple):
            result, config = outcome
            if config.groq_api_key:
                secrets.append(config.groq_api_key)
        else:
            result = outcome
        _emit(result, json_output=bool(getattr(args, "json_output", False)), text=formatter(result))
        return 0
    except (
        CliError,
        ConfigError,
        ContentValidationError,
        GenerationError,
        ProviderError,
        PublishError,
        WorkspaceError,
        OSError,
    ) as exc:
        message = str(exc)
    except Exception as exc:  # defensive: report sanitized failure without a traceback
        message = f"unexpected error: {exc}"
    redact = config.redact if config is not None else None
    sanitized = redact(message) if redact is not None else sanitize_secrets(message, secrets)
    print(f"error: {sanitized}", file=sys.stderr)
    return 1


if __name__ == "__main__":  # pragma: no cover - exercised through console entry point
    raise SystemExit(main())
