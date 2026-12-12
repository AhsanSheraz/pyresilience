---
title: "Python TTL Cache Decorator with Stampede Protection"
description: "Cache successful Python function results with a TTL and LRU limit; concurrent callers of an expired key share one computation instead of stampeding the backend."
---

# Cache with TTL and Stampede Protection

pyresilience provides a Python TTL cache decorator for sync and asyncio functions: `@resilient(cache=CacheConfig(ttl=...))`, with LRU eviction and stampede protection. The cache pattern stores successful function results and returns them on subsequent calls with the same arguments, avoiding redundant calls to slow backends.

## Concepts

The cache sits at the outermost layer of the execution pipeline. Before any other resilience pattern is applied, the cache is checked:

```
call(args) ──> Cache HIT? ──yes──> Return cached result
                   |
                   no
                   |
                   v
           Execute with all other patterns
                   |
                   v
           Store result in cache (successful calls only)
```

The cache uses:

- **LRU eviction** — Least Recently Used entries are evicted when the cache reaches `max_size`
- **TTL expiration** — Entries expire after `ttl` seconds

### What Gets Cached

Only the result of a successful call is stored. `None` and other falsy results are results too, and they are cached.

These are not stored:

- **Fallback values.** The caller gets the fallback value, and the next call runs the function again.
- **Results rejected by `retry_on_result`.** When the retries run out, the last result is returned to the caller but not cached. A result that is accepted after retries is cached.
- **Errors.** A call that raises stores nothing.
- **Rejected calls.** A call rejected by the circuit breaker, rate limiter or bulkhead does not run the function, so nothing is stored, also when a fallback answers it.

Before 0.5.1, fallback values and results rejected by `retry_on_result` were cached as well.

```python
import requests
from pyresilience import resilient, CacheConfig, FallbackConfig

@resilient(
    cache=CacheConfig(ttl=60.0),
    fallback=FallbackConfig(handler={"status": "degraded"}),
)
def get_status() -> dict:
    return requests.get("https://api.example.com/status").json()

get_status()  # API down: returns {"status": "degraded"}, nothing is cached
get_status()  # API back: calls the API and caches the real result
get_status()  # Returns the cached result
```

## Configuration

```python
from pyresilience import CacheConfig

config = CacheConfig(
    max_size=256,   # Maximum number of cached entries
    ttl=300.0,      # Time-to-live: 5 minutes
)
```

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `max_size` | `int` | `256` | Maximum number of cached entries. When the cache is full, the least recently used entry is evicted. |
| `ttl` | `float` | `300.0` | Time-to-live in seconds. `0` means entries never expire. |

## Usage

### Basic Caching

```python
import requests
from pyresilience import resilient, CacheConfig

@resilient(cache=CacheConfig(max_size=100, ttl=60.0))
def get_user(user_id: int) -> dict:
    return requests.get(f"https://api.example.com/users/{user_id}").json()

get_user(42)  # Calls API
get_user(42)  # Returns cached result (API not called)
get_user(99)  # Different args, calls API
```

### Cache Key Generation

Cache keys are generated from function arguments automatically:

```python
from pyresilience import resilient, CacheConfig

@resilient(cache=CacheConfig())
def search(query: str, page: int = 1) -> list:
    return api.search(query, page)

search("python", page=1)  # Cached separately from:
search("python", page=2)  # Different key due to different args
```

The key is built from the arguments as they are passed. Defaults are not filled in, and a positional argument is not matched to its keyword: `search("python")`, `search("python", 1)` and `search("python", page=1)` are three different keys. Call a cached function the same way everywhere.

A function decorated with `@resilient` has a cache of its own. Some caches serve several functions: functions registered under one [registry](../advanced/registry.md) name, and functions called through one FastAPI `ResilientDependency` or one Flask `Resilience` extension. There the function is part of the key as well (since 0.5.1), so each function keeps its own results. They share the cache's `max_size` and `ttl`, not its entries.

!!! note "Shared caches identify a function by the object"
    In a shared cache, a callable that is created for each call is a new function every time and is never served from the cache: a `lambda`, a `functools.partial`, and also a method of an object that is built per request. `resilience.call(repo.get_user, 42)` is cached per `repo` object, as with `functools.lru_cache` on a method. Such entries stay until `max_size` pushes them out. Pass a module-level function, or keep the object.

    A proxy is a different case. A werkzeug `LocalProxy`, for example, takes its hash from the object it points to at the time of the call, but the cache keeps the proxy and not that object. When that object is gone, the object of a later request can get the same hash, and the later request is then served the result of the earlier one. Pass the real object or a method of it, not the proxy.

### No Expiration

For data that rarely changes:

```python
from pyresilience import resilient, CacheConfig

@resilient(cache=CacheConfig(max_size=1000, ttl=0))
def get_config(key: str) -> str:
    return config_service.get(key)
```

With `ttl=0`, entries never expire (only evicted by LRU when `max_size` is reached).

### Short TTL for Real-Time Data

```python
from pyresilience import resilient, CacheConfig

@resilient(cache=CacheConfig(max_size=50, ttl=5.0))
def get_stock_price(symbol: str) -> float:
    return market_api.get_price(symbol)
```

### Cache + Retry + Circuit Breaker

Cache prevents redundant calls even when the service is healthy. If the cache misses, other patterns protect the call:

```python
import requests
from pyresilience import (
    resilient, CacheConfig, CircuitBreakerConfig, RetryConfig, TimeoutConfig,
)

@resilient(
    cache=CacheConfig(max_size=256, ttl=300.0),
    retry=RetryConfig(max_attempts=3),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
    timeout=TimeoutConfig(seconds=10),
)
def get_product(product_id: int) -> dict:
    return requests.get(f"https://api.example.com/products/{product_id}").json()
```

### Async Caching

```python
import aiohttp
from pyresilience import resilient, CacheConfig

@resilient(cache=CacheConfig(max_size=100, ttl=60.0))
async def async_get_user(user_id: int) -> dict:
    async with aiohttp.ClientSession() as session:
        async with session.get(f"https://api.example.com/users/{user_id}") as resp:
            return await resp.json()
```

## Stampede Prevention

When a cache key expires under high concurrency, many threads or coroutines may simultaneously attempt to recompute the value (thundering herd). pyresilience prevents this with **per-key locking and a double-check pattern**: only one thread/coroutine computes per cache key while others wait for the result. This eliminates redundant work and protects downstream services from load spikes.

It also holds while calls fail. Callers of one key keep sharing one lock, so a failing key is still computed by one caller at a time.

Async functions have stampede protection since 0.5.1. For them the lock belongs to the running event loop. Callers on one event loop share it. Callers on different event loops, for example one `asyncio.run()` per thread, do not wait for each other, and each loop computes the value once.

A cached function can call itself with the same arguments. The inner call runs without the key lock, and the result of the outer call is the one that stays cached.

No configuration is needed — stampede prevention is always active.

## Events

| Event | When |
|-------|------|
| `EventType.CACHE_HIT` | A cached result was returned |
| `EventType.CACHE_MISS` | No cached result found, executing the function |

```python
from pyresilience import EventType

def on_event(event):
    if event.event_type == EventType.CACHE_HIT:
        print(f"Cache hit for {event.function_name}")
    elif event.event_type == EventType.CACHE_MISS:
        print(f"Cache miss for {event.function_name}")
```

## Direct Usage

Use the cache directly without the decorator:

```python
from pyresilience import ResultCache, CacheConfig

cache = ResultCache(CacheConfig(max_size=100, ttl=60.0))

# Store and retrieve
key = ResultCache.make_key("user", 42)
cache.put(key, {"name": "Alice"})
result = cache.get(key)  # {"name": "Alice"}

# Invalidate
cache.invalidate(key)

# Statistics
print(cache.stats)
# {'hits': 1, 'misses': 0, 'hit_rate': 1.0, 'size': 0, 'max_size': 100}

# Clear all
cache.clear()
```

### Key Locks

`get_key_lock(key)` returns the per-key lock that the decorator uses for stampede prevention. It counts the caller, so give the lock back with `release_key_lock(key, lock)`, not with `lock.release()`. A lock that is not given back this way stays in the cache until `clear()`.

```python
from pyresilience import ResultCache, CacheConfig

cache = ResultCache(CacheConfig(max_size=100, ttl=60.0))
key = ResultCache.make_key("user", 42)

lock = cache.get_key_lock(key)   # counts this caller
try:
    lock.acquire()               # one caller per key at a time
    cache.put(key, {"name": "Alice"})
finally:
    cache.release_key_lock(key, lock)   # not lock.release()
```

`release_key_lock()` releases the lock only when the calling thread holds it. `AsyncResultCache` has `get_async_key_lock(key)` and `release_async_key_lock(key, lock)`; pass `held=False` to that release when the lock was not acquired. A key lock that is not given back stays in the cache until `clear()`: the lock itself for `ResultCache`, a small entry for `AsyncResultCache`, which holds its locks weakly.

## Cache Statistics

Monitor cache effectiveness:

```python
from pyresilience import ResultCache, CacheConfig

cache = ResultCache(CacheConfig(max_size=100, ttl=60.0))
key = ResultCache.make_key("user", 42)

cache.get(key)                     # miss
cache.put(key, {"name": "Alice"})
cache.get(key)                     # hit

stats = cache.stats
print(f"Hit rate: {stats['hit_rate']:.1%}")  # "Hit rate: 50.0%"
print(f"Size: {stats['size']}/{stats['max_size']}")  # "Size: 1/100"
```

The cache that `@resilient` builds for a function is internal; these statistics are available on a `ResultCache` you create.
