"""Tests for structured logging and metrics."""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import time
from typing import Generator

import pytest

from pyresilience import (
    BulkheadConfig,
    BulkheadFullError,
    CircuitBreakerConfig,
    CircuitOpenError,
    EventType,
    FallbackConfig,
    JsonEventLogger,
    MetricsCollector,
    ResilienceEvent,
    ResilienceTimeoutError,
    RetryConfig,
    TimeoutConfig,
    resilient,
)
from pyresilience._logging import _call_start


class TestJsonEventLogger:
    def test_logs_events(self, caplog: pytest.LogCaptureFixture) -> None:
        logger = JsonEventLogger(level=logging.INFO)

        with caplog.at_level(logging.INFO, logger="pyresilience"):
            event = ResilienceEvent(
                event_type=EventType.SUCCESS,
                function_name="test_func",
                attempt=1,
            )
            logger(event)

        assert len(caplog.records) == 1
        data = json.loads(caplog.records[0].message)
        assert data["event"] == "success"
        assert data["function"] == "test_func"
        assert data["attempt"] == 1
        assert "timestamp" in data

    def test_logs_error_details(self, caplog: pytest.LogCaptureFixture) -> None:
        logger = JsonEventLogger(level=logging.WARNING)

        with caplog.at_level(logging.WARNING, logger="pyresilience"):
            event = ResilienceEvent(
                event_type=EventType.RETRY,
                function_name="failing_func",
                attempt=2,
                error=ValueError("connection refused"),
                detail="retrying in 1.5s",
            )
            logger(event)

        data = json.loads(caplog.records[0].message)
        assert data["error_type"] == "ValueError"
        assert data["error_message"] == "connection refused"
        assert data["detail"] == "retrying in 1.5s"

    def test_no_timestamp(self, caplog: pytest.LogCaptureFixture) -> None:
        logger = JsonEventLogger(include_timestamp=False)

        with caplog.at_level(logging.INFO, logger="pyresilience"):
            event = ResilienceEvent(
                event_type=EventType.SUCCESS,
                function_name="test_func",
                attempt=1,
            )
            logger(event)

        data = json.loads(caplog.records[0].message)
        assert "timestamp" not in data

    def test_integrated_with_decorator(self, caplog: pytest.LogCaptureFixture) -> None:
        logger = JsonEventLogger()
        call_count = 0

        @resilient(retry=RetryConfig(max_attempts=2, delay=0.01), listeners=[logger])
        def fails_once() -> str:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise ValueError("fail")
            return "ok"

        with caplog.at_level(logging.INFO, logger="pyresilience"):
            fails_once()

        assert len(caplog.records) >= 2
        events = [json.loads(r.message)["event"] for r in caplog.records]
        assert "retry" in events
        assert "success" in events


class TestMetricsCollector:
    def test_counts_events(self) -> None:
        metrics = MetricsCollector()
        call_count = 0

        @resilient(retry=RetryConfig(max_attempts=2, delay=0.01), listeners=[metrics])
        def fails_once() -> str:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise ValueError("fail")
            return "ok"

        fails_once()

        counts = metrics.get_counts("fails_once")
        assert counts["fails_once"]["retry"] == 1
        assert counts["fails_once"]["success"] == 1

    def test_summary(self) -> None:
        metrics = MetricsCollector()

        @resilient(retry=RetryConfig(max_attempts=1, delay=0.01), listeners=[metrics])
        def ok_func() -> str:
            return "ok"

        ok_func()
        ok_func()

        summary = metrics.summary()
        assert "ok_func" in summary
        assert summary["ok_func"]["total_calls"] == 2
        assert summary["ok_func"]["success_rate"] == 1.0

    def test_reset(self) -> None:
        metrics = MetricsCollector()

        @resilient(retry=RetryConfig(max_attempts=1, delay=0.01), listeners=[metrics])
        def ok_func() -> str:
            return "ok"

        ok_func()
        assert len(metrics.get_counts()) > 0
        metrics.reset()
        assert len(metrics.get_counts()) == 0

    def test_get_latencies(self) -> None:
        metrics = MetricsCollector()

        @resilient(retry=RetryConfig(max_attempts=1, delay=0.01), listeners=[metrics])
        def ok_func() -> str:
            return "ok"

        ok_func()
        latencies = metrics.get_latencies("ok_func")
        assert len(latencies["ok_func"]) == 1

    def test_get_counts_all(self) -> None:
        metrics = MetricsCollector()

        @resilient(retry=RetryConfig(max_attempts=1, delay=0.01), listeners=[metrics])
        def func_a() -> str:
            return "a"

        @resilient(retry=RetryConfig(max_attempts=1, delay=0.01), listeners=[metrics])
        def func_b() -> str:
            return "b"

        func_a()
        func_b()
        all_counts = metrics.get_counts()
        assert "func_a" in all_counts
        assert "func_b" in all_counts

    def test_failure_tracking(self) -> None:
        metrics = MetricsCollector()

        @resilient(retry=RetryConfig(max_attempts=1, delay=0.01), listeners=[metrics])
        def fails() -> str:
            raise ValueError("boom")

        with pytest.raises(ValueError):
            fails()

        summary = metrics.summary()
        assert summary["fails"]["success_rate"] == 0.0


class TestMetricsCollectorAsyncSafety:
    @pytest.mark.asyncio
    async def test_concurrent_async_calls_dont_collide(self) -> None:
        """Verify async coroutines don't corrupt latency tracking via thread ID collision."""
        from pyresilience import RetryConfig, resilient

        metrics = MetricsCollector()
        call_count = 0

        @resilient(retry=RetryConfig(max_attempts=1, delay=0), listeners=[metrics])
        async def slow_func() -> str:
            nonlocal call_count
            call_count += 1
            await asyncio.sleep(0.01)
            return "ok"

        # Run multiple concurrent async calls
        results = await asyncio.gather(slow_func(), slow_func(), slow_func())
        assert all(r == "ok" for r in results)
        assert call_count == 3

        # All 3 calls should have latency tracked
        summary = metrics.summary()
        assert summary["slow_func"]["total_calls"] == 3

    def test_bounded_latencies(self) -> None:
        """Verify latencies are bounded to max 10,000 entries."""
        metrics = MetricsCollector()
        # Directly insert more than 10,000 entries
        for i in range(11000):
            metrics._latencies["test_func"].append(float(i))
        assert len(metrics._latencies["test_func"]) == 10000
        # Oldest entries should be evicted
        assert metrics._latencies["test_func"][0] == 1000.0


class TestLoggingLatencyTracking:
    def test_latency_tracked_on_retry_then_success(self) -> None:
        """Latency tracking works with retry+success."""
        metrics = MetricsCollector()
        call_count = 0

        @resilient(
            retry=RetryConfig(max_attempts=3, delay=0.01),
            listeners=[metrics],
        )
        def retry_then_succeed() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 2:
                raise ValueError("fail")
            return "ok"

        retry_then_succeed()
        latencies = metrics.get_latencies()
        assert len(latencies) > 0


class TestMetricsCollectorCallIdDefault:
    def test_metrics_without_executor_skips_latency(self) -> None:
        """Calling MetricsCollector directly (no executor context) skips latency tracking."""
        metrics = MetricsCollector()
        event = ResilienceEvent(
            event_type=EventType.SUCCESS,
            function_name="manual_func",
            attempt=1,
        )
        metrics(event)
        counts = metrics.get_counts("manual_func")
        assert counts["manual_func"]["success"] == 1
        # No latency should be tracked since no executor set the call start
        latencies = metrics.get_latencies("manual_func")
        assert len(latencies.get("manual_func", [])) == 0


class TestJsonEventLoggerNoAttempt:
    def test_event_without_attempt(self, caplog: pytest.LogCaptureFixture) -> None:
        """Event with attempt=0 omits attempt from JSON."""
        logger = JsonEventLogger()

        with caplog.at_level(logging.INFO, logger="pyresilience"):
            event = ResilienceEvent(
                event_type=EventType.CIRCUIT_OPEN,
                function_name="test_func",
                attempt=0,
            )
            logger(event)

        data = json.loads(caplog.records[0].message)
        assert "attempt" not in data


class TestOrjsonDumps:
    def test_make_dumps_produces_valid_json(self) -> None:
        """Verify _make_dumps (orjson or stdlib) produces valid JSON."""
        from pyresilience._logging import _dumps

        result = _dumps({"key": "value", "num": 42})
        parsed = json.loads(result)
        assert parsed["key"] == "value"
        assert parsed["num"] == 42


class TestMetricsCollectorLatency:
    def test_every_plain_call_is_measured(self) -> None:
        metrics = MetricsCollector()

        @resilient(listeners=[metrics])
        def plain() -> str:
            return "ok"

        for _ in range(10):
            plain()
        assert len(metrics.get_latencies("plain")["plain"]) == 10

    async def test_every_plain_async_call_is_measured(self) -> None:
        metrics = MetricsCollector()

        @resilient(listeners=[metrics])
        async def plain() -> str:
            return "ok"

        for _ in range(10):
            await plain()
        assert len(metrics.get_latencies("plain")["plain"]) == 10

    def test_latency_covers_the_whole_call_with_retry_wait(self) -> None:
        metrics = MetricsCollector()
        calls = 0

        @resilient(
            retry=RetryConfig(max_attempts=2, delay=0.05, jitter=False),
            listeners=[metrics],
        )
        def fails_once() -> str:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ValueError("fail")
            return "ok"

        fails_once()
        samples = metrics.get_latencies("fails_once")["fails_once"]
        assert len(samples) == 1
        # one 0.05s retry wait (use 0.04 for Windows timer precision)
        assert samples[0] >= 0.04

    async def test_async_latency_covers_the_whole_call_with_retry_wait(self) -> None:
        metrics = MetricsCollector()
        calls = 0

        @resilient(
            retry=RetryConfig(max_attempts=2, delay=0.05, jitter=False),
            listeners=[metrics],
        )
        async def fails_once() -> str:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ValueError("fail")
            return "ok"

        await fails_once()
        samples = metrics.get_latencies("fails_once")["fails_once"]
        assert len(samples) == 1
        assert samples[0] >= 0.04

    def test_nested_call_keeps_the_outer_latency(self) -> None:
        metrics = MetricsCollector()

        @resilient(listeners=[metrics])
        def inner() -> str:
            time.sleep(0.02)
            return "inner"

        @resilient(listeners=[metrics])
        def outer() -> str:
            time.sleep(0.08)
            return inner()

        outer()
        latencies = metrics.get_latencies()
        assert len(latencies["inner"]) == 1
        assert len(latencies["outer"]) == 1
        # The outer sample includes its own 0.08s before the inner call started. An
        # inner call that overwrote the outer start would make the two samples equal.
        # 0.03 leaves room for the 15.6 ms clock tick of Windows before Python 3.13.
        assert latencies["outer"][0] - latencies["inner"][0] >= 0.03
        assert _call_start.get() is None

    async def test_nested_async_call_keeps_the_outer_latency(self) -> None:
        metrics = MetricsCollector()

        @resilient(listeners=[metrics])
        async def inner() -> str:
            await asyncio.sleep(0.02)
            return "inner"

        @resilient(listeners=[metrics])
        async def outer() -> str:
            await asyncio.sleep(0.08)
            return await inner()

        await outer()
        latencies = metrics.get_latencies()
        assert len(latencies["inner"]) == 1
        assert len(latencies["outer"]) == 1
        # An inner call that overwrote the outer start would make the two samples equal
        # (0.03 leaves room for the 15.6 ms clock tick of Windows before Python 3.13)
        assert latencies["outer"][0] - latencies["inner"][0] >= 0.03
        assert _call_start.get() is None

    def test_async_call_closed_from_another_context_does_not_raise(self) -> None:
        """A pending task destroyed at exit has its coroutine closed in a foreign context."""
        metrics = MetricsCollector()

        @resilient(listeners=[metrics])
        async def paused() -> None:
            await _Pause()

        coro = paused()
        contextvars.copy_context().run(coro.send, None)  # runs up to the pause
        coro.close()  # from this context, not the one the call started in
        assert metrics.get_latencies("paused")["paused"] == []


class _Pause:
    """An awaitable that suspends the coroutine once."""

    def __await__(self) -> Generator[None, None, None]:
        yield


class _RefusesReacquireBulkhead:
    """Grants the slot at the start of a call and refuses it after the retry wait."""

    def __init__(self) -> None:
        self.acquires = 0

    def acquire(self) -> bool:
        self.acquires += 1
        return self.acquires % 2 == 1

    def release(self) -> None:
        pass


class TestMetricsCollectorNoPerCallState:
    CALLS = 200

    def _assert_no_per_call_state(self, metrics: MetricsCollector, name: str) -> dict[str, int]:
        assert set(vars(metrics)) == {"_lock", "_counts", "_latencies"}
        counts = metrics.get_counts(name)[name]
        terminal = counts.get("success", 0) + counts.get("failure", 0)
        assert len(metrics.get_latencies(name)[name]) == terminal
        return counts

    def test_retry_then_fallback(self) -> None:
        metrics = MetricsCollector()

        @resilient(
            retry=RetryConfig(max_attempts=2, delay=0),
            fallback=FallbackConfig(handler=lambda exc: "fallback"),
            listeners=[metrics],
        )
        def down() -> str:
            raise ValueError("down")

        for _ in range(self.CALLS):
            assert down() == "fallback"
        counts = self._assert_no_per_call_state(metrics, "down")
        assert counts["fallback_used"] == self.CALLS

    def test_retry_on_result_exhaustion(self) -> None:
        metrics = MetricsCollector()

        @resilient(
            retry=RetryConfig(max_attempts=2, delay=0, retry_on_result=lambda result: True),
            listeners=[metrics],
        )
        def rejected() -> str:
            return "bad"

        for _ in range(self.CALLS):
            assert rejected() == "bad"
        counts = self._assert_no_per_call_state(metrics, "rejected")
        assert counts["retry_exhausted"] == self.CALLS

    def test_circuit_opening_mid_retry(self) -> None:
        metrics = MetricsCollector()

        @resilient(
            retry=RetryConfig(max_attempts=3, delay=0),
            circuit_breaker=CircuitBreakerConfig(failure_threshold=2, recovery_timeout=60.0),
            listeners=[metrics],
        )
        def failing() -> str:
            raise ValueError("down")

        breaker = failing._executor._circuit_breaker  # type: ignore[attr-defined]
        for _ in range(self.CALLS):
            with pytest.raises(CircuitOpenError):
                failing()
            breaker.reset()
        counts = self._assert_no_per_call_state(metrics, "failing")
        assert counts["retry"] == 2 * self.CALLS

    def test_total_timeout(self) -> None:
        metrics = MetricsCollector()

        @resilient(
            retry=RetryConfig(max_attempts=5, delay=0.05, jitter=False),
            timeout=TimeoutConfig(seconds=5.0, total_seconds=0.01),
            listeners=[metrics],
        )
        def failing() -> str:
            raise ValueError("down")

        # The 0.05s retry wait never fits in the 0.01s budget: no sleep, a FAILURE each
        for _ in range(self.CALLS):
            with pytest.raises(ResilienceTimeoutError):
                failing()
        counts = self._assert_no_per_call_state(metrics, "failing")
        assert counts["failure"] == self.CALLS

    def test_bulkhead_full_on_reacquire(self) -> None:
        metrics = MetricsCollector()

        @resilient(
            retry=RetryConfig(max_attempts=2, delay=0),
            bulkhead=BulkheadConfig(max_concurrent=1),
            listeners=[metrics],
        )
        def failing() -> str:
            raise ValueError("down")

        failing._executor._bulkhead = _RefusesReacquireBulkhead()  # type: ignore[attr-defined]
        for _ in range(self.CALLS):
            with pytest.raises(BulkheadFullError):
                failing()
        counts = self._assert_no_per_call_state(metrics, "failing")
        assert counts["retry"] == self.CALLS
