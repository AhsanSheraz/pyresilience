"""Tests for timeout functionality."""

from __future__ import annotations

import asyncio
import contextvars
import ctypes
import gc
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any, Callable, Optional

import pytest

import pyresilience._executor as executor_module
from pyresilience import (
    EventType,
    ResilienceConfig,
    ResilienceEvent,
    TimeoutConfig,
    resilience_context,
    resilient,
)
from pyresilience._exceptions import ResilienceTimeoutError
from pyresilience._executor import (
    _HAS_ASYNC_EXC,
    _custom_pools,
    _interrupt_thread,
    _SyncExecutor,
)


class TestTimeoutSync:
    def test_completes_within_timeout(self) -> None:
        @resilient(timeout=TimeoutConfig(seconds=1.0))
        def fast_func() -> str:
            return "fast"

        assert fast_func() == "fast"

    def test_exceeds_timeout(self) -> None:
        @resilient(timeout=TimeoutConfig(seconds=0.1))
        def slow_func() -> str:
            time.sleep(2)
            return "slow"

        with pytest.raises(TimeoutError):
            slow_func()

    def test_timeout_event_emitted(self) -> None:
        events: list[ResilienceEvent] = []

        @resilient(
            timeout=TimeoutConfig(seconds=0.1),
            listeners=[events.append],
        )
        def slow_func() -> str:
            time.sleep(2)
            return "slow"

        with pytest.raises(TimeoutError):
            slow_func()

        event_types = [e.event_type for e in events]
        assert EventType.TIMEOUT in event_types


class TestTimeoutAsync:
    @pytest.mark.asyncio
    async def test_async_completes_within_timeout(self) -> None:
        @resilient(timeout=TimeoutConfig(seconds=1.0))
        async def fast_func() -> str:
            return "fast"

        assert await fast_func() == "fast"

    @pytest.mark.asyncio
    async def test_async_exceeds_timeout(self) -> None:
        @resilient(timeout=TimeoutConfig(seconds=0.1))
        async def slow_func() -> str:
            await asyncio.sleep(2)
            return "slow"

        with pytest.raises(TimeoutError):
            await slow_func()


class TestCustomPoolSize:
    def test_custom_timeout_pool_size(self) -> None:
        """Test custom ThreadPoolExecutor pool size."""

        @resilient(timeout=TimeoutConfig(seconds=5.0, pool_size=2))
        def fast() -> str:
            return "ok"

        assert fast() == "ok"


class TestTimeoutCancellation:
    def test_timeout_attempts_thread_interrupt(self) -> None:
        """Timeout uses best-effort thread interruption via PyThreadState_SetAsyncExc."""
        import threading

        interrupted = threading.Event()

        @resilient(timeout=TimeoutConfig(seconds=0.1))
        def long_running() -> str:
            try:
                # Busy-wait in Python bytecode (interruptible)
                while True:
                    _ = 1 + 1
            except BaseException:
                interrupted.set()
                raise
            return "done"

        with pytest.raises(TimeoutError):
            long_running()

        # Give the thread a moment to receive the async exception
        interrupted.wait(timeout=1.0)
        # On CPython, the thread should be interrupted
        import ctypes

        if hasattr(ctypes, "pythonapi"):
            assert interrupted.is_set()

    def test_timeout_preserves_exception_chain(self) -> None:
        """Timeout error chains to the original TimeoutError."""
        from pyresilience._exceptions import ResilienceTimeoutError

        @resilient(timeout=TimeoutConfig(seconds=0.05))
        def slow() -> str:
            time.sleep(2)
            return "done"

        with pytest.raises(ResilienceTimeoutError) as exc_info:
            slow()
        assert exc_info.value.__cause__ is not None


class TestPerAttemptTimeoutSync:
    def test_per_attempt_true_each_attempt_gets_full_timeout(self) -> None:
        """per_attempt=True (default): each retry attempt gets the full timeout."""
        from pyresilience import RetryConfig

        call_count = 0

        @resilient(
            retry=RetryConfig(max_attempts=3, delay=0.01, jitter=False),
            timeout=TimeoutConfig(seconds=0.3, per_attempt=True),
        )
        def my_func() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                # Sleep less than timeout — should succeed on each attempt
                time.sleep(0.05)
                raise ValueError("retry me")
            return "ok"

        assert my_func() == "ok"
        assert call_count == 3

    def test_per_attempt_false_total_budget_shared(self) -> None:
        """per_attempt=False: total timeout shared across attempts, later attempts get less time."""
        from pyresilience import RetryConfig
        from pyresilience._exceptions import ResilienceTimeoutError

        call_count = 0

        @resilient(
            retry=RetryConfig(max_attempts=5, delay=0.01, jitter=False),
            timeout=TimeoutConfig(seconds=0.2, per_attempt=False),
        )
        def my_func() -> str:
            nonlocal call_count
            call_count += 1
            time.sleep(0.1)
            raise ValueError("retry me")

        # With 0.2s total budget and each attempt using ~0.1s + 0.01s delay,
        # we should run out of budget before all 5 attempts
        with pytest.raises((ValueError, ResilienceTimeoutError)):
            my_func()

        assert call_count < 5

    def test_per_attempt_false_deadline_exceeded_raises(self) -> None:
        """per_attempt=False: raises ResilienceTimeoutError when total budget is exhausted."""
        from pyresilience import RetryConfig
        from pyresilience._exceptions import ResilienceTimeoutError

        call_count = 0

        @resilient(
            retry=RetryConfig(max_attempts=10, delay=0.01, jitter=False),
            timeout=TimeoutConfig(seconds=0.15, per_attempt=False),
        )
        def my_func() -> str:
            nonlocal call_count
            call_count += 1
            time.sleep(0.08)
            raise ValueError("retry me")

        with pytest.raises((ValueError, ResilienceTimeoutError)):
            my_func()

        # Should not use all 10 attempts due to budget constraint
        assert call_count < 10


class TestPerAttemptTimeoutAsync:
    @pytest.mark.asyncio
    async def test_async_per_attempt_true_each_attempt_gets_full_timeout(self) -> None:
        """Async per_attempt=True: each attempt gets the full timeout."""
        from pyresilience import RetryConfig

        call_count = 0

        @resilient(
            retry=RetryConfig(max_attempts=3, delay=0.01, jitter=False),
            timeout=TimeoutConfig(seconds=0.3, per_attempt=True),
        )
        async def my_func() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                await asyncio.sleep(0.05)
                raise ValueError("retry me")
            return "ok"

        assert await my_func() == "ok"
        assert call_count == 3

    @pytest.mark.asyncio
    async def test_async_per_attempt_false_total_budget_shared(self) -> None:
        """Async per_attempt=False: total timeout shared across attempts."""
        from pyresilience import RetryConfig
        from pyresilience._exceptions import ResilienceTimeoutError

        call_count = 0

        @resilient(
            retry=RetryConfig(max_attempts=5, delay=0.01, jitter=False),
            timeout=TimeoutConfig(seconds=0.2, per_attempt=False),
        )
        async def my_func() -> str:
            nonlocal call_count
            call_count += 1
            await asyncio.sleep(0.1)
            raise ValueError("retry me")

        with pytest.raises((ValueError, ResilienceTimeoutError)):
            await my_func()

        assert call_count < 5


class TestTimeoutConfigValidation:
    def test_seconds_must_be_positive(self) -> None:
        with pytest.raises(ValueError, match="seconds must be > 0"):
            TimeoutConfig(seconds=0)

    def test_pool_size_must_be_positive(self) -> None:
        with pytest.raises(ValueError, match="pool_size must be >= 1"):
            TimeoutConfig(pool_size=0)


class TestTimeoutContextSync:
    def test_caller_context_var_is_visible_in_timed_call(self) -> None:
        request_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
            "test_timeout_request_id", default=None
        )

        @resilient(timeout=TimeoutConfig(seconds=2.0))
        def read_var() -> Optional[str]:
            return request_id.get()

        token = request_id.set("req-42")
        try:
            assert read_var() == "req-42"
        finally:
            request_id.reset(token)

    def test_resilience_context_is_visible_in_timed_call(self) -> None:
        @resilient(timeout=TimeoutConfig(seconds=2.0))
        def read_context() -> Optional[dict[str, Any]]:
            return resilience_context.get()

        token = resilience_context.set({"trace_id": "abc"})
        try:
            assert read_context() == {"trace_id": "abc"}
        finally:
            resilience_context.reset(token)


def _call_from_threads(fn: Callable[[], Any], count: int) -> tuple[list[Any], list[float]]:
    """Call fn from `count` threads at once; return each result (or error) and run time."""
    results: list[Any] = [None] * count
    elapsed: list[float] = [0.0] * count
    barrier = threading.Barrier(count)

    def worker(index: int) -> None:
        barrier.wait()
        start = time.monotonic()
        try:
            results[index] = fn()
        except Exception as exc:
            results[index] = exc
        elapsed[index] = time.monotonic() - start

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads)
    return results, elapsed


class TestTimeoutPoolSync:
    def test_default_pool_size_is_64(self) -> None:
        assert TimeoutConfig().pool_size == 64

    def test_64_concurrent_callers_all_succeed(self) -> None:
        # The barrier only opens when 64 calls are inside at the same time: a pool
        # with fewer threads leaves it closed and every call fails
        inside = threading.Barrier(64)

        @resilient(timeout=TimeoutConfig(seconds=15.0))
        def work() -> str:
            inside.wait(timeout=10)
            return "ok"

        results, _ = _call_from_threads(work, 64)
        assert results == ["ok"] * 64

    def test_pool_size_caps_concurrent_calls(self) -> None:
        guard = threading.Lock()
        active = 0
        peak = 0

        @resilient(timeout=TimeoutConfig(seconds=0.6, pool_size=2))
        def work() -> str:
            nonlocal active, peak
            with guard:
                active += 1
                peak = max(peak, active)
            try:
                time.sleep(0.4)
            finally:
                with guard:
                    active -= 1
            return "ok"

        results, elapsed = _call_from_threads(work, 4)
        # Two callers get a thread at once. The other two wait 0.4s for one, and the
        # wait counts against their 0.6s timeout, so they cannot finish in time.
        assert results.count("ok") == 2
        assert sum(isinstance(r, ResilienceTimeoutError) for r in results) == 2
        assert peak == 2
        # Nobody hangs: every caller has its answer soon after the timeout
        assert max(elapsed) < 3.0

    def test_caller_without_a_free_thread_times_out_and_never_runs(self) -> None:
        release = threading.Event()
        started = 0

        @resilient(timeout=TimeoutConfig(seconds=0.2, pool_size=1))
        def work() -> str:
            nonlocal started
            started += 1
            release.wait(timeout=10)
            return "ok"

        try:
            results, elapsed = _call_from_threads(work, 3)
        finally:
            release.set()
        assert all(isinstance(r, ResilienceTimeoutError) for r in results)
        assert max(elapsed) < 3.0
        # Let the single worker go through everything that was queued: a call that
        # was not cancelled would run now
        work._executor._timeout_pool.shutdown(wait=True)  # type: ignore[attr-defined]
        assert started == 1

    def test_stuck_call_does_not_block_the_next_call(self) -> None:
        stuck = True

        @resilient(timeout=TimeoutConfig(seconds=0.3, pool_size=2))
        def work() -> str:
            if stuck:
                time.sleep(1.0)  # a blocking C call: it cannot be interrupted
            return "ok"

        with pytest.raises(ResilienceTimeoutError):
            work()
        stuck = False
        assert work() == "ok"

    def test_dropped_executors_leave_no_pool_registered(self) -> None:
        config = ResilienceConfig(timeout=TimeoutConfig(seconds=1.0))
        gc.collect()
        before = len(_custom_pools)
        live = [_SyncExecutor(config) for _ in range(3)]
        for _ in range(50):
            _SyncExecutor(config)
        gc.collect()
        assert len(_custom_pools) <= before + len(live)
        assert all(executor._timeout_pool in _custom_pools for executor in live)


class _TimeoutOnCue:
    """Stands in for a timeout pool: each result() waits for `cue`, then reports a timeout.

    The timeout branch of the executor then runs at a known moment instead of at
    whatever moment the clock picks.
    """

    def __init__(self, pool: ThreadPoolExecutor, cue: Callable[[Future[Any]], Any]) -> None:
        self._pool = pool
        self._cue = cue

    def submit(self, fn: Callable[..., Any], *args: Any) -> _TimeoutOnCueFuture:
        return _TimeoutOnCueFuture(self._pool.submit(fn, *args), self._cue)


class _TimeoutOnCueFuture:
    def __init__(self, future: Future[Any], cue: Callable[[Future[Any]], Any]) -> None:
        self._future = future
        self._cue = cue

    def result(self, timeout: Optional[float] = None) -> Any:
        self._cue(self._future)
        raise FuturesTimeoutError()

    def cancel(self) -> bool:
        return self._future.cancel()


class TestTimeoutInterruptGuardSync:
    def test_call_that_finished_before_the_timeout_branch_is_not_interrupted(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sent: list[int] = []

        def record(thread_id: int) -> bool:
            sent.append(thread_id)
            return True

        monkeypatch.setattr(executor_module, "_interrupt_thread", record)

        @resilient(timeout=TimeoutConfig(seconds=5.0, pool_size=1))
        def quick() -> str:
            return "ok"

        executor = quick._executor  # type: ignore[attr-defined]
        pool = executor._timeout_pool
        # The timeout is reported only after the call has returned on its worker
        executor._timeout_pool = _TimeoutOnCue(pool, lambda future: future.result(timeout=10))
        try:
            with pytest.raises(ResilienceTimeoutError):
                quick()
        finally:
            executor._timeout_pool = pool

        # The worker is idle again: an interrupt now would hit the pool's own loop
        assert sent == []
        assert quick() == "ok"
        threads = list(pool._threads)
        assert threads
        assert all(thread.is_alive() for thread in threads)

    def test_call_still_running_at_the_timeout_is_interrupted_once(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        started = threading.Event()
        release = threading.Event()
        workers: list[int] = []
        sent: list[int] = []
        futures: list[Future[Any]] = []
        ended_under_the_guard: list[bool] = []

        def record(thread_id: int) -> bool:
            sent.append(thread_id)
            release.set()
            # The body returns now, but the interrupt is sent under the guard lock
            # and the call needs that lock to end: it cannot end before we return
            time.sleep(0.3)
            ended_under_the_guard.append(futures[0].done())
            return True

        monkeypatch.setattr(executor_module, "_interrupt_thread", record)

        @resilient(timeout=TimeoutConfig(seconds=5.0, pool_size=1))
        def blocked() -> str:
            workers.append(threading.get_ident())
            started.set()
            release.wait(timeout=10)
            return "late"

        def cue(future: Future[Any]) -> None:
            futures.append(future)
            started.wait(timeout=10)

        executor = blocked._executor  # type: ignore[attr-defined]
        pool = executor._timeout_pool
        # The timeout is reported while the call is inside its body
        executor._timeout_pool = _TimeoutOnCue(pool, cue)
        try:
            with pytest.raises(ResilienceTimeoutError):
                blocked()
        finally:
            release.set()
            executor._timeout_pool = pool

        assert len(workers) == 1
        assert sent == workers
        assert ended_under_the_guard == [False]
        pool.shutdown(wait=True)


class TestInterruptThread:
    @pytest.mark.skipif(not _HAS_ASYNC_EXC, reason="needs PyThreadState_SetAsyncExc (CPython)")
    def test_api_error_is_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def broken(*args: Any) -> int:
            raise RuntimeError("no such thread state")

        monkeypatch.setattr(ctypes.pythonapi, "PyThreadState_SetAsyncExc", broken)
        assert _interrupt_thread(threading.get_ident()) is False

    def test_returns_false_without_the_api(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(executor_module, "_HAS_ASYNC_EXC", False)
        assert _interrupt_thread(threading.get_ident()) is False
