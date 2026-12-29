"""Unit tests for bounded retry validation and exponential backoff jitter."""

import math

import pytest

from pacetrellis.resilience import retry_with_backoff, validate_retry_config


@pytest.mark.parametrize(
    "attempts,base,maximum",
    [
        (0, 0.1, 1.0),
        (-1, 0.1, 1.0),
        (2, -0.1, 1.0),
        (2, 2.0, 1.0),
        (2, math.nan, 1.0),
        (2, 0.1, math.nan),
        (2, math.inf, math.inf),
        (2, 0.1, math.inf),
    ],
)
def test_validate_retry_config_rejects_invalid_values(attempts, base, maximum):
    with pytest.raises(ValueError):
        validate_retry_config(attempts, base, maximum)


def test_retry_with_backoff_uses_capped_jitter_and_stops_on_non_retryable():
    sleeps: list[float] = []
    calls = 0

    def flaky() -> str:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise TimeoutError("transient")
        return "ok"

    result = retry_with_backoff(
        flaky,
        attempts=4,
        base_seconds=1.0,
        max_seconds=1.5,
        retryable=(TimeoutError,),
        sleep=sleeps.append,
        random_value=lambda: 0.5,
    )
    assert result == "ok"
    assert calls == 3
    assert sleeps == [0.5, 0.75]

    with pytest.raises(ValueError, match="fatal"):
        retry_with_backoff(
            lambda: (_ for _ in ()).throw(ValueError("fatal")),
            attempts=3,
            base_seconds=0.5,
            max_seconds=2.0,
            retryable=(TimeoutError,),
            sleep=sleeps.append,
        )
