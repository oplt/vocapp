from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True, slots=True)
class ScheduleState:
    interval_days: int = 0
    repetitions: int = 0
    ease: float = 2.5


def schedule_review(
    state: ScheduleState, rating: int, *, reviewed_at: datetime
) -> tuple[ScheduleState, datetime]:
    """Apply an Again/Hard/Good/Easy rating and return its deterministic due time.

    Grades follow the conventional 0-5 scale: Again is 0-2, Hard is 3,
    Good is 4, and Easy is 5.
    """
    if rating not in range(6):
        raise ValueError("review rating must be between 0 and 5")

    ease = max(1.3, state.ease)
    if rating <= 2:
        interval = 1
        repetitions = 0
        ease = max(1.3, ease - 0.2)
    elif rating == 3:
        interval = max(1, round(max(state.interval_days, 1) * 1.2))
        repetitions = state.repetitions
        ease = max(1.3, ease - 0.15)
    elif rating == 4:
        repetitions = state.repetitions + 1
        interval = (
            1 if repetitions == 1 else 6 if repetitions == 2 else round(state.interval_days * ease)
        )
    else:
        repetitions = state.repetitions + 1
        interval = (
            4 if repetitions == 1 else max(1, round(max(state.interval_days, 1) * ease * 1.3))
        )
        ease += 0.15

    next_state = ScheduleState(
        interval_days=max(1, interval),
        repetitions=repetitions,
        ease=ease,
    )
    return next_state, reviewed_at + timedelta(days=next_state.interval_days)
