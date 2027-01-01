from __future__ import annotations

import hashlib
import io

from app.services.content_download import ContentDownloadManager, DownloadError


class Response(io.BytesIO):
    headers = {"Content-Length": "11"}


class Downloader:
    def __init__(self) -> None:
        self.calls = []

    def open(self, url: str, headers: dict[str, str]) -> Response:
        self.calls.append((url, headers))
        return Response(b"hello world")


def test_atomic_checksum_download(tmp_path) -> None:
    downloader = Downloader()
    manager = ContentDownloadManager(
        tmp_path / "downloads.db",
        tmp_path / "content",
        downloader=downloader,
        base_url="https://example.test",
    )
    data = b"hello world"
    state = manager.download_file(
        "course",
        "packs/course.json",
        sha256=hashlib.sha256(data).hexdigest(),
    )
    assert state.status == "ready"
    assert (tmp_path / "content/packs/course.json").read_bytes() == data
    assert manager.storage_bytes() == len(data)


def test_checksum_failure_preserves_no_new_pack(tmp_path) -> None:
    manager = ContentDownloadManager(
        tmp_path / "downloads.db",
        tmp_path / "content",
        downloader=Downloader(),
    )
    try:
        manager.download_file("course", "packs/course.json", sha256="0" * 64)
    except DownloadError as exc:
        assert "checksum" in str(exc)
    else:
        raise AssertionError("corrupt download was accepted")
    assert not (tmp_path / "content/packs/course.json").exists()
