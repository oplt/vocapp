from datetime import UTC, datetime, timedelta

from app.services.sync import ReviewEvent, recompute_review_state


def event(event_id: str, at: datetime, rating: int, received: datetime) -> ReviewEvent:
    return ReviewEvent(
        event_id=event_id,
        course_id="course",
        word_id="word",
        rating=rating,
        occurred_at=at,
        device_id="device",
        received_at=received,
    )


def test_duplicate_and_conflict_ordering_are_deterministic() -> None:
    now = datetime.now(UTC)
    first = event("a", now, 2, now)
    tied = event("b", now + timedelta(seconds=1), 4, now)
    duplicate = event("a", now, 2, now)

    state = recompute_review_state([tied, duplicate, first])
    assert state["word"].review_count == 2
    assert state["word"].correct_count == 1
    assert state["word"].last_rating == 4


def test_skewed_device_clock_does_not_destroy_events() -> None:
    now = datetime.now(UTC)
    old = event("old", now - timedelta(days=1), 5, now)
    skewed = event("skewed", now + timedelta(days=30), 1, now)

    state = recompute_review_state([old, skewed])
    assert state["word"].review_count == 2
    assert state["word"].last_rating == 1
