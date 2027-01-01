from __future__ import annotations

import asyncio
import hashlib

import httpx
import pytest

from app.services.content_download import ContentDownloadManager, DownloadState


class DownloadStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"downloaded"


class DelayedRawResponse:
    def aiter_raw(self, *, chunk_size: int):
        async def chunks():
            yield b"complete-file"
            await asyncio.Event().wait()

        return chunks()


def test_async_download_retries_and_limits_concurrency(tmp_path) -> None:
    async def run() -> None:
        active_requests = 0
        maximum_active_requests = 0
        retry_requests = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal active_requests, maximum_active_requests, retry_requests
            assert request.headers["Accept-Encoding"] == "identity"
            if request.url.path.endswith("/retry.bin"):
                retry_requests += 1
                if retry_requests == 1:
                    return httpx.Response(503, headers={"Retry-After": "0"})
            active_requests += 1
            maximum_active_requests = max(maximum_active_requests, active_requests)
            await asyncio.sleep(0.02)
            active_requests -= 1
            return httpx.Response(
                200,
                headers={"Content-Length": str(len(b"downloaded"))},
                stream=DownloadStream(),
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        manager = ContentDownloadManager(
            tmp_path / "download.db",
            tmp_path / "content",
            async_client=client,
            max_concurrent_downloads=2,
            base_url="https://example.test",
        )
        try:
            checksum = hashlib.sha256(b"downloaded").hexdigest()
            progress: list[DownloadState] = []
            retried = await manager.download_file_async(
                "course",
                "retry.bin",
                sha256=checksum,
                on_progress=progress.append,
            )
            assert retried.status == "ready"
            assert retry_requests == 2
            assert progress[-1].downloaded_bytes == len(b"downloaded")

            results = await asyncio.gather(
                *(
                    manager.download_file_async(
                        "course",
                        f"file-{index}.bin",
                        sha256=checksum,
                    )
                    for index in range(4)
                )
            )
            assert all(result.status == "ready" for result in results)
            assert maximum_active_requests <= 2
        finally:
            manager.close()
            await client.aclose()

    asyncio.run(run())


def test_async_cancelled_complete_transfer_is_verified_without_redownloading(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr("app.services.content_download._PROGRESS_BYTE_INTERVAL", 1)

    async def run() -> None:
        write_persisted = asyncio.Event()
        request_count = 0

        async def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal request_count
            request_count += 1
            return httpx.Response(200, content=b"complete-file")

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        manager = ContentDownloadManager(
            tmp_path / "download.db",
            tmp_path / "content",
            async_client=client,
            base_url="https://example.test",
        )
        digest = hashlib.sha256(b"complete-file").hexdigest()
        state_key = ("course", "complete.bin", digest)
        temporary = (tmp_path / "content/complete.bin").with_name(
            f"complete.bin.{digest[:16]}.part"
        )
        await manager._prepare_download(state_key, temporary, tmp_path / "content/complete.bin")

        def on_progress(state: DownloadState) -> None:
            if state.downloaded_bytes == len(b"complete-file"):
                write_persisted.set()

        task = asyncio.create_task(
            manager._write_async_response(
                DelayedRawResponse(),
                temporary,
                "wb",
                0,
                len(b"complete-file"),
                state_key,
                on_progress,
            )
        )
        try:
            await write_persisted.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            manager._mark_failed(state_key)
            interrupted = manager.get_state("course", "complete.bin", digest)
            assert interrupted.status == "failed"
            assert interrupted.downloaded_bytes == interrupted.total_bytes == len(b"complete-file")

            ready = await manager.download_file_async("course", "complete.bin", sha256=digest)
            assert ready.status == "ready"
            assert request_count == 0
            assert (tmp_path / "content/complete.bin").read_bytes() == b"complete-file"
        finally:
            manager.close()
            await client.aclose()

    asyncio.run(run())


def test_async_download_cancellation_preserves_failed_state(tmp_path) -> None:
    async def run() -> None:
        started = asyncio.Event()

        async def handler(_request: httpx.Request) -> httpx.Response:
            started.set()
            await asyncio.Event().wait()
            return httpx.Response(200, content=b"unreachable")

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        manager = ContentDownloadManager(
            tmp_path / "download.db",
            tmp_path / "content",
            async_client=client,
            base_url="https://example.test",
        )
        digest = hashlib.sha256(b"unreachable").hexdigest()
        task = asyncio.create_task(
            manager.download_file_async("course", "cancelled.bin", sha256=digest)
        )
        try:
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert manager.get_state("course", "cancelled.bin", digest).status == "failed"
        finally:
            manager.close()
            await client.aclose()

    asyncio.run(run())
