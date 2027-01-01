from __future__ import annotations

import hashlib
import sqlite3
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class DownloadError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class DownloadState:
    course_id: str
    status: str
    downloaded_bytes: int
    total_bytes: int | None
    path: str | None


class Downloader(Protocol):
    def open(self, url: str, headers: dict[str, str]) -> object: ...


class UrllibDownloader:
    def open(self, url: str, headers: dict[str, str]) -> object:
        request = urllib.request.Request(url, headers=headers)
        return urllib.request.urlopen(request, timeout=30)


class ContentDownloadManager:
    def __init__(
        self,
        database_path: str | Path,
        content_directory: str | Path,
        *,
        downloader: Downloader | None = None,
        base_url: str = "",
    ) -> None:
        self.database_path = Path(database_path)
        self.content_directory = Path(content_directory)
        self.downloader = downloader or UrllibDownloader()
        self.base_url = base_url.rstrip("/")
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.content_directory.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.database_path)
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS content_downloads (
                course_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                downloaded_bytes INTEGER NOT NULL DEFAULT 0,
                total_bytes INTEGER,
                path TEXT
            )
            """
        )
        self._connection.commit()

    def close(self) -> None:
        self._connection.close()

    def _url(self, path: str) -> str:
        if path.startswith(("http://", "https://")):
            return path
        return f"{self.base_url}/{path.lstrip('/')}"

    def download_file(
        self,
        course_id: str,
        relative_path: str,
        *,
        sha256: str | None = None,
    ) -> DownloadState:
        destination = self.content_directory / relative_path
        if ".." in Path(relative_path).parts:
            raise DownloadError("invalid content path")
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + ".part")

        row = self._connection.execute(
            "SELECT downloaded_bytes FROM content_downloads WHERE course_id = ?",
            (course_id,),
        ).fetchone()
        downloaded = row[0] if row and temporary.exists() else 0
        self._connection.execute(
            """
            INSERT INTO content_downloads
            (course_id, status, downloaded_bytes, total_bytes, path)
            VALUES (?, 'downloading', ?, NULL, ?)
            ON CONFLICT(course_id) DO UPDATE SET
                status='downloading',
                downloaded_bytes=excluded.downloaded_bytes,
                path=excluded.path
            """,
            (course_id, downloaded, str(destination)),
        )
        self._connection.commit()

        headers = {"Range": f"bytes={downloaded}-"} if downloaded else {}
        try:
            response = self.downloader.open(self._url(relative_path), headers)
            mode = "ab" if downloaded else "wb"
            received = downloaded
            content_length = (
                response.headers.get("Content-Length") if hasattr(response, "headers") else None
            )
            total = downloaded + int(content_length) if content_length else None
            with temporary.open(mode) as output:
                for chunk in iter(lambda: response.read(1024 * 1024), b""):
                    output.write(chunk)
                    received += len(chunk)
                    self._connection.execute(
                        "UPDATE content_downloads SET downloaded_bytes=? WHERE course_id=?",
                        (received, course_id),
                    )
                    self._connection.commit()
        except Exception as exc:
            self._connection.execute(
                "UPDATE content_downloads SET status='failed' WHERE course_id=?",
                (course_id,),
            )
            self._connection.commit()
            raise DownloadError(f"download interrupted: {exc}") from exc

        if sha256:
            digest = hashlib.sha256()
            with temporary.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest().lower() != sha256.lower():
                temporary.unlink(missing_ok=True)
                self._connection.execute(
                    "UPDATE content_downloads SET status='failed', downloaded_bytes=0 "
                    "WHERE course_id=?",
                    (course_id,),
                )
                self._connection.commit()
                raise DownloadError("download checksum mismatch")

        temporary.replace(destination)
        self._connection.execute(
            """
            UPDATE content_downloads
            SET status='ready', downloaded_bytes=?, total_bytes=?, path=?
            WHERE course_id=?
            """,
            (received, total or received, str(destination), course_id),
        )
        self._connection.commit()
        return DownloadState(course_id, "ready", received, total or received, str(destination))

    def get_state(self, course_id: str) -> DownloadState:
        row = self._connection.execute(
            "SELECT status, downloaded_bytes, total_bytes, path "
            "FROM content_downloads WHERE course_id=?",
            (course_id,),
        ).fetchone()
        if row is None:
            return DownloadState(course_id, "not_downloaded", 0, None, None)
        return DownloadState(course_id, row[0], row[1], row[2], row[3])

    def storage_bytes(self) -> int:
        return sum(
            path.stat().st_size for path in self.content_directory.rglob("*") if path.is_file()
        )
