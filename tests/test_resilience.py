"""Tests for resilience module — circuit breaker, retry, and cache."""
import sys
import os
import time
import threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from titan.resilience import CircuitBreaker, RetryStrategy, ActionCache


class TestCircuitBreaker:
    def test_starts_closed(self):
        cb = CircuitBreaker(failure_threshold=3, recovery_timeout=1)
        assert cb.can_execute() is True
        assert cb.state == "CLOSED"

    def test_opens_after_threshold(self):
        cb = CircuitBreaker(failure_threshold=2, recovery_timeout=60)
        cb.record_failure()
        assert cb.can_execute() is True
        cb.record_failure()
        assert cb.can_execute() is False
        assert cb.state == "OPEN"

    def test_half_open_after_timeout(self):
        cb = CircuitBreaker(failure_threshold=1, recovery_timeout=1)
        cb.record_failure()
        assert cb.can_execute() is False
        time.sleep(1.1)
        assert cb.can_execute() is True
        assert cb.state == "HALF_OPEN"

    def test_closes_on_success_in_half_open(self):
        cb = CircuitBreaker(failure_threshold=1, recovery_timeout=1)
        cb.record_failure()
        time.sleep(1.1)
        cb.can_execute()  # transitions to HALF_OPEN
        cb.record_success()
        assert cb.state == "CLOSED"

    def test_success_resets_failure_count(self):
        cb = CircuitBreaker(failure_threshold=3, recovery_timeout=60)
        cb.record_failure()
        cb.record_failure()
        cb.record_success()
        assert cb.failure_count == 0
        assert cb.state == "CLOSED"


class TestRetryStrategy:
    def test_succeeds_first_attempt(self):
        rs = RetryStrategy(max_retries=3)
        calls = []
        def fn():
            calls.append(1)
            return "ok"
        result = rs.execute(fn)
        assert result == "ok"
        assert len(calls) == 1

    def test_retries_on_failure(self):
        rs = RetryStrategy(max_retries=3, base_wait=0.01)
        calls = []
        def fn():
            calls.append(1)
            if len(calls) < 3:
                raise RuntimeError("not yet")
            return "done"
        result = rs.execute(fn)
        assert result == "done"
        assert len(calls) == 3

    def test_raises_after_max_retries(self):
        rs = RetryStrategy(max_retries=2, base_wait=0.01)
        import pytest
        with pytest.raises(RuntimeError):
            rs.execute(lambda: (_ for _ in ()).throw(RuntimeError("always fail")))


class TestActionCache:
    def test_put_and_get(self):
        cache = ActionCache(max_size=10, ttl_seconds=60)
        cache.put("key1", {"result": "ok"})
        assert cache.get("key1") == {"result": "ok"}

    def test_miss_returns_none(self):
        cache = ActionCache(max_size=10, ttl_seconds=60)
        assert cache.get("nonexistent") is None

    def test_ttl_expiry(self):
        cache = ActionCache(max_size=10, ttl_seconds=1)
        cache.put("expiring", {"v": 1})
        assert cache.get("expiring") is not None
        time.sleep(1.1)
        assert cache.get("expiring") is None

    def test_lru_eviction(self):
        cache = ActionCache(max_size=2, ttl_seconds=60)
        cache.put("a", {"v": 1})
        cache.put("b", {"v": 2})
        cache.get("a")  # access a, making b LRU
        cache.put("c", {"v": 3})  # evicts b
        assert cache.get("b") is None
        assert cache.get("a") is not None
        assert cache.get("c") is not None

    def test_thread_safety(self):
        cache = ActionCache(max_size=100, ttl_seconds=60)
        errors = []

        def writer(i):
            try:
                cache.put(f"key{i}", {"v": i})
            except Exception as e:
                errors.append(e)

        def reader(i):
            try:
                cache.get(f"key{i}")
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(50)]
        threads += [threading.Thread(target=reader, args=(i,)) for i in range(50)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0

    def test_clear(self):
        cache = ActionCache(max_size=10, ttl_seconds=60)
        cache.put("x", {"v": 1})
        cache.clear()
        assert cache.get("x") is None
