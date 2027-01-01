from datetime import date

from app.domain.scheduler import ScheduleState, schedule_review


def test_scheduler_again_and_correct_schedule() -> None:
    state = ScheduleState()
    state, due = schedule_review(state, False, today=date(2027, 1, 1))
    assert state.repetitions == 0
    assert state.interval_days == 1
    assert due.isoformat() == "2027-01-02"

    state, due = schedule_review(state, True, today=due)
    assert state.repetitions == 1
    assert due.isoformat() == "2027-01-03"
