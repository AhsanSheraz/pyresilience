---
title: "Python Retry Decorator: Exponential Backoff (sync, asyncio)"
description: "Retry failing Python calls with a decorator: exponential backoff and jitter, retry on exceptions or return values, Retry-After delays and a shared retry budget."
---

# Python Retry Decorator with Exponential Backoff and Jitter { #retry-with-exponential-backoff-and-jitter }

pyresilience provides a Python retry decorator for sync and asyncio functions: `@resilient(retry=RetryConfig(...))`. The retry pattern automatically retries a failed operation with configurable delays, backoff strategies, and jitter. This handles transient failures like network blips and temporary service unavailability.

## Concepts

When a call fails with a retryable exception, the retry mechanism:

1. Waits for a calculated delay
2. Retries the operation
3. Repeats until success or max attempts are exhausted

The delay between retries grows using **exponential backoff** (`delay=1.0`, `backoff_factor=2.0`, before jitter):

```
attempt 1 fails: wait 1.0s
attempt 2 fails: wait 1.0 * 2.0 = 2.0s
attempt 3 fails: wait 2.0 * 2.0 = 4.0s   (every wait is capped at max_delay)
```

**Jitter** adds randomness to prevent the [thundering herd problem](https://en.wikipedia.org/wiki/Thundering_herd_problem) — when many clients retry simultaneously after an outage.

## Configuration

```python
from pyresilience import RetryConfig

config = RetryConfig(
    max_attempts=3,           # 3 total attempts (1 initial + 2 retries)
    delay=1.0,                # 1 second initial delay
    backoff_factor=2.0,       # Double the delay each retry
    max_delay=60.0,           # Never wait more than 60 seconds
    jitter=True,              # Add randomized jitter
    retry_on=(Exception,),    # Which exceptions to retry
)
```

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `max_attempts` | `int` | `3` | Total number of attempts (including the first call) |
| `delay` | `float` | `1.0` | Initial delay between retries in seconds |
| `backoff_factor` | `float` | `2.0` | Multiplier applied to delay after each retry |
| `max_delay` | `float` | `60.0` | Maximum delay between retries in seconds |
| `jitter` | `bool` | `True` | Randomize each wait between 10% and 100% of the calculated delay, so it is never zero unless the delay is |
| `retry_on` | `Sequence[Type]` | `(Exception,)` | Exception types that trigger a retry |
| `retry_on_result` | `Callable[[Any], bool]` | `None` | Predicate to retry based on return value |
| `ignore_on` | `Sequence[Type]` | `()` | Exception types that are never retried; takes precedence over `retry_on` |
| `delay_func` | `Callable[[int, Any], Optional[float]]` | `None` | Dynamic per-attempt delay computed from the triggering exception or result |

## Usage

### Basic Retry

```python
import requests
from pyresilience import resilient, RetryConfig

@resilient(retry=RetryConfig(max_attempts=3, delay=1.0))
def fetch_data():
    return requests.get("https://api.example.com/data").json()
```

### Retry an Async Function (asyncio)

The retry decorator also works on an `async def`. Decorate the function and `await` each call as usual. Between attempts, pyresilience waits with `await asyncio.sleep()`, so the event loop keeps running other tasks. A decorated plain `def` waits with `time.sleep()` instead. Called from a coroutine, it blocks the event loop during the wait.

```python
import asyncio
import httpx
from pyresilience import resilient, RetryConfig

@resilient(retry=RetryConfig(
    max_attempts=3,
    delay=0.5,
    retry_on=(httpx.TransportError,),  # connection errors and timeouts
))
async def get_user(client: httpx.AsyncClient, user_id: int) -> httpx.Response:
    return await client.get(f"https://api.example.com/users/{user_id}")

async def main() -> None:
    async with httpx.AsyncClient(timeout=10.0) as client:
        responses = await asyncio.gather(get_user(client, 1), get_user(client, 2))
        for response in responses:
            response.raise_for_status()
            print(response.json())

asyncio.run(main())
```

While one call waits to retry, the other call keeps running.

### Custom Exception Types

Only retry on specific exceptions:

```python
import requests
from pyresilience import resilient, RetryConfig

@resilient(retry=RetryConfig(
    max_attempts=5,
    retry_on=(requests.ConnectionError, requests.Timeout),
))
def call_api() -> dict:
    return requests.get("https://api.example.com").json()
```

A `ValueError` will not be retried — it will propagate immediately.

### Aggressive Retry for Queues

```python
from pyresilience import resilient, RetryConfig

@resilient(retry=RetryConfig(
    max_attempts=10,
    delay=2.0,
    backoff_factor=2.0,
    max_delay=120.0,
    jitter=True,
))
async def publish_message(msg: dict) -> None:
    await producer.send(msg)
```

### No Backoff (Fixed Delay)

```python
from pyresilience import resilient, RetryConfig

@resilient(retry=RetryConfig(
    max_attempts=3,
    delay=0.5,
    backoff_factor=1.0,  # No exponential increase
    jitter=False,
))
def simple_retry():
    return do_something()
```

### Retry on Result

Retry based on return values instead of (or in addition to) exceptions:

```python
import requests
from pyresilience import resilient, RetryConfig

@resilient(retry=RetryConfig(
    max_attempts=5,
    delay=1.0,
    retry_on_result=lambda r: r.get("status") == 429,  # Retry on rate limit
))
def call_api() -> dict:
    return requests.get("https://api.example.com").json()
```

The predicate receives the return value. If it returns `True`, the call is retried. On the last attempt, the result is returned regardless of the predicate.

```python
from pyresilience import resilient, RetryConfig

# Retry until a non-empty result
@resilient(retry=RetryConfig(
    max_attempts=3,
    delay=0.5,
    retry_on_result=lambda r: r is None or len(r) == 0,
))
def poll_queue() -> list:
    return queue.receive_messages()
```

### Retry httpx Requests with Exponential Backoff

httpx raises an exception when a request gets no response, for example after a refused connection or a timeout. It returns a response for every HTTP status, including 5xx server errors. To retry both with exponential backoff, list the exceptions in `retry_on` and match the status codes with `retry_on_result`:

```python
import httpx
from pyresilience import resilient, RetryConfig
from pyresilience.contrib.http import retry_on_status

client = httpx.Client(timeout=10.0)

@resilient(retry=RetryConfig(
    max_attempts=4,  # 1 call + up to 3 retries
    delay=0.5,  # waits of 0.5s, 1s, 2s before jitter
    backoff_factor=2.0,
    retry_on=(httpx.TransportError,),  # connection errors and timeouts
    retry_on_result=retry_on_status(500, 502, 503, 504),  # server errors
))
def get_user(user_id: int) -> httpx.Response:
    return client.get(f"https://api.example.com/users/{user_id}")

response = get_user(42)
response.raise_for_status()  # HTTPStatusError unless the status is 2xx
print(response.json())
```

`httpx.TransportError` is the parent class of httpx's network and timeout errors, such as `httpx.ConnectError` and `httpx.ReadTimeout`. `retry_on_status()` reads `response.status_code` and matches only the codes you list. Retries caused by an exception and by a response count toward the same `max_attempts` and follow the same backoff. If the last attempt still gets a listed status, such as 503, the function returns that response. If the last attempt raises, the exception propagates. Call `raise_for_status()` outside the decorated function: an `httpx.HTTPStatusError` raised inside it is not a `TransportError`, so it is not retried.

Retry like this only requests that are safe to repeat, such as GET. For `httpx.AsyncClient`, put the same `RetryConfig` on an `async def`, as in [Retry an Async Function](#retry-an-async-function-asyncio). For 429 Too Many Requests and the `Retry-After` header, see [Retry HTTP 429 with Retry-After](../guides/retry-http-429.md).

### Never Retry Certain Exceptions (`ignore_on`)

Some failures are terminal — invalid credentials, exhausted quotas, malformed requests. Retrying
them wastes time and can mask the real bug. `ignore_on` lists exception types that are re-raised
immediately, even when they also match `retry_on`:

```python
from pyresilience import resilient, RetryConfig

# AuthError and QuotaExceededError stand for your client's exception types
@resilient(retry=RetryConfig(
    max_attempts=5,
    retry_on=(Exception,),            # retry everything...
    ignore_on=(AuthError, QuotaExceededError, ValueError),  # ...except these
))
def call_api() -> dict:
    return client.fetch()
```

`ignore_on` takes precedence over `retry_on`, bypasses any configured fallback, and emits a
single `EventType.FAILURE` event. The same option exists on `CircuitBreakerConfig` so ignored
exceptions don't trip the circuit either — see [CircuitBreaker](circuitbreaker.md).

### Dynamic Delays (`delay_func`)

`delay_func` receives the attempt number and the *trigger* — the raised exception
(exception-driven retries) or the raw return value (`retry_on_result` retries) — and returns the
delay in seconds. Return `None` to fall back to the configured exponential backoff. Non-`None`
returns are clamped to `[0, max_delay]`.

```python
from typing import Optional
from pyresilience import resilient, RetryConfig

# RateLimitError stands for your client's error that carries the server's wait time
def delay_from_error(attempt: int, trigger) -> Optional[float]:
    if isinstance(trigger, RateLimitError):
        return trigger.retry_after          # server told us how long to wait
    return None                             # exponential backoff for everything else

@resilient(retry=RetryConfig(max_attempts=4, delay=1.0, delay_func=delay_from_error))
def call_api() -> dict:
    return client.fetch()
```

For HTTP `Retry-After` headers on 429 responses there is a ready-made `delay_func` in
[`pyresilience.contrib.http`](../advanced/http.md):

```python
import requests
from pyresilience import resilient, RetryConfig
from pyresilience.contrib.http import retry_on_status, retry_after_delay

@resilient(retry=RetryConfig(
    max_attempts=4,
    retry_on_result=retry_on_status(429, 503),
    delay_func=retry_after_delay(max_wait=60.0),
))
def call_api():
    return requests.get("https://api.example.com")
```

## Events

| Event | When |
|-------|------|
| `EventType.RETRY` | A retry attempt is about to be made |
| `EventType.RETRY_EXHAUSTED` | All retry attempts have been used up |
| `EventType.SUCCESS` | The call succeeded (includes attempt number) |
| `EventType.FAILURE` | The call failed and no fallback answered: a non-retryable exception, or the last attempt failed |

```python
from pyresilience import EventType

def on_event(event):
    if event.event_type == EventType.RETRY:
        print(f"Retrying {event.function_name} (attempt {event.attempt}): {event.detail}")
    elif event.event_type == EventType.RETRY_EXHAUSTED:
        print(f"All retries exhausted for {event.function_name}: {event.error}")
```

## Retry Budget: Prevent Retry Storms { #retry-budget }

In a retry storm, many callers of a struggling service retry their failed calls at once, and the extra load keeps the service from recovering. A retry budget caps the number of retries, so that a widespread outage does not turn into a retry storm. It is a token bucket: each retry takes one token, the first call takes none, and tokens refill at `refill_rate` per second.

`@resilient(retry=..., retry_budget=RetryBudgetConfig(...))` gives that one function its own budget. To share a budget between functions, register them under one [registry](../advanced/registry.md) name:

```python
import requests
from pyresilience import ResilienceConfig, ResilienceRegistry, RetryBudgetConfig, RetryConfig

registry = ResilienceRegistry()
registry.register("backend", ResilienceConfig(
    retry=RetryConfig(max_attempts=3),
    retry_budget=RetryBudgetConfig(max_retries=100, refill_rate=10),
))

@registry.decorator("backend")
def call_service_a():
    return requests.get("https://a.example.com").json()

@registry.decorator("backend")
def call_service_b():
    return requests.get("https://b.example.com").json()
```

To share it between processes as well, add [shared state](../advanced/shared-state.md).

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `max_retries` | `int` | `100` | Maximum retry tokens in the budget pool |
| `refill_rate` | `float` | `10.0` | Tokens refilled per second |

When the budget is empty, the call stops retrying: the last exception propagates (or the fallback answers), and with `retry_on_result` the last result is returned. A `RETRY_EXHAUSTED` event with the detail `retry budget exhausted` is emitted. The budget refills over time at the configured rate.

This helps when many functions share one downstream dependency and one budget: if the dependency is down, the shared budget stops them all from retrying at once.

## Backoff Strategies

The delays below are before jitter. With the default `jitter=True`, each wait is a random value between 10% and 100% of the delay shown.

### Exponential Backoff (default)

```python
from pyresilience import RetryConfig

RetryConfig(delay=1.0, backoff_factor=2.0)
# Delays: 1s, 2s, 4s, 8s, 16s, ...
```

### Linear Backoff

```python
from pyresilience import RetryConfig

RetryConfig(delay=1.0, backoff_factor=1.0)
# Delays: 1s, 1s, 1s, 1s, ...
```

With `backoff_factor=1.0` the delay stays constant. For a delay that grows by a fixed step (1s, 2s, 3s, ...), return it from `delay_func`, for example `RetryConfig(delay_func=lambda attempt, trigger: 1.0 * attempt)`. A value from `delay_func` is used without jitter and capped at `max_delay`.

### Aggressive Backoff

```python
from pyresilience import RetryConfig

RetryConfig(delay=0.1, backoff_factor=3.0, max_delay=30.0)
# Delays: 0.1s, 0.3s, 0.9s, 2.7s, 8.1s, 24.3s, 30s (capped), ...
```

## Related pages

- [Migrate from tenacity](../migration/from-tenacity.md)
- [Migrate from backoff](../migration/from-backoff.md)
- [Retry 429 responses with Retry-After (requests, httpx, aiohttp)](../guides/retry-http-429.md)
- [Stop retry storms in an agent loop](../guides/llm-rate-limits.md#how-do-i-stop-retry-storms-in-an-agent-loop)
- [Python retry libraries compared: tenacity vs backoff vs stamina](../getting-started/comparison.md#tenacity-vs-backoff-vs-stamina-python-retry-library-comparison)
- [Why does bare `@resilient` not retry?](../faq.md#why-does-bare-resilient-not-retry)
- [Resilience4j Retry properties in pyresilience](../getting-started/resilience4j-python.md#retry-properties)
