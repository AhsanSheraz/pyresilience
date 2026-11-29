"""Tests for graceful shutdown infrastructure."""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from typing import Any, Callable, Generator

import pytest

import pyresilience._executor as _exec_mod
from pyresilience import TimeoutConfig, resilient
from pyresilience._executor import enable_in_flight_tracking, get_in_flight_count, shutdown


def _reset_shutdown_state() -> None:
    """Reset module-level shutdown globals to clean state."""
    _exec_mod._shutting_down = False
    _exec_mod._tracking_enabled = False
    _exec_mod._in_flight_count = 0


class TestGetInFlightCount:
    def setup_method(self) -> None:
        _reset_shutdown_state()
        enable_in_flight_tracking()

    def teardown_method(self) -> None:
        _reset_shutdown_state()

    def test_returns_zero_when_idle(self) -> None:
        assert get_in_flight_count() == 0

    def test_increments_during_call(self) -> None:
        seen_count = 0
        barrier = threading.Event()
        done = threading.Event()

        @resilient()
        def slow_func() -> str:
            nonlocal seen_count
            seen_count = get_in_flight_count()
            barrier.set()
            done.wait(timeout=5.0)
            return "ok"

        t = threading.Thread(target=slow_func)
        t.start()

        barrier.wait(timeout=5.0)
        assert seen_count >= 1

        done.set()
        t.join(timeout=5.0)

    def test_returns_zero_after_call_completes(self) -> None:
        @resilient()
        def quick_func() -> str:
            return "done"

        quick_func()
        assert get_in_flight_count() == 0

    def test_tracks_multiple_concurrent_calls(self) -> None:
        max_seen = 0
        lock = threading.Lock()
        all_started = threading.Barrier(3, timeout=5.0)
        release = threading.Event()

        @resilient()
        def concurrent_func() -> str:
            nonlocal max_seen
            all_started.wait()
            current = get_in_flight_count()
            with lock:
                if current > max_seen:
                    max_seen = current
            release.wait(timeout=5.0)
            return "ok"

        threads = [threading.Thread(target=concurrent_func) for _ in range(3)]
        for t in threads:
            t.start()

        # Wait a bit for all threads to reach the barrier
        time.sleep(0.1)
        release.set()

        for t in threads:
            t.join(timeout=5.0)

        assert max_seen >= 2  # At least 2 concurrent calls seen

    def test_tracking_disabled_by_default(self) -> None:
        """Without enable_in_flight_tracking(), count stays 0."""
        _reset_shutdown_state()  # Disables tracking

        @resilient()
        def func() -> str:
            return "ok"

        func()
        assert get_in_flight_count() == 0


class TestShutdown:
    def setup_method(self) -> None:
        _reset_shutdown_state()

    def teardown_method(self) -> None:
        _reset_shutdown_state()

    def test_returns_true_when_no_calls_in_progress(self) -> None:
        result = shutdown(wait=True, timeout=5.0)
        assert result is True

    def test_returns_true_after_calls_drain(self) -> None:
        enable_in_flight_tracking()
        done = threading.Event()

        @resilient()
        def slow_func() -> str:
            done.wait(timeout=5.0)
            return "ok"

        t = threading.Thread(target=slow_func)
        t.start()

        # Give the call time to start
        time.sleep(0.05)
        assert get_in_flight_count() >= 1

        # Release the call so it drains
        done.set()
        t.join(timeout=5.0)

        result = shutdown(wait=True, timeout=5.0)
        assert result is True

    def test_returns_false_on_timeout(self) -> None:
        enable_in_flight_tracking()
        release = threading.Event()

        @resilient()
        def blocking_func() -> str:
            release.wait(timeout=10.0)
            return "ok"

        t = threading.Thread(target=blocking_func)
        t.start()

        # Give the call time to start
        time.sleep(0.05)

        result = shutdown(wait=True, timeout=0.1)
        assert result is False

        # Clean up
        release.set()
        t.join(timeout=5.0)

    def test_sets_shutting_down_flag(self) -> None:
        assert _exec_mod._shutting_down is False
        shutdown(wait=True, timeout=1.0)
        assert _exec_mod._shutting_down is True

    def test_shutdown_without_wait(self) -> None:
        result = shutdown(wait=False, timeout=1.0)
        assert result is True

    def test_shutdown_enables_tracking(self) -> None:
        """shutdown() automatically enables in-flight tracking."""
        assert _exec_mod._tracking_enabled is False
        shutdown(wait=True, timeout=1.0)
        assert _exec_mod._tracking_enabled is True

    def test_failing_call_is_not_left_in_flight(self) -> None:
        enable_in_flight_tracking()

        @resilient()
        def boom() -> str:
            raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            boom()
        assert get_in_flight_count() == 0
        assert shutdown(wait=True, timeout=1.0) is True

    def test_shutdown_without_a_time_limit_waits_for_the_call(self) -> None:
        started = threading.Event()
        release = threading.Event()

        @resilient()
        def slow() -> str:
            started.set()
            release.wait(timeout=5.0)
            return "done"

        enable_in_flight_tracking()
        worker = threading.Thread(target=slow, daemon=True)
        worker.start()
        assert started.wait(timeout=5.0)
        outcome: list[bool] = []

        def wait_without_limit() -> None:
            outcome.append(shutdown(wait=True, timeout=None))  # type: ignore[arg-type]

        # On its own thread, so that a shutdown() that never returns fails the test
        waiter = threading.Thread(target=wait_without_limit, daemon=True)
        waiter.start()
        try:
            waiter.join(timeout=0.1)
            assert waiter.is_alive()  # the call still runs: shutdown() waits for it
            release.set()
            waiter.join(timeout=10.0)
            assert outcome == [True]
            assert get_in_flight_count() == 0
        finally:
            release.set()
            worker.join(timeout=5.0)

    def test_gap_between_two_calls_counts_as_drained(self) -> None:
        stop = threading.Event()
        first_started = threading.Event()

        @resilient()
        def brief() -> None:
            first_started.set()
            time.sleep(0.02)

        def call_back_to_back() -> None:
            while not stop.is_set():
                brief()

        enable_in_flight_tracking()
        worker = threading.Thread(target=call_back_to_back, daemon=True)
        worker.start()
        assert first_started.wait(timeout=5.0)
        outcome: list[bool] = []
        waiter = threading.Thread(
            target=lambda: outcome.append(shutdown(wait=True, timeout=5.0)), daemon=True
        )
        waiter.start()
        try:
            # After every call the count is back at 0 for a moment. That is enough, as it
            # was when shutdown() waited on an event
            waiter.join(timeout=2.0)
            assert outcome == [True]
        finally:
            stop.set()
            worker.join(timeout=5.0)
            waiter.join(timeout=10.0)

    @pytest.mark.parametrize("timeout", [0, -1.0, float("nan")])
    def test_timeout_that_leaves_no_time_gives_up_at_once(self, timeout: float) -> None:
        started = threading.Event()
        release = threading.Event()

        @resilient()
        def blocking() -> None:
            started.set()
            release.wait(timeout=10.0)

        assert shutdown(wait=True, timeout=timeout) is True  # nothing in flight: no wait
        worker = threading.Thread(target=blocking, daemon=True)
        worker.start()
        assert started.wait(timeout=5.0)
        outcome: list[bool] = []
        # On its own thread, so that a shutdown() that waits fails the test
        waiter = threading.Thread(
            target=lambda: outcome.append(shutdown(wait=True, timeout=timeout)), daemon=True
        )
        waiter.start()
        try:
            waiter.join(timeout=2.0)
            assert outcome == [False]
        finally:
            release.set()
            worker.join(timeout=5.0)
            waiter.join(timeout=5.0)

    def test_shutdown_without_wait_does_not_wait_for_a_running_call(self) -> None:
        started = threading.Event()
        release = threading.Event()

        @resilient()
        def blocking() -> None:
            started.set()
            release.wait(timeout=10.0)

        enable_in_flight_tracking()
        worker = threading.Thread(target=blocking, daemon=True)
        worker.start()
        assert started.wait(timeout=5.0)
        outcome: list[bool] = []
        waiter = threading.Thread(
            target=lambda: outcome.append(shutdown(wait=False, timeout=5.0)), daemon=True
        )
        waiter.start()
        try:
            waiter.join(timeout=2.0)
            assert outcome == [True]
            assert get_in_flight_count() == 1
        finally:
            release.set()
            worker.join(timeout=5.0)
            waiter.join(timeout=10.0)

    def test_shutdown_closes_the_timeout_pool_of_a_sync_function(self) -> None:
        @resilient(timeout=TimeoutConfig(seconds=5.0))
        def timed() -> str:
            return "ok"

        assert timed() == "ok"
        assert shutdown(wait=True, timeout=1.0) is True
        with pytest.raises(RuntimeError, match="after shutdown"):
            timed()

    def test_call_started_before_tracking_is_not_counted_down(self) -> None:
        started = [threading.Event(), threading.Event()]
        release = [threading.Event(), threading.Event()]

        @resilient()
        def blocking(index: int) -> None:
            started[index].set()
            release[index].wait(timeout=10.0)

        first = threading.Thread(target=blocking, args=(0,), daemon=True)
        first.start()
        assert started[0].wait(timeout=5.0)  # runs before tracking is on: not counted
        enable_in_flight_tracking()
        second = threading.Thread(target=blocking, args=(1,), daemon=True)
        second.start()
        try:
            assert started[1].wait(timeout=5.0)
            assert get_in_flight_count() == 1
            release[0].set()
            first.join(timeout=5.0)
            assert get_in_flight_count() == 1  # the end of the first call is not counted
        finally:
            release[0].set()
            release[1].set()
            first.join(timeout=5.0)
            second.join(timeout=5.0)
        assert get_in_flight_count() == 0

    def test_count_never_goes_below_zero(self) -> None:
        enable_in_flight_tracking()
        _exec_mod._track_call_end()  # an end without a start, as after a reset
        assert get_in_flight_count() == 0

    def test_call_is_counted_while_it_runs(self) -> None:
        enable_in_flight_tracking()
        barrier = threading.Event()
        release = threading.Event()

        @resilient()
        def func() -> str:
            barrier.set()
            release.wait(timeout=5.0)
            return "ok"

        t = threading.Thread(target=func)
        t.start()

        barrier.wait(timeout=5.0)
        assert get_in_flight_count() == 1

        release.set()
        t.join(timeout=5.0)

        assert get_in_flight_count() == 0


class TestShutdownAsync:
    @pytest.mark.asyncio
    async def test_async_call_tracks_in_flight(self) -> None:
        """Async calls should also be tracked by the in-flight counter."""
        _reset_shutdown_state()
        enable_in_flight_tracking()

        try:

            @resilient()
            async def async_func() -> str:
                return "ok"

            await async_func()
            assert get_in_flight_count() == 0
        finally:
            _reset_shutdown_state()

    async def test_failing_async_call_is_not_left_in_flight(self) -> None:
        _reset_shutdown_state()
        enable_in_flight_tracking()

        try:

            @resilient()
            async def boom() -> str:
                raise ValueError("boom")

            with pytest.raises(ValueError, match="boom"):
                await boom()
            assert get_in_flight_count() == 0
        finally:
            _reset_shutdown_state()

    async def test_async_call_started_before_tracking_is_not_counted_down(self) -> None:
        _reset_shutdown_state()
        try:
            release = [asyncio.Event(), asyncio.Event()]

            @resilient()
            async def blocking(index: int) -> None:
                await release[index].wait()

            first = asyncio.ensure_future(blocking(0))
            await asyncio.sleep(0)  # runs before tracking is on: not counted
            enable_in_flight_tracking()
            second = asyncio.ensure_future(blocking(1))
            await asyncio.sleep(0)
            assert get_in_flight_count() == 1
            release[0].set()
            await first
            assert get_in_flight_count() == 1  # the end of the first call is not counted
            release[1].set()
            await second
            assert get_in_flight_count() == 0
        finally:
            _reset_shutdown_state()


class _Pause:
    """An awaitable that suspends the coroutine once."""

    def __await__(self) -> Generator[None, None, None]:
        yield


class _HookedLock:
    """Wraps the tracking lock and runs a hook once, right after the lock was taken."""

    def __init__(self, inner: Any, hook: Callable[[], None]) -> None:
        self._inner = inner
        self._hook: Any = hook

    def __enter__(self) -> None:
        self._inner.acquire()
        hook, self._hook = self._hook, None
        if hook is not None:
            hook()

    def __exit__(self, *exc_info: Any) -> None:
        self._inner.release()


class TestInFlightTrackingReentry:
    """The garbage collector can finalize an abandoned call while the tracking code runs."""

    def setup_method(self) -> None:
        _reset_shutdown_state()

    def teardown_method(self) -> None:
        _reset_shutdown_state()

    def test_abandoned_call_finalized_inside_the_tracking_lock_does_not_hang(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        holder: list[Any] = []
        outcome: list[Any] = []
        tracking_lock = _exec_mod._in_flight_lock

        @resilient
        async def parked() -> int:
            await _Pause()
            return 1

        @resilient
        def plain() -> int:
            return 2

        def scenario() -> None:
            call = parked()
            call.send(None)  # runs up to the pause: one call is in flight
            holder.append(call)
            del call
            # The next tracked call takes the lock, and the parked call loses its last
            # reference right then: its cleanup needs the same lock on this thread
            monkeypatch.setattr(
                _exec_mod, "_in_flight_lock", _HookedLock(tracking_lock, holder.clear)
            )
            outcome.append(plain())
            outcome.append(get_in_flight_count())

        enable_in_flight_tracking()
        thread = threading.Thread(target=scenario, daemon=True)
        thread.start()
        thread.join(timeout=10)
        try:
            assert not thread.is_alive(), "the call waits for a lock its own thread holds"
            assert outcome == [2, 0]
        finally:
            if thread.is_alive():
                # Free the thread, or every later test that tracks calls waits for the lock
                with contextlib.suppress(RuntimeError):
                    tracking_lock.release()
                thread.join(timeout=5)

    def test_shutdown_sees_a_call_that_ends_while_it_waits(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        holder: list[Any] = []

        @resilient
        async def parked() -> int:
            await _Pause()
            return 1

        enable_in_flight_tracking()
        call = parked()
        call.send(None)  # runs up to the pause: one call is in flight
        holder.append(call)
        del call
        assert get_in_flight_count() == 1

        real_sleep = time.sleep

        def sleep_and_drop(seconds: float) -> None:
            # While shutdown() waits, the parked call loses its last reference
            holder.clear()
            real_sleep(0)

        monkeypatch.setattr(time, "sleep", sleep_and_drop)
        assert shutdown(wait=True, timeout=5.0) is True
        assert get_in_flight_count() == 0
