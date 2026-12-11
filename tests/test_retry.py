"""Tests for retry functionality."""

from __future__ import annotations

import pytest

from pyresilience import (
    EventType,
    FallbackConfig,
    ResilienceEvent,
    RetryConfig,
    resilient,
)
from pyresilience._executor import _compute_delay


class TestRetrySync:
    def test_succeeds_on_first_attempt(self) -> None:
        @resilient(retry=RetryConfig(max_attempts=3, delay=0.01))
        def always_ok() -> str:
            return "ok"

        assert always_ok() == "ok"

    def test_retries_on_failure_then_succeeds(self) -> None:
        call_count = 0

        @resilient(retry=RetryConfig(max_attempts=3, delay=0.01, jitter=False))
        def fails_twice() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ValueError("not yet")
            return "ok"

        assert fails_twice() == "ok"
        assert call_count == 3

    def test_exhausts_retries(self) -> None:
        @resilient(retry=RetryConfig(max_attempts=2, delay=0.01))
        def always_fails() -> str:
            raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            always_fails()

    def test_retry_on_specific_exceptions(self) -> None:
        call_count = 0

        @resilient(retry=RetryConfig(max_attempts=3, delay=0.01, retry_on=(ValueError,)))
        def fails_with_type_error() -> str:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise TypeError("wrong type")
            return "ok"

        with pytest.raises(TypeError, match="wrong type"):
            fails_with_type_error()
        assert call_count == 1  # No retry for TypeError

    def test_backoff_factor(self) -> None:
        import time

        call_count = 0
        start = time.monotonic()

        @resilient(retry=RetryConfig(max_attempts=3, delay=0.05, backoff_factor=2.0, jitter=False))
        def fails_then_ok() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ValueError("retry")
            return "done"

        result = fails_then_ok()
        elapsed = time.monotonic() - start
        assert result == "done"
        # delay=0.05 + delay=0.1 = 0.15s minimum (use 0.13 for Windows timer precision)
        assert elapsed >= 0.13

    def test_events_emitted(self) -> None:
        events: list[ResilienceEvent] = []
        call_count = 0

        @resilient(
            retry=RetryConfig(max_attempts=2, delay=0.01),
            listeners=[events.append],
        )
        def fails_once() -> str:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise ValueError("fail")
            return "ok"

        fails_once()
        event_types = [e.event_type for e in events]
        assert EventType.RETRY in event_types
        assert EventType.SUCCESS in event_types


class TestRetryAsync:
    @pytest.mark.asyncio
    async def test_async_retry(self) -> None:
        call_count = 0

        @resilient(retry=RetryConfig(max_attempts=3, delay=0.01, jitter=False))
        async def async_fails_twice() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ValueError("not yet")
            return "async ok"

        result = await async_fails_twice()
        assert result == "async ok"
        assert call_count == 3

    @pytest.mark.asyncio
    async def test_async_exhausted(self) -> None:
        @resilient(retry=RetryConfig(max_attempts=2, delay=0.01))
        async def always_fails() -> str:
            raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            await always_fails()


class TestRetryLoopGuard:
    """A max_attempts changed to 0 after validation must fail loudly, not return None."""

    def test_sync_loop_without_an_attempt_raises(self) -> None:
        call_count = 0
        config = RetryConfig(max_attempts=3, delay=0.01)
        config.max_attempts = 0

        @resilient(retry=config)
        def never_called() -> str:
            nonlocal call_count
            call_count += 1
            return "ok"

        with pytest.raises(RuntimeError, match="Unexpected state in retry loop"):
            never_called()
        assert call_count == 0

    async def test_async_loop_without_an_attempt_raises(self) -> None:
        call_count = 0
        config = RetryConfig(max_attempts=3, delay=0.01)
        config.max_attempts = 0

        @resilient(retry=config)
        async def never_called() -> str:
            nonlocal call_count
            call_count += 1
            return "ok"

        with pytest.raises(RuntimeError, match="Unexpected state in retry loop"):
            await never_called()
        assert call_count == 0


class TestBareDecorator:
    def test_bare_decorator_no_retry(self) -> None:
        """Bare @resilient is a passthrough - no patterns enabled."""
        call_count = 0

        @resilient
        def fails() -> str:
            nonlocal call_count
            call_count += 1
            raise ValueError("no retry")

        with pytest.raises(ValueError, match="no retry"):
            fails()
        assert call_count == 1

    async def test_bare_async_decorator_no_retry(self) -> None:
        call_count = 0

        @resilient
        async def fails() -> str:
            nonlocal call_count
            call_count += 1
            raise ValueError("no retry")

        with pytest.raises(ValueError, match="no retry"):
            await fails()
        assert call_count == 1


class TestMaxDelayCap:
    def test_max_delay_caps_computed_delay(self) -> None:
        """Verify max_delay caps the computed backoff delay."""
        call_count = 0

        @resilient(
            retry=RetryConfig(
                max_attempts=3,
                delay=10.0,
                backoff_factor=10.0,
                max_delay=0.01,
                jitter=False,
            ),
        )
        def flaky() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ValueError("fail")
            return "ok"

        result = flaky()
        assert result == "ok"
        assert call_count == 3


class TestSyncRetryOnResultRetries:
    def test_retry_on_result_retries_then_succeeds(self) -> None:
        """Test retry_on_result retries and eventually returns good result."""
        events: list[ResilienceEvent] = []
        call_count = 0

        @resilient(
            retry=RetryConfig(
                max_attempts=3,
                delay=0.001,
                retry_on_result=lambda r: r == "bad",
            ),
            listeners=[events.append],
        )
        def eventually_good() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                return "bad"
            return "good"

        result = eventually_good()
        assert result == "good"
        assert call_count == 3
        event_types = [e.event_type for e in events]
        assert EventType.RETRY in event_types

    def test_retry_on_result_exhausted_emits_event(self) -> None:
        """On last attempt, if predicate matches, RETRY_EXHAUSTED is emitted."""
        events: list[ResilienceEvent] = []

        @resilient(
            retry=RetryConfig(
                max_attempts=2,
                delay=0.001,
                retry_on_result=lambda r: r == "bad",
            ),
            listeners=[events.append],
        )
        def always_bad() -> str:
            return "bad"

        result = always_bad()
        assert result == "bad"
        event_types = [e.event_type for e in events]
        assert EventType.RETRY_EXHAUSTED in event_types


class TestRetryIgnoreOn:
    def test_ignore_on_exception_raises_immediately(self) -> None:
        """ignore_on exception raises verbatim on first attempt, no retry."""
        call_count = 0

        @resilient(retry=RetryConfig(max_attempts=3, delay=0.01, ignore_on=[ValueError]))
        def fails_with_ignored_error() -> str:
            nonlocal call_count
            call_count += 1
            raise ValueError("ignored error")

        with pytest.raises(ValueError, match="ignored error"):
            fails_with_ignored_error()
        assert call_count == 1

    def test_ignore_on_takes_precedence_over_retry_on(self) -> None:
        """When class is in both ignore_on and retry_on, it is ignored."""
        call_count = 0

        @resilient(
            retry=RetryConfig(
                max_attempts=3,
                delay=0.01,
                retry_on=[ValueError],
                ignore_on=[ValueError],
            )
        )
        def fails_with_both() -> str:
            nonlocal call_count
            call_count += 1
            raise ValueError("should not retry")

        with pytest.raises(ValueError, match="should not retry"):
            fails_with_both()
        assert call_count == 1

    def test_ignore_on_bypasses_fallback(self) -> None:
        """ignore_on exception is never caught by fallback_on handler."""
        call_count = 0
        fallback_calls = []

        def fallback_handler(e: BaseException) -> str:
            fallback_calls.append(e)
            return "fallback"

        @resilient(
            retry=RetryConfig(max_attempts=3, delay=0.01, ignore_on=[ValueError]),
            fallback=FallbackConfig(
                handler=fallback_handler,
                fallback_on=[ValueError],
            ),
        )
        def fails_with_ignored_error() -> str:
            nonlocal call_count
            call_count += 1
            raise ValueError("ignored error")

        with pytest.raises(ValueError, match="ignored error"):
            fails_with_ignored_error()
        assert call_count == 1
        assert len(fallback_calls) == 0

    def test_ignore_on_exception_emits_single_failure_event(self) -> None:
        """ignore_on exception emits exactly one FAILURE event, no RETRY."""
        events: list[ResilienceEvent] = []

        @resilient(
            retry=RetryConfig(max_attempts=3, delay=0.01, ignore_on=[ValueError]),
            listeners=[events.append],
        )
        def fails_with_ignored_error() -> str:
            raise ValueError("ignored error")

        with pytest.raises(ValueError, match="ignored error"):
            fails_with_ignored_error()

        event_types = [e.event_type for e in events]
        failure_events = [e for e in events if e.event_type == EventType.FAILURE]
        assert len(failure_events) == 1
        assert failure_events[0].attempt == 1
        assert isinstance(failure_events[0].error, ValueError)
        assert EventType.RETRY not in event_types

    def test_ignore_on_empty_tuple_allows_retry(self) -> None:
        """ignore_on=() (default) allows normal retry behavior."""
        call_count = 0

        @resilient(retry=RetryConfig(max_attempts=3, delay=0.01, jitter=False, ignore_on=()))
        def fails_twice() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ValueError("not yet")
            return "ok"

        result = fails_twice()
        assert result == "ok"
        assert call_count == 3

    def test_ignore_on_non_matching_uses_retry(self) -> None:
        """When raised exception doesn't match ignore_on, normal retry applies."""
        call_count = 0

        @resilient(retry=RetryConfig(max_attempts=3, delay=0.01, ignore_on=[KeyError]))
        def fails_with_value_error() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ValueError("not ignored")
            return "ok"

        result = fails_with_value_error()
        assert result == "ok"
        assert call_count == 3


class TestRetryIgnoreOnAsync:
    async def test_ignore_on_exception_raises_immediately(self) -> None:
        """ignore_on exception raises verbatim on first attempt, no retry."""
        call_count = 0

        @resilient(retry=RetryConfig(max_attempts=3, delay=0.01, ignore_on=[ValueError]))
        async def fails_with_ignored_error() -> str:
            nonlocal call_count
            call_count += 1
            raise ValueError("ignored error")

        with pytest.raises(ValueError, match="ignored error"):
            await fails_with_ignored_error()
        assert call_count == 1

    async def test_ignore_on_takes_precedence_over_retry_on(self) -> None:
        """When class is in both ignore_on and retry_on, it is ignored."""
        call_count = 0

        @resilient(
            retry=RetryConfig(
                max_attempts=3,
                delay=0.01,
                retry_on=[ValueError],
                ignore_on=[ValueError],
            )
        )
        async def fails_with_both() -> str:
            nonlocal call_count
            call_count += 1
            raise ValueError("should not retry")

        with pytest.raises(ValueError, match="should not retry"):
            await fails_with_both()
        assert call_count == 1

    async def test_ignore_on_bypasses_fallback(self) -> None:
        """ignore_on exception is never caught by fallback_on handler."""
        call_count = 0

        def fallback_handler(e: BaseException) -> str:
            return "fallback"

        @resilient(
            retry=RetryConfig(max_attempts=3, delay=0.01, ignore_on=[ValueError]),
            fallback=FallbackConfig(
                handler=fallback_handler,
                fallback_on=[ValueError],
            ),
        )
        async def fails_with_ignored_error() -> str:
            nonlocal call_count
            call_count += 1
            raise ValueError("ignored error")

        with pytest.raises(ValueError, match="ignored error"):
            await fails_with_ignored_error()
        assert call_count == 1

    async def test_ignore_on_exception_emits_single_failure_event(self) -> None:
        """ignore_on exception emits exactly one FAILURE event, no RETRY."""
        events: list[ResilienceEvent] = []

        @resilient(
            retry=RetryConfig(max_attempts=3, delay=0.01, ignore_on=[ValueError]),
            listeners=[events.append],
        )
        async def fails_with_ignored_error() -> str:
            raise ValueError("ignored error")

        with pytest.raises(ValueError, match="ignored error"):
            await fails_with_ignored_error()

        event_types = [e.event_type for e in events]
        failure_events = [e for e in events if e.event_type == EventType.FAILURE]
        assert len(failure_events) == 1
        assert failure_events[0].attempt == 1
        assert isinstance(failure_events[0].error, ValueError)
        assert EventType.RETRY not in event_types

    async def test_ignore_on_empty_tuple_allows_retry(self) -> None:
        """ignore_on=() (default) allows normal retry behavior."""
        call_count = 0

        @resilient(retry=RetryConfig(max_attempts=3, delay=0.01, jitter=False, ignore_on=()))
        async def fails_twice() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ValueError("not yet")
            return "ok"

        result = await fails_twice()
        assert result == "ok"
        assert call_count == 3

    async def test_ignore_on_non_matching_uses_retry(self) -> None:
        """When raised exception doesn't match ignore_on, normal retry applies."""
        call_count = 0

        @resilient(retry=RetryConfig(max_attempts=3, delay=0.01, ignore_on=[KeyError]))
        async def fails_with_value_error() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ValueError("not ignored")
            return "ok"

        result = await fails_with_value_error()
        assert result == "ok"
        assert call_count == 3


class TestRetryConfigValidation:
    def test_max_attempts_must_be_positive(self) -> None:
        with pytest.raises(ValueError, match="max_attempts must be >= 1"):
            RetryConfig(max_attempts=0)

    def test_delay_must_be_non_negative(self) -> None:
        with pytest.raises(ValueError, match="delay must be >= 0"):
            RetryConfig(delay=-1)

    def test_max_delay_must_be_non_negative(self) -> None:
        with pytest.raises(ValueError, match="max_delay must be >= 0"):
            RetryConfig(max_delay=-1)


class TestRetryDelayFunc:
    def test_custom_delay_honored(self) -> None:
        """Custom delay_func return value overrides exponential backoff."""
        import time

        call_count = 0
        start = time.monotonic()

        @resilient(
            retry=RetryConfig(
                max_attempts=2,
                delay=10.0,
                jitter=False,
                delay_func=lambda a, t: 0.05,
            )
        )
        def fails_once() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 2:
                raise ValueError("fail")
            return "ok"

        result = fails_once()
        elapsed = time.monotonic() - start
        assert result == "ok"
        assert call_count == 2
        assert elapsed >= 0.04  # Windows timer tolerance
        assert elapsed < 5.0  # Proves 10s base delay was overridden

    def test_none_return_falls_back_to_backoff(self) -> None:
        """delay_func returning None falls back to exponential backoff."""
        call_count = 0

        @resilient(
            retry=RetryConfig(
                max_attempts=3,
                delay=0.001,
                jitter=False,
                delay_func=lambda a, t: None,
            )
        )
        def fails_twice() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ValueError("fail")
            return "ok"

        result = fails_twice()
        assert result == "ok"
        assert call_count == 3

    def test_trigger_is_exception_instance(self) -> None:
        """delay_func receives the raised exception as trigger."""
        triggers_received: list[BaseException | None] = []
        exc_instance = ValueError("specific")
        call_count = 0

        def capture_trigger(attempt: int, trigger: BaseException | None) -> float | None:
            triggers_received.append(trigger)
            return 0.001

        @resilient(
            retry=RetryConfig(
                max_attempts=2,
                delay=0.001,
                jitter=False,
                delay_func=capture_trigger,
            )
        )
        def fails_once() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 2:
                raise exc_instance
            return "ok"

        result = fails_once()
        assert result == "ok"
        assert len(triggers_received) == 1
        assert triggers_received[0] is exc_instance

    def test_trigger_is_raw_result_on_retry_on_result(self) -> None:
        """delay_func receives raw result (including falsy values) on
        retry_on_result retries."""
        triggers_received: list[object] = []

        def capture_trigger(attempt: int, trigger: object) -> float | None:
            triggers_received.append(trigger)
            return 0.001

        @resilient(
            retry=RetryConfig(
                max_attempts=3,
                delay=0.001,
                jitter=False,
                retry_on_result=lambda r: r is None,
                delay_func=capture_trigger,
            )
        )
        def returns_none_then_ok() -> str | None:
            if len(triggers_received) == 0:
                return None
            return "ok"

        result = returns_none_then_ok()
        assert result == "ok"
        assert len(triggers_received) == 1
        assert triggers_received[0] is None

    def test_attempt_numbers(self) -> None:
        """delay_func receives correct 1-based attempt numbers."""
        attempts_received: list[int] = []

        def capture_attempt(attempt: int, trigger: object) -> float | None:
            attempts_received.append(attempt)
            return 0.001

        @resilient(
            retry=RetryConfig(
                max_attempts=3,
                delay=0.001,
                jitter=False,
                delay_func=capture_attempt,
            )
        )
        def fails_twice() -> str:
            if len(attempts_received) < 2:
                raise ValueError("fail")
            return "ok"

        result = fails_twice()
        assert result == "ok"
        assert attempts_received == [1, 2]

    def test_negative_return_clamped_to_zero(self) -> None:
        """delay_func returning negative value is clamped to 0."""
        import time

        call_count = 0
        start = time.monotonic()

        @resilient(
            retry=RetryConfig(
                max_attempts=2,
                delay=0.1,
                jitter=False,
                delay_func=lambda a, t: -5.0,
            )
        )
        def fails_once() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 2:
                raise ValueError("fail")
            return "ok"

        result = fails_once()
        elapsed = time.monotonic() - start
        assert result == "ok"
        assert call_count == 2
        assert elapsed < 0.5  # Proves negative was clamped to 0

    def test_return_clamped_to_max_delay(self) -> None:
        """delay_func returning value above max_delay is clamped."""
        import time

        call_count = 0
        start = time.monotonic()

        @resilient(
            retry=RetryConfig(
                max_attempts=2,
                delay=0.01,
                max_delay=0.05,
                jitter=False,
                delay_func=lambda a, t: 999.0,
            )
        )
        def fails_once() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 2:
                raise ValueError("fail")
            return "ok"

        result = fails_once()
        elapsed = time.monotonic() - start
        assert result == "ok"
        assert call_count == 2
        assert elapsed >= 0.04  # Windows timer tolerance
        assert elapsed < 2.0  # Proves 999s was clamped to max_delay

    def test_no_delay_func_behaves_as_before(self) -> None:
        """When delay_func is not set, behavior is identical to before."""
        call_count = 0

        @resilient(
            retry=RetryConfig(
                max_attempts=2,
                delay=0.001,
                jitter=False,
            )
        )
        def fails_once() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 2:
                raise ValueError("fail")
            return "ok"

        result = fails_once()
        assert result == "ok"
        assert call_count == 2


class TestRetryDelayFuncAsync:
    async def test_custom_delay_honored(self) -> None:
        """Custom delay_func return value overrides exponential backoff."""
        import time

        call_count = 0
        start = time.monotonic()

        @resilient(
            retry=RetryConfig(
                max_attempts=2,
                delay=10.0,
                jitter=False,
                delay_func=lambda a, t: 0.05,
            )
        )
        async def fails_once() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 2:
                raise ValueError("fail")
            return "ok"

        result = await fails_once()
        elapsed = time.monotonic() - start
        assert result == "ok"
        assert call_count == 2
        assert elapsed >= 0.04  # Windows timer tolerance
        assert elapsed < 5.0  # Proves 10s base delay was overridden

    async def test_none_return_falls_back_to_backoff(self) -> None:
        """delay_func returning None falls back to exponential backoff."""
        call_count = 0

        @resilient(
            retry=RetryConfig(
                max_attempts=3,
                delay=0.001,
                jitter=False,
                delay_func=lambda a, t: None,
            )
        )
        async def fails_twice() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise ValueError("fail")
            return "ok"

        result = await fails_twice()
        assert result == "ok"
        assert call_count == 3

    async def test_trigger_is_exception_instance(self) -> None:
        """delay_func receives the raised exception as trigger."""
        triggers_received: list[BaseException | None] = []
        exc_instance = ValueError("specific")
        call_count = 0

        def capture_trigger(attempt: int, trigger: BaseException | None) -> float | None:
            triggers_received.append(trigger)
            return 0.001

        @resilient(
            retry=RetryConfig(
                max_attempts=2,
                delay=0.001,
                jitter=False,
                delay_func=capture_trigger,
            )
        )
        async def fails_once() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 2:
                raise exc_instance
            return "ok"

        result = await fails_once()
        assert result == "ok"
        assert len(triggers_received) == 1
        assert triggers_received[0] is exc_instance

    async def test_trigger_is_raw_result_on_retry_on_result(self) -> None:
        """delay_func receives raw result (including falsy values) on
        retry_on_result retries."""
        triggers_received: list[object] = []

        def capture_trigger(attempt: int, trigger: object) -> float | None:
            triggers_received.append(trigger)
            return 0.001

        @resilient(
            retry=RetryConfig(
                max_attempts=3,
                delay=0.001,
                jitter=False,
                retry_on_result=lambda r: r is None,
                delay_func=capture_trigger,
            )
        )
        async def returns_none_then_ok() -> str | None:
            if len(triggers_received) == 0:
                return None
            return "ok"

        result = await returns_none_then_ok()
        assert result == "ok"
        assert len(triggers_received) == 1
        assert triggers_received[0] is None

    async def test_attempt_numbers(self) -> None:
        """delay_func receives correct 1-based attempt numbers."""
        attempts_received: list[int] = []

        def capture_attempt(attempt: int, trigger: object) -> float | None:
            attempts_received.append(attempt)
            return 0.001

        @resilient(
            retry=RetryConfig(
                max_attempts=3,
                delay=0.001,
                jitter=False,
                delay_func=capture_attempt,
            )
        )
        async def fails_twice() -> str:
            if len(attempts_received) < 2:
                raise ValueError("fail")
            return "ok"

        result = await fails_twice()
        assert result == "ok"
        assert attempts_received == [1, 2]

    async def test_negative_return_clamped_to_zero(self) -> None:
        """delay_func returning negative value is clamped to 0."""
        import time

        call_count = 0
        start = time.monotonic()

        @resilient(
            retry=RetryConfig(
                max_attempts=2,
                delay=0.1,
                jitter=False,
                delay_func=lambda a, t: -5.0,
            )
        )
        async def fails_once() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 2:
                raise ValueError("fail")
            return "ok"

        result = await fails_once()
        elapsed = time.monotonic() - start
        assert result == "ok"
        assert call_count == 2
        assert elapsed < 0.5  # Proves negative was clamped to 0

    async def test_return_clamped_to_max_delay(self) -> None:
        """delay_func returning value above max_delay is clamped."""
        import time

        call_count = 0
        start = time.monotonic()

        @resilient(
            retry=RetryConfig(
                max_attempts=2,
                delay=0.01,
                max_delay=0.05,
                jitter=False,
                delay_func=lambda a, t: 999.0,
            )
        )
        async def fails_once() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 2:
                raise ValueError("fail")
            return "ok"

        result = await fails_once()
        elapsed = time.monotonic() - start
        assert result == "ok"
        assert call_count == 2
        assert elapsed >= 0.04  # Windows timer tolerance
        assert elapsed < 2.0  # Proves 999s was clamped to max_delay

    async def test_no_delay_func_behaves_as_before(self) -> None:
        """When delay_func is not set, behavior is identical to before."""
        call_count = 0

        @resilient(
            retry=RetryConfig(
                max_attempts=2,
                delay=0.001,
                jitter=False,
            )
        )
        async def fails_once() -> str:
            nonlocal call_count
            call_count += 1
            if call_count < 2:
                raise ValueError("fail")
            return "ok"

        result = await fails_once()
        assert result == "ok"
        assert call_count == 2


class TestBackoffOverflow:
    """The backoff power stops being representable around attempt 1025 (factor 2)."""

    def test_factor_two_at_a_huge_attempt_gives_max_delay(self) -> None:
        cfg = RetryConfig(delay=1.0, backoff_factor=2.0, max_delay=30.0, jitter=False)
        assert _compute_delay(cfg, 2000) == 30.0

    def test_factor_three_at_a_huge_attempt_gives_max_delay(self) -> None:
        cfg = RetryConfig(delay=1.0, backoff_factor=3.0, max_delay=30.0, jitter=False)
        assert _compute_delay(cfg, 700) == 30.0

    def test_default_max_delay_gives_a_finite_delay(self) -> None:
        """No max_delay configured: the default cap applies, jitter included."""
        cfg = RetryConfig(delay=1.0, backoff_factor=2.0)
        delay = _compute_delay(cfg, 2000)
        assert 6.0 <= delay <= 60.0

    def test_zero_delay_stays_zero(self) -> None:
        cfg = RetryConfig(delay=0, backoff_factor=2.0, jitter=False)
        assert _compute_delay(cfg, 5000) == 0.0

    def test_long_retry_run_raises_the_function_error(self) -> None:
        call_count = 0

        @resilient(retry=RetryConfig(max_attempts=1030, delay=0))
        def always_fails() -> str:
            nonlocal call_count
            call_count += 1
            raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            always_fails()
        assert call_count == 1030

    async def test_long_async_retry_run_raises_the_function_error(self) -> None:
        call_count = 0

        @resilient(retry=RetryConfig(max_attempts=1030, delay=0))
        async def always_fails() -> str:
            nonlocal call_count
            call_count += 1
            raise ValueError("boom")

        with pytest.raises(ValueError, match="boom"):
            await always_fails()
        assert call_count == 1030
