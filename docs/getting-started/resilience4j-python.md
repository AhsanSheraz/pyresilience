---
title: "Resilience4j for Python: config mapping and migration"
description: "A Python equivalent of Resilience4j: map CircuitBreaker, Retry, RateLimiter, Bulkhead and TimeLimiter settings to pyresilience and see where behavior differs."
---

# Resilience4j for Python with pyresilience

pyresilience brings the Resilience4j patterns to Python: circuit breaker, retry, rate limiter, bulkhead, time limiter, cache and fallback, configured on one `@resilient` decorator that works on sync and async functions. This page maps the Resilience4j modules and their main configuration properties to pyresilience parameters, marks the ones with no equivalent, and explains where behavior and call order differ.

!!! note "Versions"
    Checked against pyresilience 0.5.1 and the Resilience4j documentation and source in December 2026. Parameters added after 0.4.0 name the pyresilience version that introduced them.

## Is there a Python equivalent of Resilience4j?

Resilience4j runs on the JVM, so a Python service needs a Python library. pyresilience is modeled on Resilience4j and has a counterpart for each of its six core modules (CircuitBreaker, RateLimiter, Bulkhead, Retry, TimeLimiter and Cache), except the thread-pool variant of the bulkhead. It has nothing like the separate `resilience4j-hedge` module. What changes when you move code:

- **One decorator per function instead of one object per module.** `@resilient(circuit_breaker=..., retry=...)` builds the configured circuit breaker, rate limiter and bulkhead for that one function. To share them between functions, as several methods share a named Resilience4j instance, register the policy under a name in a [`ResilienceRegistry`](#circuitbreakerregistry-vs-resilienceregistry).
- **Configs are dataclasses.** `CircuitBreakerConfig(sliding_window_size=100)` replaces `CircuitBreakerConfig.custom().slidingWindowSize(100).build()`. Many invalid values raise `ValueError` when the config is created, but a few fields are not checked.
- **Seconds and fractions.** Durations are `float` seconds and rates are fractions: `waitDurationInOpenState: 60s` becomes `recovery_timeout=60.0`, and `failureRateThreshold: 50` becomes `failure_rate_threshold=0.5`.
- **Different defaults.** Many defaults differ from Resilience4j's (see the tables below), so write out each value when you port a configuration.
- **Sync and async share one API.** The decorator detects `async def` functions. There is no separate variant for futures or reactive types, and `TimeoutConfig` also works on plain blocking functions.
- **No Spring layer.** There is no YAML or properties binding and no actuator endpoint: the policy is Python code. pyresilience has no runtime dependencies and comes with helpers for [FastAPI, Django and Flask](../advanced/frameworks.md).

### Resilience4j defaults, written out in pyresilience

These settings match `CircuitBreakerConfig.ofDefaults()`, `RetryConfig.ofDefaults()` and `TimeLimiterConfig.ofDefaults()`, except for the two defaults noted below the code:

```python
import requests
from pyresilience import CircuitBreakerConfig, RetryConfig, TimeoutConfig, resilient


@resilient(
    # CircuitBreakerConfig.ofDefaults(), without the slow-call rule
    circuit_breaker=CircuitBreakerConfig(
        sliding_window_size=100,
        minimum_calls=100,
        failure_rate_threshold=0.5,
        recovery_timeout=60.0,
    ),
    # RetryConfig.ofDefaults(): 3 attempts with a fixed 500 ms wait
    retry=RetryConfig(max_attempts=3, delay=0.5, backoff_factor=1.0, jitter=False),
    # TimeLimiterConfig.ofDefaults()
    timeout=TimeoutConfig(seconds=1.0),
)
def get_stock(sku: str) -> dict:
    response = requests.get(f"https://inventory.example.com/stock/{sku}", timeout=1.0)
    response.raise_for_status()
    return response.json()
```

Two defaults are left out. Resilience4j's slow-call rule opens the breaker only when every call in the window is slower than 60 s; add `slow_call_duration=60.0, slow_call_rate_threshold=1.0` if you rely on it. `permittedNumberOfCallsInHalfOpenState: 10` has no exact counterpart (see `success_threshold` below).

Configs created without arguments use pyresilience's own defaults: `CircuitBreakerConfig()` opens after 5 consecutive failures and stays open for 30 s, `RetryConfig()` makes 3 attempts with exponential backoff and jitter starting at 1 s, and `TimeoutConfig()` allows 30 s. A bare `@resilient` with no arguments enables nothing.

## Which pyresilience feature replaces each Resilience4j module?

| Resilience4j | pyresilience | Argument |
|---|---|---|
| `CircuitBreaker` | [`CircuitBreakerConfig`](../core/circuitbreaker.md), or the standalone `CircuitBreaker` class | `circuit_breaker=` |
| `Retry` | [`RetryConfig`](../core/retry.md) | `retry=` |
| `RateLimiter` | [`RateLimiterConfig`](../core/ratelimiter.md) | `rate_limiter=` |
| `Bulkhead` (semaphore) | [`BulkheadConfig`](../core/bulkhead.md) | `bulkhead=` |
| `ThreadPoolBulkhead` | No equivalent | |
| `TimeLimiter` | [`TimeoutConfig`](../core/timelimiter.md). Resilience4j decorates a `CompletionStage` or `Future`; pyresilience times plain functions and coroutines | `timeout=` |
| `Cache` (wraps a JCache instance) | [`CacheConfig`](../core/cache.md), an in-process LRU cache with a TTL | `cache=` |
| `Hedge` (`resilience4j-hedge`) | No equivalent | |
| Fallback (`Decorators.withFallback`, `fallbackMethod`) | `FallbackConfig` | `fallback=` |
| `CircuitBreakerRegistry`, `RetryRegistry` and the other registries | `ResilienceRegistry` | `@registry.decorator(name)` |
| `getEventPublisher()` consumers | Listener callables | `listeners=` |
| `resilience4j-micrometer` | `PrometheusListener`, `OpenTelemetryListener`, `MetricsCollector` | `listeners=` |
| Spring Boot health indicators | `health_check(registry)` | |

pyresilience also has a [retry budget](../core/retry.md#retry-budget) shared by many functions, [shared state across processes](../advanced/shared-state.md) (0.5.0) and [presets](../advanced/presets.md) such as `http_policy()` and `llm_policy()`.

## Resilience4j configuration properties in pyresilience

Resilience4j names are the config builder and Spring Boot property names. Defaults are in parentheses. pyresilience durations are seconds.

### CircuitBreaker properties

| Resilience4j (default) | pyresilience (default) | Notes |
|---|---|---|
| `slidingWindowType` (`COUNT_BASED`) | `sliding_window_size` > 0 | Count-based only. With `sliding_window_size=0`, the default, the breaker opens after `failure_threshold` (5) consecutive failures. `TIME_BASED`: no equivalent. |
| `slidingWindowSize` (100) | `sliding_window_size` (0) | Number of recorded calls in the window. |
| `minimumNumberOfCalls` (100) | `minimum_calls` (0) | 0 means the window size. Resilience4j lowers a larger value to `slidingWindowSize`; pyresilience does not, and a breaker with `minimum_calls` above `sliding_window_size` never opens. |
| `failureRateThreshold` (50) | `failure_rate_threshold` (0.5) | A fraction from 0.0 to 1.0. The breaker opens at or above it. |
| `slowCallDurationThreshold` (60000 ms) | `slow_call_duration` (0.0) | 0 turns slow-call tracking off. Slow calls count only in sliding-window mode. |
| `slowCallRateThreshold` (100) | `slow_call_rate_threshold` (1.0) | A fraction. |
| `waitDurationInOpenState` (60000 ms) | `recovery_timeout` (30.0) | |
| `waitIntervalFunctionInOpenState` (`enableExponentialBackoff` in Spring Boot) | No equivalent | `recovery_timeout` is fixed. |
| `automaticTransitionFromOpenToHalfOpenEnabled` (false) | No option | No background thread: the breaker becomes HALF_OPEN at the first call after `recovery_timeout`, as with the Resilience4j default. Reading its state, as `health_check()` does, also moves it. |
| `permittedNumberOfCallsInHalfOpenState` (10) | `success_threshold` (2) | A different rule: HALF_OPEN closes after `success_threshold` consecutive successes and reopens on the first failure. The number of calls let through in HALF_OPEN is not limited. |
| `maxWaitDurationInHalfOpenState` (0 ms) | No equivalent | |
| `recordExceptions` (empty: all) | `error_types` (`(Exception,)`) | Exceptions outside `error_types` are not recorded at all. Resilience4j counts them as successes. |
| `ignoreExceptions` (empty) | `ignore_on` (`()`) | Wins over `error_types`. |
| `recordFailurePredicate`, `ignoreExceptionPredicate`, `recordResultPredicate` | No equivalent | Match on exception types instead. |
| `transitionToForcedOpenState()` | `force_open()` | Opens now, but `recovery_timeout` still applies: the breaker turns HALF_OPEN afterwards. |
| `transitionToClosedState()`, `reset()` | `force_close()`, `reset()` | |
| `transitionToDisabledState()`, `transitionToMetricsOnlyState()` | No equivalent | |

!!! warning "Percentages become fractions"
    `failure_rate_threshold=50` raises `ValueError`. `slow_call_rate_threshold` is not range-checked in 0.5.1: `80` instead of `0.8` is accepted, and the slow-call rule never trips.

`force_open()`, `force_close()` and `reset()` are methods of the standalone [`CircuitBreaker`](../core/circuitbreaker.md#manual-control) class. The breaker that `@resilient` or a registry builds has no public accessor in 0.5.1.

### Retry properties

| Resilience4j (default) | pyresilience (default) | Notes |
|---|---|---|
| `maxAttempts` (3) | `max_attempts` (3) | Both count the first call. |
| `waitDuration` (500 ms) | `delay` (1.0) | The wait after the first failed attempt. |
| `intervalFunction` (fixed `waitDuration`) | `backoff_factor` (2.0) | pyresilience backs off exponentially by default. For a fixed wait, set `backoff_factor=1.0` and `jitter=False`. |
| `enableExponentialBackoff`, `exponentialBackoffMultiplier`, `IntervalFunction.ofExponentialBackoff(initial, multiplier)` | `delay`, `backoff_factor` | The same formula: the wait after attempt *n* is `delay * backoff_factor ** (n - 1)`. Set `jitter=False` to get exactly these waits. |
| `exponentialMaxWaitDuration`, `ofExponentialBackoff(initial, multiplier, max)` | `max_delay` (60.0) | |
| `enableRandomizedWait`, `randomizedWaitFactor`, `ofExponentialRandomBackoff(...)` | `jitter` (True) | A different spread: pyresilience waits a random time between 10% and 100% of the computed delay; Resilience4j picks a value within plus or minus `randomizationFactor` times the delay. |
| `intervalBiFunction` | `delay_func(attempt, trigger)` | Returns seconds, or `None` for the normal backoff. `trigger` is the exception or the rejected result. Clamped to `[0, max_delay]`. See [Dynamic Delays](../core/retry.md#dynamic-delays-delay_func). |
| `retryExceptions` (empty: all) | `retry_on` (`(Exception,)`) | |
| `ignoreExceptions` (empty) | `ignore_on` (`()`) | Raised at once: no retry and no fallback. |
| `retryOnException` (`retryExceptionPredicate` in Spring Boot) | No equivalent | Use `retry_on` and `ignore_on`. |
| `retryOnResult` (`resultPredicate` in Spring Boot) | `retry_on_result` (`None`) | |
| `failAfterMaxAttempts` (false) | No option | When `retry_on_result` still matches after the last attempt, the last result is returned, as with the Resilience4j default. |

### RateLimiter properties

| Resilience4j (default) | pyresilience (default) | Notes |
|---|---|---|
| `limitForPeriod` (50) | `max_calls` (10) | |
| `limitRefreshPeriod` (500 ns) | `period` (1.0) | pyresilience refills a token bucket continuously at `max_calls / period` and allows bursts of up to `max_calls`. Resilience4j's default limiter resets the permissions at the start of each cycle. |
| `timeoutDuration` (5 s) | `max_wait` (0.0) | 0 rejects at once with `RateLimitExceededError`. |
| `acquirePermission(permits)`, `Decorators.withRateLimiter(limiter, permits)` | `cost` (0.5.0) | A callable that receives the call's arguments and returns the units the call uses. |

Since 0.5.0 a limiter can also enforce several limits at once (`limits`, for example requests and tokens per minute), settle the real cost from the result (`actual_cost`), follow `Retry-After` and rate-limit headers (`feedback`) and charge every retry (`charge_retries`). See [RateLimiter](../core/ratelimiter.md).

### Bulkhead properties

| Resilience4j (default) | pyresilience (default) | Notes |
|---|---|---|
| `maxConcurrentCalls` (25) | `max_concurrent` (10) | |
| `maxWaitDuration` (0) | `max_wait` (0.0) | 0 rejects at once with `BulkheadFullError`. |
| `ThreadPoolBulkhead`: `maxThreadPoolSize`, `coreThreadPoolSize`, `queueCapacity`, `keepAliveDuration` | No equivalent | Closest: a sync function with `TimeoutConfig` runs on its own pool of up to `pool_size` threads, and extra calls wait for a free thread. Add `BulkheadConfig` to reject them instead. |

### TimeLimiter properties

| Resilience4j (default) | pyresilience (default) | Notes |
|---|---|---|
| `timeoutDuration` (1 s) | `TimeoutConfig.seconds` (30.0) | Applies to each attempt (`per_attempt=True`). Raises `ResilienceTimeoutError`, a subclass of `TimeoutError`. |
| `cancelRunningFuture` (true) | No option | A coroutine is cancelled. A sync function runs in a worker thread that gets a best-effort interrupt on CPython; a thread blocked in C code, such as a socket read, runs until that call returns. |

`TimeoutConfig` can also set one deadline for all attempts and retry waits (`total_seconds`, 0.5.0, or `per_attempt=False`) and an idle limit for streamed results (`stream_idle_seconds`, 0.5.0). See [TimeLimiter](../core/timelimiter.md).

### Cache and fallback

| Resilience4j | pyresilience (default) | Notes |
|---|---|---|
| `Cache.of(jcache)` | `CacheConfig` (`max_size=256`, `ttl=300.0`) | An in-process LRU cache keyed by the call's arguments; no JCache provider. Only successful results are stored (fallback values are not, since 0.5.1). |
| `Decorators.withFallback(...)`, `fallbackMethod` | `FallbackConfig` (`handler=None`, `fallback_on=(Exception,)`) | `handler` is a value or a callable that receives the exception, not the call's arguments. `alternatives` (0.5.0) are called with the original arguments. |

A Spring Boot `fallbackMethod` has the signature of the protected method plus one exception parameter. In pyresilience, a call rejected before its first attempt (`CircuitOpenError`, `RateLimitExceededError`, `BulkheadFullError`) goes to the fallback even when `fallback_on` does not list the error, and exceptions in `RetryConfig.ignore_on` never reach the fallback. See [Fallback](../core/fallback.md).

## How does call order compare with Resilience4j's aspect order?

Resilience4j's Spring Boot aspects run in this documented default order: `Retry ( CircuitBreaker ( RateLimiter ( TimeLimiter ( Bulkhead ( Function ) ) ) ) )`, so Retry is the outermost layer ([Resilience4j: Getting started with Spring Boot](https://resilience4j.readme.io/docs/getting-started-3)). You change it with the `retryAspectOrder`, `circuitBreakerAspectOrder`, `rateLimiterAspectOrder`, `timeLimiterAspectOrder` and `bulkheadAspectOrder` properties (for example, a `retryAspectOrder` greater than `circuitBreakerAspectOrder` makes the circuit breaker act after the retries are done), or by building the chain with `Decorators`, where each `withX(...)` call wraps the ones before it.

pyresilience has one fixed order for every function, and it cannot be changed: cache, then circuit breaker, then rate limiter, then bulkhead, then `retry(timeout(function))`, then fallback ([Combining Patterns](../advanced/combining.md#execution-order)). What that means pattern by pattern:

| | Resilience4j default aspect order | pyresilience 0.5.1 |
|---|---|---|
| Retry | Outermost: each attempt passes through the circuit breaker, rate limiter, time limiter and bulkhead | Inside the circuit breaker, rate limiter and bulkhead checks. Each attempt runs under the timeout |
| Circuit breaker | Records each attempt. When open, it throws `CallNotPermittedException`, which reaches Retry like any other exception | Records each attempt and is checked again after each retry wait. When open, the retry loop stops with `CircuitOpenError` |
| Rate limiter | Each attempt needs a permit | One permit per call. `charge_retries=True` (0.5.0) also charges each retry, without waiting |
| Time limiter | Wraps the bulkhead | Per attempt, inside the bulkhead: the wait for a bulkhead slot is not part of the timeout |
| Bulkhead | Innermost | Slot taken before the first attempt, released during retry waits, taken again before the next attempt. When no slot is free within `max_wait` at that point, the call raises `BulkheadFullError` and skips the fallback (0.5.1) |
| Fallback | Each annotation can name a `fallbackMethod` | One fallback, applied last |
| Cache | Not in the aspect chain | Checked first: a hit skips every other step |

The order is fixed, but decorators nest. To make every attempt wait for a rate-limiter permit, as with Resilience4j's default order, put the retry in an outer `@resilient`:

```python
import requests
from pyresilience import RateLimiterConfig, RetryConfig, resilient


# Retry ( RateLimiter ( Function ) ): every attempt waits up to 2 s for a permit
@resilient(retry=RetryConfig(max_attempts=3, delay=0.5))
@resilient(rate_limiter=RateLimiterConfig(max_calls=10, period=1.0, max_wait=2.0))
def get_stock(sku: str) -> dict:
    response = requests.get(f"https://inventory.example.com/stock/{sku}", timeout=2)
    response.raise_for_status()
    return response.json()
```

The outer decorator retries whatever the inner one raises, `RateLimitExceededError` included, unless you add it to `ignore_on`. Each decorator keeps its own state and emits its own events. Most code does not need this: the built-in order already records every attempt in the circuit breaker.

## CircuitBreakerRegistry vs ResilienceRegistry

Resilience4j has one registry per module (`CircuitBreakerRegistry`, `RetryRegistry`, `RateLimiterRegistry`, `BulkheadRegistry`, `TimeLimiterRegistry`), and `registry.circuitBreaker("inventory")` returns the shared instance for a name, created from the default config when needed. pyresilience has one [`ResilienceRegistry`](../advanced/registry.md), and each name holds a complete `ResilienceConfig`: every pattern plus its listeners.

| Resilience4j | pyresilience |
|---|---|
| `instances.<name>` in Spring Boot, `registry.circuitBreaker(name, config)` | `registry.register(name, config)` and `@registry.decorator(name)` |
| Default config for names without their own entry | `registry.set_default(config)` |
| `baseConfig` | `dataclasses.replace(base, ...)`: the configs are dataclasses, and `replace()` validates the new values |
| `getAllCircuitBreakers()` | `registry.names` |
| Health indicators | `health_check(registry)` |

```python
import dataclasses

from pyresilience import (
    CircuitBreakerConfig,
    ResilienceConfig,
    ResilienceRegistry,
    RetryConfig,
)

# resilience4j.circuitbreaker.configs.default
default_breaker = CircuitBreakerConfig(sliding_window_size=50, minimum_calls=20)

registry = ResilienceRegistry()
registry.set_default(ResilienceConfig(circuit_breaker=default_breaker))
registry.register(
    "inventory",
    ResilienceConfig(
        circuit_breaker=default_breaker,
        retry=RetryConfig(max_attempts=3),
    ),
)
# instances.payments: baseConfig default, waitDurationInOpenState 120s
payments_breaker = dataclasses.replace(default_breaker, recovery_timeout=120.0)
registry.register("payments", ResilienceConfig(circuit_breaker=payments_breaker))
print(registry.names)  # ['inventory', 'payments']
```

Functions decorated with the same name share the circuit breaker, the rate limits, the retry budget and the fallback cooldown, also between sync and async functions (0.5.0). Bulkhead slots and cached results are shared only among functions of the same kind, sync or async. Register names before you decorate: a function keeps the policy it was decorated with, so `register()` on an existing name changes only functions decorated afterwards.

## EventPublisher vs listeners

A Resilience4j instance publishes typed events through `getEventPublisher()`. In pyresilience, every pattern of a decorated function or registry name reports to the same `listeners`: callables that receive a [`ResilienceEvent`](../advanced/observability.md#event-system) with `event_type`, `function_name`, `attempt`, `error`, `detail`, `context` and `duration`. Listeners run synchronously in the thread or event loop of the call. An exception in a listener is logged as a warning and does not fail the call.

| Resilience4j event consumer | pyresilience `EventType` |
|---|---|
| CircuitBreaker `onStateTransition` to OPEN | `CIRCUIT_OPEN`, with the exception in `event.error`. Not emitted when the slow-call rule opens the breaker on a successful call; the next rejected call reports it |
| CircuitBreaker `onCallNotPermitted` | `CIRCUIT_OPEN`, with `event.error` set to `None` |
| CircuitBreaker `onStateTransition` to CLOSED | `CIRCUIT_CLOSED` |
| CircuitBreaker `onStateTransition` to HALF_OPEN | Not emitted in 0.5.1: `EventType.CIRCUIT_HALF_OPEN` exists, but nothing emits it |
| CircuitBreaker `onSuccess`, `onError` | `SUCCESS`, `FAILURE`: once per call, after the retries |
| CircuitBreaker `onSlowCallRateExceeded` | `SLOW_CALL` for each slow call that succeeds. A slow failure counts toward the slow-call rate but emits no `SLOW_CALL`. The breaker counts slow calls only in sliding-window mode |
| CircuitBreaker `onFailureRateExceeded`, `onIgnoredError`, `onReset` | No separate event |
| Retry `onRetry` | `RETRY`; `event.detail` holds the wait, for example `retrying in 0.50s` |
| Retry `onError` | `RETRY_EXHAUSTED`, then `FAILURE` or `FALLBACK_USED` |
| Retry `onIgnoredError` | `FAILURE` |
| Retry `onSuccess` | `SUCCESS`, with the attempt number in `event.attempt` |
| RateLimiter `onFailure` | `RATE_LIMITED` |
| Bulkhead `onCallRejected` | `BULKHEAD_REJECTED` |
| TimeLimiter `onTimeout` | `TIMEOUT` |
| Cache `onCacheHit`, `onCacheMiss` | `CACHE_HIT`, `CACHE_MISS` |
| Fallback | `FALLBACK_USED`, and `COOLDOWN` (0.5.0) |

## Micrometer vs Prometheus and OpenTelemetry listeners

`resilience4j-micrometer` binds a registry to a `MeterRegistry` and publishes timers, counters and gauges such as `resilience4j.circuitbreaker.state` ([Resilience4j: Micrometer](https://resilience4j.readme.io/docs/micrometer)). pyresilience builds metrics from events, through listeners:

| Resilience4j metric | pyresilience |
|---|---|
| `resilience4j.circuitbreaker.calls` | `PrometheusListener`: a `<namespace>_call_duration_seconds` histogram labeled by `function_name`. It times the attempt that succeeded; failed calls are not timed |
| `resilience4j.circuitbreaker.not.permitted.calls`, `resilience4j.retry.calls`, `resilience4j.timelimiter.calls` | `<namespace>_events_total`, a counter labeled by `event_type` and `function_name` (`circuit_open`, `retry`, `retry_exhausted`, `timeout` and the others) |
| `resilience4j.circuitbreaker.state` | No gauge. Poll `health_check(registry)`: no event marks the move to HALF_OPEN |
| `resilience4j.circuitbreaker.failure.rate`, `slow.call.rate`, `buffered.calls` | `CircuitBreaker.metrics` on a standalone breaker: `failure_rate`, `slow_call_rate`, `total_calls`, `state` |
| `resilience4j.ratelimiter.available.permissions`, `resilience4j.bulkhead.available.concurrent.calls` | No gauge. Rejections are counted as `rate_limited` and `bulkhead_rejected` events |
| Traces | `OpenTelemetryListener` adds each event, named like `pyresilience.retry`, to the current span as a span event, and drops it when no span is recording. It creates no spans and no metrics |
| In-process numbers | `MetricsCollector.summary()`: event counts, success rate, average and p99 latency per function |

```python
import requests
from prometheus_client import start_http_server
from pyresilience import (
    CircuitBreakerConfig,
    MetricsCollector,
    ResilienceConfig,
    ResilienceRegistry,
    RetryConfig,
)
from pyresilience.contrib.prometheus import PrometheusListener

# One instance per process: it registers its metrics globally
prometheus = PrometheusListener(namespace="inventory_app")
metrics = MetricsCollector()

registry = ResilienceRegistry()
registry.register(
    "inventory",
    ResilienceConfig(
        circuit_breaker=CircuitBreakerConfig(sliding_window_size=20),
        retry=RetryConfig(max_attempts=3),
        listeners=[prometheus, metrics],
    ),
)


@registry.decorator("inventory")
def get_stock(sku: str) -> dict:
    response = requests.get(f"https://inventory.example.com/stock/{sku}", timeout=2)
    response.raise_for_status()
    return response.json()


start_http_server(8000)  # exposes the metrics on port 8000 at /metrics
```

Create the `PrometheusListener` once and pass the same object to every policy: a second instance with the same namespace raises `ValueError` (duplicated timeseries). `PrometheusListener` needs `prometheus-client`. `OpenTelemetryListener` (`from pyresilience.contrib.otel import OpenTelemetryListener`) needs `opentelemetry-api`. See [Observability](../advanced/observability.md).

## Full example: a Resilience4j instance as a pyresilience policy

A Spring Boot service that configures an `inventory` instance for every module ports to one registry entry. The comments name the Resilience4j property each line replaces.

```python
import logging
from typing import Optional

import requests
from pyresilience import (
    BulkheadConfig,
    CircuitBreakerConfig,
    EventType,
    FallbackConfig,
    RateLimiterConfig,
    ResilienceConfig,
    ResilienceEvent,
    ResilienceRegistry,
    RetryConfig,
    TimeoutConfig,
    health_check,
)

BASE_URL = "https://inventory.example.com"
LOGGED_EVENTS = {EventType.CIRCUIT_OPEN, EventType.CIRCUIT_CLOSED, EventType.RETRY}
log = logging.getLogger("inventory")


class ClientError(Exception):
    """A 4xx answer: the request is wrong, the service is healthy."""


def log_event(event: ResilienceEvent) -> None:
    # Replaces the onStateTransition and onRetry event consumers
    if event.event_type in LOGGED_EVENTS:
        log.warning(
            "%s: %s %s", event.function_name, event.event_type.value, event.detail
        )


def unavailable(exc: Exception) -> None:
    # fallbackMethod: receives the exception, not the call's arguments
    log.warning("inventory unavailable: %r", exc)
    return None


registry = ResilienceRegistry()
registry.register(
    "inventory",  # resilience4j.<module>.instances.inventory
    ResilienceConfig(
        circuit_breaker=CircuitBreakerConfig(
            sliding_window_size=20,  # slidingWindowSize 20 (COUNT_BASED)
            minimum_calls=10,  # minimumNumberOfCalls 10
            failure_rate_threshold=0.5,  # failureRateThreshold 50
            recovery_timeout=30.0,  # waitDurationInOpenState 30s
            success_threshold=3,  # instead of permittedNumberOfCallsInHalfOpenState 3
            slow_call_duration=1.0,  # slowCallDurationThreshold 1s
            slow_call_rate_threshold=0.8,  # slowCallRateThreshold 80
            ignore_on=(ClientError,),  # ignoreExceptions
        ),
        retry=RetryConfig(
            max_attempts=3,  # maxAttempts 3
            delay=0.5,  # waitDuration 500ms
            backoff_factor=2.0,  # exponentialBackoffMultiplier 2
            retry_on=(requests.RequestException, TimeoutError),  # retryExceptions
            ignore_on=(ClientError,),  # ignoreExceptions
        ),
        # limitForPeriod 50, limitRefreshPeriod 1s, timeoutDuration 0
        rate_limiter=RateLimiterConfig(max_calls=50, period=1.0, max_wait=0.0),
        # maxConcurrentCalls 25, maxWaitDuration 100ms
        bulkhead=BulkheadConfig(max_concurrent=25, max_wait=0.1),
        # timelimiter timeoutDuration 2s
        timeout=TimeoutConfig(seconds=2.0),
        fallback=FallbackConfig(handler=unavailable),
        listeners=[log_event],
    ),
)


def fetch(path: str) -> dict:
    response = requests.get(f"{BASE_URL}{path}", timeout=2)
    if 400 <= response.status_code < 500:
        raise ClientError(f"HTTP {response.status_code} for {path}")
    response.raise_for_status()
    return response.json()


@registry.decorator("inventory")
def get_stock(sku: str) -> Optional[int]:
    return fetch(f"/stock/{sku}")["available"]


@registry.decorator("inventory")
def get_price(sku: str) -> Optional[float]:
    return fetch(f"/prices/{sku}")["price"]


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(get_stock("sku-1"), get_price("sku-1"))
    print(health_check(registry))
```

What this policy does:

- `get_stock` and `get_price` share the `inventory` name, so they share one circuit breaker, one rate limit and one bulkhead, the way two methods annotated with `@CircuitBreaker(name = "inventory")` share one instance.
- A 4xx response raises `ClientError`. It is not retried, the breaker does not count it, and the fallback does not catch it: the caller gets the exception.
- A connection error, a 5xx response or a timeout is retried, up to 3 attempts in all, with jittered waits of up to 0.5 s and 1 s. The breaker records every attempt.
- When at least 10 attempts are recorded and half or more of them (the last 20 at most) failed, the breaker opens. Both functions then return `None` from the fallback without a network call, until the breaker has been open for 30 s and lets calls through again.
- `health_check(registry)` returns the breaker state per name, for example `{'inventory': {'circuit_breaker': {'state': 'closed', 'failure_count': 0}}}`. Only names with a decorated function and a circuit breaker appear.

!!! note
    Keep the HTTP client's own `timeout=`. `TimeoutConfig` stops waiting after 2 seconds, but a sync call blocked in a socket read ends only when `requests` gives up.

## Is there a Polly for Python?

Polly is a .NET library, so Python code needs a different one. Polly v8 resilience pipelines map to pyresilience like this:

| Polly v8 | pyresilience | Watch out for |
|---|---|---|
| `ResiliencePipelineBuilder` | `@resilient(...)` or a registry name | A Polly pipeline runs its strategies "in the same order they were added to the builder" ([Polly API docs](https://www.pollydocs.org/api/Polly.ResiliencePipelineBuilder.html)). The pyresilience order is fixed. |
| `AddRetry` | `RetryConfig` | `MaxRetryAttempts` (3) counts retries "in addition to the original call", so `MaxRetryAttempts = 3` becomes `max_attempts=4`. Polly's default is a constant 2 s delay without jitter. `DelayGenerator` becomes `delay_func`. |
| `AddCircuitBreaker` | `CircuitBreakerConfig` | `FailureRatio` (0.1) becomes `failure_rate_threshold`, `MinimumThroughput` (100) becomes `minimum_calls`, and `BreakDuration` (5 s) becomes `recovery_timeout`. `SamplingDuration` (30 s) is a time window; pyresilience counts calls with `sliding_window_size`, which must be at least `minimum_calls`. |
| `AddTimeout` | `TimeoutConfig` | Both default to 30 s. |
| `AddFallback` | `FallbackConfig` | `FallbackAction` becomes `handler`, or `alternatives` to call another target with the original arguments. |
| `AddRateLimiter` | `RateLimiterConfig` | With a rate limiter such as `SlidingWindowRateLimiter`; pyresilience uses a token bucket. When no `RateLimiter` is given, `AddRateLimiter` builds a concurrency limiter (1000 permits, no queue): that is `BulkheadConfig`. |
| `AddConcurrencyLimiter` | `BulkheadConfig` | |
| `AddHedging` | No equivalent | |
| `ShouldHandle` | `retry_on`, `ignore_on`, `retry_on_result`, `error_types`, `fallback_on` | |

## Is there a Hystrix for Python?

Hystrix is a Java library, and its README says it "is no longer in active development, and is currently in maintenance mode". Its last release is 1.5.18 (November 2018), and Netflix points new projects to Resilience4j ([Hystrix status](https://github.com/Netflix/Hystrix#hystrix-status)). Everything above applies. These are the Hystrix names ([Hystrix configuration](https://github.com/Netflix/Hystrix/wiki/Configuration)):

| Hystrix (default) | pyresilience |
|---|---|
| `HystrixCommand.run()` | The decorated function |
| `getFallback()` | `FallbackConfig(handler=...)` |
| `execution.isolation.thread.timeoutInMilliseconds` (1000) | `TimeoutConfig(seconds=1.0)` |
| `circuitBreaker.requestVolumeThreshold` (20) | `minimum_calls=20`, with `sliding_window_size` of at least 20 |
| `circuitBreaker.errorThresholdPercentage` (50) | `failure_rate_threshold=0.5` |
| `circuitBreaker.sleepWindowInMilliseconds` (5000) | `recovery_timeout=5.0` |
| `metrics.rollingStats.timeInMilliseconds` (10000) | No equivalent: the window counts calls, not seconds |
| `execution.isolation.semaphore.maxConcurrentRequests` (10) | `BulkheadConfig(max_concurrent=10)` |
| Thread-pool isolation (`execution.isolation.strategy` `THREAD`, `coreSize` 10) | No equivalent. Closest: `TimeoutConfig(seconds=1.0, pool_size=10)` runs a sync function on a pool of up to 10 threads of its own, and `BulkheadConfig(max_concurrent=10)` rejects calls beyond that |

## When to keep Resilience4j

Keep Resilience4j for services on the JVM. It is in active development, and it integrates with Spring Boot (starters, annotations, health indicators) and Micrometer. pyresilience is for the Python services in the same system, where a Java library cannot run.

Resilience4j features that pyresilience 0.5.1 does not have:

- Time-based sliding windows and a cap on trial calls in HALF_OPEN.
- The thread-pool bulkhead and hedging (`resilience4j-hedge`).
- The forced-open, disabled and metrics-only breaker states, and predicates that decide which exceptions or results count.
- A configurable order of the patterns.
- Gauges for breaker state, available permits and free bulkhead slots.
- Caching through any JCache provider.

For the full pyresilience call order, see [Combining Patterns](../advanced/combining.md). For other Python libraries, see the [Comparison](comparison.md).
