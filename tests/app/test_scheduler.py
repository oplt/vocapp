from datetime import UTC, datetime, timedelta

from app.domain.scheduler import ScheduleState, schedule_review


def test_scheduler_maps_four_ratings_to_due_intervals() -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)
    state = ScheduleState()
    state, due = schedule_review(state, 0, reviewed_at=now)
    assert state.repetitions == 0
    assert state.interval_days == 1
    assert due == now + timedelta(days=1)

    state, due = schedule_review(ScheduleState(), 4, reviewed_at=now)
    assert state.repetitions == 1
    assert state.interval_days == 1
    assert due == now + timedelta(days=1)

    state, due = schedule_review(ScheduleState(), 5, reviewed_at=now)
    assert state.repetitions == 1
    assert state.interval_days == 4
    assert due == now + timedelta(days=4)


def test_scheduler_rejects_invalid_rating() -> None:
    try:
        schedule_review(ScheduleState(), 6, reviewed_at=datetime.now(UTC))
    except ValueError as exc:
        assert "between 0 and 5" in str(exc)
    else:
        raise AssertionError("out-of-range rating was accepted")
