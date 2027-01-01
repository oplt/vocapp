from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LearningProgress:
    word_id: str
    repetitions: int = 0
    interval_days: int = 1
