from __future__ import annotations

import hashlib
import io
import json
import sqlite3

import pytest

from app.services.content_download import ContentDownloadManager, DownloadError


def lesson_pack_bytes(pack_id: str = "course-pack", course_id: str = "course") -> bytes:
    target_words = [
        {"vocabulary_id": f"word-{index}", "surface_form": f"word {index}"} for index in range(5)
    ]
    return json.dumps(
        {
            "schema_version": "1.0",
            "id": pack_id,
            "course_id": course_id,
            "title": "A lesson",
            "target_language": "nl",
            "explanation_language": "en",
            "content_version": "1.0.0",
            "demonstration": False,
            "generation": {"method": "human"},
            "review": {"status": "published"},
            "paragraph": "A short reading.",
            "target_words": target_words,
            "exercises": [
                {
                    "id": f"exercise-{index}",
                    "vocabulary_id": f"word-{index}",
                    "prompt": f"Fill blank {index} {{{{blank}}}}.",
                    "answers": [f"answer {index}"],
                    "explanation": f"Explanation {index}.",
                }
                for index in range(5)
            ],
        }
    ).encode()


class Response(io.BytesIO):
    def __init__(
        self,
        data: bytes,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(data)
        self.status = status
        self.headers = headers or {"Content-Length": str(len(data))}


class InterruptedResponse(Response):
    def __init__(self, data: bytes, *, cut_after: int) -> None:
        super().__init__(data)
        self.cut_after = cut_after

    def read(self, size: int = -1) -> bytes:
        remaining = self.cut_after - self.tell()
        if remaining <= 0:
            raise OSError("connection interrupted")
        return super().read(min(size, remaining))


class Downloader:
    def __init__(self, *responses: Response) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.opened: list[Response] = []

    def open(self, url: str, headers: dict[str, str]) -> Response:
        self.calls.append((url, headers))
        response = self.responses.pop(0)
        self.opened.append(response)
        return response


def manager_for(tmp_path, downloader: Downloader) -> ContentDownloadManager:
    return ContentDownloadManager(
        tmp_path / "downloads.db",
        tmp_path / "content",
        downloader=downloader,
        base_url="https://example.test",
    )


def checksum(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_atomic_checksum_download_validates_pack(tmp_path) -> None:
    data = lesson_pack_bytes()
    downloader = Downloader(Response(data))
    manager = manager_for(tmp_path, downloader)

    state = manager.download_file("course", "packs/course-pack.json", sha256=checksum(data))

    assert state.status == "ready"
    assert (tmp_path / "content/packs/course-pack.json").read_bytes() == data
    assert manager.storage_bytes() == len(data)
    assert manager.get_state("course", "packs/course-pack.json", checksum(data)) == state
    assert downloader.opened[0].closed
    manager.close()


def test_checksum_failure_preserves_existing_content(tmp_path) -> None:
    destination = tmp_path / "content/packs/course-pack.json"
    destination.parent.mkdir(parents=True)
    destination.write_bytes(b"previous installed version")
    manager = manager_for(tmp_path, Downloader(Response(lesson_pack_bytes())))

    with pytest.raises(DownloadError, match="checksum"):
        manager.download_file("course", "packs/course-pack.json", sha256="0" * 64)

    assert destination.read_bytes() == b"previous installed version"
    manager.close()


def test_interrupted_download_resumes_with_matching_content_range(tmp_path) -> None:
    data = lesson_pack_bytes()
    offset = 17
    resumed_response = Response(
        data[offset:],
        status=206,
        headers={
            "Content-Length": str(len(data) - offset),
            "Content-Range": f"bytes {offset}-{len(data) - 1}/{len(data)}",
        },
    )
    downloader = Downloader(InterruptedResponse(data, cut_after=offset), resumed_response)
    manager = manager_for(tmp_path, downloader)
    digest = checksum(data)

    with pytest.raises(DownloadError, match="interrupted"):
        manager.download_file("course", "packs/course-pack.json", sha256=digest)
    failed = manager.get_state("course", "packs/course-pack.json", digest)
    assert failed.status == "failed"
    assert failed.downloaded_bytes == offset
    assert downloader.opened[0].closed

    state = manager.download_file("course", "packs/course-pack.json", sha256=digest)

    assert downloader.calls[1][1] == {"Range": f"bytes={offset}-"}
    assert state.status == "ready"
    assert (tmp_path / "content/packs/course-pack.json").read_bytes() == data
    assert resumed_response.closed
    manager.close()


@pytest.mark.parametrize("range_headers", [None, {"Content-Range": "bytes 0-4/100"}])
def test_unsupported_or_mismatched_resume_restarts_from_zero(tmp_path, range_headers) -> None:
    data = lesson_pack_bytes()
    offset = 12
    if range_headers is None:
        ranged_response = Response(data)
    else:
        ranged_response = Response(
            b"wrong",
            status=206,
            headers={"Content-Length": "5", **range_headers},
        )
    full_response = Response(data)
    downloader = Downloader(
        InterruptedResponse(data, cut_after=offset),
        ranged_response,
        full_response,
    )
    manager = manager_for(tmp_path, downloader)
    digest = checksum(data)

    with pytest.raises(DownloadError, match="interrupted"):
        manager.download_file("course", "packs/course-pack.json", sha256=digest)

    state = manager.download_file("course", "packs/course-pack.json", sha256=digest)

    assert downloader.calls[1][1] == {"Range": f"bytes={offset}-"}
    assert downloader.calls[2][1] == {}
    assert state.status == "ready"
    assert (tmp_path / "content/packs/course-pack.json").read_bytes() == data
    assert all(response.closed for response in downloader.opened)
    manager.close()


def test_download_state_is_scoped_to_course_and_file(tmp_path) -> None:
    first = lesson_pack_bytes("first-pack")
    second = lesson_pack_bytes("second-pack")
    manager = manager_for(tmp_path, Downloader(Response(first), Response(second)))

    first_state = manager.download_file("course", "packs/first.json", sha256=checksum(first))
    second_state = manager.download_file("course", "packs/second.json", sha256=checksum(second))

    assert first_state.relative_path != second_state.relative_path
    assert manager.get_state("course", "packs/first.json", checksum(first)) == first_state
    assert manager.get_state("course", "packs/second.json", checksum(second)) == second_state
    assert manager._connection.execute("SELECT COUNT(*) FROM content_downloads").fetchone()[0] == 2
    manager.close()


def test_download_progress_commits_are_throttled_by_bytes(tmp_path, monkeypatch) -> None:
    data = b"x" * (5 * 1024 * 1024)
    manager = manager_for(tmp_path, Downloader(Response(data)))
    updates: list[int] = []
    set_downloaded_bytes = manager._set_downloaded_bytes

    def record_update(
        state_key,
        received: int,
        total_bytes: int | None = None,
        *,
        reset_total=False,
    ) -> None:
        updates.append(received)
        set_downloaded_bytes(state_key, received, total_bytes, reset_total=reset_total)

    monkeypatch.setattr(manager, "_set_downloaded_bytes", record_update)
    state = manager.download_file("course", "large.bin", sha256=checksum(data))

    assert state.downloaded_bytes == len(data)
    assert updates == [4 * 1024 * 1024, len(data)]
    manager.close()


def test_new_file_version_supersedes_previous_ready_state(tmp_path) -> None:
    first = lesson_pack_bytes("course-pack")
    second = lesson_pack_bytes("course-pack") + b" "
    manager = manager_for(tmp_path, Downloader(Response(first), Response(second)))

    manager.download_file("course", "packs/course-pack.json", sha256=checksum(first))
    manager.download_file("course", "packs/course-pack.json", sha256=checksum(second))

    assert (
        manager.get_state("course", "packs/course-pack.json", checksum(first)).status
        == "superseded"
    )
    assert manager.get_state("course", "packs/course-pack.json", checksum(second)).status == "ready"
    assert (tmp_path / "content/packs/course-pack.json").read_bytes() == second
    manager.close()


@pytest.mark.parametrize("relative_path", ["../escape.json", "/tmp/escape.json", "C:\\escape.json"])
def test_rejects_absolute_and_traversing_paths(tmp_path, relative_path) -> None:
    manager = manager_for(tmp_path, Downloader())

    with pytest.raises(DownloadError, match="invalid content path"):
        manager.download_file("course", relative_path, sha256="0" * 64)

    manager.close()


def test_rejects_paths_that_escape_through_symlinks(tmp_path) -> None:
    manager = manager_for(tmp_path, Downloader())
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "content/link").symlink_to(outside, target_is_directory=True)

    with pytest.raises(DownloadError, match="escapes"):
        manager.download_file("course", "link/escape.json", sha256="0" * 64)

    manager.close()


def test_requires_checksum_and_rejects_invalid_lesson_json(tmp_path) -> None:
    manager = manager_for(tmp_path, Downloader(Response(b"{}")))

    with pytest.raises(DownloadError, match="trusted SHA-256"):
        manager.download_file("course", "packs/course-pack.json")
    with pytest.raises(DownloadError, match="lesson pack is invalid"):
        manager.download_file("course", "packs/course-pack.json", sha256=checksum(b"{}"))

    assert not (tmp_path / "content/packs/course-pack.json").exists()
    state = manager.get_state("course", "packs/course-pack.json", checksum(b"{}"))
    assert state.status == "failed"
    assert state.downloaded_bytes == 0
    manager.close()


def test_rejects_lesson_pack_for_another_course(tmp_path) -> None:
    data = lesson_pack_bytes(course_id="different-course")
    manager = manager_for(tmp_path, Downloader(Response(data)))

    with pytest.raises(DownloadError, match="lesson pack is invalid"):
        manager.download_file("course", "packs/course-pack.json", sha256=checksum(data))

    assert not (tmp_path / "content/packs/course-pack.json").exists()
    manager.close()


def test_invalid_full_response_length_is_reported(tmp_path) -> None:
    data = lesson_pack_bytes()
    response = Response(data, headers={"Content-Length": "not-a-number"})
    manager = manager_for(tmp_path, Downloader(response))

    with pytest.raises(DownloadError, match="invalid Content-Length"):
        manager.download_file("course", "packs/course-pack.json", sha256=checksum(data))

    assert response.closed
    assert not (tmp_path / "content/packs/course-pack.json").exists()
    manager.close()


def test_migrates_course_only_download_state_without_resuming_untrusted_partial(tmp_path) -> None:
    database_path = tmp_path / "downloads.db"
    legacy = sqlite3.connect(database_path)
    legacy.execute(
        """
        CREATE TABLE content_downloads (
            course_id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            downloaded_bytes INTEGER NOT NULL DEFAULT 0,
            total_bytes INTEGER,
            path TEXT
        )
        """
    )
    legacy.execute(
        "INSERT INTO content_downloads VALUES ('course', 'failed', 20, 100, '/old/path')"
    )
    legacy.commit()
    legacy.close()

    manager = ContentDownloadManager(database_path, tmp_path / "content", downloader=Downloader())

    assert (
        manager._connection.execute(
            "SELECT status FROM content_downloads_legacy WHERE course_id='course'"
        ).fetchone()[0]
        == "failed"
    )
    assert manager._connection.execute("SELECT COUNT(*) FROM content_downloads").fetchone()[0] == 0
    manager.close()
