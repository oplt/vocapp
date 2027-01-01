from app.storage.database import connect
from app.storage.repositories import load_progress, save_progress


def test_progress_persists_across_connections(tmp_path) -> None:
    path = tmp_path / "app.db"
    first = connect(path)
    save_progress(first, "hello", repetitions=3, interval_days=7)
    first.close()

    second = connect(path)
    assert load_progress(second, "hello") == {
        "word_id": "hello",
        "repetitions": 3,
        "interval_days": 7,
    }
    second.close()
