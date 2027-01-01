from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import HTTPException, status

from server.config import get_settings


def content_root() -> Path:
    root = Path(get_settings().content_root).resolve()
    if not root.is_dir():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Content service unavailable")
    return root


def safe_content_file(relative_path: str) -> Path:
    root = content_root()
    candidate = (root / relative_path).resolve()
    if not candidate.is_relative_to(root):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid content path")
    if not candidate.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Content not found")
    return candidate


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@lru_cache(maxsize=4)
def _load_manifest_cached(
    root_value: str,
    modified_ns: int,
    manifest_size: int,
) -> dict[str, Any]:
    del modified_ns, manifest_size
    root = Path(root_value)
    path = root / "manifest.json"
    if not path.is_file():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Content manifest unavailable")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Invalid content manifest"
        ) from exc
    if not isinstance(manifest, dict):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Invalid content manifest")

    for section in ("courses", "packs"):
        entries = manifest.get(section)
        if not isinstance(entries, list):
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Invalid content manifest")
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
                raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Invalid content manifest")
            file_path = (root / entry["path"]).resolve()
            if not file_path.is_relative_to(root) or not file_path.is_file():
                raise HTTPException(
                    status.HTTP_503_SERVICE_UNAVAILABLE,
                    "Invalid content manifest",
                )
            if "sha256" not in entry:
                entry["sha256"] = sha256_file(file_path)
            if "size_bytes" not in entry:
                entry["size_bytes"] = file_path.stat().st_size
    return manifest


def load_manifest() -> dict[str, Any]:
    root = content_root()
    path = root / "manifest.json"
    try:
        stat = path.stat()
    except OSError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Content manifest unavailable",
        ) from exc
    return deepcopy(_load_manifest_cached(str(root), stat.st_mtime_ns, stat.st_size))


def clear_manifest_cache() -> None:
    _load_manifest_cached.cache_clear()
