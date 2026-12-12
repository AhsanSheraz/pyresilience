---
title: "Bulkhead Pattern in Python: Limit Concurrent Calls"
description: "Limit concurrent calls in Python with the bulkhead pattern: a semaphore-like decorator that rejects or waits when every slot is busy, for threads and asyncio."
---

# Bulkhead Pattern in Python: Limit Concurrent Calls { #bulkhead-limit-concurrent-calls }

pyresilience implements the bulkhead pattern in Python as a decorator for sync and asyncio functions: `@resilient(bulkhead=BulkheadConfig(max_concurrent=...))`. The bulkhead pattern limits the number of concurrent executions to prevent resource exhaustion. Named after the compartments in a ship's hull that prevent a single breach from sinking the entire vessel.

## Concepts

A bulkhead acts as a semaphore that limits how many calls can execute simultaneously:

```
                    Bulkhead (max_concurrent=3)
                    ┌──────────────────────────┐
Request 1 ────────> │  Slot 1: [executing]     │
Request 2 ────────> │  Slot 2: [executing]     │
Request 3 ────────> │  Slot 3: [executing]     │
                    └──────────────────────────┘
Request 4 ────────> REJECTED (BulkheadFullError)
```

This prevents a single slow dependency from consuming all available threads/connections in your application.

### Bulkhead vs Semaphore

A plain `threading.Semaphore` or `asyncio.Semaphore` also limits concurrent calls. In `with sem:` or `async with sem:`, a caller with no free slot waits as long as it takes. A semaphore is enough when callers may wait without a time limit and you need no events or fallback.

`BulkheadConfig(max_concurrent=...)` sets the same slot count and adds:

- **Fail fast or wait briefly.** With the default `max_wait=0.0`, a call that finds every slot busy raises `BulkheadFullError` at once. A positive `max_wait` lets the call wait up to that many seconds for a slot.
- **Threads and asyncio.** The bulkhead limits a `def` function across threads and an `async def` function across tasks. Each decorated function has its own slots. A [registry](../advanced/registry.md#shared-state) can share them between functions. A plain `asyncio.Semaphore` stays tied to one event loop. The async bulkhead rebuilds its semaphore when the loop changes ([Async Loop Safety](#async-loop-safety)).
- **Events and fallback.** When the bulkhead rejects a new call, listeners receive `EventType.BULKHEAD_REJECTED`. With a `FallbackConfig`, the call can return a fallback value instead of raising.
- **A fixed place before retry and timeout.** The bulkhead runs after the cache, circuit breaker and rate limiter ([Execution Order](../advanced/combining.md#execution-order)). A call frees its slot during each retry wait and takes a slot again before the next attempt. If none is free in time, it raises `BulkheadFullError`. The timeout clock starts only once the call holds a slot.

Below, a semaphore and the bulkhead decorator each allow two calls at once. The semaphore makes the third call wait. The bulkhead rejects it at once:

```python
import asyncio
from pyresilience import resilient, BulkheadConfig

async def fetch_with_semaphore(sem: asyncio.Semaphore, page: int) -> str:
    async with sem:
        await asyncio.sleep(0.1)  # stands in for a slow network call
        return f"page {page}"

@resilient(bulkhead=BulkheadConfig(max_concurrent=2))
async def fetch_with_bulkhead(page: int) -> str:
    await asyncio.sleep(0.1)  # stands in for a slow network call
    return f"page {page}"

async def main() -> None:
    sem = asyncio.Semaphore(2)  # create it inside the loop that uses it
    semaphore_calls = [fetch_with_semaphore(sem, p) for p in range(3)]
    print(await asyncio.gather(*semaphore_calls))
    # ['page 0', 'page 1', 'page 2']
    bulkhead_calls = [fetch_with_bulkhead(p) for p in range(3)]
    print(await asyncio.gather(*bulkhead_calls, return_exceptions=True))
    # ['page 0', 'page 1', BulkheadFullError('Bulkhead full')]

asyncio.run(main())
```

## Configuration

```python
from pyresilience import BulkheadConfig

config = BulkheadConfig(
    max_concurrent=10,  # Allow up to 10 concurrent executions
    max_wait=0.0,       # Fail immediately if no slot available (0 = no waiting)
)
```

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `max_concurrent` | `int` | `10` | Maximum number of concurrent executions |
| `max_wait` | `float` | `0.0` | Maximum seconds to wait for a slot. `0` means fail immediately. |

## Usage

### Basic Bulkhead

```python
from pyresilience import resilient, BulkheadConfig

@resilient(bulkhead=BulkheadConfig(max_concurrent=5))
def query_database(sql: str) -> list:
    return cursor.execute(sql).fetchall()
```

When 5 calls are already in progress, a new call raises `BulkheadFullError`.

### With Waiting

Allow callers to wait briefly for a slot:

```python
import requests
from pyresilience import resilient, BulkheadConfig

@resilient(bulkhead=BulkheadConfig(max_concurrent=10, max_wait=5.0))
def call_api() -> dict:
    return requests.get("https://api.example.com").json()
```

Callers wait up to 5 seconds for a slot. If no slot opens, `BulkheadFullError` is raised.

### With Fallback

Return a degraded response instead of raising:

```python
import requests
from pyresilience import resilient, BulkheadConfig, FallbackConfig, BulkheadFullError

@resilient(
    bulkhead=BulkheadConfig(max_concurrent=10),
    fallback=FallbackConfig(
        handler=lambda e: {"status": "busy", "retry_after": 5},
        fallback_on=(BulkheadFullError,),
    ),
)
def get_data() -> dict:
    return requests.get("https://api.example.com/data").json()
```

### Protecting Database Connection Pools

```python
from pyresilience import resilient, BulkheadConfig

@resilient(bulkhead=BulkheadConfig(max_concurrent=20, max_wait=3.0))
def db_query(sql: str) -> list:
    with connection_pool.get_connection() as conn:
        return conn.execute(sql).fetchall()
```

## Async Loop Safety

`AsyncBulkhead` automatically detects event loop changes and recreates its internal semaphore. This makes it safe to use across multiple `asyncio.run()` calls without manual cleanup:

```python
import asyncio
from pyresilience import resilient, BulkheadConfig

@resilient(bulkhead=BulkheadConfig(max_concurrent=5))
async def my_func():
    await asyncio.sleep(0.1)
    return "done"

asyncio.run(my_func())  # First loop — semaphore created
asyncio.run(my_func())  # New loop detected — semaphore recreated automatically
```

## Events

| Event | When |
|-------|------|
| `EventType.BULKHEAD_REJECTED` | A call was rejected because the bulkhead is full |

## Exception

```python
from pyresilience import BulkheadConfig, BulkheadFullError, resilient

@resilient(bulkhead=BulkheadConfig(max_concurrent=10))
def my_function():
    ...

try:
    result = my_function()
except BulkheadFullError:
    result = None  # No concurrent slot available: degrade, or try again later
```
