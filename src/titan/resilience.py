"""
Resilience primitives: CircuitBreaker, RetryStrategy, ActionCache.

All stdlib — no external dependencies.
"""

import logging
import time
import threading
from collections import OrderedDict
from enum import Enum
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Circuit Breaker
# ---------------------------------------------------------------------------

class _CBState(Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreaker:
    """
    Classic three-state circuit breaker.

    States
    ------
    CLOSED    — normal operation; failures are counted.
    OPEN      — calls rejected immediately; reset timer running.
    HALF_OPEN — one probe call allowed; success → CLOSED, failure → OPEN.
    """

    def __init__(self, failure_threshold: int = 3, recovery_timeout: float = 10.0) -> None:
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout

        self._state: _CBState = _CBState.CLOSED
        self._failure_count: int = 0
        self._last_failure_time: Optional[float] = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    @property
    def state(self) -> str:
        return self._state.value

    @property
    def failure_count(self) -> int:
        return self._failure_count

    def can_execute(self) -> bool:
        """Return True if a call should be allowed through."""
        with self._lock:
            if self._state is _CBState.CLOSED:
                return True

            if self._state is _CBState.OPEN:
                if self._should_attempt_reset():
                    logger.info("CircuitBreaker: OPEN → HALF_OPEN (recovery timeout elapsed)")
                    self._state = _CBState.HALF_OPEN
                    return True
                return False

            # HALF_OPEN — allow the single probe
            return True

    def record_failure(self) -> None:
        """Record a failed call and update state accordingly."""
        with self._lock:
            self._failure_count += 1
            self._last_failure_time = time.monotonic()

            if self._state is _CBState.HALF_OPEN:
                logger.warning("CircuitBreaker: probe failed in HALF_OPEN → OPEN")
                self._state = _CBState.OPEN
                return

            if self._failure_count >= self.failure_threshold:
                logger.warning(
                    "CircuitBreaker: %d failures reached threshold → OPEN", self._failure_count
                )
                self._state = _CBState.OPEN

    def record_success(self) -> None:
        """Record a successful call and reset state if in HALF_OPEN."""
        with self._lock:
            if self._state is _CBState.HALF_OPEN:
                logger.info("CircuitBreaker: HALF_OPEN → CLOSED after successful probe")
                self._state = _CBState.CLOSED
                self._failure_count = 0
                self._last_failure_time = None
            elif self._state is _CBState.CLOSED:
                # Optional: reset failure counter on success
                self._failure_count = 0

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _should_attempt_reset(self) -> bool:
        if self._last_failure_time is None:
            return True
        elapsed = time.monotonic() - self._last_failure_time
        return elapsed >= self.recovery_timeout


# ---------------------------------------------------------------------------
# Retry Strategy
# ---------------------------------------------------------------------------

class RetryStrategy:
    """
    Exponential-backoff retry wrapper.

    Wait schedule (seconds): base_wait * 2^attempt
    Example with base_wait=1.0: 1 s, 2 s, 4 s, …
    """

    def __init__(self, max_retries: int = 3, base_wait: float = 1.0) -> None:
        self.max_retries = max_retries
        self.base_wait = base_wait

    def execute(self, func: Callable, *args: Any, **kwargs: Any) -> Any:
        """
        Call *func* with *args*/*kwargs*, retrying up to max_retries times on
        any exception with exponential back-off.

        Raises the last exception if all attempts fail.
        """
        last_exc: Optional[Exception] = None

        for attempt in range(self.max_retries + 1):
            try:
                result = func(*args, **kwargs)
                if attempt > 0:
                    logger.info("RetryStrategy: succeeded on attempt %d", attempt + 1)
                return result
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt < self.max_retries:
                    wait = self.base_wait * (2 ** attempt)
                    logger.warning(
                        "RetryStrategy: attempt %d/%d failed (%s), retrying in %.1fs",
                        attempt + 1,
                        self.max_retries,
                        exc,
                        wait,
                    )
                    time.sleep(wait)
                else:
                    logger.error(
                        "RetryStrategy: all %d attempts exhausted, last error: %s",
                        self.max_retries + 1,
                        exc,
                    )

        raise last_exc  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Action Cache  (LRU + TTL, thread-safe)
# ---------------------------------------------------------------------------

class _CacheEntry:
    __slots__ = ("value", "inserted_at")

    def __init__(self, value: dict) -> None:
        self.value = value
        self.inserted_at: float = time.monotonic()


class ActionCache:
    """
    Thread-safe LRU cache with per-entry TTL expiration.

    LRU eviction is performed when *max_size* is exceeded on a ``put``.
    TTL eviction is lazy: stale entries are detected on ``get``.
    """

    def __init__(self, max_size: int = 100, ttl_seconds: float = 3600.0) -> None:
        self.max_size = max_size
        self.ttl_seconds = ttl_seconds
        self._store: OrderedDict = OrderedDict()
        self._hits: int = 0
        self._misses: int = 0
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def get(self, key: str) -> Optional[dict]:
        """
        Return cached value for *key*, or None if absent/expired.
        Moves accessed entry to the end (most-recently-used).
        """
        with self._lock:
            entry: Optional[_CacheEntry] = self._store.get(key)
            if entry is None:
                self._misses += 1
                return None

            if self._is_expired(entry):
                del self._store[key]
                self._misses += 1
                logger.debug("ActionCache: key '%s' expired and removed", key)
                return None

            # Move to MRU position
            self._store.move_to_end(key)
            self._hits += 1
            logger.debug("ActionCache: cache hit for key '%s'", key)
            return entry.value

    def put(self, key: str, value: dict) -> None:
        """Insert or update *key* → *value* in the cache."""
        with self._lock:
            if key in self._store:
                # Update and promote to MRU
                self._store[key] = _CacheEntry(value)
                self._store.move_to_end(key)
            else:
                self._store[key] = _CacheEntry(value)
                # Evict LRU if over capacity
                while len(self._store) > self.max_size:
                    evicted_key, _ = self._store.popitem(last=False)
                    logger.debug("ActionCache: evicted LRU key '%s'", evicted_key)

    def clear(self) -> None:
        """Remove all entries and reset hit/miss counters."""
        with self._lock:
            self._store.clear()
            self._hits = 0
            self._misses = 0
            logger.debug("ActionCache: cleared")

    @property
    def hits(self) -> int:
        with self._lock:
            return self._hits

    @property
    def misses(self) -> int:
        with self._lock:
            return self._misses

    @property
    def size(self) -> int:
        with self._lock:
            return len(self._store)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _is_expired(self, entry: _CacheEntry) -> bool:
        return (time.monotonic() - entry.inserted_at) > self.ttl_seconds
