from __future__ import annotations

import unicodedata


def normalize_answer(value: str) -> str:
    return unicodedata.normalize("NFC", value).strip().casefold()


def answer_matches(answer: str, accepted: str) -> bool:
    return normalize_answer(answer) == normalize_answer(accepted)


def any_answer_matches(answer: str, accepted_answers: list[str]) -> bool:
    return any(answer_matches(answer, accepted) for accepted in accepted_answers)
