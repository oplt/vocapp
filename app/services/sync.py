from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ReviewEvent:
    event_id: str
    course_id: str
    word_id: str
    rating: int
    occurred_at: datetime
    device_id: str
    received_at: datetime
    payload: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class ReviewState:
    course_id: str
    word_id: str
    review_count: int
    correct_count: int
    last_rating: int
    last_reviewed_at: datetime


class EventStore(Protocol):
    def list_events(self) -> list[ReviewEvent]: ...

    def add_event(self, event: ReviewEvent) -> bool: ...


def deduplicate_events(events: Iterable[ReviewEvent]) -> list[ReviewEvent]:
    unique: dict[str, ReviewEvent] = {}
    for event in events:
        unique.setdefault(event.event_id, event)
    return list(unique.values())


def event_sort_key(event: ReviewEvent) -> tuple[datetime, datetime, str]:
    return (event.occurred_at, event.received_at, event.event_id)


def recompute_review_state(
    events: Iterable[ReviewEvent],
) -> dict[tuple[str, str], ReviewState]:
    ordered = sorted(deduplicate_events(events), key=event_sort_key)
    state: dict[tuple[str, str], ReviewState] = {}
    for event in ordered:
        identity = (event.course_id, event.word_id)
        current = state.get(identity)
        if current is None:
            state[identity] = ReviewState(
                event.course_id,
                event.word_id,
                1,
                int(event.rating >= 3),
                event.rating,
                event.occurred_at,
            )
        else:
            state[identity] = ReviewState(
                event.course_id,
                event.word_id,
                current.review_count + 1,
                current.correct_count + int(event.rating >= 3),
                event.rating,
                event.occurred_at,
            )
    return state


class LocalFirstSync:
    def __init__(self, store: EventStore) -> None:
        self.store = store

    def record(self, event: ReviewEvent) -> bool:
        return self.store.add_event(event)

    def merge_download(self, events: Iterable[ReviewEvent]) -> int:
        return sum(1 for event in events if self.store.add_event(event))

    def state(self) -> dict[tuple[str, str], ReviewState]:
        return recompute_review_state(self.store.list_events())
