from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from functools import wraps
from time import perf_counter
from typing import ParamSpec, TypeVar

P = ParamSpec("P")
R = TypeVar("R")
logger = logging.getLogger("vocab_app.performance")


def configure_performance_logging() -> None:
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO)
    logger.setLevel(logging.INFO)


def timed(operation: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorate(function: Callable[P, R]) -> Callable[P, R]:
        @wraps(function)
        def measured(*args: P.args, **kwargs: P.kwargs) -> R:
            started = perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                logger.info(
                    json.dumps(
                        {
                            "event": "performance",
                            "operation": operation,
                            "duration_ms": round((perf_counter() - started) * 1000, 2),
                        }
                    )
                )

        return measured

    return decorate


def timed_async(
    operation: str,
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    def decorate(function: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @wraps(function)
        async def measured(*args: P.args, **kwargs: P.kwargs) -> R:
            started = perf_counter()
            try:
                return await function(*args, **kwargs)
            finally:
                logger.info(
                    json.dumps(
                        {
                            "event": "performance",
                            "operation": operation,
                            "duration_ms": round((perf_counter() - started) * 1000, 2),
                        }
                    )
                )

        return measured

    return decorate


def record_performance(operation: str, **measurements: int | float | str) -> None:
    logger.info(
        json.dumps(
            {
                "event": "performance",
                "operation": operation,
                **measurements,
            }
        )
    )
