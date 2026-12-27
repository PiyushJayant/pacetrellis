"""Bounded retry helpers for transient cloud dependency failures."""

from __future__ import annotations

import math
import random
import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


def validate_retry_config(attempts: int, base_seconds: float, max_seconds: float) -> None:
    """Validate bounded retry attempt count and finite non-negative backoff delays."""
    if attempts < 1:
        raise ValueError("attempts must be positive")
    if (
        not math.isfinite(base_seconds)
        or not math.isfinite(max_seconds)
        or base_seconds < 0
        or max_seconds < base_seconds
    ):
        raise ValueError("retry delay configuration is invalid")


def retry_with_backoff(
    operation: Callable[[], T],
    *,
    attempts: int,
    base_seconds: float,
    max_seconds: float,
    retryable: tuple[type[BaseException], ...],
    sleep: Callable[[float], None] = time.sleep,
    random_value: Callable[[], float] = random.random,
) -> T:
    """Execute an operation with capped exponential backoff and full jitter."""

    validate_retry_config(attempts, base_seconds, max_seconds)
    for attempt in range(attempts):
        try:
            return operation()
        except retryable:
            if attempt == attempts - 1:
                raise
            cap = min(max_seconds, base_seconds * (2**attempt))
            sleep(cap * random_value())
    raise AssertionError("retry loop did not return or raise")
