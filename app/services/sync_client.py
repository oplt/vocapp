from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from itertools import islice
from typing import Any
from urllib.parse import urljoin

import httpx

from app.services.performance import timed_async
from app.services.sync import ReviewEvent

_UPLOAD_BATCH_SIZE = 200
_MAX_RETRY_DELAY_SECONDS = 5.0


class SyncClientError(RuntimeError):
    pass


class SyncAuthenticationRequired(SyncClientError):
    pass


@dataclass(frozen=True, slots=True)
class SyncPage:
    events: tuple[dict[str, Any], ...]
    next_cursor: int
    has_more: bool


class AsyncSyncClient:
    def __init__(
        self,
        base_url: str,
        token_provider: Callable[[], Awaitable[str | None]],
        *,
        client: httpx.AsyncClient | None = None,
        retry_attempts: int = 3,
    ) -> None:
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("sync base_url must use HTTP or HTTPS")
        if retry_attempts < 1:
            raise ValueError("retry_attempts must be positive")
        self.base_url = base_url.rstrip("/") + "/"
        self.token_provider = token_provider
        self.retry_attempts = retry_attempts
        self._client = client
        self._owns_client = False
        self._request_semaphore: asyncio.Semaphore | None = None

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
            self._owns_client = False

    @timed_async("sync.upload_events")
    async def upload_events(self, events: Iterable[ReviewEvent]) -> dict[str, list[str]]:
        iterator = iter(events)
        accepted: list[str] = []
        duplicates: list[str] = []
        while batch := list(islice(iterator, _UPLOAD_BATCH_SIZE)):
            payload = {
                "events": [
                    {
                        "event_id": event.event_id,
                        "course_id": event.course_id,
                        "word_id": event.word_id,
                        "rating": event.rating,
                        "occurred_at": event.occurred_at.isoformat(),
                        "device_id": event.device_id,
                        "payload": event.payload,
                    }
                    for event in batch
                ]
            }
            response = await self._request("POST", "sync/events", json=payload)
            body = self._json_object(response)
            batch_ids = {event.event_id for event in batch}
            accepted_batch = body.get("accepted")
            duplicate_batch = body.get("duplicates")
            if (
                not isinstance(accepted_batch, list)
                or not isinstance(duplicate_batch, list)
                or any(not isinstance(value, str) for value in [*accepted_batch, *duplicate_batch])
                or not set(accepted_batch).issubset(batch_ids)
                or not set(duplicate_batch).issubset(batch_ids)
            ):
                raise SyncClientError("sync server returned an invalid upload response")
            accepted.extend(accepted_batch)
            duplicates.extend(duplicate_batch)
        return {"accepted": accepted, "duplicates": duplicates}

    @timed_async("sync.download_page")
    async def download_page(self, *, cursor: int = 0, limit: int = 100) -> SyncPage:
        if cursor < 0 or not 1 <= limit <= 1000:
            raise ValueError(
                "sync cursor must be non-negative and limit must be between 1 and 1000"
            )
        response = await self._request(
            "GET",
            "sync/events",
            params={"cursor": cursor, "limit": limit},
        )
        body = self._json_object(response)
        events = body.get("events")
        next_cursor = body.get("next_cursor")
        has_more = body.get("has_more")
        if (
            not isinstance(events, list)
            or any(not isinstance(event, dict) for event in events)
            or isinstance(next_cursor, bool)
            or not isinstance(next_cursor, int)
            or next_cursor < cursor
            or not isinstance(has_more, bool)
            or (has_more and next_cursor == cursor)
        ):
            raise SyncClientError("sync server returned an invalid download page")
        return SyncPage(tuple(events), next_cursor, has_more)

    async def iter_download_pages(
        self,
        *,
        cursor: int = 0,
        limit: int = 100,
    ) -> AsyncIterator[SyncPage]:
        while True:
            page = await self.download_page(cursor=cursor, limit=limit)
            cursor = page.next_cursor
            yield page
            if not page.has_more:
                return

    async def _request(
        self,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> httpx.Response:
        semaphore = self._request_semaphore
        if semaphore is None:
            semaphore = asyncio.Semaphore(2)
            self._request_semaphore = semaphore
        async with semaphore:
            return await self._request_with_retry(method, path, **kwargs)

    async def _request_with_retry(
        self,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> httpx.Response:
        token = await self.token_provider()
        if token is None or not token.strip():
            raise SyncAuthenticationRequired("sign in before synchronizing review progress")
        headers = dict(kwargs.pop("headers", {}))
        headers["Authorization"] = f"Bearer {token}"
        client = self._get_client()
        url = urljoin(self.base_url, path)

        for attempt in range(self.retry_attempts):
            try:
                response = await client.request(method, url, headers=headers, **kwargs)
                if self._retryable_status(response.status_code):
                    if attempt + 1 < self.retry_attempts:
                        await asyncio.sleep(self._retry_delay(response, attempt))
                        continue
                response.raise_for_status()
                return response
            except httpx.TimeoutException, httpx.NetworkError:
                if attempt + 1 >= self.retry_attempts:
                    raise
                await asyncio.sleep(min(0.25 * 2**attempt, _MAX_RETRY_DELAY_SECONDS))
            except httpx.HTTPStatusError as exc:
                raise SyncClientError(
                    f"sync server returned HTTP {exc.response.status_code}"
                ) from exc
        raise SyncClientError("sync request retries were exhausted")

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(30.0, connect=10.0),
                limits=httpx.Limits(max_connections=2, max_keepalive_connections=2),
            )
            self._owns_client = True
        return self._client

    @staticmethod
    def _retryable_status(status_code: int) -> bool:
        return status_code in {408, 429} or 500 <= status_code < 600

    @staticmethod
    def _retry_delay(response: httpx.Response, attempt: int) -> float:
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                return min(max(float(retry_after), 0.0), _MAX_RETRY_DELAY_SECONDS)
            except ValueError:
                try:
                    retry_at = parsedate_to_datetime(retry_after)
                except TypeError, ValueError, OverflowError:
                    pass
                else:
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=UTC)
                    return min(
                        max((retry_at - datetime.now(UTC)).total_seconds(), 0.0),
                        _MAX_RETRY_DELAY_SECONDS,
                    )
        return min(0.25 * 2**attempt, _MAX_RETRY_DELAY_SECONDS)

    @staticmethod
    def _json_object(response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError as exc:
            raise SyncClientError("sync server returned invalid JSON") from exc
        if not isinstance(body, dict):
            raise SyncClientError("sync server returned an invalid response")
        return body
