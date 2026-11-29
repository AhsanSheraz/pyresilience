"""Tests for result cache."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import gc
import sys
import threading
import time
import weakref
from typing import Any, Callable, Generator

import pytest

from pyresilience import (
    CircuitBreakerConfig,
    FallbackConfig,
    ResilienceConfig,
    ResilienceRegistry,
    RetryBudgetConfig,
    RetryConfig,
    TimeoutConfig,
    resilient,
)
from pyresilience._cache import (
    _SENTINEL,
    AsyncResultCache,
    ResultCache,
    _computing,
    _make_call_key,
)
from pyresilience._exceptions import ResilienceTimeoutError
from pyresilience._executor import _HAS_ASYNC_EXC, _interrupt_thread, _SyncExecutor
from pyresilience._types import CacheConfig

_CACHE_ONLY = ResilienceConfig(cache=CacheConfig(max_size=10, ttl=60.0))


class _RaisingLock:
    """A key lock whose acquire fails, so the caller never owns it."""

    def acquire(self) -> bool:
        raise RuntimeError("acquire failed")

    def release(self) -> None:
        raise RuntimeError("cannot release un-acquired lock")


def _key_of(decorated: Any, *args: Any) -> Any:
    """The cache key of a call of a decorated function: its arguments.

    A decorated function has its executor, and with it its cache, to itself.
    """
    return ResultCache.make_key(*args)


class _HookedTable(dict):  # type: ignore[type-arg]
    """A key-lock table that runs a hook once, right after its next get(), setdefault()
    or item assignment.

    The table is only used inside the table lock, so the hook runs in there: at a point
    where the garbage collector could finalize an abandoned call.
    """

    after_get: Any = None
    after_setdefault: Any = None
    after_setitem: Any = None

    def __setitem__(self, key: Any, value: Any) -> None:
        super().__setitem__(key, value)
        hook, self.after_setitem = self.after_setitem, None
        if hook is not None:
            hook()

    def get(self, *args: Any) -> Any:
        found = super().get(*args)
        hook, self.after_get = self.after_get, None
        if hook is not None:
            hook()
        return found

    def setdefault(self, *args: Any) -> Any:
        found = super().setdefault(*args)
        hook, self.after_setdefault = self.after_setdefault, None
        if hook is not None:
            hook()
        return found


class _UnhashableCallable:
    """A callable with value equality and no hash, like a dataclass instance."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _UnhashableCallable) and other.name == self.name

    def __repr__(self) -> str:
        return f"_UnhashableCallable({self.name!r})"

    def __call__(self, x: int) -> str:
        return f"{self.name}-{x}"


def _free_for_other_threads(lock: Any) -> bool:
    """True when a thread that does not own the lock can take it right now."""
    taken: list[bool] = []

    def probe() -> None:
        if lock.acquire(blocking=False):
            lock.release()
            taken.append(True)

    thread = threading.Thread(target=probe)
    thread.start()
    thread.join(timeout=5)
    return bool(taken)


def _async_entry(cache: AsyncResultCache, key: Any) -> list[Any]:
    """The lock and the number of users of a key that is in use on one event loop."""
    ((lock_ref, users, _loop_ref),) = cache._async_key_locks[key].values()
    return [lock_ref(), users]


def _call_bounded(fn: Callable[[], Any], timeout: float = 10.0) -> Any:
    """Run fn on its own thread and hand back its result; fail when it does not return."""
    outcome: list[Any] = []

    def target() -> None:
        try:
            outcome.append((True, fn()))
        except BaseException as exc:
            outcome.append((False, exc))

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout=timeout)
    assert not thread.is_alive(), "the call did not return"
    ok, value = outcome[0]
    if not ok:
        raise value
    return value


class TestResultCache:
    def test_cache_hit(self) -> None:
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = ResultCache(config)
        cache.put("key1", "value1")
        assert cache.get("key1") == "value1"

    def test_cache_miss(self) -> None:
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = ResultCache(config)
        assert cache.get("missing") is _SENTINEL

    def test_ttl_expiration(self) -> None:
        config = CacheConfig(max_size=10, ttl=0.05)
        cache = ResultCache(config)
        cache.put("key1", "value1")
        assert cache.get("key1") == "value1"
        time.sleep(0.1)
        assert cache.get("key1") is _SENTINEL

    def test_no_ttl_expiration(self) -> None:
        config = CacheConfig(max_size=10, ttl=0)
        cache = ResultCache(config)
        cache.put("key1", "value1")
        assert cache.get("key1") == "value1"

    def test_lru_eviction(self) -> None:
        config = CacheConfig(max_size=2, ttl=60.0)
        cache = ResultCache(config)
        cache.put("k1", "v1")
        cache.put("k2", "v2")
        cache.put("k3", "v3")  # Should evict k1
        assert cache.get("k1") is _SENTINEL
        assert cache.get("k2") == "v2"
        assert cache.get("k3") == "v3"

    def test_lru_access_updates_order(self) -> None:
        config = CacheConfig(max_size=2, ttl=60.0)
        cache = ResultCache(config)
        cache.put("k1", "v1")
        cache.put("k2", "v2")
        cache.get("k1")  # Access k1, making k2 the LRU
        cache.put("k3", "v3")  # Should evict k2
        assert cache.get("k1") == "v1"
        assert cache.get("k2") is _SENTINEL
        assert cache.get("k3") == "v3"

    def test_invalidate(self) -> None:
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = ResultCache(config)
        cache.put("key1", "value1")
        assert cache.invalidate("key1") is True
        assert cache.get("key1") is _SENTINEL
        assert cache.invalidate("key1") is False

    def test_clear(self) -> None:
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = ResultCache(config)
        cache.put("k1", "v1")
        cache.put("k2", "v2")
        cache.clear()
        assert cache.size == 0
        assert cache.get("k1") is _SENTINEL

    def test_size(self) -> None:
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = ResultCache(config)
        assert cache.size == 0
        cache.put("k1", "v1")
        assert cache.size == 1

    def test_stats(self) -> None:
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = ResultCache(config)
        cache.put("k1", "v1")
        cache.get("k1")  # hit
        cache.get("missing")  # miss
        stats = cache.stats
        assert stats["hits"] == 1
        assert stats["misses"] == 1
        assert stats["hit_rate"] == 0.5
        assert stats["size"] == 1
        assert stats["max_size"] == 10

    def test_stats_empty(self) -> None:
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = ResultCache(config)
        stats = cache.stats
        assert stats["hit_rate"] == 0.0

    def test_make_key(self) -> None:
        key1 = ResultCache.make_key(1, "hello", x=10)
        key2 = ResultCache.make_key(1, "hello", x=10)
        key3 = ResultCache.make_key(1, "hello", x=20)
        assert key1 == key2
        assert key1 != key3

    def test_overwrite_existing_key(self) -> None:
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = ResultCache(config)
        cache.put("k1", "v1")
        cache.put("k1", "v2")
        assert cache.get("k1") == "v2"
        assert cache.size == 1


class TestAsyncResultCache:
    def test_delegates_to_result_cache(self) -> None:
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = AsyncResultCache(config)
        cache.put("k1", "v1")
        assert cache.get("k1") == "v1"
        assert cache.size == 1
        assert cache.invalidate("k1") is True
        assert cache.stats["misses"] == 0

    def test_clear(self) -> None:
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = AsyncResultCache(config)
        cache.put("k1", "v1")
        cache.clear()
        assert cache.size == 0

    def test_make_key(self) -> None:
        key = AsyncResultCache.make_key(1, 2, a=3)
        assert isinstance(key, str)


class TestCacheIntegration:
    def test_sync_decorator_caches_result(self) -> None:
        from pyresilience import CacheConfig, resilient

        call_count = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        def my_func(x: int) -> int:
            nonlocal call_count
            call_count += 1
            return x * 2

        assert my_func(5) == 10
        assert my_func(5) == 10  # cached
        assert call_count == 1

        assert my_func(6) == 12  # different args, not cached
        assert call_count == 2

    async def test_async_decorator_caches_result(self) -> None:
        from pyresilience import CacheConfig, resilient

        call_count = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def my_func(x: int) -> int:
            nonlocal call_count
            call_count += 1
            return x * 2

        assert await my_func(5) == 10
        assert await my_func(5) == 10  # cached
        assert call_count == 1

    def test_cache_events_emitted(self) -> None:
        from pyresilience import CacheConfig, EventType, resilient
        from pyresilience._types import ResilienceEvent

        events: list[ResilienceEvent] = []

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0), listeners=[events.append])
        def my_func(x: int) -> int:
            return x * 2

        my_func(5)
        my_func(5)

        event_types = [e.event_type for e in events]
        assert EventType.CACHE_MISS in event_types
        assert EventType.CACHE_HIT in event_types

    def test_cache_with_ttl_expiry(self) -> None:
        from pyresilience import CacheConfig, resilient

        call_count = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=0.05))
        def my_func() -> str:
            nonlocal call_count
            call_count += 1
            return "result"

        my_func()
        assert call_count == 1
        my_func()  # cached
        assert call_count == 1
        time.sleep(0.1)
        my_func()  # expired, re-executes
        assert call_count == 2


class TestCacheConfigValidation:
    def test_max_size_must_be_positive(self) -> None:
        import pytest

        with pytest.raises(ValueError, match="max_size must be >= 1"):
            CacheConfig(max_size=0)

    def test_max_size_negative_raises(self) -> None:
        import pytest

        with pytest.raises(ValueError, match="max_size must be >= 1"):
            CacheConfig(max_size=-1)

    def test_ttl_negative_raises(self) -> None:
        import pytest

        with pytest.raises(ValueError, match="ttl must be >= 0"):
            CacheConfig(ttl=-1)

    def test_ttl_zero_is_valid(self) -> None:
        cfg = CacheConfig(ttl=0)
        assert cfg.ttl == 0


class TestCacheStampedePrevention:
    def test_sync_stampede_prevention(self) -> None:
        """Only one thread computes on cache miss; others get the cached result."""
        import threading

        from pyresilience import CacheConfig, resilient

        call_count = 0
        started = threading.Event()

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        def expensive(x: int) -> int:
            nonlocal call_count
            call_count += 1
            started.set()
            time.sleep(0.1)  # Simulate slow computation
            return x * 2

        results: list[int] = []
        errors: list[Exception] = []

        def run() -> None:
            try:
                results.append(expensive(5))
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=run) for _ in range(3)]
        for t in threads:
            t.start()
        # Wait for the first thread to start computing
        started.wait(timeout=2.0)
        for t in threads:
            t.join(timeout=5.0)

        assert not errors
        assert all(r == 10 for r in results)
        # Only 1 thread should have actually computed
        assert call_count == 1
        # The callers that found the value after their wait gave their use back too
        assert len(expensive._executor._cache._key_locks) == 0  # type: ignore[attr-defined]

    async def test_async_stampede_prevention(self) -> None:
        """Only one coroutine computes on cache miss; the others get the stored result."""
        call_count = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def expensive(x: int) -> int:
            nonlocal call_count
            call_count += 1
            await asyncio.sleep(0.05)
            return x * 2

        results = await asyncio.gather(*(expensive(5) for _ in range(10)))

        assert call_count == 1
        assert results == [10] * 10
        # The callers that found the value after their wait gave their use back too
        cache = expensive._executor._cache  # type: ignore[attr-defined]
        assert len(cache._async_key_locks) == 0

    def test_failing_key_never_runs_concurrently_sync(self) -> None:
        """Callers of a key that keeps failing queue on one lock, newcomers included."""
        guard = threading.Lock()
        running = 0
        peak = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        def always_fails(x: int) -> int:
            nonlocal running, peak
            with guard:
                running += 1
                peak = max(peak, running)
            time.sleep(0.02)
            with guard:
                running -= 1
            raise ValueError("boom")

        errors: list[Exception] = []

        def run() -> None:
            try:
                always_fails(5)
            except ValueError as e:
                errors.append(e)

        threads = [threading.Thread(target=run, daemon=True) for _ in range(8)]
        for t in threads:
            t.start()
        # Newcomers arrive one by one while the first callers are still failing
        for _ in range(8):
            time.sleep(0.01)
            late = threading.Thread(target=run, daemon=True)
            late.start()
            threads.append(late)
        for t in threads:
            t.join(timeout=10.0)

        assert peak == 1
        assert len(errors) == 16
        assert len(always_fails._executor._cache._key_locks) == 0  # type: ignore[attr-defined]

    async def test_failing_key_never_runs_concurrently_async(self) -> None:
        """Async twin: one computation per key at a time while every call fails."""
        running = 0
        peak = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def always_fails(x: int) -> int:
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.02)
            running -= 1
            raise ValueError("boom")

        tasks = [asyncio.ensure_future(always_fails(5)) for _ in range(8)]
        # Newcomers arrive one by one while the first callers are still failing
        for _ in range(8):
            await asyncio.sleep(0.01)
            tasks.append(asyncio.ensure_future(always_fails(5)))
        results = await asyncio.gather(*tasks, return_exceptions=True)

        assert peak == 1
        assert len(results) == 16
        assert all(isinstance(r, ValueError) for r in results)
        cache = always_fails._executor._cache  # type: ignore[attr-defined]
        assert len(cache._async_key_locks) == 0

    def test_cache_key_lock_cleanup_on_clear(self) -> None:
        """clear() also clears the per-key lock dict."""
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = ResultCache(config)
        lock = cache.get_key_lock("test_key")
        assert lock is not None
        cache.clear()
        # After clear, a new lock should be created
        lock2 = cache.get_key_lock("test_key")
        assert lock2 is not lock


class TestCacheLockCleanupSync:
    def test_lru_eviction_keeps_key_lock_until_released(self) -> None:
        """LRU eviction leaves the lock of the evicted key to its user."""
        config = CacheConfig(max_size=2, ttl=60.0)
        cache = ResultCache(config)
        # Create a lock for k1 by requesting it
        lock = cache.get_key_lock("k1")
        assert "k1" in cache._key_locks

        cache.put("k1", "v1")
        cache.put("k2", "v2")
        cache.put("k3", "v3")  # Evicts k1

        assert cache.get("k1") is _SENTINEL
        assert "k1" in cache._key_locks
        cache.release_key_lock("k1", lock)
        assert "k1" not in cache._key_locks

    def test_ttl_expiration_keeps_key_lock_until_released(self) -> None:
        """TTL expiration + get leaves the lock of the expired key to its user."""
        config = CacheConfig(max_size=10, ttl=0.05)
        cache = ResultCache(config)
        cache.put("k1", "v1")
        lock = cache.get_key_lock("k1")
        assert "k1" in cache._key_locks

        time.sleep(0.1)
        assert cache.get("k1") is _SENTINEL
        assert "k1" in cache._key_locks
        cache.release_key_lock("k1", lock)
        assert "k1" not in cache._key_locks

    def test_invalidate_keeps_key_lock_until_released(self) -> None:
        """invalidate(key) leaves the lock of that key to its user."""
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = ResultCache(config)
        cache.put("k1", "v1")
        lock = cache.get_key_lock("k1")
        assert "k1" in cache._key_locks

        cache.invalidate("k1")
        assert "k1" in cache._key_locks
        cache.release_key_lock("k1", lock)
        assert "k1" not in cache._key_locks

    def test_failing_keys_leave_no_locks(self) -> None:
        """A call that raises keeps no per-key lock, however many keys fail."""

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        def always_fails(x: int) -> int:
            raise ValueError("boom")

        failures = 0
        for i in range(20000):
            try:
                always_fails(i)
            except ValueError:
                failures += 1

        assert failures == 20000
        assert len(always_fails._executor._cache._key_locks) == 0  # type: ignore[attr-defined]

    def test_successful_call_leaves_no_lock(self) -> None:
        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        def double(x: int) -> int:
            return x * 2

        assert double(5) == 10  # computed
        assert double(5) == 10  # cached
        assert len(double._executor._cache._key_locks) == 0  # type: ignore[attr-defined]

    def test_acquire_error_gives_the_count_back(self) -> None:
        """A caller that never gets the key lock leaves no entry behind."""

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        def double(x: int) -> int:
            return x * 2

        cache = double._executor._cache  # type: ignore[attr-defined]
        key = _key_of(double, 5)
        cache._key_locks[key] = [_RaisingLock(), 0]

        with pytest.raises(RuntimeError, match="acquire failed"):
            double(5)
        assert key not in cache._key_locks

    def test_clear_cleans_up_all_key_locks(self) -> None:
        """After clear(), all locks are cleaned up."""
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = ResultCache(config)
        cache.put("k1", "v1")
        cache.put("k2", "v2")
        cache.get_key_lock("k1")
        cache.get_key_lock("k2")
        assert len(cache._key_locks) == 2

        cache.clear()
        assert len(cache._key_locks) == 0


class TestCacheLockCleanupAsync:
    @pytest.mark.asyncio
    async def test_async_lru_eviction_keeps_async_key_lock_until_released(self) -> None:
        """LRU eviction in AsyncResultCache leaves the async lock to its user."""
        config = CacheConfig(max_size=2, ttl=60.0)
        cache = AsyncResultCache(config)
        lock = cache.get_async_key_lock("k1")
        assert "k1" in cache._async_key_locks

        cache.put("k1", "v1")
        cache.put("k2", "v2")
        cache.put("k3", "v3")  # Evicts k1

        assert "k1" in cache._async_key_locks
        cache.release_async_key_lock("k1", lock, held=False)
        assert "k1" not in cache._async_key_locks

    @pytest.mark.asyncio
    async def test_async_ttl_expiration_keeps_async_key_lock_until_released(self) -> None:
        """TTL expiration in AsyncResultCache leaves the async lock to its user."""
        config = CacheConfig(max_size=10, ttl=0.05)
        cache = AsyncResultCache(config)
        cache.put("k1", "v1")
        lock = cache.get_async_key_lock("k1")
        assert "k1" in cache._async_key_locks

        await asyncio.sleep(0.1)
        assert cache.get("k1") is _SENTINEL
        assert "k1" in cache._async_key_locks
        cache.release_async_key_lock("k1", lock, held=False)
        assert "k1" not in cache._async_key_locks

    @pytest.mark.asyncio
    async def test_async_invalidate_keeps_async_key_lock_until_released(self) -> None:
        """invalidate in AsyncResultCache leaves the async lock to its user."""
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = AsyncResultCache(config)
        cache.put("k1", "v1")
        lock = cache.get_async_key_lock("k1")
        assert "k1" in cache._async_key_locks

        cache.invalidate("k1")
        assert "k1" in cache._async_key_locks
        cache.release_async_key_lock("k1", lock, held=False)
        assert "k1" not in cache._async_key_locks

    async def test_failing_async_keys_leave_no_locks(self) -> None:
        """A failing async call keeps no per-key lock, however many keys fail."""

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def always_fails(x: int) -> int:
            raise ValueError("boom")

        failures = 0
        for i in range(1000):
            try:
                await always_fails(i)
            except ValueError:
                failures += 1

        assert failures == 1000
        cache = always_fails._executor._cache  # type: ignore[attr-defined]
        assert len(cache._async_key_locks) == 0

    async def test_cancelled_waiter_leaves_no_entry(self) -> None:
        """A waiter cancelled before it gets the key lock gives its count back."""
        started = asyncio.Event()
        finish = asyncio.Event()
        runs = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def slow(x: int) -> int:
            nonlocal runs
            runs += 1
            started.set()
            await finish.wait()
            return x * 2

        cache = slow._executor._cache  # type: ignore[attr-defined]
        key = _key_of(slow, 5)

        holder = asyncio.ensure_future(slow(5))
        await started.wait()
        waiter = asyncio.ensure_future(slow(5))
        third = asyncio.ensure_future(slow(5))
        await asyncio.sleep(0.02)  # both now queue on the key lock
        assert _async_entry(cache, key)[1] == 3

        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        # The cancelled waiter never had the lock, so it must not unlock it: the third
        # caller keeps waiting while the first one computes
        await asyncio.sleep(0.02)
        assert runs == 1
        finish.set()
        assert await holder == 10
        assert await third == 10
        assert runs == 1
        assert len(cache._async_key_locks) == 0

        # The key still works when it has to be computed again
        cache.invalidate(key)
        assert await slow(5) == 10
        assert len(cache._async_key_locks) == 0

    @pytest.mark.asyncio
    async def test_async_clear_cleans_up_all_async_key_locks(self) -> None:
        """After clear in AsyncResultCache, all async locks are cleaned up."""
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = AsyncResultCache(config)
        cache.put("k1", "v1")
        cache.put("k2", "v2")
        cache.get_async_key_lock("k1")
        cache.get_async_key_lock("k2")
        assert len(cache._async_key_locks) == 2

        cache.clear()
        assert len(cache._async_key_locks) == 0


class TestCacheKeyUnhashable:
    def test_unhashable_args_fallback_to_string_key(self) -> None:
        """Unhashable args use string-based key."""
        from pyresilience._cache import _make_cache_key

        key = _make_cache_key([1, 2, 3])
        assert isinstance(key, str)
        assert "list" in key

    def test_kwargs_uses_string_key(self) -> None:
        """make_key with kwargs."""
        from pyresilience._cache import _make_cache_key

        key = _make_cache_key(1, name="test")
        assert isinstance(key, str)


class TestResultCachePutReturnsEvictedKeys:
    def test_put_returns_empty_list_when_no_eviction(self) -> None:
        config = CacheConfig(max_size=10, ttl=60.0)
        cache = ResultCache(config)
        evicted = cache.put("k1", "v1")
        assert evicted == []

    def test_put_returns_evicted_keys(self) -> None:
        config = CacheConfig(max_size=2, ttl=60.0)
        cache = ResultCache(config)
        cache.put("k1", "v1")
        cache.put("k2", "v2")
        evicted = cache.put("k3", "v3")
        assert evicted == ["k1"]

    def test_put_overwrite_returns_no_eviction(self) -> None:
        config = CacheConfig(max_size=2, ttl=60.0)
        cache = ResultCache(config)
        cache.put("k1", "v1")
        cache.put("k2", "v2")
        evicted = cache.put("k1", "v1_updated")
        assert evicted == []


class TestAsyncCachePutRaceFree:
    @pytest.mark.asyncio
    async def test_async_put_eviction_leaves_locks_to_their_users(self) -> None:
        """AsyncResultCache.put() evicts values only; an in-use key lock stays."""
        config = CacheConfig(max_size=2, ttl=60.0)
        cache = AsyncResultCache(config)
        lock = cache.get_async_key_lock("k1")
        assert "k1" in cache._async_key_locks

        cache.put("k1", "v1")
        cache.put("k2", "v2")
        cache.put("k3", "v3")  # Evicts k1

        assert "k1" in cache._async_key_locks
        assert cache.get("k3") == "v3"
        cache.release_async_key_lock("k1", lock, held=False)
        assert "k1" not in cache._async_key_locks


class TestKeyLockCountingSync:
    def test_two_gets_return_the_same_lock(self) -> None:
        cache = ResultCache(CacheConfig(max_size=10, ttl=60.0))
        lock = cache.get_key_lock("k1")
        assert cache.get_key_lock("k1") is lock
        assert cache._key_locks["k1"][1] == 2

    def test_entry_is_deleted_by_the_last_release(self) -> None:
        cache = ResultCache(CacheConfig(max_size=10, ttl=60.0))
        lock = cache.get_key_lock("k1")
        cache.get_key_lock("k1")

        cache.release_key_lock("k1", lock)
        assert "k1" in cache._key_locks
        cache.release_key_lock("k1", lock)
        assert "k1" not in cache._key_locks

    def test_release_unlocks_a_held_lock(self) -> None:
        cache = ResultCache(CacheConfig(max_size=10, ttl=60.0))
        lock = cache.get_key_lock("k1")
        lock.acquire()
        cache.release_key_lock("k1", lock)
        assert _free_for_other_threads(lock)
        assert "k1" not in cache._key_locks

    def test_release_by_a_thread_that_does_not_own_the_lock_leaves_it_held(self) -> None:
        cache = ResultCache(CacheConfig(max_size=10, ttl=60.0))
        lock = cache.get_key_lock("k1")
        assert cache.get_key_lock("k1") is lock
        lock.acquire()

        # A waiter that never got the lock gives its use back and nothing else
        other = threading.Thread(target=cache.release_key_lock, args=("k1", lock))
        other.start()
        other.join(timeout=5)
        assert cache._key_locks["k1"] == [lock, 1]
        assert not _free_for_other_threads(lock)

        cache.release_key_lock("k1", lock)
        assert _free_for_other_threads(lock)
        assert "k1" not in cache._key_locks

    def test_release_after_clear_does_not_raise(self) -> None:
        cache = ResultCache(CacheConfig(max_size=10, ttl=60.0))
        old = cache.get_key_lock("k1")
        old.acquire()
        cache.clear()
        cache.release_key_lock("k1", old)  # missing entry: ignored
        assert _free_for_other_threads(old)

        # An entry created after clear() belongs to the newcomers, not to the old lock
        old2 = cache.get_key_lock("k2")
        cache.clear()
        new = cache.get_key_lock("k2")
        cache.release_key_lock("k2", old2)
        assert cache._key_locks["k2"] == [new, 1]

    def test_invalidate_eviction_and_expiry_keep_an_in_use_entry(self) -> None:
        """A second caller joins the same queue whatever happens to the stored value."""
        cache = ResultCache(CacheConfig(max_size=1, ttl=0.05))
        lock = cache.get_key_lock("k1")

        cache.put("k1", "v1")
        cache.invalidate("k1")
        assert cache._key_locks["k1"] == [lock, 1]

        cache.put("k1", "v1")
        cache.put("k2", "v2")  # Evicts k1
        assert cache._key_locks["k1"] == [lock, 1]

        cache.put("k1", "v1")
        time.sleep(0.1)
        assert cache.get("k1") is _SENTINEL  # expired
        assert cache.get_key_lock("k1") is lock


class TestKeyLockCountingAsync:
    async def test_two_gets_return_the_same_lock(self) -> None:
        cache = AsyncResultCache(CacheConfig(max_size=10, ttl=60.0))
        lock = cache.get_async_key_lock("k1")
        assert cache.get_async_key_lock("k1") is lock
        assert _async_entry(cache, "k1")[1] == 2

    async def test_entry_is_deleted_by_the_last_release(self) -> None:
        cache = AsyncResultCache(CacheConfig(max_size=10, ttl=60.0))
        lock = cache.get_async_key_lock("k1")
        cache.get_async_key_lock("k1")

        cache.release_async_key_lock("k1", lock, held=False)
        assert "k1" in cache._async_key_locks
        cache.release_async_key_lock("k1", lock, held=False)
        assert "k1" not in cache._async_key_locks

    async def test_release_unlocks_a_held_lock(self) -> None:
        cache = AsyncResultCache(CacheConfig(max_size=10, ttl=60.0))
        lock = cache.get_async_key_lock("k1")
        await lock.acquire()
        cache.release_async_key_lock("k1", lock)
        assert not lock.locked()
        assert "k1" not in cache._async_key_locks

    async def test_release_after_clear_does_not_raise(self) -> None:
        cache = AsyncResultCache(CacheConfig(max_size=10, ttl=60.0))
        old = cache.get_async_key_lock("k1")
        await old.acquire()
        cache.clear()
        cache.release_async_key_lock("k1", old)  # missing entry: ignored
        assert not old.locked()

        # An entry created after clear() belongs to the newcomers, not to the old lock
        old2 = cache.get_async_key_lock("k2")
        cache.clear()
        new = cache.get_async_key_lock("k2")
        cache.release_async_key_lock("k2", old2, held=False)
        assert _async_entry(cache, "k2") == [new, 1]

    async def test_invalidate_eviction_and_expiry_keep_an_in_use_entry(self) -> None:
        """A second caller joins the same queue whatever happens to the stored value."""
        cache = AsyncResultCache(CacheConfig(max_size=1, ttl=0.05))
        lock = cache.get_async_key_lock("k1")

        cache.put("k1", "v1")
        cache.invalidate("k1")
        assert _async_entry(cache, "k1") == [lock, 1]

        cache.put("k1", "v1")
        cache.put("k2", "v2")  # Evicts k1
        assert _async_entry(cache, "k1") == [lock, 1]

        cache.put("k1", "v1")
        await asyncio.sleep(0.1)
        assert cache.get("k1") is _SENTINEL  # expired
        assert cache.get_async_key_lock("k1") is lock


class TestCacheStoresOnlySuccessesSync:
    def test_fallback_value_is_not_cached(self) -> None:
        down = True
        call_count = 0

        @resilient(
            cache=CacheConfig(max_size=10, ttl=60.0),
            fallback=FallbackConfig(handler=lambda exc: "fallback"),
        )
        def fetch(x: int) -> str:
            nonlocal call_count
            call_count += 1
            if down:
                raise ConnectionError("down")
            return "real"

        assert fetch(1) == "fallback"
        down = False
        assert fetch(1) == "real"
        assert fetch(1) == "real"  # the real value is cached
        assert call_count == 2

    def test_result_rejected_on_the_last_attempt_is_not_cached(self) -> None:
        call_count = 0

        @resilient(
            cache=CacheConfig(max_size=10, ttl=60.0),
            retry=RetryConfig(max_attempts=2, delay=0, retry_on_result=lambda r: r == "bad"),
        )
        def fetch(x: int) -> str:
            nonlocal call_count
            call_count += 1
            return "bad" if call_count <= 2 else "good"

        assert fetch(1) == "bad"  # returned to the caller, but never stored
        assert call_count == 2
        assert fetch(1) == "good"
        assert call_count == 3

    def test_result_rejected_with_the_retry_budget_spent_is_not_cached(self) -> None:
        call_count = 0

        @resilient(
            cache=CacheConfig(max_size=10, ttl=60.0),
            retry=RetryConfig(max_attempts=5, delay=0, retry_on_result=lambda r: r == "bad"),
            retry_budget=RetryBudgetConfig(max_retries=1, refill_rate=0.0001),
        )
        def fetch(x: int) -> str:
            nonlocal call_count
            call_count += 1
            return "bad" if call_count <= 2 else "good"

        # One retry is allowed; the second rejected result comes back with attempts left
        assert fetch(1) == "bad"
        assert call_count == 2
        assert fetch(1) == "good"
        assert call_count == 3

    def test_result_rejected_with_the_total_deadline_spent_is_not_cached(self) -> None:
        call_count = 0

        @resilient(
            cache=CacheConfig(max_size=10, ttl=60.0),
            retry=RetryConfig(
                max_attempts=3, delay=5, jitter=False, retry_on_result=lambda r: r == "bad"
            ),
            timeout=TimeoutConfig(seconds=2, total_seconds=1),
        )
        def fetch(x: int) -> str:
            nonlocal call_count
            call_count += 1
            return "bad" if call_count == 1 else "good"

        # The 5s retry wait does not fit in the 1s total: the result comes back at once
        assert fetch(1) == "bad"
        assert call_count == 1
        assert fetch(1) == "good"
        assert call_count == 2

    def test_result_accepted_after_one_rejection_is_cached(self) -> None:
        call_count = 0

        @resilient(
            cache=CacheConfig(max_size=10, ttl=60.0),
            retry=RetryConfig(max_attempts=3, delay=0, retry_on_result=lambda r: r == "bad"),
        )
        def fetch(x: int) -> str:
            nonlocal call_count
            call_count += 1
            return "bad" if call_count == 1 else "good"

        assert fetch(1) == "good"
        assert fetch(1) == "good"
        assert call_count == 2

    def test_none_success_is_cached(self) -> None:
        call_count = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        def fetch(x: int) -> None:
            nonlocal call_count
            call_count += 1

        assert fetch(1) is None
        assert fetch(1) is None
        assert call_count == 1

    def test_circuit_open_fallback_is_not_cached(self) -> None:
        call_count = 0

        @resilient(
            cache=CacheConfig(max_size=10, ttl=60.0),
            circuit_breaker=CircuitBreakerConfig(failure_threshold=5, recovery_timeout=60.0),
            fallback=FallbackConfig(handler=lambda exc: "fallback"),
        )
        def fetch(x: int) -> str:
            nonlocal call_count
            call_count += 1
            return "real"

        breaker = fetch._executor._circuit_breaker  # type: ignore[attr-defined]
        breaker.force_open()
        assert fetch(1) == "fallback"
        assert call_count == 0
        breaker.force_close()
        assert fetch(1) == "real"
        assert call_count == 1


class TestCacheStoresOnlySuccessesAsync:
    async def test_fallback_value_is_not_cached(self) -> None:
        down = True
        call_count = 0

        @resilient(
            cache=CacheConfig(max_size=10, ttl=60.0),
            fallback=FallbackConfig(handler=lambda exc: "fallback"),
        )
        async def fetch(x: int) -> str:
            nonlocal call_count
            call_count += 1
            if down:
                raise ConnectionError("down")
            return "real"

        assert await fetch(1) == "fallback"
        down = False
        assert await fetch(1) == "real"
        assert await fetch(1) == "real"  # the real value is cached
        assert call_count == 2

    async def test_result_rejected_on_the_last_attempt_is_not_cached(self) -> None:
        call_count = 0

        @resilient(
            cache=CacheConfig(max_size=10, ttl=60.0),
            retry=RetryConfig(max_attempts=2, delay=0, retry_on_result=lambda r: r == "bad"),
        )
        async def fetch(x: int) -> str:
            nonlocal call_count
            call_count += 1
            return "bad" if call_count <= 2 else "good"

        assert await fetch(1) == "bad"  # returned to the caller, but never stored
        assert call_count == 2
        assert await fetch(1) == "good"
        assert call_count == 3

    async def test_result_rejected_with_the_retry_budget_spent_is_not_cached(self) -> None:
        call_count = 0

        @resilient(
            cache=CacheConfig(max_size=10, ttl=60.0),
            retry=RetryConfig(max_attempts=5, delay=0, retry_on_result=lambda r: r == "bad"),
            retry_budget=RetryBudgetConfig(max_retries=1, refill_rate=0.0001),
        )
        async def fetch(x: int) -> str:
            nonlocal call_count
            call_count += 1
            return "bad" if call_count <= 2 else "good"

        # One retry is allowed; the second rejected result comes back with attempts left
        assert await fetch(1) == "bad"
        assert call_count == 2
        assert await fetch(1) == "good"
        assert call_count == 3

    async def test_result_rejected_with_the_total_deadline_spent_is_not_cached(self) -> None:
        call_count = 0

        @resilient(
            cache=CacheConfig(max_size=10, ttl=60.0),
            retry=RetryConfig(
                max_attempts=3, delay=5, jitter=False, retry_on_result=lambda r: r == "bad"
            ),
            timeout=TimeoutConfig(seconds=2, total_seconds=1),
        )
        async def fetch(x: int) -> str:
            nonlocal call_count
            call_count += 1
            return "bad" if call_count == 1 else "good"

        # The 5s retry wait does not fit in the 1s total: the result comes back at once
        assert await fetch(1) == "bad"
        assert call_count == 1
        assert await fetch(1) == "good"
        assert call_count == 2

    async def test_result_accepted_after_one_rejection_is_cached(self) -> None:
        call_count = 0

        @resilient(
            cache=CacheConfig(max_size=10, ttl=60.0),
            retry=RetryConfig(max_attempts=3, delay=0, retry_on_result=lambda r: r == "bad"),
        )
        async def fetch(x: int) -> str:
            nonlocal call_count
            call_count += 1
            return "bad" if call_count == 1 else "good"

        assert await fetch(1) == "good"
        assert await fetch(1) == "good"
        assert call_count == 2

    async def test_none_success_is_cached(self) -> None:
        call_count = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def fetch(x: int) -> None:
            nonlocal call_count
            call_count += 1

        assert await fetch(1) is None
        assert await fetch(1) is None
        assert call_count == 1

    async def test_circuit_open_fallback_is_not_cached(self) -> None:
        call_count = 0

        @resilient(
            cache=CacheConfig(max_size=10, ttl=60.0),
            circuit_breaker=CircuitBreakerConfig(failure_threshold=5, recovery_timeout=60.0),
            fallback=FallbackConfig(handler=lambda exc: "fallback"),
        )
        async def fetch(x: int) -> str:
            nonlocal call_count
            call_count += 1
            return "real"

        breaker = fetch._executor._circuit_breaker  # type: ignore[attr-defined]
        breaker.force_open()
        assert await fetch(1) == "fallback"
        assert call_count == 0
        breaker.force_close()
        assert await fetch(1) == "real"
        assert call_count == 1


@pytest.mark.skipif(not _HAS_ASYNC_EXC, reason="needs PyThreadState_SetAsyncExc (CPython)")
class TestKeyLockAfterThreadInterruptSync:
    def test_waiter_interrupted_while_it_waits_gives_the_key_lock_back(self) -> None:
        entered = threading.Event()
        finish = threading.Event()

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        def compute(x: int) -> int:
            entered.set()
            finish.wait(timeout=10)
            return x * 2

        cache = compute._executor._cache  # type: ignore[attr-defined]
        key = _key_of(compute, 5)
        outcomes: list[str] = []

        def wait_for_key() -> None:
            try:
                compute(5)
                for _ in range(1000):  # a pending interrupt surfaces here at the latest
                    pass
                outcomes.append("returned")
            except ResilienceTimeoutError:
                outcomes.append("interrupted")

        holder = threading.Thread(target=compute, args=(5,), daemon=True)
        waiter = threading.Thread(target=wait_for_key, daemon=True)
        holder.start()
        try:
            assert entered.wait(timeout=5)
            lock = cache._key_locks[key][0]
            waiter.start()
            deadline = time.monotonic() + 5
            while cache._key_locks[key][1] < 2 and time.monotonic() < deadline:
                time.sleep(0.005)
            assert cache._key_locks[key][1] == 2
            time.sleep(0.2)  # let the waiter block inside acquire()
            # The interrupt stays pending while the waiter is blocked. It surfaces
            # right after acquire() returned, when the waiter owns the lock.
            assert waiter.ident is not None
            assert _interrupt_thread(waiter.ident) is True
        finally:
            finish.set()
        holder.join(timeout=5)
        waiter.join(timeout=5)
        assert not holder.is_alive()
        assert not waiter.is_alive()

        assert outcomes == ["interrupted"]
        assert len(cache._key_locks) == 0
        assert _free_for_other_threads(lock)
        cache.invalidate(key)
        assert _call_bounded(lambda: compute(5)) == 10

    def test_timed_out_callers_of_a_slow_cached_call_do_not_wedge_the_key(self) -> None:
        release = threading.Event()

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        def lookup(key: str) -> str:
            release.wait(timeout=10)
            return "value"

        @resilient(timeout=TimeoutConfig(seconds=0.2))
        def handler(key: str) -> str:
            return lookup(key)

        cache = lookup._executor._cache  # type: ignore[attr-defined]
        pool = handler._executor._timeout_pool  # type: ignore[attr-defined]
        results: list[Any] = []
        start = threading.Barrier(4)

        def call_handler() -> None:
            start.wait(timeout=10)
            try:
                results.append(handler("k"))
            except Exception as exc:
                results.append(exc)

        callers = [threading.Thread(target=call_handler, daemon=True) for _ in range(4)]
        try:
            for caller in callers:
                caller.start()
            for caller in callers:
                caller.join(timeout=10)
            assert not any(caller.is_alive() for caller in callers)
            # One worker computes, three wait for its key lock; all were interrupted
            assert len(results) == 4
            assert all(isinstance(r, ResilienceTimeoutError) for r in results)

            release.set()
            # The abandoned workers leave one after the other
            deadline = time.monotonic() + 10
            while cache._key_locks and time.monotonic() < deadline:
                time.sleep(0.01)
            assert len(cache._key_locks) == 0
            assert _call_bounded(lambda: lookup("k")) == "value"
        finally:
            release.set()

            # Workers left blocked on a key lock would keep the interpreter from
            # exiting. Only its owner can release the lock, and after a regression
            # that owner is an idle thread of the pool. A pool does not hand work to
            # its idle threads in turn, so each round keeps every thread busy with one
            # job: then the owner gets one too.
            def release_leftovers() -> None:
                for entry in list(cache._key_locks.values()):
                    with contextlib.suppress(RuntimeError):
                        entry[0].release()
                time.sleep(0.05)

            deadline = time.monotonic() + 5
            while cache._key_locks and time.monotonic() < deadline:
                for _ in range(len(pool._threads)):
                    pool.submit(release_leftovers)
                time.sleep(0.1)


class TestCachedSelfCallSync:
    def test_function_that_calls_itself_with_the_same_arguments_returns(self) -> None:
        runs = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        def fetch(x: int) -> int:
            nonlocal runs
            runs += 1
            if runs == 1:
                return fetch(x) + 1
            return x

        result, computing = _call_bounded(lambda: (fetch(5), _computing.get()))
        assert result == 6
        assert runs == 2
        assert computing == frozenset()  # nothing is marked as being computed any more
        assert len(fetch._executor._cache._key_locks) == 0  # type: ignore[attr-defined]
        assert fetch(5) == 6  # the outer result is the stored one
        assert runs == 2

    def test_self_call_on_the_timeout_thread_returns(self) -> None:
        runs = 0

        # The inner call runs on the pool thread of the outer call, which holds the key lock
        @resilient(cache=CacheConfig(max_size=10, ttl=60.0), timeout=TimeoutConfig(seconds=5.0))
        def fetch(x: int) -> int:
            nonlocal runs
            runs += 1
            if runs == 1:
                return fetch(x) + 1
            return x

        assert _call_bounded(lambda: fetch(5), timeout=30.0) == 6
        assert runs == 2
        assert len(fetch._executor._cache._key_locks) == 0  # type: ignore[attr-defined]
        assert fetch(5) == 6
        assert runs == 2

    def test_same_key_is_locked_again_after_the_call_chain_ended(self) -> None:
        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        def fetch(x: int) -> int:
            return len(fetch._executor._cache._key_locks)  # type: ignore[attr-defined]

        cache = fetch._executor._cache  # type: ignore[attr-defined]
        assert fetch(5) == 1
        cache.invalidate(_key_of(fetch, 5))
        assert fetch(5) == 1  # the second computation took the key lock as well


class TestCachedSelfCallAsync:
    async def test_function_that_awaits_itself_with_the_same_arguments_returns(self) -> None:
        runs = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def fetch(x: int) -> int:
            nonlocal runs
            runs += 1
            if runs == 1:
                return await fetch(x) + 1
            return x

        async def scenario() -> tuple[int, Any]:
            return await fetch(5), _computing.get()

        result, computing = await asyncio.wait_for(scenario(), timeout=10)
        assert result == 6
        assert runs == 2
        assert computing == frozenset()  # nothing is marked as being computed any more
        cache = fetch._executor._cache  # type: ignore[attr-defined]
        assert len(cache._async_key_locks) == 0
        assert await fetch(5) == 6  # the outer result is the stored one
        assert runs == 2

    async def test_child_tasks_that_call_with_the_same_arguments_return(self) -> None:
        runs = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def fetch(x: int) -> int:
            nonlocal runs
            runs += 1
            if runs == 1:
                # gather() runs each call in a child task of this call chain
                return sum(await asyncio.gather(fetch(x), fetch(x)))
            await asyncio.sleep(0.01)  # both children are inside at the same time
            return x

        assert await asyncio.wait_for(fetch(5), timeout=10) == 10
        assert runs == 3
        cache = fetch._executor._cache  # type: ignore[attr-defined]
        assert len(cache._async_key_locks) == 0
        assert await fetch(5) == 10
        assert runs == 3

    async def test_same_key_is_locked_again_after_the_call_chain_ended(self) -> None:
        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def fetch(x: int) -> int:
            return len(fetch._executor._cache._async_key_locks)  # type: ignore[attr-defined]

        cache = fetch._executor._cache  # type: ignore[attr-defined]
        assert await fetch(5) == 1
        cache.invalidate(_key_of(fetch, 5))
        assert await fetch(5) == 1  # the second computation took the key lock as well

    async def test_call_closed_from_another_context_gives_the_key_lock_back(self) -> None:
        """A pending task destroyed at exit has its coroutine closed in a foreign context."""

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def paused(x: int) -> None:
            await _Pause()

        cache = paused._executor._cache  # type: ignore[attr-defined]
        coro = paused(5)
        contextvars.copy_context().run(coro.send, None)  # runs up to the pause
        assert len(cache._async_key_locks) == 1
        coro.close()  # from this context, not the one the call started in
        assert len(cache._async_key_locks) == 0


class _Pause:
    """An awaitable that suspends the coroutine once."""

    def __await__(self) -> Generator[None, None, None]:
        yield


class TestAsyncKeyLocksPerEventLoop:
    @pytest.mark.skipif(
        sys.version_info < (3, 10), reason="on 3.9 an asyncio lock needs an event loop when made"
    )
    def test_call_driven_without_asyncio_takes_the_key_lock_and_gives_it_back(self) -> None:
        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def paused(x: int) -> int:
            await _Pause()
            return x * 2

        cache = paused._executor._cache  # type: ignore[attr-defined]
        coro = paused(5)
        coro.send(None)  # driven by hand up to the pause: no event loop is running
        assert list(cache._async_key_locks[_key_of(paused, 5)]) == [None]
        with pytest.raises(StopIteration) as stop:
            coro.send(None)
        assert stop.value.value == 10
        assert len(cache._async_key_locks) == 0

    def test_threads_with_their_own_loops_do_not_wait_for_each_other(self) -> None:
        runs = 0
        guard = threading.Lock()
        # Opens only when the call runs on all four loops at the same time
        inside = threading.Barrier(4)

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def shared(x: int) -> int:
            nonlocal runs
            with guard:
                runs += 1
            inside.wait(timeout=5)
            await asyncio.sleep(0)
            return x * 2

        results: list[Any] = []

        def run_loop() -> None:
            try:
                results.append(asyncio.run(shared(1)))
            except BaseException as exc:
                results.append(exc)

        threads = [threading.Thread(target=run_loop, daemon=True) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        assert not any(thread.is_alive() for thread in threads)

        assert results == [2] * 4
        assert runs == 4  # once per loop: single-flight holds inside a loop only
        cache = shared._executor._cache  # type: ignore[attr-defined]
        assert len(cache._async_key_locks) == 0

    def test_sequential_event_loops_with_contention_in_each(self) -> None:
        runs = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def shared(x: int) -> int:
            nonlocal runs
            runs += 1
            await asyncio.sleep(0.01)
            return x * 2

        cache = shared._executor._cache  # type: ignore[attr-defined]

        async def contend() -> list[int]:
            return list(await asyncio.gather(*(shared(1) for _ in range(5))))

        assert _call_bounded(lambda: asyncio.run(contend())) == [2] * 5
        assert runs == 1
        assert len(cache._async_key_locks) == 0

        cache.invalidate(_key_of(shared, 1))  # cold again for the second loop
        assert _call_bounded(lambda: asyncio.run(contend())) == [2] * 5
        assert runs == 2
        assert len(cache._async_key_locks) == 0

    def test_release_outside_the_event_loop_removes_the_entry(self) -> None:
        """An abandoned call can be closed when its loop no longer runs."""
        cache = AsyncResultCache(CacheConfig(max_size=10, ttl=60.0))

        async def take() -> asyncio.Lock:
            return cache.get_async_key_lock("k1")

        lock = _call_bounded(lambda: asyncio.run(take()))
        assert "k1" in cache._async_key_locks
        cache.release_async_key_lock("k1", lock, held=False)
        assert len(cache._async_key_locks) == 0


class TestCallKey:
    def test_same_function_and_arguments_give_the_same_key(self) -> None:
        def f(x: Any) -> Any:
            return x

        assert _make_call_key(f, (1, "a"), {}) == _make_call_key(f, (1, "a"), {})
        assert _make_call_key(f, (1,), {"b": 2}) == _make_call_key(f, (1,), {"b": 2})
        assert _make_call_key(f, ([1],), {}) == _make_call_key(f, ([1],), {})

    def test_two_functions_never_share_a_key(self) -> None:
        def f(x: Any) -> Any:
            return x

        def g(x: Any) -> Any:
            return x

        assert _make_call_key(f, (1,), {}) != _make_call_key(g, (1,), {})
        assert _make_call_key(f, (), {"x": 1}) != _make_call_key(g, (), {"x": 1})
        assert _make_call_key(f, ([1],), {}) != _make_call_key(g, ([1],), {})

    def test_text_argument_does_not_collide_with_a_text_key(self) -> None:
        def f(x: Any) -> Any:
            return x

        # f(["a"]) is keyed by a text; f("list:['a']") must not land on the same key
        assert _make_call_key(f, (["a"],), {}) != _make_call_key(f, ("list:['a']",), {})

    def test_unhashable_callable_is_keyed_by_identity(self) -> None:
        first, twin = _UnhashableCallable("a"), _UnhashableCallable("a")
        with pytest.raises(TypeError):
            hash(first)
        assert first == twin

        assert _make_call_key(first, (1,), {}) == _make_call_key(first, (1,), {})
        assert _make_call_key(first, (1,), {}) != _make_call_key(twin, (1,), {})
        assert _make_call_key(first, (), {"x": 1}) != _make_call_key(twin, (), {"x": 1})
        hash(_make_call_key(first, (1,), {}))  # the key itself can be stored


class TestSharedCacheKeepsFunctionsApartSync:
    def test_functions_under_one_registry_name_keep_their_own_results(self) -> None:
        registry = ResilienceRegistry()
        registry.register("api", ResilienceConfig(cache=CacheConfig(max_size=10, ttl=60.0)))
        calls: list[str] = []

        @registry.decorator("api")
        def get_user(i: int) -> str:
            calls.append("user")
            return f"user-{i}"

        @registry.decorator("api")
        def get_order(i: int) -> str:
            calls.append("order")
            return f"order-{i}"

        assert get_user(1) == "user-1"
        assert get_order(1) == "order-1"  # not the cached result of get_user(1)
        assert get_user(1) == "user-1"
        assert get_order(1) == "order-1"
        assert calls == ["user", "order"]  # each ran once, then came from the cache

    def test_keyword_and_unhashable_arguments_keep_functions_apart(self) -> None:
        registry = ResilienceRegistry()
        registry.register("api", ResilienceConfig(cache=CacheConfig(max_size=10, ttl=60.0)))

        @registry.decorator("api")
        def first(items: Any = None) -> str:
            return f"first-{items}"

        @registry.decorator("api")
        def second(items: Any = None) -> str:
            return f"second-{items}"

        assert first(items=1) == "first-1"
        assert second(items=1) == "second-1"
        assert first([1]) == "first-[1]"
        assert second([1]) == "second-[1]"

    def test_functions_under_one_name_share_the_size_limit(self) -> None:
        registry = ResilienceRegistry()
        registry.register("api", ResilienceConfig(cache=CacheConfig(max_size=2, ttl=60.0)))

        runs: list[str] = []

        @registry.decorator("api")
        def first(x: int) -> int:
            runs.append(f"first({x})")
            return x

        @registry.decorator("api")
        def second(x: int) -> int:
            runs.append(f"second({x})")
            return -x

        first(1)
        second(1)
        first(2)  # the third entry evicts the oldest one, first(1)
        cache = registry.get_executor("api")._cache  # type: ignore[union-attr]
        assert cache.size == 2
        del runs[:]
        assert second(1) == -1
        assert first(2) == 2
        assert first(1) == 1
        assert runs == ["first(1)"]  # the two newer entries were served from the cache

    def test_functions_with_the_same_name_keep_their_own_results(self) -> None:
        registry = ResilienceRegistry()
        registry.register("api", ResilienceConfig(cache=CacheConfig(max_size=10, ttl=60.0)))

        def make(prefix: str) -> Any:
            @registry.decorator("api")
            def fetch(i: int) -> str:
                return f"{prefix}-{i}"

            return fetch

        users, orders = make("user"), make("order")
        assert users.__qualname__ == orders.__qualname__
        assert users(1) == "user-1"
        assert orders(1) == "order-1"  # the same name, but another function

    def test_bound_methods_are_cached_per_object(self) -> None:
        executor = _SyncExecutor(_CACHE_ONLY)
        runs: list[int] = []

        class Repo:
            def __init__(self, number: int) -> None:
                self.number = number

            def load(self, x: int) -> int:
                runs.append(self.number)
                return self.number * 100 + x

        # Each object is dropped after its call; a later one can get the same address
        results = [executor.execute(Repo(n).load, "load", 1) for n in range(20)]
        assert results == [n * 100 + 1 for n in range(20)]

        repo = Repo(7)
        del runs[:]
        assert executor.execute(repo.load, "load", 1) == 701
        assert executor.execute(repo.load, "load", 1) == 701  # the same object: from the cache
        assert runs == [7]

    def test_decorated_function_keeps_the_arguments_only_key(self) -> None:
        runs = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        def fetch(x: int) -> int:
            nonlocal runs
            runs += 1
            return x * 2

        cache = fetch._executor._cache  # type: ignore[attr-defined]
        assert fetch(5) == 10
        # One function, one cache: an entry is found with the public key builder
        assert cache.get(ResultCache.make_key(5)) == 10
        assert cache.invalidate(ResultCache.make_key(5)) is True
        assert fetch(5) == 10
        assert runs == 2

    def test_unhashable_callable_runs_and_is_cached(self) -> None:
        executor = _SyncExecutor(_CACHE_ONLY)
        runs: list[str] = []

        class Fetch(_UnhashableCallable):
            def __call__(self, x: int) -> str:
                runs.append(self.name)
                return super().__call__(x)

        fetch, twin = Fetch("a"), Fetch("a")
        assert executor.execute(fetch, "fetch", 1) == "a-1"
        assert executor.execute(fetch, "fetch", 1) == "a-1"  # the same object: from the cache
        assert executor.execute(twin, "fetch", 1) == "a-1"  # an equal object is another callable
        assert runs == ["a", "a"]

    def test_short_lived_unhashable_callables_never_share_an_entry(self) -> None:
        executor = _SyncExecutor(_CACHE_ONLY)

        class Plain:
            """Equality without a hash and without a repr of its own."""

            def __init__(self, value: int) -> None:
                self.value = value

            def __eq__(self, other: object) -> bool:
                return isinstance(other, Plain) and other.value == self.value

            def __call__(self) -> int:
                return self.value

        # Each callable is dropped after its call; a later one can get the same address
        assert [executor.execute(Plain(n), "plain") for n in range(50)] == list(range(50))


class TestSharedCacheKeepsFunctionsApartAsync:
    async def test_functions_under_one_registry_name_keep_their_own_results(self) -> None:
        registry = ResilienceRegistry()
        registry.register("api", ResilienceConfig(cache=CacheConfig(max_size=10, ttl=60.0)))
        calls: list[str] = []

        @registry.decorator("api")
        async def get_user(i: int) -> str:
            calls.append("user")
            return f"user-{i}"

        @registry.decorator("api")
        async def get_order(i: int) -> str:
            calls.append("order")
            return f"order-{i}"

        assert await get_user(1) == "user-1"
        assert await get_order(1) == "order-1"  # not the cached result of get_user(1)
        assert await get_user(1) == "user-1"
        assert await get_order(1) == "order-1"
        assert calls == ["user", "order"]  # each ran once, then came from the cache

    async def test_keyword_and_unhashable_arguments_keep_functions_apart(self) -> None:
        registry = ResilienceRegistry()
        registry.register("api", ResilienceConfig(cache=CacheConfig(max_size=10, ttl=60.0)))

        @registry.decorator("api")
        async def first(items: Any = None) -> str:
            return f"first-{items}"

        @registry.decorator("api")
        async def second(items: Any = None) -> str:
            return f"second-{items}"

        assert await first(items=1) == "first-1"
        assert await second(items=1) == "second-1"
        assert await first([1]) == "first-[1]"
        assert await second([1]) == "second-[1]"


class TestAsyncKeyLockBuildFailure:
    def test_failing_lock_constructor_leaves_no_entry(self, monkeypatch: Any) -> None:
        def no_loop() -> None:
            raise RuntimeError("There is no current event loop")

        cache = AsyncResultCache(CacheConfig(max_size=10, ttl=60.0))
        monkeypatch.setattr(asyncio, "Lock", no_loop)

        with pytest.raises(RuntimeError, match="no current event loop"):
            cache.get_async_key_lock("key")
        assert cache._async_key_locks == {}


class TestAsyncKeyLocksOnAClosedLoop:
    def test_loop_closed_with_pending_calls_of_one_key_leaves_no_entry(self) -> None:
        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def fetch(key: str) -> str:
            await asyncio.sleep(3600)
            return key

        cache = fetch._executor._cache  # type: ignore[attr-defined]

        def abandon_a_loop() -> int:
            loop = asyncio.new_event_loop()

            async def main() -> None:
                calls = [asyncio.ensure_future(fetch("k")) for _ in range(3)]
                await asyncio.sleep(0.01)  # one call computes, two wait for its key
                assert not any(call.done() for call in calls)

            loop.run_until_complete(main())
            users = sum(entry[1] for entry in cache._async_key_locks[_key_of(fetch, "k")].values())
            loop.close()  # the pending calls are abandoned, not cancelled
            return users

        assert _call_bounded(abandon_a_loop) == 3
        # The abandoned calls are closed when they are collected. The first one cannot
        # wake the next waiter on a closed loop; the entry must go all the same.
        for _ in range(3):
            gc.collect()
        assert len(cache._async_key_locks) == 0


class TestKeyLockUsersSync:
    def test_each_caller_gives_its_use_back_exactly_once(self) -> None:
        entered = [threading.Event() for _ in range(3)]
        leave = [threading.Event() for _ in range(3)]
        runs = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        def failing(x: int) -> int:
            nonlocal runs
            index = runs
            runs += 1
            entered[index].set()
            leave[index].wait(timeout=10)
            raise ValueError("boom")

        cache = failing._executor._cache  # type: ignore[attr-defined]
        key = _key_of(failing, 5)

        def call() -> None:
            with contextlib.suppress(ValueError):
                failing(5)

        callers = [threading.Thread(target=call, daemon=True) for _ in range(3)]
        try:
            callers[0].start()
            assert entered[0].wait(timeout=10)
            callers[1].start()
            callers[2].start()
            deadline = time.monotonic() + 10
            while cache._key_locks[key][1] < 3 and time.monotonic() < deadline:
                time.sleep(0.005)
            assert cache._key_locks[key][1] == 3  # one computes, two wait for the key

            leave[0].set()  # the first caller fails and leaves
            assert entered[1].wait(timeout=10)
            assert cache._key_locks[key][1] == 2
            leave[1].set()
            assert entered[2].wait(timeout=10)
            assert cache._key_locks[key][1] == 1
            leave[2].set()
            for caller in callers:
                caller.join(timeout=10)
            assert key not in cache._key_locks
        finally:
            for event in leave:
                event.set()

    def test_failed_call_unmarks_its_key(self) -> None:
        runs = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        def fetch(x: int) -> int:
            nonlocal runs
            runs += 1
            if runs == 1:
                raise ValueError("boom")
            return len(fetch._executor._cache._key_locks)  # type: ignore[attr-defined]

        def scenario() -> int:
            with pytest.raises(ValueError, match="boom"):
                fetch(5)
            assert _computing.get() == frozenset()
            return fetch(5)  # the same context takes the key lock again

        assert _call_bounded(scenario) == 1

    def test_same_function_behind_two_caches_takes_both_key_locks(self) -> None:
        nested: list[bool] = []

        def raw(x: int) -> int:
            if not nested:
                nested.append(True)
                return second(x)
            return len(second._executor._cache._key_locks)  # type: ignore[attr-defined]

        first = resilient(cache=CacheConfig(max_size=10, ttl=60.0))(raw)
        second = resilient(cache=CacheConfig(max_size=10, ttl=60.0))(raw)

        # first(5) computes its key and calls second(5): the same function and
        # arguments, but another cache, so the inner call takes its own key lock
        assert _call_bounded(lambda: first(5)) == 1


class TestKeyLockUsersAsync:
    async def test_each_caller_gives_its_use_back_exactly_once(self) -> None:
        entered = [asyncio.Event() for _ in range(3)]
        leave = [asyncio.Event() for _ in range(3)]
        runs = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def failing(x: int) -> int:
            nonlocal runs
            index = runs
            runs += 1
            entered[index].set()
            await leave[index].wait()
            raise ValueError("boom")

        cache = failing._executor._cache  # type: ignore[attr-defined]
        key = _key_of(failing, 5)
        calls = [asyncio.ensure_future(failing(5)) for _ in range(3)]
        try:
            await asyncio.wait_for(entered[0].wait(), timeout=10)
            for _ in range(200):
                if _async_entry(cache, key)[1] == 3:
                    break
                await asyncio.sleep(0.005)
            assert _async_entry(cache, key)[1] == 3  # one computes, two wait for the key

            leave[0].set()  # the first caller fails and leaves
            await asyncio.wait_for(entered[1].wait(), timeout=10)
            assert _async_entry(cache, key)[1] == 2
            leave[1].set()
            await asyncio.wait_for(entered[2].wait(), timeout=10)
            assert _async_entry(cache, key)[1] == 1
            leave[2].set()
            results = await asyncio.gather(*calls, return_exceptions=True)
            assert all(isinstance(result, ValueError) for result in results)
            assert key not in cache._async_key_locks
        finally:
            for call in calls:
                call.cancel()

    async def test_failed_call_unmarks_its_key(self) -> None:
        runs = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def fetch(x: int) -> int:
            nonlocal runs
            runs += 1
            if runs == 1:
                raise ValueError("boom")
            return len(fetch._executor._cache._async_key_locks)  # type: ignore[attr-defined]

        with pytest.raises(ValueError, match="boom"):
            await fetch(5)
        assert _computing.get() == frozenset()
        assert await fetch(5) == 1  # the same task takes the key lock again

    async def test_same_function_behind_two_caches_takes_both_key_locks(self) -> None:
        nested: list[bool] = []

        async def raw(x: int) -> int:
            if not nested:
                nested.append(True)
                return int(await second(x))
            return len(second._executor._cache._async_key_locks)  # type: ignore[attr-defined]

        first = resilient(cache=CacheConfig(max_size=10, ttl=60.0))(raw)
        second = resilient(cache=CacheConfig(max_size=10, ttl=60.0))(raw)

        # The same function and arguments, but another cache: the inner call takes
        # its own key lock
        assert await first(5) == 1


class TestDecoratedAsyncFunctionKey:
    async def test_decorated_function_keeps_the_arguments_only_key(self) -> None:
        runs = 0

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def fetch(x: int) -> int:
            nonlocal runs
            runs += 1
            return x * 2

        cache = fetch._executor._cache  # type: ignore[attr-defined]
        assert await fetch(5) == 10
        # One function, one cache: an entry is found with the public key builder
        assert cache.get(AsyncResultCache.make_key(5)) == 10
        assert cache.invalidate(AsyncResultCache.make_key(5)) is True
        assert await fetch(5) == 10
        assert runs == 2


class TestAsyncKeyLockTableReentry:
    """The garbage collector can finalize an abandoned call while the table lock is held."""

    @pytest.mark.parametrize("same_key", [False, True])
    def test_abandoned_call_finalized_inside_the_table_lock_does_not_hang(
        self, same_key: bool
    ) -> None:
        park = [True]
        parked: list[Any] = []

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def fetch(key: str) -> str:
            if park[0]:
                park[0] = False
                await _Pause()
            return "value"

        cache = fetch._executor._cache  # type: ignore[attr-defined]

        async def scenario() -> str:
            abandoned = fetch("k" if same_key else "other")
            # Runs up to the pause, in a context of its own: the call holds a key lock now
            contextvars.copy_context().run(abandoned.send, None)
            parked.append(abandoned)
            del abandoned
            table = cache._async_key_locks = _HookedTable(cache._async_key_locks)
            assert len(table) == 1
            # The next call is inside the table lock when the parked call loses its last
            # reference. Its cleanup then needs the same lock on this very thread.
            table.after_get = parked.clear
            result = await fetch("k")
            assert parked == []
            return result

        assert _call_bounded(lambda: asyncio.run(scenario())) == "value"
        assert len(cache._async_key_locks) == 0

    def test_abandoned_call_finalized_inside_a_release_does_not_hang(self) -> None:
        parked: list[Any] = []

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def fetch(key: str) -> str:
            if key == "other":
                await _Pause()
            else:
                # The next read of the table is the one in the release of this call
                cache._async_key_locks.after_get = parked.clear
            return "value"

        cache = fetch._executor._cache  # type: ignore[attr-defined]

        async def scenario() -> str:
            abandoned = fetch("other")
            contextvars.copy_context().run(abandoned.send, None)  # holds a key lock now
            parked.append(abandoned)
            del abandoned
            cache._async_key_locks = _HookedTable(cache._async_key_locks)
            result = await fetch("k")
            assert parked == []
            return result

        assert _call_bounded(lambda: asyncio.run(scenario())) == "value"
        assert len(cache._async_key_locks) == 0

    def test_entries_removed_by_finalizers_while_a_release_walks_the_table(self) -> None:
        mode = ["park"]
        parked: list[Any] = []
        loops: list[Any] = []

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def fetch(key: str) -> str:
            if mode[0] == "park":
                await _Pause()
            else:
                # A second parked call, on a third loop: its entry comes after this call's
                mode[0] = "park"
                _call_bounded(lambda: asyncio.run(park_on_this_loop()))
                # The release of this call walks the table of the key. Its first read
                # finalizes both parked calls: one entry it is looking at, one it has
                # not reached yet.
                table = cache._async_key_locks
                table[lock_key] = hooked = _HookedTable(table[lock_key])
                hooked.after_get = parked.clear
            return "value"

        cache = fetch._executor._cache  # type: ignore[attr-defined]
        lock_key = _key_of(fetch, "k")

        async def park_on_this_loop() -> None:
            loops.append(asyncio.get_running_loop())  # kept: its id must stay taken
            abandoned = fetch("k")
            contextvars.copy_context().run(abandoned.send, None)  # holds the key lock
            parked.append(abandoned)

        _call_bounded(lambda: asyncio.run(park_on_this_loop()))
        assert [users for _, users, _ in cache._async_key_locks[lock_key].values()] == [1]

        mode[0] = "live"
        assert _call_bounded(lambda: asyncio.run(fetch("k"))) == "value"
        assert len(loops) == 2
        assert parked == []
        assert len(cache._async_key_locks) == 0

    async def test_collection_inside_the_copy_of_the_table_does_not_break_a_release(self) -> None:
        # Before Python 3.12 the collector runs inside the allocation of a tracked object,
        # so also inside the C code that copies the table of a key. The sweep of the
        # threshold puts one collection on every allocation of a release in turn.
        class Dropper:
            """A garbage cycle whose finalizer gives a use back, as an abandoned call does."""

            def __init__(self, cache: AsyncResultCache, lock: asyncio.Lock) -> None:
                self.cycle = self
                self.cache = cache
                self.lock = lock

            def __del__(self) -> None:
                self.cache.release_async_key_lock("key", self.lock, held=False)

        # 25 entries for each round: the copy of a small table can come from a free list
        # of the allocator, and then no collection can run inside it. Built here, because
        # on Python 3.9 a lock needs the event loop of its thread.
        locks_of_round = [[asyncio.Lock() for _ in range(25)] for _ in range(16)]
        thresholds = gc.get_threshold()
        was_enabled = gc.isenabled()

        def sweep() -> None:
            for offset, locks in enumerate(locks_of_round):
                cache = AsyncResultCache(CacheConfig(max_size=10, ttl=60.0))
                cache._async_key_locks["key"] = {
                    number: [weakref.ref(lock), 1, None] for number, lock in enumerate(locks)
                }
                gc.collect()
                gc.disable()
                Dropper(cache, locks[1])  # garbage at once, finalized only by the collector
                gc.set_threshold(gc.get_count()[0] + offset, 0, 10**9)
                gc.enable()
                try:
                    cache.release_async_key_lock("key", locks[0], held=False)
                finally:
                    gc.disable()
                    gc.set_threshold(*thresholds)
                gc.collect()
                assert len(cache._async_key_locks["key"]) == 23, offset

        try:
            # On its own thread, with a time limit: a table lock that is not re-entrant
            # would wait for itself in here
            _call_bounded(sweep)
        finally:
            gc.set_threshold(*thresholds)
            if was_enabled:
                gc.enable()

    async def test_caller_is_counted_before_its_entry_is_stored(self) -> None:
        cache = AsyncResultCache(CacheConfig(max_size=10, ttl=60.0))
        other, another = asyncio.Lock(), asyncio.Lock()
        per_key = _HookedTable(
            {-1: [weakref.ref(other), 1, None], -2: [weakref.ref(another), 1, None]}
        )
        cache._async_key_locks["key"] = per_key
        # What a release run by the garbage collector can do right after the entry of this
        # caller was stored: give back a use of another entry of the same key
        per_key.after_setitem = lambda: cache.release_async_key_lock("key", other, held=False)

        lock = cache.get_async_key_lock("key")

        assert sorted(key for key in per_key if key < 0) == [-2]
        lock_ref, users, _loop_ref = per_key[id(asyncio.get_running_loop())]
        assert lock_ref() is lock
        assert users == 1

    async def test_entry_is_stored_again_when_the_table_of_its_key_was_dropped(self) -> None:
        cache = AsyncResultCache(CacheConfig(max_size=10, ttl=60.0))
        table = cache._async_key_locks = _HookedTable()  # type: ignore[assignment]
        # What a release run by the garbage collector can do right after the table of
        # the key was fetched: that table had no entry in use, so it is dropped
        table.after_setdefault = lambda: table.pop("key")

        lock = cache.get_async_key_lock("key")
        assert _async_entry(cache, "key") == [lock, 1]
        cache.release_async_key_lock("key", lock, held=False)
        assert table == {}


class TestAsyncKeyLocksAcrossLoops:
    def test_loop_closed_right_after_a_hand_over_leaves_no_entry(self) -> None:
        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def fetch(key: str) -> str:
            await asyncio.sleep(0.01)
            return key

        cache = fetch._executor._cache  # type: ignore[attr-defined]

        def abandon_a_loop() -> None:
            loop = asyncio.new_event_loop()

            async def main() -> None:
                calls = [asyncio.ensure_future(fetch("k")) for _ in range(5)]
                # Leaves when the first call is done: it has handed the key lock to a
                # waiter that never gets to run, and more waiters queue behind that one
                await calls[0]

            loop.run_until_complete(main())
            loop.close()  # the pending calls are abandoned, not cancelled

        _call_bounded(abandon_a_loop)
        # The table holds the lock weakly, so nothing keeps the abandoned waiters alive:
        # they are collected and their entry goes with them
        for _ in range(4):
            gc.collect()
        assert len(cache._async_key_locks) == 0

    # The loop is dropped unclosed on purpose. Its ResourceWarning names the loop, and a
    # recorded warning would keep the loop alive on Python 3.15.
    @pytest.mark.filterwarnings("ignore::ResourceWarning")
    def test_loop_dropped_without_close_is_not_kept_alive(self) -> None:
        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def fetch(key: str) -> str:
            await asyncio.sleep(3600)
            return key

        cache = fetch._executor._cache  # type: ignore[attr-defined]

        def drop_a_loop() -> Any:
            loop = asyncio.new_event_loop()

            async def main() -> None:
                calls = [asyncio.ensure_future(fetch("k")) for _ in range(3)]
                await asyncio.sleep(0.01)  # one call computes, two wait for its key
                assert not any(call.done() for call in calls)

            loop.run_until_complete(main())
            assert len(cache._async_key_locks) == 1
            # The loop is dropped here: not closed, its calls still pending
            return weakref.ref(loop)

        loop_ref = _call_bounded(drop_a_loop)
        for _ in range(4):
            gc.collect()
        assert loop_ref() is None
        assert len(cache._async_key_locks) == 0

    async def test_loop_type_without_weak_references_is_accepted(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class SlottedLoop:
            __slots__ = ()

            def is_closed(self) -> bool:
                return False

        loop = SlottedLoop()
        monkeypatch.setattr(asyncio, "get_running_loop", lambda: loop)
        cache = AsyncResultCache(CacheConfig(max_size=10, ttl=60.0))

        lock = cache.get_async_key_lock("key")
        assert cache.get_async_key_lock("key") is lock  # the second caller joins the entry
        assert _async_entry(cache, "key") == [lock, 2]
        cache.release_async_key_lock("key", lock, held=False)
        cache.release_async_key_lock("key", lock, held=False)
        assert cache._async_key_locks == {}

    async def test_release_drops_an_entry_whose_lock_is_gone(self) -> None:
        cache = AsyncResultCache(CacheConfig(max_size=10, ttl=60.0))
        # What collected calls leave behind when their releases could not find their
        # lock any more: a counted entry whose lock is gone
        gone = asyncio.Lock()
        dead_ref = weakref.ref(gone)
        del gone
        loop = asyncio.get_running_loop()
        cache._async_key_locks["key"] = {id(loop): [dead_ref, 2, weakref.ref(loop)]}

        cache.release_async_key_lock("key", asyncio.Lock(), held=False)
        assert cache._async_key_locks == {}

    async def test_entry_left_under_the_id_of_another_loop_is_not_used(self) -> None:
        cache = AsyncResultCache(CacheConfig(max_size=10, ttl=60.0))

        class Gone:
            """Stands in for a loop that was collected: only its weak reference is left."""

        gone = Gone()
        gone_ref = weakref.ref(gone)
        del gone
        gc.collect()
        assert gone_ref() is None
        # What a loop that is gone can leave behind when the program still holds one of
        # its calls: a held lock, filed under an id that this loop now has
        stale = asyncio.Lock()
        stale_entry = [weakref.ref(stale), 1, gone_ref]
        cache._async_key_locks["key"] = {id(asyncio.get_running_loop()): stale_entry}

        lock = cache.get_async_key_lock("key")
        assert lock is not stale
        assert _async_entry(cache, "key") == [lock, 1]
        cache.release_async_key_lock("key", lock, held=False)
        assert cache._async_key_locks == {}

    def test_entry_of_a_live_loop_survives_another_loop_using_the_key(self) -> None:
        entered = threading.Event()
        gates: list[asyncio.Event] = []
        loops: list[asyncio.AbstractEventLoop] = []

        @resilient(cache=CacheConfig(max_size=10, ttl=60.0))
        async def fetch(key: str) -> str:
            if not entered.is_set():
                # The first call parks on its own loop until the test lets it go
                gates.append(asyncio.Event())
                loops.append(asyncio.get_running_loop())
                entered.set()
                await gates[0].wait()
            return key

        cache = fetch._executor._cache  # type: ignore[attr-defined]
        key = _key_of(fetch, "k")
        first = threading.Thread(target=lambda: asyncio.run(fetch("k")), daemon=True)
        first.start()
        try:
            assert entered.wait(timeout=10)
            assert [entry[1] for entry in cache._async_key_locks[key].values()] == [1]

            # Another loop computes the same key and leaves: the parked call keeps its entry
            assert _call_bounded(lambda: asyncio.run(fetch("k"))) == "k"
            assert list(cache._async_key_locks[key]) == [id(loops[0])]
            assert [entry[1] for entry in cache._async_key_locks[key].values()] == [1]
        finally:
            if gates:
                loops[0].call_soon_threadsafe(gates[0].set)
            first.join(timeout=10)
        assert not first.is_alive()
        assert len(cache._async_key_locks) == 0
