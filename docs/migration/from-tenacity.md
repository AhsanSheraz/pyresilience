---
title: "Tenacity alternative: migrate from tenacity"
description: "A tenacity alternative for Python: map tenacity's stop, wait and retry options to pyresilience, then add a circuit breaker and per-attempt timeouts."
---

# Tenacity alternative: migrate from tenacity to pyresilience

pyresilience is a tenacity alternative that keeps the retry decorator model and adds a circuit breaker, a per-attempt timeout with an overall deadline, rate limiting, a bulkhead, fallbacks and caching to the same `@resilient` decorator. The common `@retry(...)` options map directly to `RetryConfig(...)`. This guide maps tenacity's stop, wait, retry and callback options, shows where the behavior differs, and lists what has no equivalent.

!!! note "Versions"
    Written for pyresilience 0.5.1 and tenacity 9.2.1. `ignore_on` and `delay_func` need pyresilience 0.4.0 or later. `total_seconds`, fallback `alternatives` and several rate limits at once need 0.5.0 or later.

## Tenacity vs pyresilience: should you migrate?

tenacity is a mature, focused retry library. It has been on PyPI since 2016, had more than 400 million downloads in the 30 days before 2026-12-12 according to pypistats.org, and has no runtime dependencies. Keep tenacity when:

- You compose strategies: `wait_fixed(3) + wait_random(0, 2)`, `wait_chain(...)`, `retry_if_exception(predicate)`, `retry_if_exception_message(...)`, retry conditions joined with `&`. pyresilience matches exception types and a result predicate only, and a wait other than exponential or fixed means writing a `delay_func`.
- You retry a block of code with `for attempt in Retrying(...)` or `async for attempt in AsyncRetrying(...)`.
- You change the policy per call with `fn.retry_with(...)`.
- You run on trio or Tornado. tenacity detects trio for its async sleep and ships a Tornado retrier. pyresilience's async support is built on asyncio.
- Retries are all you need.

Move to pyresilience when retries are one part of the policy for a dependency: you also want a circuit breaker, a timeout per attempt, a rate limit or a fallback, configured in one place and observed through one event stream, instead of stacking tenacity, pybreaker and a timeout decorator.

If you use [stamina](https://pypi.org/project/stamina/), it is built on tenacity (stamina 26.2.0 requires `tenacity>=8.3.0`). This page maps tenacity's API, not stamina's.

## How do tenacity options map to pyresilience?

### Stop conditions

| tenacity | pyresilience | Notes |
|---|---|---|
| `stop=stop_after_attempt(5)` | `RetryConfig(max_attempts=5)` | Both count the first call: at most 5 calls. |
| `stop=stop_after_delay(30)` | `TimeoutConfig(seconds=30, per_attempt=False)` and a `max_attempts` high enough to use the time | The deadline also cuts off a running attempt. If the deadline ends the call, you get `ResilienceTimeoutError`. See [timeout per attempt](#does-tenacity-have-a-timeout-per-attempt). |
| `stop=stop_before_delay(30)` | Same as `stop_after_delay` | Since 0.5.0 the deadline works this way: the call stops when the next wait would cross it. |
| `stop=stop_after_attempt(5) | stop_after_delay(30)` | `RetryConfig(max_attempts=5)` with `TimeoutConfig(seconds=30, per_attempt=False)` | Whichever comes first. To cap each attempt as well, use `TimeoutConfig(seconds=10, total_seconds=30)` (0.5.0+). |
| `stop=stop_never` (the default) | None | `max_attempts` is always a number (default 3). |
| `stop=stop_when_event_set(event)` | None | |

### Wait strategies

| tenacity | pyresilience | Notes |
|---|---|---|
| `wait=wait_none()` (the default) | `RetryConfig(delay=0)` | The pyresilience default is not zero: computed waits of 1 s, 2 s, 4 s, then jitter. |
| `wait=wait_fixed(2)` | `RetryConfig(delay=2, backoff_factor=1.0, jitter=False)` | |
| `wait=wait_exponential(multiplier=1, max=10)` | `RetryConfig(delay=1, backoff_factor=2.0, max_delay=10, jitter=False)` | Same formula, same waits: 1, 2, 4, 8, 10 s. See [the math](#how-does-wait_exponential-compare-to-delay-and-backoff_factor). |
| `wait_exponential(exp_base=3)` | `RetryConfig(backoff_factor=3.0, jitter=False)` | Waits are capped at `max_delay`, 60 s by default. tenacity's default `max` is effectively unlimited. |
| `wait_exponential(min=4)` | `RetryConfig(delay_func=...)` | There is no minimum parameter. |
| `wait=wait_random_exponential(multiplier=1, max=10)` | `RetryConfig(delay=1, max_delay=10)` | `jitter=True` is the default. pyresilience never waits less than 10% of the computed delay. |
| `wait=wait_exception(predicate)` | `RetryConfig(delay_func=...)` | `delay_func(attempt, trigger)` receives the exception. For HTTP `Retry-After`, use [`retry_after_delay()`](../advanced/http.md). |
| `wait_random`, `wait_incrementing`, `wait_chain`, `wait_exponential_jitter`, `wait_a + wait_b` | `RetryConfig(delay_func=...)` | Return any delay in seconds; it is clamped to `[0, max_delay]`. |

### Retry conditions

| tenacity | pyresilience | Notes |
|---|---|---|
| `retry=retry_if_exception_type((ConnectionError, TimeoutError))` | `RetryConfig(retry_on=(ConnectionError, TimeoutError))` | Both default to any `Exception`. |
| `retry=retry_if_not_exception_type(AuthError)` | `RetryConfig(ignore_on=(AuthError,))` | `ignore_on` wins over `retry_on`. The exception also skips the fallback. |
| `retry=retry_if_result(lambda r: r is None)` | `RetryConfig(retry_on_result=lambda r: r is None)` | When attempts run out, pyresilience returns the last result. tenacity raises `RetryError`. |
| `retry_if_exception_type(X) | retry_if_result(p)` | `RetryConfig(retry_on=(X,), retry_on_result=p)` | Either one triggers a retry. |
| `retry_if_exception(predicate)`, `retry_if_exception_message(...)`, `retry_if_exception_cause_type(...)`, `&` combinations | None | `retry_on` matches exception types only. Raise a dedicated exception type inside the function. |
| `raise TryAgain` | Raise an exception listed in `retry_on` | |

### Errors, callbacks and statistics

| tenacity | pyresilience | Notes |
|---|---|---|
| `reraise=True` | The default | The last exception is raised unchanged. |
| `RetryError` (default, `reraise=False`) | None | Catch the original exception types. See [exceptions](#what-exception-do-i-get-when-retries-run-out). |
| `retry_error_callback=fn` | `fallback=FallbackConfig(handler=fn)` | The handler receives the exception, not a `RetryCallState`. It also runs for exceptions outside `retry_on` (narrow this with `fallback_on`) and for calls rejected by the circuit breaker, rate limiter or bulkhead. It does not run when `retry_on_result` retries run out. |
| `before_sleep=before_sleep_log(logger, logging.WARNING)` | `listeners=[...]` handling `EventType.RETRY` | Emitted before each wait with `attempt`, `error` and `detail` (`"retrying in 2.00s"`). Listeners are called synchronously, also for async functions; tenacity's async callbacks have no equivalent. |
| `after=after_log(...)` | `EventType.RETRY` and `EventType.RETRY_EXHAUSTED` | |
| `before=before_log(...)` | None | No event fires before an attempt starts. |
| `fn.statistics` | [`MetricsCollector`](../advanced/observability.md#metricscollector) listener | Event counts and latency per function, across calls. |
| `fn.retry_with(stop=...)` | None | Decorate the original function again: `resilient(retry=RetryConfig(...))(fn.__wrapped__)`. |

### Call styles

| tenacity | pyresilience | Notes |
|---|---|---|
| `@retry(...)` on `def` or `async def` | `@resilient(retry=RetryConfig(...))` | Sync or async is detected from the function. |
| `@retry` with no arguments | `@resilient(retry=RetryConfig())` | Bare `@retry` retries forever with no wait. Bare `@resilient` applies no pattern at all. |
| `Retrying(...)(fn, *args)`, `await AsyncRetrying(...)(fn, *args)` | `resilient(retry=RetryConfig(...))(fn)(*args)` | Build the wrapper once and reuse it. See [the iterator style](#is-there-an-equivalent-of-tenacitys-retrying-iterator). |
| `for attempt in Retrying(...): with attempt: ...` | None | Move the block into a function. |
| `async for attempt in AsyncRetrying(...)` | None | Move the block into an `async def`. |
| `sleep=` (custom sleep, for tests) | None | Use `delay=0` in tests. |

## Before and after: a typical tenacity decorator

A common tenacity setup retries network errors with randomized exponential backoff and logs each retry:

=== "tenacity"

    ```python
    import logging

    import requests
    from tenacity import (
        before_sleep_log,
        retry,
        retry_if_exception_type,
        stop_after_attempt,
        wait_random_exponential,
    )

    logger = logging.getLogger(__name__)


    @retry(
        stop=stop_after_attempt(5),
        wait=wait_random_exponential(multiplier=0.5, max=10),
        retry=retry_if_exception_type((requests.ConnectionError, requests.Timeout)),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    def get_user(user_id: int) -> dict:
        response = requests.get(f"https://api.example.com/users/{user_id}", timeout=5)
        response.raise_for_status()
        return response.json()
    ```

=== "pyresilience"

    ```python
    import logging

    import requests
    from pyresilience import EventType, ResilienceEvent, RetryConfig, resilient

    logger = logging.getLogger(__name__)


    def log_retry(event: ResilienceEvent) -> None:
        if event.event_type == EventType.RETRY:
            logger.warning(
                "Retrying %s after attempt %d: %r (%s)",
                event.function_name, event.attempt, event.error, event.detail,
            )


    @resilient(
        retry=RetryConfig(
            max_attempts=5,
            delay=0.5,
            max_delay=10,
            retry_on=(requests.ConnectionError, requests.Timeout),
        ),
        listeners=[log_retry],
    )
    def get_user(user_id: int) -> dict:
        response = requests.get(f"https://api.example.com/users/{user_id}", timeout=5)
        response.raise_for_status()
        return response.json()
    ```

`backoff_factor` defaults to 2.0 and `jitter` to `True`. Together they give the randomized exponential waits of `wait_random_exponential`, except that a wait is never shorter than 10% of the computed delay. `reraise=True` is how pyresilience always behaves. A listener that raises is logged and ignored, so a logging bug cannot break the call.

## What exception do I get when retries run out?

By default tenacity raises `tenacity.RetryError`, chained from the last exception; `reraise=True` raises the last exception instead. pyresilience always raises the last exception unchanged, so `except RetryError` blocks become `except` on your own exception types:

=== "tenacity"

    ```python
    import requests
    from tenacity import RetryError, retry, stop_after_attempt


    @retry(stop=stop_after_attempt(3))
    def fetch() -> bytes:
        return requests.get("https://api.example.com/data", timeout=5).content


    try:
        fetch()
    except RetryError as err:
        print("gave up:", err.last_attempt.exception())
    ```

=== "pyresilience"

    ```python
    import requests
    from pyresilience import RetryConfig, resilient


    @resilient(retry=RetryConfig(max_attempts=3))
    def fetch() -> bytes:
        return requests.get("https://api.example.com/data", timeout=5).content


    try:
        fetch()
    except requests.RequestException as err:
        print("gave up:", err)
    ```

Two more differences:

- **Result-based retries.** When `retry_on_result` still matches on the last attempt, pyresilience returns that result. tenacity raises `RetryError` in that case, even with `reraise=True`. Check the result after the call if you relied on that exception.
- **pyresilience's own errors.** The other patterns raise their own exceptions, all subclasses of `ResilienceError`: `ResilienceTimeoutError` (also a `TimeoutError`) when a timeout or deadline ends the call, `CircuitOpenError` while the circuit is open, `RateLimitExceededError` and `BulkheadFullError`. When the overall deadline stops the retries, the `ResilienceTimeoutError` is chained from the last error (`err.__cause__`).

## How does wait_exponential compare to delay and backoff_factor?

Both libraries compute the wait after attempt `n` (counting from 1) the same way:

| | Formula |
|---|---|
| tenacity `wait_exponential(multiplier, max, exp_base, min)` | `multiplier * exp_base ** (n - 1)`, clamped to `[min, max]` |
| pyresilience `RetryConfig(delay, backoff_factor, max_delay)` | `delay * backoff_factor ** (n - 1)`, capped at `max_delay`, then jitter when `jitter=True` |

So `wait_exponential(multiplier=1, max=10)` and `RetryConfig(delay=1, backoff_factor=2, max_delay=10, jitter=False)` both wait 1, 2, 4, 8 and 10 seconds. Three things differ:

1. **Jitter is on by default in pyresilience.** `wait_exponential` has none. With `jitter=True`, each wait is a random value between 10% and 100% of the computed delay, which is tenacity's `wait_random_exponential` (full jitter) with a floor. Set `jitter=False` to keep the exact waits of `wait_fixed` or `wait_exponential`.
2. **There is no `min`.** Use `delay_func`, which receives the attempt number and the exception or result that triggered the retry. A value it returns is used as is (no jitter), clamped to `[0, max_delay]`:

    ```python
    import requests
    from pyresilience import RetryConfig, resilient


    def exponential_from_4s(attempt: int, trigger: object) -> float:
        # tenacity: wait_exponential(multiplier=1, min=4, max=10)
        return max(4.0, 1.0 * 2 ** (attempt - 1))


    @resilient(retry=RetryConfig(max_attempts=6, max_delay=10, delay_func=exponential_from_4s))
    def get_status() -> str:
        return requests.get("https://api.example.com/status", timeout=5).text
    ```

    This waits 4, 4, 4, 8 and 10 seconds, like the tenacity version. Return `None` from `delay_func` to fall back to the configured backoff for that attempt.

3. **The defaults differ.** tenacity waits 0 seconds unless you pass `wait=`. `RetryConfig()` computes 1 s, 2 s, 4 s, ... capped at 60 s, then applies jitter.

## Does tenacity have a timeout per attempt?

No. tenacity has no timeout of its own. `stop_after_delay` is checked after an attempt has finished, so an attempt that hangs is never interrupted, and the next wait can still run past the limit. With tenacity, the timeout has to come from inside the function, for example `asyncio.wait_for` or the HTTP client's timeout. pyresilience has both a per-attempt timeout and an overall deadline:

=== "tenacity"

    ```python
    import asyncio

    import httpx
    from tenacity import (
        retry,
        retry_if_exception_type,
        stop_after_attempt,
        stop_after_delay,
        wait_exponential,
    )


    @retry(
        stop=stop_after_attempt(5) | stop_after_delay(20),
        wait=wait_exponential(multiplier=0.5, max=8),
        retry=retry_if_exception_type((httpx.TransportError, asyncio.TimeoutError)),
        reraise=True,
    )
    async def get_report(client: httpx.AsyncClient, report_id: str) -> dict:
        # tenacity cannot bound an attempt: do it inside the function
        response = await asyncio.wait_for(
            client.get(f"https://api.example.com/reports/{report_id}"), timeout=5
        )
        response.raise_for_status()
        return response.json()
    ```

=== "pyresilience"

    ```python
    import httpx
    from pyresilience import RetryConfig, TimeoutConfig, resilient


    @resilient(
        retry=RetryConfig(
            max_attempts=5,
            delay=0.5,
            max_delay=8,
            jitter=False,
            retry_on=(httpx.TransportError, TimeoutError),
        ),
        timeout=TimeoutConfig(seconds=5, total_seconds=20),
    )
    async def get_report(client: httpx.AsyncClient, report_id: str) -> dict:
        response = await client.get(f"https://api.example.com/reports/{report_id}")
        response.raise_for_status()
        return response.json()
    ```

Each attempt gets 5 seconds or the time left before the 20-second deadline, whichever is shorter. When the time left cannot cover the next wait, the call stops at once and raises `ResilienceTimeoutError` chained from the last error, instead of sleeping past the deadline. Both `total_seconds` and this early stop need pyresilience 0.5.0 or later. For a single deadline over all attempts, the equivalent of `stop_after_delay`, use `TimeoutConfig(seconds=20, per_attempt=False)`.

Against a server that never answers, the tenacity version gives up after about 23.5 seconds and four attempts: its fourth attempt starts at 18.5 seconds and runs its full 5 seconds. The pyresilience version raises at 20 seconds.

!!! warning "Keep `TimeoutError` in a narrowed `retry_on`"
    A timed-out attempt raises `ResilienceTimeoutError`, a subclass of `TimeoutError`. If you narrow `retry_on`, include `TimeoutError`, or timed-out attempts are not retried.

For sync functions the call runs on a worker thread. The caller gets `ResilienceTimeoutError` on time, and the thread is interrupted on a best-effort basis: a blocking C call, such as a socket read, runs on until it returns. Keep the HTTP client's own timeout as well. Details are in [TimeLimiter](../core/timelimiter.md).

## Does tenacity have a circuit breaker?

No. tenacity only retries. To get a tenacity circuit breaker, you stack a second library such as [pybreaker](https://pypi.org/project/pybreaker/) under the retry decorator, and the wiring is yours: two configurations, the decorator order, and keeping tenacity from retrying pybreaker's `CircuitBreakerError`. In pyresilience the circuit breaker is one more argument:

=== "tenacity + pybreaker"

    ```python
    import pybreaker
    import requests
    from tenacity import (
        retry,
        retry_if_not_exception_type,
        stop_after_attempt,
        wait_exponential,
    )

    breaker = pybreaker.CircuitBreaker(fail_max=5, reset_timeout=30)


    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.5, max=5),
        retry=retry_if_not_exception_type(pybreaker.CircuitBreakerError),
        reraise=True,
    )
    @breaker
    def get_prices() -> dict:
        response = requests.get("https://api.example.com/prices", timeout=5)
        response.raise_for_status()
        return response.json()
    ```

=== "pyresilience"

    ```python
    import requests
    from pyresilience import CircuitBreakerConfig, RetryConfig, resilient


    @resilient(
        retry=RetryConfig(max_attempts=3, delay=0.5, max_delay=5),
        circuit_breaker=CircuitBreakerConfig(failure_threshold=5, recovery_timeout=30),
    )
    def get_prices() -> dict:
        response = requests.get("https://api.example.com/prices", timeout=5)
        response.raise_for_status()
        return response.json()
    ```

Every failed attempt counts toward `failure_threshold`, and the breaker is checked again before each retry. If an attempt opens the circuit and attempts remain, the call still waits out the retry delay, then raises `CircuitOpenError` instead of calling the function again. With pybreaker, the call that trips the breaker raises `CircuitBreakerError` at once. Later calls fail fast with `CircuitOpenError`, without calling the function, until `recovery_timeout` has passed. Add `fallback=FallbackConfig(handler=...)` to return a default value instead. Sliding-window failure rates and slow-call detection are covered in [CircuitBreaker](../core/circuitbreaker.md).

## What does pyresilience add beyond retries?

- **Circuit breaker**: consecutive failures or a sliding-window failure rate, plus slow-call detection. [CircuitBreaker](../core/circuitbreaker.md)
- **Timeouts**: per attempt, one deadline for the whole call, or both at once with `total_seconds` (0.5.0+), plus an idle limit for streamed results (0.5.0+). [TimeLimiter](../core/timelimiter.md)
- **Rate limiter**: a token bucket that can wait for capacity; several limits at once, token costs for LLM APIs and limits that follow rate-limit headers (0.5.0+). [RateLimiter](../core/ratelimiter.md)
- **Bulkhead**: caps concurrent calls and frees the slot during retry waits. [Bulkhead](../core/bulkhead.md)
- **Fallback**: a static value or a handler, plus alternatives tried with the same arguments and a cooldown for a failing target (0.5.0+). [Fallback](../core/fallback.md)
- **Cache**: LRU with TTL and stampede protection. [Cache](../core/cache.md)
- **Retry budget**: a token bucket that caps retries during an outage. The functions under one registry name share one budget. [Registry](../advanced/registry.md#shared-state)
- **HTTP 429 handling**: `retry_on_status()` and `retry_after_delay()` for `Retry-After`. [HTTP & LLM Helpers](../advanced/http.md), [Retry HTTP 429](../guides/retry-http-429.md)
- **One event stream** for every pattern: JSON logs, metrics, Prometheus and OpenTelemetry. [Observability](../advanced/observability.md)
- **Lower overhead**: in the project benchmark (macOS on Apple Silicon, 100,000 calls of a no-op function that never fails), a pyresilience call took 0.64 μs and a tenacity call 6.64 μs. In the benchmark's retry case the configured waits dominate: pyresilience was set up to wait 3 ms per call and tenacity 2 ms, and pyresilience measured slower. See [Performance](../advanced/performance.md) and the [benchmark tables](../getting-started/comparison.md#performance-benchmarks).

The patterns run in a fixed order: cache, circuit breaker, rate limiter, bulkhead, then retry around the timeout around your function, with the fallback last ([Execution Order](../advanced/combining.md#execution-order)). A full policy for one dependency:

```python
import requests
from pyresilience import (
    CircuitBreakerConfig,
    FallbackConfig,
    RateLimiterConfig,
    RetryConfig,
    TimeoutConfig,
    resilient,
)


@resilient(
    retry=RetryConfig(
        max_attempts=4,
        delay=0.5,
        max_delay=8,
        retry_on=(requests.ConnectionError, requests.Timeout, TimeoutError),
    ),
    timeout=TimeoutConfig(seconds=5, total_seconds=20),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5, recovery_timeout=30),
    rate_limiter=RateLimiterConfig(max_calls=10, period=1.0, max_wait=2.0),
    fallback=FallbackConfig(handler=lambda exc: {"status": "unknown"}),
)
def get_service_status(service: str) -> dict:
    response = requests.get(f"https://status.example.com/{service}", timeout=5)
    response.raise_for_status()
    return response.json()
```

## Is there an equivalent of tenacity's Retrying iterator?

No. pyresilience wraps functions; it has no iterator or context-manager style for retrying a block of code. Move the block into a function:

=== "tenacity"

    ```python
    import requests
    from tenacity import Retrying, stop_after_attempt, wait_fixed

    for attempt in Retrying(stop=stop_after_attempt(3), wait=wait_fixed(1), reraise=True):
        with attempt:
            response = requests.get("https://api.example.com/health", timeout=5)
            response.raise_for_status()
    ```

=== "pyresilience"

    ```python
    import requests
    from pyresilience import RetryConfig, resilient


    @resilient(retry=RetryConfig(max_attempts=3, delay=1, backoff_factor=1.0, jitter=False))
    def check_health() -> None:
        response = requests.get("https://api.example.com/health", timeout=5)
        response.raise_for_status()


    check_health()
    ```

`resilient(...)` returns an ordinary decorator, so the call style `Retrying(...)(fn, *args)` becomes `resilient(retry=RetryConfig(...))(fn)(*args)`. Build such a wrapper once, at import time, and reuse it: the wrapper holds the circuit breaker, rate limiter, cache and timeout thread pool, and a new wrapper starts with fresh state.

## Checklist to migrate from tenacity

1. Replace `@retry(...)` with `@resilient(retry=RetryConfig(...))`. A bare `@resilient` applies no pattern; it does not retry.
2. Translate `stop=`, `wait=` and `retry=` with the tables above. Add `jitter=False` where you need the exact waits of `wait_fixed` or `wait_exponential`.
3. Replace `except RetryError` with your own exception types, and catch `ResilienceError` for rejections by the other patterns.
4. Review `retry_if_result` code: pyresilience returns the last result instead of raising.
5. Move `before_sleep` and `after` callbacks into a listener.
6. If you add a timeout and narrow `retry_on`, include `TimeoutError`.
7. Keep the timeouts of your HTTP or database client.
8. In tests, use `delay=0` instead of a custom `sleep=`.

Next: the [Retry](../core/retry.md) guide covers every `RetryConfig` option, and the [API reference](../api.md#retryconfig) lists the defaults.

## Related pages

- [Migrate from backoff](from-backoff.md)
- [Migrate from pybreaker or circuitbreaker](from-pybreaker.md)
