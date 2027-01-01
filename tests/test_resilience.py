"""Unit tests for retry/backoff and the circuit breaker."""

import asyncio

import pytest

from app.resilience import (
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
    RetryPolicy,
    retry_with_backoff,
)


class FakeClock:
    """Manually-advanceable clock for deterministic breaker tests."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, dt: float) -> None:
        self.now += dt


def fast_policy() -> RetryPolicy:
    return RetryPolicy(max_attempts=3, base_delay=0.0, max_delay=0.0, jitter=0.0)


# --- RetryPolicy.backoff ---


def test_backoff_grows_exponentially():
    p = RetryPolicy(base_delay=1.0, multiplier=2.0, max_delay=100.0, jitter=0.0)
    assert p.delay_for(1) == 1.0
    assert p.delay_for(2) == 2.0
    assert p.delay_for(3) == 4.0


def test_backoff_is_capped():
    p = RetryPolicy(base_delay=1.0, multiplier=2.0, max_delay=5.0, jitter=0.0)
    assert p.delay_for(10) == 5.0


def test_backoff_jitter_stays_within_bounds():
    p = RetryPolicy(base_delay=1.0, multiplier=2.0, max_delay=100.0, jitter=0.5)
    for _ in range(50):
        assert 0.5 <= p.delay_for(1) <= 1.5


# --- retry_with_backoff ---


def test_retry_succeeds_after_transient_failures():
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ConnectionError("boom")
        return "ok"

    result = asyncio.run(retry_with_backoff(flaky, fast_policy()))
    assert result == "ok"
    assert calls["n"] == 3


def test_retry_exhausts_and_raises_last_error():
    calls = {"n": 0}

    async def always_fails():
        calls["n"] += 1
        raise ValueError(f"fail {calls['n']}")

    with pytest.raises(ValueError, match="fail 3"):
        asyncio.run(retry_with_backoff(always_fails, fast_policy()))
    assert calls["n"] == 3  # max_attempts respected


def test_retry_does_not_retry_circuit_open():
    calls = {"n": 0}

    async def open_circuit():
        calls["n"] += 1
        raise CircuitOpenError("open")

    with pytest.raises(CircuitOpenError):
        asyncio.run(retry_with_backoff(open_circuit, fast_policy()))
    assert calls["n"] == 1  # failed fast, no retries


def test_retry_ignores_non_matching_exception():
    calls = {"n": 0}

    async def bad_type():
        calls["n"] += 1
        raise KeyError("nope")

    with pytest.raises(KeyError):
        asyncio.run(
            retry_with_backoff(bad_type, fast_policy(), retry_on=(ValueError,))
        )
    assert calls["n"] == 1  # KeyError not in retry_on -> propagated immediately


# --- CircuitBreaker ---


def _failing():
    async def fail():
        raise RuntimeError("down")

    return fail


def _ok(value="ok"):
    async def succeed():
        return value

    return succeed


def test_breaker_starts_closed():
    b = CircuitBreaker("t", clock=FakeClock())
    assert b.state is CircuitState.CLOSED


def test_breaker_opens_after_failure_threshold():
    clock = FakeClock()
    b = CircuitBreaker("t", failure_threshold=3, clock=clock)
    calls = {"n": 0}

    async def counted_fail():
        calls["n"] += 1
        raise RuntimeError("down")

    for _ in range(3):
        with pytest.raises(RuntimeError):
            asyncio.run(b.call(counted_fail))
    assert b.state is CircuitState.OPEN
    assert calls["n"] == 3

    # Now open: calls are rejected without invoking the function.
    with pytest.raises(CircuitOpenError):
        asyncio.run(b.call(_ok()))
    assert calls["n"] == 3  # function not invoked while open


def test_breaker_success_resets_failure_count():
    b = CircuitBreaker("t", failure_threshold=3, clock=FakeClock())
    for _ in range(2):
        with pytest.raises(RuntimeError):
            asyncio.run(b.call(_failing()))
    asyncio.run(b.call(_ok()))  # success resets the counter
    assert b.state is CircuitState.CLOSED
    # Two more failures should not trip it (counter restarted).
    for _ in range(2):
        with pytest.raises(RuntimeError):
            asyncio.run(b.call(_failing()))
    assert b.state is CircuitState.CLOSED


def test_breaker_half_open_then_closes():
    clock = FakeClock()
    b = CircuitBreaker(
        "t", failure_threshold=2, recovery_timeout=30.0, success_threshold=2, clock=clock
    )
    for _ in range(2):
        with pytest.raises(RuntimeError):
            asyncio.run(b.call(_failing()))
    assert b.state is CircuitState.OPEN

    clock.advance(31.0)  # recovery timeout elapsed -> probing allowed
    asyncio.run(b.call(_ok()))
    assert b.state is CircuitState.HALF_OPEN
    asyncio.run(b.call(_ok()))  # second success closes it
    assert b.state is CircuitState.CLOSED


def test_breaker_half_open_failure_reopens():
    clock = FakeClock()
    b = CircuitBreaker(
        "t", failure_threshold=2, recovery_timeout=30.0, success_threshold=2, clock=clock
    )
    for _ in range(2):
        with pytest.raises(RuntimeError):
            asyncio.run(b.call(_failing()))
    assert b.state is CircuitState.OPEN

    clock.advance(31.0)
    with pytest.raises(RuntimeError):  # probe fails
        asyncio.run(b.call(_failing()))
    assert b.state is CircuitState.OPEN  # back to open, not closed
