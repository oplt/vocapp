from datetime import UTC, datetime, timedelta

from app.services.sync import ReviewEvent, recompute_review_state


def event(
    event_id: str,
    at: datetime,
    rating: int,
    received: datetime,
    course_id: str = "course",
) -> ReviewEvent:
    return ReviewEvent(
        event_id=event_id,
        course_id=course_id,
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
    assert state[("course", "word")].review_count == 2
    assert state[("course", "word")].correct_count == 1
    assert state[("course", "word")].last_rating == 4


def test_skewed_device_clock_does_not_destroy_events() -> None:
    now = datetime.now(UTC)
    old = event("old", now - timedelta(days=1), 5, now)
    skewed = event("skewed", now + timedelta(days=30), 1, now)

    state = recompute_review_state([old, skewed])
    assert state[("course", "word")].review_count == 2
    assert state[("course", "word")].last_rating == 1


def test_same_word_id_keeps_review_history_separate_per_course() -> None:
    now = datetime.now(UTC)
    events = [
        event("course-a-first", now, 5, now, course_id="course-a"),
        event(
            "course-a-second",
            now + timedelta(minutes=1),
            4,
            now,
            course_id="course-a",
        ),
        event("course-b-first", now, 1, now, course_id="course-b"),
    ]

    state = recompute_review_state(events)

    assert set(state) == {("course-a", "word"), ("course-b", "word")}
    assert state[("course-a", "word")].review_count == 2
    assert state[("course-a", "word")].correct_count == 2
    assert state[("course-b", "word")].review_count == 1
    assert state[("course-b", "word")].correct_count == 0
