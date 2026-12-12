---
title: "Python Timeout Decorator for Sync and Async Calls"
description: "Add a timeout to any Python function, sync or asyncio: a per-attempt limit, an overall deadline across retries and an idle timeout for streamed responses."
---

# Python Timeout Decorator (TimeLimiter) { #timeout-timelimiter }

pyresilience provides a Python timeout decorator for sync and asyncio functions: `@resilient(timeout=TimeoutConfig(seconds=...))`. The time limiter pattern enforces a maximum execution time for each call. If the call exceeds the timeout, `ResilienceTimeoutError` (a subclass of the built-in `TimeoutError`) is raised and the call is cancelled (best effort for sync functions, see below).

## Concepts

By default the timeout wraps each individual call attempt (not the total time across retries). An overall deadline and a stream idle limit can be added on top:

```
@resilient(retry=RetryConfig(max_attempts=3), timeout=TimeoutConfig(seconds=5))

Attempt 1: [─── 5s max ───] TIMEOUT!
Attempt 2: [── 3s ──] SUCCESS!
```

### Implementation

| Mode | How it works |
|------|-------------|
| **Sync** | Runs the function in a copy of the caller's context on a thread pool that belongs to this function, uses `future.result(timeout=...)` with best-effort thread cancellation |
| **Async** | Uses `asyncio.wait_for(coro, timeout=...)` |

!!! note "Thread Cancellation (Sync)"
    On CPython, when a sync function exceeds its timeout, pyresilience uses `ctypes.pythonapi.PyThreadState_SetAsyncExc` for best-effort thread interruption. This raises an exception in the worker thread so it can clean up. The interrupt is sent only while the call is still running: a call that returned just as its timeout fired is not interrupted. However, blocking C extensions (e.g., `socket.recv()` without a timeout) cannot be interrupted. The original exception chain is preserved via `from exc`.

    The exception can arrive at any point of the call, also between taking and releasing a lock: in your code, or in a library the call runs, a nested `@resilient` function with `cache=` included. In rare cases such a lock stays held. Give blocking operations their own timeout (socket, HTTP client, database driver), so that the thread interrupt is the last resort and not the usual way a call ends.

!!! note "Concurrency (Sync)"
    Each sync function with a timeout has its own thread pool. Its threads start when they are needed and are reused. `pool_size` (default 64) is a hard cap: at most that many calls of the function run at once.

    - A call above the cap waits for a free thread, and the wait counts against its timeout. A call that gets no thread in time raises `ResilienceTimeoutError` and never runs, so no caller waits longer than its timeout.
    - A timed-out call that cannot be interrupted keeps its thread until it returns. Later calls run on the other threads. Python joins pool threads at interpreter exit, so a call that is still stuck then delays the exit.
    - Idle threads stay alive until `shutdown()` or interpreter exit. After `shutdown()` the pools are closed: a sync function with a timeout that was decorated before `shutdown()` raises `RuntimeError` when it is called.
    - The threads of all pools add up. 30 timed functions that each ran 32 calls at once keep 960 idle threads. Lower `pool_size` for functions that never need 64 concurrent calls, or let functions share one pool through a registry name.
    - Functions that share an executor share its pool and its cap: sync functions under one [registry](../advanced/registry.md) name, calls through one Flask `Resilience` extension, and the views behind the Django middleware. When `max_attempts` is set, the Django middleware has two pools: one for GET, HEAD and OPTIONS requests and one for all other methods.

    The function runs in a copy of the caller's context. Context variables set by the caller are visible in it, for example `resilience_context`, the active OpenTelemetry span and Flask's request context. Values set inside the function do not reach the caller. The function still runs in another thread: `threading.local` values and objects tied to the calling thread are not available in it.

## Configuration

```python
from pyresilience import TimeoutConfig

config = TimeoutConfig(
    seconds=30.0,              # Maximum execution time
    per_attempt=True,          # True = per attempt, False = total deadline
    total_seconds=None,        # Overall deadline on top of the per-attempt limit
    stream_idle_seconds=None,  # Max gap between items of a streamed result
)
```

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `seconds` | `float` | `30.0` | Maximum time in seconds before the call is aborted |
| `per_attempt` | `bool` | `True` | Whether `seconds` applies per attempt or as a total deadline |
| `total_seconds` | `Optional[float]` | `None` | Overall deadline for all attempts and retry waits, enforced together with the per-attempt `seconds`. Requires `per_attempt=True` |
| `stream_idle_seconds` | `Optional[float]` | `None` | Idle limit for results that are iterators or async iterators |
| `pool_size` | `int` | `64` | Most sync calls of this function that can run at once under the timeout. A hard cap: extra calls wait for a free thread, and the wait counts against the timeout (see "Concurrency (Sync)" above) |

`total_seconds` and `stream_idle_seconds` require pyresilience 0.5.0 or later. The `pool_size` default is 64 since 0.5.1; it was 4 before.

## Usage

### Basic Timeout

```python
import requests
from pyresilience import resilient, TimeoutConfig

@resilient(timeout=TimeoutConfig(seconds=5.0))
def slow_operation() -> dict:
    return requests.get("https://slow-api.example.com").json()
```

### With Retry

Each retry attempt gets its own timeout:

```python
import requests
from pyresilience import resilient, RetryConfig, TimeoutConfig

@resilient(
    retry=RetryConfig(max_attempts=3, delay=1.0),
    timeout=TimeoutConfig(seconds=10),
)
def call_api() -> dict:
    return requests.get("https://api.example.com").json()
```

Total maximum time: 3 attempts * 10s timeout + 2 retry waits (at most 1s and 2s) = about 33s worst case.

### Async Timeout

```python
import aiohttp
from pyresilience import resilient, TimeoutConfig

@resilient(timeout=TimeoutConfig(seconds=5.0))
async def async_fetch(url: str) -> dict:
    async with aiohttp.ClientSession() as session:
        async with session.get(url) as resp:
            return await resp.json()
```

### Per-Attempt vs Total Deadline

By default (`per_attempt=True`), each retry attempt gets the full timeout:

```
@resilient(retry=RetryConfig(max_attempts=3), timeout=TimeoutConfig(seconds=5))

Attempt 1: [─── 5s max ───] TIMEOUT!
Attempt 2: [─── 5s max ───] TIMEOUT!
Attempt 3: [── 3s ──] SUCCESS!
Total: up to 15s + delays
```

With `per_attempt=False`, the timeout is a total deadline shared across all attempts:

```
@resilient(retry=RetryConfig(max_attempts=3), timeout=TimeoutConfig(seconds=5, per_attempt=False))

Attempt 1: [──── 3s ────] ConnectionError     wait up to 1s
Attempt 2: [─ 1s left ─] TIMEOUT!             no time left for attempt 3
           raise ResilienceTimeoutError("... exceeded total timeout budget of 5.0s")
Total: 5s max
```

Use `per_attempt=False` when you have a strict SLA and need to bound total latency:

```python
import requests
from pyresilience import resilient, RetryConfig, TimeoutConfig

@resilient(
    retry=RetryConfig(max_attempts=3, delay=0.5),
    timeout=TimeoutConfig(seconds=5.0, per_attempt=False),
)
def call_with_deadline() -> dict:
    return requests.get("https://api.example.com").json()
```

### Per-Attempt Limit and Overall Deadline Together

`total_seconds` bounds the whole call while `seconds` still bounds every attempt. Each attempt gets `min(seconds, time left)`:

```python
import requests
from pyresilience import resilient, RetryConfig, TimeoutConfig

@resilient(
    retry=RetryConfig(max_attempts=4, delay=1.0),
    timeout=TimeoutConfig(seconds=10.0, total_seconds=30.0),
)
def call_api() -> dict:
    return requests.get("https://api.example.com").json()
```

```
seconds=10, total_seconds=30

Attempt 1: [─── 10s max ───] TIMEOUT!          wait 1s
Attempt 2: [─── 10s max ───] TIMEOUT!          wait 2s
Attempt 3: [── 7s left ──]   TIMEOUT!          next wait (4s) does not fit
           raise ResilienceTimeoutError("... exceeded total timeout budget of 30.0s")
Total: 30s max
```

When the time left cannot cover the next retry wait, the call stops retrying at once and raises `ResilienceTimeoutError`, chained from the last error. It does not sleep past the deadline. The same applies to `per_attempt=False`. A fallback is used instead when `fallback_on` matches the timeout or the error that was being retried; a handler set up for the retried error receives that error.

Two details: an attempt that is cut short by the deadline emits one `TIMEOUT` event, whose detail names the time the attempt really had. And with a bulkhead, the wait for a slot after a retry sleep is bounded by `BulkheadConfig.max_wait`, not by the deadline; if the deadline has passed when the slot is granted, the call stops without another attempt.

With `retry_on_result`, the last result is returned when the budget runs out, as it is when attempts run out.

The deadline covers the attempts and the retry waits. It does not cover the wait for rate-limit capacity or a bulkhead slot before the first attempt, and it does not bound [fallback alternatives](fallback.md): give an alternative its own `@resilient(timeout=...)`.

### Stream Idle Timeout

A call that returns a stream finishes quickly; the waiting happens while the stream is consumed. `stream_idle_seconds` bounds the wait for the first item and between two items:

```python
import asyncio
from pyresilience import resilient, TimeoutConfig

@resilient(timeout=TimeoutConfig(seconds=30.0, stream_idle_seconds=15.0))
async def stream_completion(prompt: str):
    return client.stream(prompt)   # an async iterator

async def main():
    async for chunk in await stream_completion("hello"):
        ...   # ResilienceTimeoutError if no chunk arrives for 15s

asyncio.run(main())
```

- Applies when the function returns an iterator, generator, async iterator or async generator. Other results are returned unchanged.
- The wait for the first item is the time to first token.
- Each sync stream is read by its own daemon thread, started with the first item, so any number of streams can run at once. A read that is abandoned keeps that thread busy, and the underlying stream open, until the read returns.
- The body of a sync stream runs in a copy of the caller's context, taken at the first item: context variables set by the caller are visible in it, changes made inside it do not reach the caller.
- Because that body runs in another thread, objects tied to the thread that created them cannot be used in it: a `sqlite3` connection opened by the caller raises `ProgrammingError`, and `threading.local` values set by the caller are not there. Create such objects inside the stream.
- Handing each item of a sync stream from one thread to the other costs far more than the async guard (see [Performance](../advanced/performance.md)). It does not matter for network streams; think twice for streams of many small in-memory items.
- After a timeout the stream is finished. Retries and fallbacks do not cover a stream that already started.
- `with` / `async with`, `close()`, `aclose()` and other attributes are passed through to the wrapped stream.

### Strict Timeout (Fail Fast)

For latency-sensitive paths:

```python
from pyresilience import resilient, TimeoutConfig

@resilient(timeout=TimeoutConfig(seconds=1.0))
def cache_lookup(key: str) -> dict:
    return redis_client.get(key)
```

## Events

| Event | When |
|-------|------|
| `EventType.TIMEOUT` | A call exceeded the configured timeout |

```python
from pyresilience import EventType

def on_event(event):
    if event.event_type == EventType.TIMEOUT:
        print(f"{event.function_name} timed out: {event.detail}")
        # detail contains "exceeded {seconds}s", "exceeded total {seconds}s budget"
        # or "stream idle for more than {seconds}s"
```

## Exception

```python
import time
from pyresilience import resilient, TimeoutConfig

@resilient(timeout=TimeoutConfig(seconds=5.0))
def slow_function():
    time.sleep(10)

try:
    result = slow_function()
except TimeoutError as e:
    print(e)  # "slow_function exceeded timeout of 5.0s"
```

!!! note
    pyresilience raises `ResilienceTimeoutError`, a subclass of `ResilienceError` and of the built-in `TimeoutError`, in sync and async code. On Python 3.9 and 3.10, `asyncio.TimeoutError` is a different class and does not catch it; from Python 3.11 on, `asyncio.TimeoutError` is an alias of `TimeoutError`.

## Related pages

- [How do I add a timeout to a Python function (sync and async)?](../faq.md#how-do-i-add-a-timeout-to-a-python-function-sync-and-async)
- [Time out a stalled OpenAI stream](../guides/llm-rate-limits.md#how-do-i-time-out-a-stalled-streaming-response)
- [Give up when `Retry-After` does not fit the deadline](../guides/retry-http-429.md#what-if-the-server-asks-me-to-wait-too-long)
- [Replace backoff's `max_time` with `total_seconds`](../migration/from-backoff.md#limit-the-total-retry-time-max_time)
- [Does tenacity have a timeout per attempt?](../migration/from-tenacity.md#does-tenacity-have-a-timeout-per-attempt)
