"""Resilience primitives: retry with exponential backoff and a circuit breaker.

Both isbnlib and the LLM fallback talk to flaky external services, so calls are
wrapped with:

* **retry + exponential backoff (with jitter)** — transient failures (timeouts,
  rate limits, connection resets) are retried a few times with growing delays.
* **circuit breaker** — if a service keeps failing, we stop calling it for a
  cooldown period and fail fast instead of piling on more doomed requests.

The circuit breaker is shared per-service so repeated requests don't each pay
the full retry cost while the upstream is down.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Awaitable, Callable, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


class CircuitOpenError(Exception):
    """Raised when a call is rejected because the circuit breaker is open."""


class CircuitState(str, Enum):
    CLOSED = "closed"  # normal: calls pass through
    OPEN = "open"  # tripped: calls rejected immediately
    HALF_OPEN = "half_open"  # probing: allow a limited number of trial calls


@dataclass
class RetryPolicy:
    """Exponential backoff with full jitter."""

    max_attempts: int = 3  # total tries (1 initial + retries)
    base_delay: float = 0.5  # seconds, delay before the first retry
    max_delay: float = 8.0  # cap for a single backoff delay
    multiplier: float = 2.0  # exponential growth factor
    jitter: float = 0.25  # +/- fraction of the computed delay

    def delay_for(self, attempt: int) -> float:
        """Delay before retry number ``attempt`` (1-based)."""
        raw = self.base_delay * (self.multiplier ** (attempt - 1))
        raw = min(raw, self.max_delay)
        spread = raw * self.jitter
        return max(0.0, raw + random.uniform(-spread, spread))


class CircuitBreaker:
    """Thread-safe circuit breaker usable from async code.

    Transitions:
      CLOSED --(failure_threshold consecutive failures)--> OPEN
      OPEN   --(recovery_timeout elapsed)--> HALF_OPEN
      HALF_OPEN --(success_threshold successes)--> CLOSED
      HALF_OPEN --(any failure)--> OPEN
    """

    def __init__(
        self,
        name: str,
        failure_threshold: int = 5,
        recovery_timeout: float = 30.0,
        success_threshold: int = 2,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.failure_threshold = max(1, failure_threshold)
        self.recovery_timeout = recovery_timeout
        self.success_threshold = max(1, success_threshold)
        self._clock = clock

        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._half_open_successes = 0
        self._opened_at = 0.0
        self._lock = asyncio.Lock()

    @property
    def state(self) -> CircuitState:
        return self._state

    def _maybe_half_open(self) -> None:
        """Move OPEN -> HALF_OPEN once the recovery timeout has elapsed."""
        if (
            self._state is CircuitState.OPEN
            and self._clock() - self._opened_at >= self.recovery_timeout
        ):
            self._state = CircuitState.HALF_OPEN
            self._half_open_successes = 0
            logger.info("circuit %s: OPEN -> HALF_OPEN (probing)", self.name)

    async def call(self, func: Callable[[], Awaitable[T]]) -> T:
        """Run ``func`` through the breaker, tracking success/failure."""
        async with self._lock:
            self._maybe_half_open()
            if self._state is CircuitState.OPEN:
                raise CircuitOpenError(
                    f"circuit '{self.name}' is open; failing fast"
                )
            probing = self._state is CircuitState.HALF_OPEN

        try:
            result = await func()
        except BaseException as exc:  # noqa: BLE001 - breaker records any failure
            await self._record_failure(exc)
            raise
        else:
            await self._record_success(probing)
            return result

    async def _record_success(self, probing: bool) -> None:
        async with self._lock:
            if self._state is CircuitState.HALF_OPEN or probing:
                self._half_open_successes += 1
                if self._half_open_successes >= self.success_threshold:
                    self._state = CircuitState.CLOSED
                    self._consecutive_failures = 0
                    logger.info("circuit %s: HALF_OPEN -> CLOSED", self.name)
            else:
                self._consecutive_failures = 0

    async def _record_failure(self, exc: BaseException) -> None:
        async with self._lock:
            if self._state is CircuitState.HALF_OPEN:
                self._trip("probe failed")
                return
            self._consecutive_failures += 1
            if self._consecutive_failures >= self.failure_threshold:
                self._trip(f"{self._consecutive_failures} consecutive failures")

    def _trip(self, reason: str) -> None:
        self._state = CircuitState.OPEN
        self._opened_at = self._clock()
        self._half_open_successes = 0
        logger.warning("circuit %s: tripped OPEN (%s)", self.name, reason)


async def retry_with_backoff(
    func: Callable[[], Awaitable[T]],
    policy: RetryPolicy,
    *,
    retry_on: tuple[type[BaseException], ...] = (Exception,),
    description: str = "operation",
) -> T:
    """Await ``func`` retrying transient failures with exponential backoff.

    Raises the last exception if all attempts fail. ``CircuitOpenError`` is
    never retried — it means we deliberately should not call upstream.
    """
    last_exc: BaseException | None = None
    for attempt in range(1, policy.max_attempts + 1):
        try:
            return await func()
        except CircuitOpenError:
            raise
        except retry_on as exc:  # noqa: PERF203
            last_exc = exc
            if attempt >= policy.max_attempts:
                break
            delay = policy.delay_for(attempt)
            logger.warning(
                "%s failed (attempt %d/%d): %s; retrying in %.2fs",
                description,
                attempt,
                policy.max_attempts,
                exc,
                delay,
            )
            await asyncio.sleep(delay)
    assert last_exc is not None
    raise last_exc
