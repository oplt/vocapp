from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import httpx

from app.services.sync import ReviewEvent
from app.services.sync_client import AsyncSyncClient


def test_async_sync_client_batches_upload_and_streams_download_pages() -> None:
    async def run() -> None:
        upload_sizes: list[int] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers["Authorization"] == "Bearer access-token"
            if request.method == "POST":
                event_ids = [item["event_id"] for item in json.loads(request.read())["events"]]
                upload_sizes.append(len(event_ids))
                return httpx.Response(200, json={"accepted": event_ids, "duplicates": []})
            cursor = int(request.url.params["cursor"])
            if cursor == 0:
                return httpx.Response(
                    200,
                    json={
                        "events": [{"event_id": "remote-1"}],
                        "next_cursor": 1,
                        "has_more": True,
                    },
                )
            return httpx.Response(
                200,
                json={"events": [{"event_id": "remote-2"}], "next_cursor": 2, "has_more": False},
            )

        http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        client = AsyncSyncClient(
            "https://example.test/",
            lambda: asyncio.sleep(0, result="access-token"),
            client=http_client,
        )
        occurred_at = datetime(2027, 1, 1, tzinfo=UTC)
        events = [
            ReviewEvent(
                f"event-{index}",
                "course",
                f"word-{index}",
                4,
                occurred_at,
                "device",
                occurred_at,
                {"source": "review"},
            )
            for index in range(450)
        ]
        try:
            uploaded = await client.upload_events(events)
            pages = [page async for page in client.iter_download_pages(cursor=0, limit=100)]
        finally:
            await client.aclose()
            await http_client.aclose()

        assert upload_sizes == [200, 200, 50]
        assert len(uploaded["accepted"]) == 450
        assert [page.next_cursor for page in pages] == [1, 2]
        assert [page.events[0]["event_id"] for page in pages] == ["remote-1", "remote-2"]

    asyncio.run(run())


def test_async_sync_client_retries_rate_limits() -> None:
    async def run() -> None:
        attempts = 0

        async def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            return httpx.Response(
                200,
                json={"events": [], "next_cursor": 0, "has_more": False},
            )

        http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        client = AsyncSyncClient(
            "https://example.test",
            lambda: asyncio.sleep(0, result="token"),
            client=http_client,
        )
        try:
            page = await client.download_page()
        finally:
            await http_client.aclose()

        assert attempts == 2
        assert page.events == ()

    asyncio.run(run())
