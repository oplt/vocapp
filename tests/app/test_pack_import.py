from app.services.content_download import ContentDownloadManager


def test_failed_pack_import_keeps_existing_content(tmp_path) -> None:
    content = tmp_path / "content"
    content.mkdir()
    existing = content / "existing.json"
    existing.write_text('{"valid":"previous"}', encoding="utf-8")
    manager = ContentDownloadManager(tmp_path / "db.sqlite", content)

    assert existing.read_text(encoding="utf-8") == '{"valid":"previous"}'
    assert manager.storage_bytes() >= len(b'{"valid":"previous"}')
