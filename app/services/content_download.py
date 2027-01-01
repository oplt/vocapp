from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sqlite3
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Protocol, TypeVar

import httpx

from app.services.performance import timed, timed_async

_PROGRESS_BYTE_INTERVAL = 4 * 1024 * 1024
_PROGRESS_TIME_INTERVAL = 0.75
_OperationResult = TypeVar("_OperationResult")


class DownloadError(RuntimeError):
    pass


class _DownloadedContentError(DownloadError):
    pass


@dataclass(frozen=True, slots=True)
class DownloadState:
    course_id: str
    relative_path: str
    sha256: str
    status: str
    downloaded_bytes: int
    total_bytes: int | None
    path: str | None


class DownloadResponse(Protocol):
    headers: Mapping[str, str]

    def read(self, size: int = -1) -> bytes: ...

    def __enter__(self) -> DownloadResponse: ...

    def __exit__(self, *args: object) -> None: ...


class Downloader(Protocol):
    def open(self, url: str, headers: dict[str, str]) -> DownloadResponse: ...


class UrllibDownloader:
    def open(self, url: str, headers: dict[str, str]) -> DownloadResponse:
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
        async_client: httpx.AsyncClient | None = None,
        max_concurrent_downloads: int = 2,
        retry_attempts: int = 3,
    ) -> None:
        if max_concurrent_downloads < 1 or retry_attempts < 1:
            raise ValueError("download concurrency and retry attempts must be positive")
        self.database_path = Path(database_path)
        self.content_directory = Path(content_directory).resolve()
        self.downloader = downloader or UrllibDownloader()
        self.base_url = base_url.rstrip("/")
        self._async_client = async_client
        self._owns_async_client = False
        self._max_concurrent_downloads = max_concurrent_downloads
        self._retry_attempts = retry_attempts
        self._async_semaphore: asyncio.Semaphore | None = None
        self._async_locks: dict[tuple[str, str, str], asyncio.Lock] = {}
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.content_directory.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.database_path)
        self._initialize_downloads_table()

    def _initialize_downloads_table(self) -> None:
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            existing = self._connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='content_downloads'"
            ).fetchone()
            if existing is not None:
                columns = {
                    row[1]
                    for row in self._connection.execute("PRAGMA table_info(content_downloads)")
                }
                if not {"relative_path", "sha256"}.issubset(columns):
                    legacy_name = "content_downloads_legacy"
                    suffix = 1
                    while self._connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (legacy_name,),
                    ).fetchone():
                        legacy_name = f"content_downloads_legacy_{suffix}"
                        suffix += 1
                    self._connection.execute(
                        f"ALTER TABLE content_downloads RENAME TO {legacy_name}"
                    )
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS content_downloads (
                    course_id TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    downloaded_bytes INTEGER NOT NULL DEFAULT 0,
                    total_bytes INTEGER,
                    path TEXT,
                    PRIMARY KEY (course_id, relative_path, sha256)
                )
                """
            )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise

    def close(self) -> None:
        self._connection.close()

    async def aclose(self) -> None:
        if self._owns_async_client and self._async_client is not None:
            await self._async_client.aclose()
            self._async_client = None
            self._owns_async_client = False

    def _url(self, path: str) -> str:
        return f"{self.base_url}/{path}"

    def _resolve_path(self, relative_path: str) -> tuple[str, Path]:
        windows_path = PureWindowsPath(relative_path)
        path = Path(relative_path)
        if (
            not relative_path
            or "\x00" in relative_path
            or "\\" in relative_path
            or path.is_absolute()
            or windows_path.is_absolute()
            or windows_path.drive
            or ".." in path.parts
            or ".." in windows_path.parts
        ):
            raise DownloadError("invalid content path")

        resolved = (self.content_directory / path).resolve()
        try:
            resolved.relative_to(self.content_directory)
        except ValueError as exc:
            raise DownloadError("content path escapes the content directory") from exc
        if resolved == self.content_directory:
            raise DownloadError("content path must identify a file")
        normalized = path.as_posix()
        return normalized, resolved

    @timed("content.download")
    def download_file(
        self,
        course_id: str,
        relative_path: str,
        *,
        sha256: str | None = None,
        on_progress: Callable[[DownloadState], None] | None = None,
    ) -> DownloadState:
        normalized_path, destination = self._resolve_path(relative_path)
        if sha256 is None or not re.fullmatch(r"[a-fA-F0-9]{64}", sha256):
            raise DownloadError("a trusted SHA-256 checksum is required")
        expected_digest = sha256.lower()
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f"{destination.name}.{expected_digest[:16]}.part")
        state_key = (course_id, normalized_path, expected_digest)

        row = self._connection.execute(
            """
            SELECT downloaded_bytes, total_bytes FROM content_downloads
            WHERE course_id=? AND relative_path=? AND sha256=?
            """,
            state_key,
        ).fetchone()
        downloaded = (
            temporary.stat().st_size
            if row is not None and temporary.exists() and temporary.stat().st_size == row[0]
            else 0
        )
        previous_total = row[1] if row is not None and downloaded else None
        self._connection.execute(
            """
            INSERT INTO content_downloads
                (course_id, relative_path, sha256, status, downloaded_bytes, total_bytes, path)
            VALUES (?, ?, ?, 'downloading', ?, ?, ?)
            ON CONFLICT(course_id, relative_path, sha256) DO UPDATE SET
                status='downloading',
                downloaded_bytes=excluded.downloaded_bytes,
                total_bytes=excluded.total_bytes,
                path=excluded.path
            """,
            (*state_key, downloaded, previous_total, str(destination)),
        )
        self._connection.commit()

        received = downloaded
        total: int | None = previous_total if previous_total == downloaded else None
        try:
            url = self._url(normalized_path)
            resumed = bool(downloaded and total == downloaded)
            if downloaded and not resumed:
                with self.downloader.open(url, {"Range": f"bytes={downloaded}-"}) as response:
                    content_range = self._valid_content_range(response, downloaded)
                    if content_range is not None:
                        total = content_range
                        received = self._write_response(
                            response,
                            temporary,
                            mode="ab",
                            prior_bytes=downloaded,
                            expected_total=total,
                            state_key=state_key,
                            on_progress=on_progress,
                        )
                        resumed = True

            if not resumed:
                if downloaded:
                    temporary.unlink(missing_ok=True)
                    downloaded = 0
                    received = 0
                    self._connection.execute(
                        """
                        UPDATE content_downloads SET downloaded_bytes=0, total_bytes=NULL
                        WHERE course_id=? AND relative_path=? AND sha256=?
                        """,
                        state_key,
                    )
                    self._connection.commit()
                with self.downloader.open(url, {}) as response:
                    if self._status_code(response) != 200:
                        raise DownloadError("server did not return a complete file")
                    content_length = self._content_length(response)
                    total = content_length
                    received = self._write_response(
                        response,
                        temporary,
                        mode="wb",
                        prior_bytes=0,
                        expected_total=total,
                        state_key=state_key,
                        on_progress=on_progress,
                    )

            self._verify_checksum(temporary, expected_digest)
            self._validate_content(temporary, normalized_path, course_id)
        except DownloadError as exc:
            self._mark_failed(state_key)
            if isinstance(exc, _DownloadedContentError) and temporary.exists():
                temporary.unlink()
                self._set_downloaded_bytes(state_key, 0, reset_total=True)
            raise
        except Exception as exc:
            self._mark_failed(state_key)
            raise DownloadError(f"download interrupted: {exc}") from exc

        temporary.replace(destination)
        from app.services.lessons import clear_lesson_cache

        clear_lesson_cache()
        self._connection.execute(
            """
            UPDATE content_downloads SET status='superseded'
            WHERE course_id=? AND relative_path=? AND sha256!=? AND status='ready'
            """,
            state_key,
        )
        self._connection.execute(
            """
            UPDATE content_downloads
            SET status='ready', downloaded_bytes=?, total_bytes=?, path=?
            WHERE course_id=? AND relative_path=? AND sha256=?
            """,
            (received, total or received, str(destination), *state_key),
        )
        self._connection.commit()
        return DownloadState(
            course_id,
            normalized_path,
            expected_digest,
            "ready",
            received,
            total or received,
            str(destination),
        )

    @timed_async("content.download_async")
    async def download_file_async(
        self,
        course_id: str,
        relative_path: str,
        *,
        sha256: str | None = None,
        on_progress: Callable[[DownloadState], None] | None = None,
    ) -> DownloadState:
        normalized_path, destination = self._resolve_path(relative_path)
        if sha256 is None or not re.fullmatch(r"[a-fA-F0-9]{64}", sha256):
            raise DownloadError("a trusted SHA-256 checksum is required")
        expected_digest = sha256.lower()
        state_key = (course_id, normalized_path, expected_digest)
        semaphore = self._async_semaphore
        if semaphore is None:
            semaphore = asyncio.Semaphore(self._max_concurrent_downloads)
            self._async_semaphore = semaphore
        lock = self._async_locks.setdefault(state_key, asyncio.Lock())
        async with semaphore, lock:
            destination.parent.mkdir(parents=True, exist_ok=True)
            temporary = destination.with_name(f"{destination.name}.{expected_digest[:16]}.part")
            client = self._get_async_client()
            await self._prepare_download(state_key, temporary, destination)
            try:
                received, total = await self._download_async_content(
                    client,
                    state_key,
                    temporary,
                    on_progress,
                )
                await self._run_blocking_file_operation(
                    lambda: self._verify_checksum(temporary, expected_digest)
                )
                await self._run_blocking_file_operation(
                    lambda: self._validate_content(temporary, normalized_path, course_id)
                )
            except asyncio.CancelledError:
                self._mark_failed(state_key)
                raise
            except _DownloadedContentError:
                self._mark_failed(state_key)
                temporary.unlink(missing_ok=True)
                self._set_downloaded_bytes(state_key, 0, reset_total=True)
                raise
            except httpx.HTTPStatusError as exc:
                self._mark_failed(state_key)
                if self._retryable_status(exc.response.status_code):
                    return await self._retry_async_download(
                        client,
                        state_key,
                        temporary,
                        destination,
                        normalized_path,
                        course_id,
                        on_progress,
                        exc,
                    )
                raise DownloadError(
                    f"content server returned HTTP {exc.response.status_code}"
                ) from exc
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                self._mark_failed(state_key)
                return await self._retry_async_download(
                    client,
                    state_key,
                    temporary,
                    destination,
                    normalized_path,
                    course_id,
                    on_progress,
                    exc,
                )
            except DownloadError:
                self._mark_failed(state_key)
                raise
            except Exception as exc:
                self._mark_failed(state_key)
                raise DownloadError(f"download interrupted: {exc}") from exc

            return self._finish_download(
                state_key,
                temporary,
                destination,
                received,
                total,
            )

    def _get_async_client(self) -> httpx.AsyncClient:
        if self._async_client is None:
            self._async_client = httpx.AsyncClient(
                timeout=httpx.Timeout(30.0, connect=10.0),
                limits=httpx.Limits(
                    max_connections=self._max_concurrent_downloads,
                    max_keepalive_connections=self._max_concurrent_downloads,
                ),
            )
            self._owns_async_client = True
        return self._async_client

    @staticmethod
    async def _run_blocking_file_operation(
        operation: Callable[[], _OperationResult],
    ) -> _OperationResult:
        task = asyncio.create_task(asyncio.to_thread(operation))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.shield(task)
            raise

    async def _prepare_download(
        self,
        state_key: tuple[str, str, str],
        temporary: Path,
        destination: Path,
    ) -> None:
        row = self._connection.execute(
            """
            SELECT downloaded_bytes, total_bytes FROM content_downloads
            WHERE course_id=? AND relative_path=? AND sha256=?
            """,
            state_key,
        ).fetchone()
        downloaded = (
            temporary.stat().st_size
            if row is not None and temporary.exists() and temporary.stat().st_size == row[0]
            else 0
        )
        previous_total = row[1] if row is not None and downloaded else None
        self._connection.execute(
            """
            INSERT INTO content_downloads
                (course_id, relative_path, sha256, status, downloaded_bytes, total_bytes, path)
            VALUES (?, ?, ?, 'downloading', ?, ?, ?)
            ON CONFLICT(course_id, relative_path, sha256) DO UPDATE SET
                status='downloading',
                downloaded_bytes=excluded.downloaded_bytes,
                total_bytes=excluded.total_bytes,
                path=excluded.path
            """,
            (*state_key, downloaded, previous_total, str(destination)),
        )
        self._connection.commit()

    async def _download_async_content(
        self,
        client: httpx.AsyncClient,
        state_key: tuple[str, str, str],
        temporary: Path,
        on_progress: Callable[[DownloadState], None] | None,
    ) -> tuple[int, int | None]:
        row = self._connection.execute(
            """
            SELECT downloaded_bytes, total_bytes FROM content_downloads
            WHERE course_id=? AND relative_path=? AND sha256=?
            """,
            state_key,
        ).fetchone()
        downloaded = (
            temporary.stat().st_size
            if row is not None and temporary.exists() and temporary.stat().st_size == row[0]
            else 0
        )
        total_bytes = row[1] if row is not None and downloaded else None
        if downloaded and total_bytes == downloaded:
            return downloaded, total_bytes
        url = self._url(state_key[1])
        if downloaded:
            async with client.stream(
                "GET",
                url,
                headers={
                    "Range": f"bytes={downloaded}-",
                    "Accept-Encoding": "identity",
                },
            ) as r:
                if r.status_code >= 400:
                    r.raise_for_status()
                total = self._valid_content_range(r, downloaded)
                if total is not None:
                    received = await self._write_async_response(
                        r, temporary, "ab", downloaded, total, state_key, on_progress
                    )
                    return received, total

        if downloaded:
            temporary.unlink(missing_ok=True)
            self._set_downloaded_bytes(state_key, 0, reset_total=True)
        async with client.stream(
            "GET",
            url,
            headers={"Accept-Encoding": "identity"},
        ) as response:
            if response.status_code != 200:
                response.raise_for_status()
                raise DownloadError("server did not return a complete file")
            total = self._content_length(response)
            received = await self._write_async_response(
                response, temporary, "wb", 0, total, state_key, on_progress
            )
        return received, total

    async def _write_async_response(
        self,
        response: httpx.Response,
        temporary: Path,
        mode: str,
        prior_bytes: int,
        expected_total: int | None,
        state_key: tuple[str, str, str],
        on_progress: Callable[[DownloadState], None] | None,
    ) -> int:
        received = prior_bytes
        last_persisted = prior_bytes
        last_persisted_at = time.monotonic()
        try:
            with temporary.open(mode) as output:
                async for chunk in response.aiter_raw(chunk_size=1024 * 1024):
                    try:
                        await self._run_blocking_file_operation(
                            lambda chunk=chunk: output.write(chunk)
                        )
                    except asyncio.CancelledError:
                        received += len(chunk)
                        self._set_downloaded_bytes(state_key, received, expected_total)
                        raise
                    received += len(chunk)
                    now = time.monotonic()
                    if (
                        received - last_persisted >= _PROGRESS_BYTE_INTERVAL
                        or now - last_persisted_at >= _PROGRESS_TIME_INTERVAL
                    ):
                        self._set_downloaded_bytes(state_key, received, expected_total)
                        last_persisted = received
                        last_persisted_at = now
                        if on_progress is not None:
                            on_progress(
                                DownloadState(
                                    state_key[0],
                                    state_key[1],
                                    state_key[2],
                                    "downloading",
                                    received,
                                    expected_total,
                                    str(temporary),
                                )
                            )
        finally:
            self._set_downloaded_bytes(state_key, received, expected_total)
            if on_progress is not None and received != last_persisted:
                on_progress(
                    DownloadState(
                        state_key[0],
                        state_key[1],
                        state_key[2],
                        "downloading",
                        received,
                        expected_total,
                        str(temporary),
                    )
                )
        if expected_total is not None and received != expected_total:
            raise DownloadError("download size does not match the server response")
        return received

    async def _retry_async_download(
        self,
        client: httpx.AsyncClient,
        state_key: tuple[str, str, str],
        temporary: Path,
        destination: Path,
        relative_path: str,
        course_id: str,
        on_progress: Callable[[DownloadState], None] | None,
        error: Exception,
    ) -> DownloadState:
        current_error = error
        for attempt in range(1, self._retry_attempts):
            retry_after = (
                current_error.response.headers.get("Retry-After")
                if isinstance(current_error, httpx.HTTPStatusError)
                else None
            )
            try:
                delay = (
                    min(max(float(retry_after), 0.0), 5.0)
                    if retry_after
                    else 0.25 * 2 ** (attempt - 1)
                )
            except ValueError:
                delay = 0.25 * 2 ** (attempt - 1)
            await asyncio.sleep(min(delay, 5.0))
            try:
                received, total = await self._download_async_content(
                    client,
                    state_key,
                    temporary,
                    on_progress,
                )
                await self._run_blocking_file_operation(
                    lambda: self._verify_checksum(temporary, state_key[2])
                )
                await self._run_blocking_file_operation(
                    lambda: self._validate_content(temporary, relative_path, course_id)
                )
            except asyncio.CancelledError:
                self._mark_failed(state_key)
                raise
            except httpx.HTTPStatusError as exc:
                current_error = exc
                self._mark_failed(state_key)
                if not self._retryable_status(exc.response.status_code):
                    raise DownloadError(
                        f"content server returned HTTP {exc.response.status_code}"
                    ) from exc
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                current_error = exc
                self._mark_failed(state_key)
            except _DownloadedContentError:
                self._mark_failed(state_key)
                temporary.unlink(missing_ok=True)
                self._set_downloaded_bytes(state_key, 0, reset_total=True)
                raise
            except DownloadError:
                self._mark_failed(state_key)
                raise
            except Exception as exc:
                self._mark_failed(state_key)
                raise DownloadError(f"download interrupted: {exc}") from exc
            else:
                return self._finish_download(
                    state_key,
                    temporary,
                    destination,
                    received,
                    total,
                )
        raise DownloadError(f"download interrupted: {current_error}") from current_error

    @staticmethod
    def _retryable_status(status_code: int) -> bool:
        return status_code in {408, 429} or 500 <= status_code < 600

    def _finish_download(
        self,
        state_key: tuple[str, str, str],
        temporary: Path,
        destination: Path,
        received: int,
        total: int | None,
    ) -> DownloadState:
        temporary.replace(destination)
        from app.services.lessons import clear_lesson_cache

        clear_lesson_cache()
        self._connection.execute(
            """
            UPDATE content_downloads SET status='superseded'
            WHERE course_id=? AND relative_path=? AND sha256!=? AND status='ready'
            """,
            state_key,
        )
        self._connection.execute(
            """
            UPDATE content_downloads
            SET status='ready', downloaded_bytes=?, total_bytes=?, path=?
            WHERE course_id=? AND relative_path=? AND sha256=?
            """,
            (received, total or received, str(destination), *state_key),
        )
        self._connection.commit()
        return DownloadState(
            state_key[0],
            state_key[1],
            state_key[2],
            "ready",
            received,
            total or received,
            str(destination),
        )

    def _write_response(
        self,
        response: DownloadResponse,
        temporary: Path,
        *,
        mode: str,
        prior_bytes: int,
        expected_total: int | None,
        state_key: tuple[str, str, str],
        on_progress: Callable[[DownloadState], None] | None = None,
    ) -> int:
        received = prior_bytes
        last_persisted = prior_bytes
        last_persisted_at = time.monotonic()
        try:
            with temporary.open(mode) as output:
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
                    received += len(chunk)
                    now = time.monotonic()
                    if (
                        received - last_persisted >= _PROGRESS_BYTE_INTERVAL
                        or now - last_persisted_at >= _PROGRESS_TIME_INTERVAL
                    ):
                        self._set_downloaded_bytes(state_key, received, expected_total)
                        last_persisted = received
                        last_persisted_at = now
                        if on_progress is not None:
                            on_progress(
                                DownloadState(
                                    state_key[0],
                                    state_key[1],
                                    state_key[2],
                                    "downloading",
                                    received,
                                    expected_total,
                                    str(temporary),
                                )
                            )
        finally:
            self._set_downloaded_bytes(state_key, received, expected_total)
            if on_progress is not None and received != last_persisted:
                on_progress(
                    DownloadState(
                        state_key[0],
                        state_key[1],
                        state_key[2],
                        "downloading",
                        received,
                        expected_total,
                        str(temporary),
                    )
                )
        if expected_total is not None and received != expected_total:
            raise DownloadError("download size does not match the server response")
        return received

    def _valid_content_range(self, response: DownloadResponse, offset: int) -> int | None:
        if self._status_code(response) != 206:
            return None
        match = re.fullmatch(
            r"bytes\s+(\d+)-(\d+)/(\d+)",
            self._header(response, "Content-Range") or "",
            flags=re.IGNORECASE,
        )
        if match is None:
            return None
        start, end, total = (int(value) for value in match.groups())
        if start != offset or end < start or total <= end:
            return None
        try:
            content_length = self._content_length(response)
        except DownloadError:
            return None
        if content_length is not None and content_length != end - start + 1:
            return None
        return total

    @staticmethod
    def _status_code(response: DownloadResponse) -> int:
        status = getattr(response, "status", None)
        if status is None:
            status = getattr(response, "status_code", None)
        if status is None:
            getcode = getattr(response, "getcode", None)
            status = getcode() if getcode is not None else 200
        return int(status)

    @staticmethod
    def _header(response: DownloadResponse, name: str) -> str | None:
        headers = response.headers
        value = headers.get(name)
        if value is not None:
            return str(value)
        value = headers.get(name.lower())
        return str(value) if value is not None else None

    def _content_length(self, response: DownloadResponse) -> int | None:
        value = self._header(response, "Content-Length")
        if value is None:
            return None
        try:
            length = int(value)
        except ValueError as exc:
            raise DownloadError("server returned an invalid Content-Length") from exc
        if length < 0:
            raise DownloadError("server returned an invalid Content-Length")
        return length

    @staticmethod
    def _verify_checksum(path: Path, expected_digest: str) -> None:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest().lower() != expected_digest:
            raise _DownloadedContentError("download checksum mismatch")

    @staticmethod
    @timed("content.validate_download")
    def _validate_content(path: Path, relative_path: str, course_id: str) -> None:
        if Path(relative_path).suffix.lower() != ".json":
            return
        try:
            content = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise _DownloadedContentError("downloaded JSON is invalid") from exc
        if not isinstance(content, dict):
            raise _DownloadedContentError("downloaded content must be a JSON object")
        if "packs" not in Path(relative_path).parts:
            return
        required = {
            "schema_version",
            "id",
            "course_id",
            "title",
            "target_language",
            "explanation_language",
            "content_version",
            "demonstration",
            "generation",
            "review",
            "paragraph",
            "target_words",
            "exercises",
        }
        if (
            not required.issubset(content)
            or content["schema_version"] != "1.0"
            or content["course_id"] != course_id
            or any(
                not isinstance(content[field], str) or not content[field].strip()
                for field in (
                    "id",
                    "course_id",
                    "title",
                    "target_language",
                    "explanation_language",
                    "content_version",
                    "paragraph",
                )
            )
            or not isinstance(content["demonstration"], bool)
            or not isinstance(content["generation"], dict)
            or content["generation"].get("method") not in {"human", "llm", "hybrid"}
            or not isinstance(content["review"], dict)
            or content["review"].get("status")
            not in {"draft", "machine_validated", "human_reviewed", "published", "demonstration"}
            or not isinstance(content["target_words"], list)
            or not 5 <= len(content["target_words"]) <= 10
            or not isinstance(content["exercises"], list)
            or not 5 <= len(content["exercises"]) <= 10
        ):
            raise _DownloadedContentError("downloaded lesson pack is invalid")
        target_ids = set()
        for target_word in content["target_words"]:
            if (
                not isinstance(target_word, dict)
                or not isinstance(target_word.get("vocabulary_id"), str)
                or not target_word["vocabulary_id"].strip()
                or not isinstance(target_word.get("surface_form"), str)
                or not target_word["surface_form"].strip()
            ):
                raise _DownloadedContentError("downloaded lesson pack is invalid")
            target_ids.add(target_word["vocabulary_id"])
        exercise_ids = set()
        for exercise in content["exercises"]:
            if (
                not isinstance(exercise, dict)
                or not isinstance(exercise.get("id"), str)
                or not exercise["id"].strip()
                or exercise["id"] in exercise_ids
                or not isinstance(exercise.get("vocabulary_id"), str)
                or exercise["vocabulary_id"] not in target_ids
                or not isinstance(exercise.get("answers"), list)
                or not exercise["answers"]
                or any(
                    not isinstance(answer, str) or not answer.strip()
                    for answer in exercise["answers"]
                )
                or not isinstance(exercise.get("prompt"), str)
                or "{{blank}}" not in exercise["prompt"]
                or not isinstance(exercise.get("explanation"), str)
                or not exercise["explanation"].strip()
            ):
                raise _DownloadedContentError("downloaded lesson pack is invalid")
            exercise_ids.add(exercise["id"])

    def _set_downloaded_bytes(
        self,
        state_key: tuple[str, str, str],
        received: int,
        total_bytes: int | None = None,
        *,
        reset_total: bool = False,
    ) -> None:
        self._connection.execute(
            """
            UPDATE content_downloads
            SET downloaded_bytes=?,
                total_bytes=CASE WHEN ? THEN NULL ELSE COALESCE(?, total_bytes) END
            WHERE course_id=? AND relative_path=? AND sha256=?
            """,
            (received, int(reset_total), total_bytes, *state_key),
        )
        self._connection.commit()

    def _mark_failed(self, state_key: tuple[str, str, str]) -> None:
        self._connection.execute(
            """
            UPDATE content_downloads SET status='failed'
            WHERE course_id=? AND relative_path=? AND sha256=?
            """,
            state_key,
        )
        self._connection.commit()

    def get_state(self, course_id: str, relative_path: str, sha256: str) -> DownloadState:
        normalized_path, _ = self._resolve_path(relative_path)
        digest = sha256.lower()
        row = self._connection.execute(
            """
            SELECT status, downloaded_bytes, total_bytes, path
            FROM content_downloads
            WHERE course_id=? AND relative_path=? AND sha256=?
            """,
            (course_id, normalized_path, digest),
        ).fetchone()
        if row is None:
            return DownloadState(
                course_id, normalized_path, digest, "not_downloaded", 0, None, None
            )
        return DownloadState(course_id, normalized_path, digest, row[0], row[1], row[2], row[3])

    def storage_bytes(self) -> int:
        return sum(
            path.stat().st_size for path in self.content_directory.rglob("*") if path.is_file()
        )
