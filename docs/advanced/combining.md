---
title: "Combine Retry, Circuit Breaker and Timeout in Python"
description: "How pyresilience runs cache, circuit breaker, rate limiter, bulkhead, retry, timeout and fallback in one Python decorator: the fixed order and common setups."
---

# Combining Resilience Patterns

pyresilience combines retry, circuit breaker, timeout, rate limiter, bulkhead, cache and fallback in a single Python decorator, and runs them in a fixed, well-defined order.

## Execution Order

When multiple patterns are configured, they execute in this order:

```
Incoming call
     |
     v
 [1. Cache] ──── hit? ──> return cached result
     |
     miss
     |
     v
 [2. Circuit Breaker] ──── open? ──> reject / fallback
     |
     closed/half-open
     |
     v
 [3. Rate Limiter] ──── exceeded? ──> reject / fallback
     |
     allowed
     |
     v
 [4. Bulkhead] ──── full? ──> reject / fallback
     |
     slot acquired
     |
     v
 [5. Retry Loop] ──── retries exhausted? ──> fallback / raise
     |
     v
 [6. Timeout] ──── exceeded? ──> ResilienceTimeoutError (may retry)
     |
     v
 [7. Function Call]
     |
     v
 Store in cache (if configured; successful results only)
     |
     v
 Return result
```

### Why This Order?

1. **Cache first** — avoid unnecessary work entirely
2. **Circuit breaker** — fail fast if the dependency is known to be down
3. **Rate limiter** — respect upstream rate limits before consuming resources
4. **Bulkhead** — protect local resources (connections, threads)
5. **Retry** — handle transient failures within the protected scope
6. **Timeout** — each retry attempt gets its own timeout

## Common Combinations

### HTTP API Client

```python
import requests
from pyresilience import (
    resilient, CircuitBreakerConfig, FallbackConfig, RetryConfig, TimeoutConfig,
)

@resilient(
    retry=RetryConfig(max_attempts=3, delay=0.5, backoff_factor=2.0),
    timeout=TimeoutConfig(seconds=10),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5, recovery_timeout=30),
    fallback=FallbackConfig(handler=lambda e: {"error": str(e)}),
)
def call_api(endpoint: str) -> dict:
    return requests.get(endpoint).json()
```

### Database with Connection Protection

```python
from pyresilience import (
    resilient, BulkheadConfig, CircuitBreakerConfig, RetryConfig, TimeoutConfig,
)

@resilient(
    retry=RetryConfig(max_attempts=2, delay=1.0),
    timeout=TimeoutConfig(seconds=30),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=3),
    bulkhead=BulkheadConfig(max_concurrent=10, max_wait=5.0),
)
def query_db(sql: str) -> list:
    return connection.execute(sql).fetchall()
```

### Rate-Limited External API

```python
import aiohttp
from pyresilience import (
    resilient, CircuitBreakerConfig, RateLimiterConfig, RetryConfig, TimeoutConfig,
)

@resilient(
    retry=RetryConfig(max_attempts=3),
    timeout=TimeoutConfig(seconds=15),
    rate_limiter=RateLimiterConfig(max_calls=100, period=60.0, max_wait=5.0),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=10),
)
async def call_third_party_api(query: str) -> dict:
    async with aiohttp.ClientSession() as session:
        async with session.get(f"https://api.example.com/search?q={query}") as resp:
            return await resp.json()
```

### Cached + Protected Reads

```python
import requests
from pyresilience import (
    resilient, CacheConfig, CircuitBreakerConfig, RetryConfig, TimeoutConfig,
)

@resilient(
    cache=CacheConfig(max_size=1000, ttl=300.0),
    retry=RetryConfig(max_attempts=2),
    timeout=TimeoutConfig(seconds=5),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
)
def get_product(product_id: int) -> dict:
    return requests.get(f"https://api.example.com/products/{product_id}").json()
```

### Maximum Resilience

All patterns enabled:

```python
import requests
from pyresilience import (
    resilient,
    BulkheadConfig,
    CacheConfig,
    CircuitBreakerConfig,
    FallbackConfig,
    JsonEventLogger,
    MetricsCollector,
    RateLimiterConfig,
    RetryConfig,
    TimeoutConfig,
)

@resilient(
    cache=CacheConfig(max_size=256, ttl=300.0),
    retry=RetryConfig(max_attempts=3, delay=0.5, backoff_factor=2.0, jitter=True),
    timeout=TimeoutConfig(seconds=10),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5, recovery_timeout=30),
    rate_limiter=RateLimiterConfig(max_calls=100, period=60.0),
    bulkhead=BulkheadConfig(max_concurrent=20),
    fallback=FallbackConfig(handler=lambda e: {"status": "unavailable"}),
    listeners=[JsonEventLogger(), MetricsCollector()],
)
def mission_critical_call(request_id: str) -> dict:
    return requests.post("https://api.example.com/process", json={"id": request_id}).json()
```

## Fallback Behavior

The fallback is checked when:

- The **circuit breaker** is open
- The **rate limiter** rejects a call
- The **bulkhead** is full
- All **retries** are exhausted
- The overall **deadline** (`total_seconds`) is spent
- A non-retryable exception occurs, unless it is listed in `RetryConfig.ignore_on`

The error must match `fallback_on`, except for a rejection before the function runs, which always reaches the fallback.

A fallback can be a value, a handler, or a list of alternatives that receive the original
arguments, with an optional cooldown for targets that keep failing. See [Fallback](../core/fallback.md).

### Default Constructor

`FallbackConfig()` works without arguments. With no handler and no alternative, `fallback_on` is cleared to `()`, so errors of the function are raised instead of being turned into `None`:

```python
from pyresilience import resilient, FallbackConfig

# Errors of my_func are raised: fallback_on is empty
@resilient(fallback=FallbackConfig())
def my_func(): ...
```

A call rejected by a circuit breaker, rate limiter or bulkhead is different: with `FallbackConfig()` it returns `None` (pyresilience 0.5.1). Leave `fallback` unset when you combine those patterns without a handler.

### Sync Fallback

```python
import requests
from pyresilience import (
    resilient,
    BulkheadConfig,
    CircuitBreakerConfig,
    FallbackConfig,
    RateLimiterConfig,
)

@resilient(
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
    rate_limiter=RateLimiterConfig(max_calls=10, period=1.0),
    bulkhead=BulkheadConfig(max_concurrent=5),
    fallback=FallbackConfig(
        # e is CircuitOpenError, RateLimitExceededError or BulkheadFullError for a
        # rejected call, or the error the function raised
        handler=lambda e: {"status": "degraded", "reason": type(e).__name__},
    ),
)
def resilient_call() -> dict:
    return requests.get("https://api.example.com").json()
```

### Async Fallback Handlers

The fallback handler can be an async function when used with async decorated functions. pyresilience awaits whatever the handler returns when it is awaitable, so a sync handler that returns a coroutine (`lambda exc: backup()`) works as well:

```python
import aiohttp
from pyresilience import resilient, FallbackConfig, RetryConfig

async def fetch_from_backup(exc: Exception) -> dict:
    async with aiohttp.ClientSession() as session:
        async with session.get("https://backup-api.example.com/data") as resp:
            return await resp.json()

@resilient(
    retry=RetryConfig(max_attempts=3),
    fallback=FallbackConfig(
        handler=fetch_from_backup,
        fallback_on=(Exception,),
    ),
)
async def fetch_data() -> dict:
    async with aiohttp.ClientSession() as session:
        async with session.get("https://primary-api.example.com/data") as resp:
            return await resp.json()
```

## Pattern Interactions

### Retry + Circuit Breaker

Each failed attempt counts toward the circuit breaker's failure threshold:

```
Attempt 1: ConnectionError → circuit records failure (1/5)
Attempt 2: ConnectionError → circuit records failure (2/5)
Attempt 3: ConnectionError → circuit records failure (3/5)
(retries exhausted)

Next call:
Attempt 1: ConnectionError → circuit records failure (4/5)
...
```

### Cache + Retry

Cache hits bypass the entire retry/timeout/circuit breaker pipeline:

```
Call 1: CACHE_MISS → execute (with retries) → SUCCESS → store in cache
Call 2: CACHE_HIT → return immediately (no retries needed)
```

### Timeout + Retry

Each retry attempt gets its own timeout:

```
Attempt 1: [──── 10s timeout ────] TIMEOUT
Attempt 2: [──── 10s timeout ────] TIMEOUT
Attempt 3: [── 3s ──] SUCCESS
```

Without `total_seconds`, the worst case is `max_attempts × seconds` plus the waits between attempts. The wait after attempt n is at most `min(delay × backoff_factor^(n-1), max_delay)`: jitter only shortens it, and a `delay_func` can ask for up to `max_delay`. For example, `RetryConfig(max_attempts=3, delay=1.0)` with `TimeoutConfig(seconds=10)` can take 10 + 1 + 10 + 2 + 10 = 33 seconds. To cap the whole call, set `TimeoutConfig(total_seconds=...)`; see [Timeout](../core/timelimiter.md).

## Related pages

- [How this order compares with Resilience4j's aspect order](../getting-started/resilience4j-python.md#how-does-call-order-compare-with-resilience4js-aspect-order)
