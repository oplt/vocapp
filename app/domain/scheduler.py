from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta


@dataclass(frozen=True, slots=True)
class ScheduleState:
    interval_days: int = 1
    repetitions: int = 0
    ease: float = 2.5


def schedule_review(
    state: ScheduleState, correct: bool, *, today: date
) -> tuple[ScheduleState, date]:
    """Deterministic minimal spaced-repetition update for testable offline use."""
    if not correct:
        next_state = ScheduleState(interval_days=1, repetitions=0, ease=max(1.3, state.ease - 0.2))
    else:
        ease = max(1.3, state.ease + (0.1 if state.repetitions == 0 else 0.05))
        repetitions = state.repetitions + 1
        interval = (
            1 if repetitions == 1 else 6 if repetitions == 2 else round(state.interval_days * ease)
        )
        next_state = ScheduleState(max(1, interval), repetitions, ease)
    return next_state, today + timedelta(days=next_state.interval_days)
