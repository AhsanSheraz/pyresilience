---
title: "Quick Start: Retry and Timeout for Python Functions"
description: "Make a Python function resilient: add retry with backoff, a timeout, a circuit breaker and a fallback with one pyresilience decorator, for sync or async code."
---

# pyresilience Quick Start

This page adds retry, a timeout and the other pyresilience patterns to a Python function, sync or async. Every pattern stays off until you pass its config to `@resilient()`.

## Your First Resilient Function

The simplest useful setup — retry with the default settings:

```python
import requests
from pyresilience import RetryConfig, resilient

@resilient(retry=RetryConfig())
def fetch_data():
    return requests.get("https://api.example.com/data").json()
```

`RetryConfig()` makes up to 3 attempts in total (the first call and 2 retries) when the call raises any `Exception`. It waits 1s before the first retry and 2s before the second (exponential backoff with `backoff_factor=2.0`, capped at `max_delay=60.0`). Jitter is on, so each wait is a random value between 10% and 100% of that delay.

!!! note "Bare `@resilient` enables nothing"
    Since 0.2.0, `@resilient` without arguments (like `@resilient()`) is a passthrough: it calls the function once, with no retry, timeout or other pattern. Pass a config for each pattern you want, for example `retry=RetryConfig()`.

## Configuring Patterns

Pass configuration objects to enable specific patterns:

```python
import requests
from pyresilience import resilient, RetryConfig, TimeoutConfig

@resilient(
    retry=RetryConfig(max_attempts=3, delay=0.5),
    timeout=TimeoutConfig(seconds=10),
)
def call_api(endpoint: str) -> dict:
    return requests.get(endpoint).json()
```

## Async Support

The decorator auto-detects async functions — no changes needed:

```python
import aiohttp
from pyresilience import resilient, RetryConfig, TimeoutConfig

@resilient(
    retry=RetryConfig(max_attempts=3),
    timeout=TimeoutConfig(seconds=5),
)
async def async_fetch(url: str) -> dict:
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as resp:
            return await resp.json()
```

## Full Example

Combine all patterns in one decorator:

```python
import requests
from pyresilience import (
    resilient,
    RetryConfig,
    TimeoutConfig,
    CircuitBreakerConfig,
    FallbackConfig,
    BulkheadConfig,
    RateLimiterConfig,
    CacheConfig,
)

@resilient(
    retry=RetryConfig(max_attempts=3, delay=0.5, backoff_factor=2.0),
    timeout=TimeoutConfig(seconds=10),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5, recovery_timeout=30),
    fallback=FallbackConfig(handler=lambda e: {"error": str(e), "degraded": True}),
    bulkhead=BulkheadConfig(max_concurrent=20),
    rate_limiter=RateLimiterConfig(max_calls=100, period=60.0),
    cache=CacheConfig(max_size=256, ttl=300.0),
)
def get_user_profile(user_id: int) -> dict:
    return requests.get(f"https://api.example.com/users/{user_id}").json()
```

This single decorator:

1. Checks the **cache** for a previously stored result
2. Checks the **circuit breaker** — fails fast if the service is down
3. Checks the **rate limiter** — respects API rate limits
4. Acquires a **bulkhead** slot — limits to 20 concurrent calls
5. **Retries** a failed attempt with exponential backoff, up to 3 attempts in total
6. **Times out** each attempt after 10 seconds
7. Returns a **fallback** value if all else fails
8. Stores successful results in the **cache**

## Using Presets

For common integration patterns, use opinionated presets instead of manual config:

```python
import requests
from pyresilience import resilient
from pyresilience.presets import http_policy, db_policy

@resilient(**http_policy())
def call_api(url: str) -> dict:
    return requests.get(url).json()

@resilient(**db_policy())
def query_db(sql: str) -> list:
    return cursor.execute(sql).fetchall()
```

Both presets set a timeout, so a sync function runs in a worker thread. Objects bound to the calling thread, such as a `sqlite3` connection, cannot be used there; see [Timeout](../core/timelimiter.md). See [Presets](../advanced/presets.md) for all available presets and their defaults.

## Next Steps

- Explore each [Core Module](../core/circuitbreaker.md) in depth
- Learn about [Observability](../advanced/observability.md)
- Use the [Registry](../advanced/registry.md) to share state across functions
- [Compare pyresilience with tenacity, backoff, stamina and pybreaker](comparison.md)
- Read the [FAQ](../faq.md)
