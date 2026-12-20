"""Retry classification, backoff and budgets."""

from __future__ import annotations

import pytest

from mcp_gateway_client.errors import ConfigurationError
from mcp_gateway_client.retry import RetryPolicy


def test_safe_methods_always_retry() -> None:
    policy = RetryPolicy()
    for method in ("GET", "HEAD", "OPTIONS", "TRACE", "get"):
        assert policy.method_retryable(method) is True


def test_writes_retry_only_when_marked_safe() -> None:
    policy = RetryPolicy()
    for method in ("POST", "PATCH", "PUT", "DELETE"):
        assert policy.method_retryable(method) is False
    assert policy.method_retryable("PUT", retry_safe=True) is True
    assert policy.method_retryable("DELETE", retry_safe=True) is True


def test_condition_retryable_is_transient_only() -> None:
    policy = RetryPolicy()
    assert policy.condition_retryable(transport_error=True) is True
    for status in (429, 502, 503, 504):
        assert policy.condition_retryable(status=status) is True
    for status in (400, 401, 403, 404, 409, 422, 500, 501, 505):
        assert policy.condition_retryable(status=status) is False


def test_backoff_is_full_jitter_bounded_by_the_cap() -> None:
    policy = RetryPolicy(base=1.0, cap=8.0)
    assert policy.backoff(1, rand=lambda: 0.0) == 0.0
    assert policy.backoff(1, rand=lambda: 1.0) == 1.0
    assert policy.backoff(2, rand=lambda: 1.0) == 2.0
    assert policy.backoff(10, rand=lambda: 1.0) == 8.0


def test_retry_after_is_clamped() -> None:
    policy = RetryPolicy(retry_after_cap=10.0)
    assert policy.retry_after_delay(None) is None
    assert policy.retry_after_delay(3.0) == 3.0
    assert policy.retry_after_delay(300.0) == 10.0
    assert policy.retry_after_delay(-1.0) == 0.0


def test_decide_stops_at_the_attempt_budget() -> None:
    policy = RetryPolicy(max_attempts=2, base=0.001, cap=0.001)
    decision = policy.decide(method="GET", attempts=2, elapsed=0.0, status=503, rand=lambda: 0.5)
    assert decision.retry is False
    assert decision.reason == "max attempts reached"


def test_decide_stops_at_the_elapsed_budget() -> None:
    policy = RetryPolicy(max_attempts=5, max_elapsed=1.0, base=0.001, cap=0.001)
    decision = policy.decide(method="GET", attempts=1, elapsed=1.0, status=503, rand=lambda: 0.5)
    assert decision.retry is False
    assert decision.reason == "retry budget exhausted"


def test_decide_refuses_unsafe_methods() -> None:
    policy = RetryPolicy()
    decision = policy.decide(method="POST", attempts=1, elapsed=0.0, status=503)
    assert decision.retry is False
    assert decision.reason == "POST is not retryable"


def test_decide_refuses_deterministic_statuses() -> None:
    policy = RetryPolicy()
    decision = policy.decide(method="GET", attempts=1, elapsed=0.0, status=404)
    assert decision.retry is False
    assert decision.reason == "HTTP 404 is not retryable"


def test_decide_retries_transient_status_with_backoff() -> None:
    policy = RetryPolicy(max_attempts=3, base=1.0, cap=1.0)
    decision = policy.decide(method="GET", attempts=1, elapsed=0.0, status=503, rand=lambda: 0.5)
    assert decision.retry is True
    assert decision.delay == 0.5
    assert decision.reason == "HTTP 503"


def test_decide_prefers_a_clamped_retry_after_for_429() -> None:
    policy = RetryPolicy(max_attempts=3, retry_after_cap=10.0)
    decision = policy.decide(
        method="GET",
        attempts=1,
        elapsed=0.0,
        status=429,
        retry_after=300.0,
        rand=lambda: 0.5,
    )
    assert decision.retry is True
    assert decision.delay == 10.0


def test_decide_honours_the_retry_safe_flag() -> None:
    policy = RetryPolicy()
    assert policy.decide(method="DELETE", attempts=1, elapsed=0.0, status=503).retry is False
    assert (
        policy.decide(method="DELETE", retry_safe=True, attempts=1, elapsed=0.0, status=503).retry
        is True
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_attempts": 0},
        {"max_attempts": True},
        {"max_elapsed": 0},
        {"base": float("inf")},
        {"cap": -1},
        {"retry_after_cap": -1},
    ],
)
def test_invalid_policies_are_rejected(kwargs: dict[str, object]) -> None:
    with pytest.raises(ConfigurationError):
        RetryPolicy(**kwargs)  # type: ignore[arg-type]
