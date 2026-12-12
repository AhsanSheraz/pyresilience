---
title: "Python Retry and Circuit Breaker Overhead Benchmarks"
description: "Per-call overhead of pyresilience retry, circuit breaker, rate limiter and cache decorators, with benchmarks against tenacity, backoff, stamina and pybreaker."
---

# Performance and Benchmarks

These benchmarks measure the per-call overhead that the pyresilience retry, circuit breaker, rate limiter, bulkhead and cache decorators add, and compare it with tenacity, backoff, stamina and pybreaker. Benchmarked on macOS (Apple Silicon) across Python 3.10 — 3.14; the 0.5.0 feature table below was measured on Windows with Python 3.14 and 3.15.

## Overhead

Each figure is the mean of 100k calls of a no-op function.

| Pattern | Mean Latency |
|---------|----------:|
| No decorator (baseline) | 0.07μs |
| Retry (happy path, no failures) | 0.64μs |
| Circuit breaker (closed state) | 1.03μs |
| Fallback (triggered) | 0.69μs |
| Bulkhead (acquire/release) | 0.74μs |
| Rate limiter (within limits) | 0.89μs |
| Cache (hit) | 0.68μs |
| **All 7 patterns combined (cache hit)** | **0.67μs** |

Next to I/O these costs are small: 1.03μs is about 0.02% of a 5 ms database query and about 0.002% of a 50 ms HTTP call. A sync timeout costs more, about 20μs per call, because the call runs in a worker thread (see the timeout rows below).

## vs Competitors

### Happy Path (no failures, 100k calls)

| Library | Mean | vs pyresilience |
|---------|-----:|-----:|
| **pyresilience** | **0.64μs** | **1.0x** |
| pybreaker | 0.64μs | 1.0x |
| backoff | 1.29μs | 2.0x slower |
| stamina | 5.33μs | 8.3x slower |
| tenacity | 6.64μs | 10.4x slower |

pyresilience, tenacity, backoff and stamina are measured with a retry decorator (`benchmarks/full_benchmark.py`), pybreaker with its circuit breaker. pyresilience's own circuit breaker took 1.03μs in the table above, so in these runs pybreaker's circuit breaker has the lower overhead.

### Throughput (10k calls, 10 threads, ops/sec)

| Library | ops/sec | vs pyresilience |
|---------|--------:|-----:|
| **pyresilience** | **223,934** | **1.0x** |
| tenacity | 58,109 | 3.9x slower |

### Async (50k calls)

| Library | Mean | vs pyresilience |
|---------|-----:|-----:|
| **pyresilience** | **0.82μs** | **1.0x** |
| tenacity | 11.83μs | 14.4x slower |

### Memory (1,000 decorated functions)

| Library | Memory |
|---------|-------:|
| **pyresilience** | **1,224 KB** |
| tenacity | 2,150 KB |

## 0.5.0 Feature Overhead

Cost of one successful decorated call with the features added in 0.5.0, from
`benchmarks/bench_new_features.py`. Measured on Windows 11 (x86-64) with Python 3.14.4 and
3.15.1, minimum of 7 alternating runs. This is a different machine than the tables above, so
compare within this table only.

| Configuration | Python 3.14 | Python 3.15 |
|---------------|------------:|------------:|
| bare function (baseline) | 0.03μs | 0.02μs |
| Rate limiter: plain (one token per call) | 1.57μs | 1.23μs |
| Rate limiter: weighted cost | 2.47μs | 1.86μs |
| Rate limiter: three limits at once | 2.68μs | 2.21μs |
| Rate limiter: token reconcile + server feedback | 4.73μs | 3.74μs |
| Rate limiter: shared through a backend (in-memory) | 3.96μs | 3.26μs |
| Fallback: plain handler | 1.19μs | 0.93μs |
| Fallback: alternatives + cooldown (primary healthy) | 1.66μs | 1.27μs |
| Fallback: primary cooling down, alternative used | 1.60μs | 1.24μs |
| Shared circuit breaker + retry budget | 1.88μs | 1.34μs |
| Registry: state shared by sync and async (sync call) | 2.27μs | 1.77μs |
| Registry: state shared by sync and async (async call) | 2.99μs | 2.36μs |
| Timeout: per attempt (sync, worker thread) | 21.11μs | 21.34μs |
| Timeout: per attempt + overall deadline (sync) | 22.39μs | 20.88μs |
| Stream idle timeout (async, per item) | 2.51μs | 1.96μs |

What the numbers say:

- **Weighted and multi-limit rate limiting** costs about 0.6 to 1.1μs more than the plain limiter. The plain limiter is still used whenever the configuration needs nothing more.
- **Reconciliation and server feedback** wrap the call to observe its result, which adds about 2μs.
- **Shared rate limits** add one backend round trip per call. The figure above is for the in-memory backend; with Redis, add the network round trip to the Redis server.
- **Shared circuit breaker and retry budget** cost nothing on the call path beyond two counters; the exchange with the backend runs in a background thread.
- **The overall deadline** adds no measurable cost to a call with a timeout. Sync timeouts are dominated by the hop through a worker thread; async timeouts are not.
- **The stream idle timeout** costs about 2 to 2.5μs per item for async streams (`asyncio.wait_for` per item). A sync stream hands every item from its reader thread to the caller, which cost about 15μs per item on this machine.

### Hot Path Check Against 0.4.1

`benchmarks/bench_compare.py` times the `bench_overhead.py` configurations against two source
trees in short alternating rounds. Working tree against 0.4.1, Python 3.14, same machine,
median of 25 rounds for each side:

| Configuration | 0.4.1 | 0.5.0 | Change |
|---------------|------:|------:|-------:|
| Bare `@resilient` (no pattern) | 1.01μs | 1.00μs | -0.6% |
| Retry only | 1.26μs | 1.26μs | -0.4% |
| Retry + `ignore_on` | 1.26μs | 1.27μs | +0.8% |
| Retry + `delay_func` | 1.28μs | 1.26μs | -1.6% |
| Retry + timeout (sync) | 21.39μs | 22.01μs | +2.9% |
| Retry + circuit breaker | 1.81μs | 1.82μs | +0.1% |
| All patterns (no cache) | 23.74μs | 23.81μs | +0.3% |
| Cache (hit) | 2.37μs | 2.36μs | -0.1% |

Bare `@resilient` enables no pattern, so its row measures the decorator's own call path; the benchmark scripts label it "default retry", but it does not retry. Every configuration is within 3% of 0.4.1, which is run-to-run noise. The table shows medians
because the fastest round is not stable for the sync timeout rows, where every call hops
through a worker thread. Features that are not configured cost nothing measurable.

### Hot Path Check Against 0.5.0

The same comparison for 0.5.1: working tree against 0.5.0, Windows 11 (x86-64), Python 3.14,
median of 25 rounds for each side:

| Configuration | 0.5.0 | 0.5.1 | Change |
|---------------|------:|------:|-------:|
| Bare `@resilient` (no pattern) | 0.95μs | 0.76μs | -19.8% |
| Retry only | 1.21μs | 1.04μs | -13.9% |
| Retry + `ignore_on` | 1.21μs | 1.05μs | -13.3% |
| Retry + `delay_func` | 1.23μs | 1.05μs | -15.0% |
| Retry + timeout (sync) | 32.97μs | 33.66μs | +2.1% |
| Retry + circuit breaker | 2.50μs | 2.13μs | -14.6% |
| All patterns (no cache) | 37.59μs | 34.08μs | -9.3% |
| Cache (hit) | 3.46μs | 2.94μs | -15.1% |

No configuration is measurably slower than in 0.5.0. The six rows without a sync timeout are 13% to 20%
faster. Part of that is the call id: 0.5.0 set a context variable with a call id on every call
(about 0.1μs), and 0.5.1 no longer needs it. The two rows with a sync timeout hop through a
worker thread and vary from round to round: their fastest rounds are 20.25μs against 21.28μs
(retry + timeout) and 23.45μs against 22.96μs (all patterns), so the difference between the
releases is run-to-run noise. The medians of these two rows are higher than in the table
above, because the cost of the thread hop depends on what else the machine is doing. Compare
within one table only.

### Python 3.15

Python 3.15 is supported and tested in CI. On the same machine most benchmark
configurations ran 18 to 29% faster than on Python 3.14 (retry + circuit breaker: 1.31μs
against 1.72μs; weighted rate limiter: 1.86μs against 2.47μs). Sync timeouts do not improve:
they are bound by the hop through a worker thread.

## Optional Performance Backends

### uvloop

[uvloop](https://github.com/MagicStack/uvloop) is an asyncio event loop built on libuv. Its project states that it makes asyncio 2-4x faster.

```bash
pip install "pyresilience[fast]"
```

```python
from pyresilience import install_uvloop

install_uvloop()  # Sets uvloop as the default event loop policy; returns True on success
```

!!! note
    uvloop is only available on **Linux and macOS** (not Windows). pyresilience gracefully handles this — `install_uvloop()` returns `False` on Windows and when uvloop is not installed, and logs nothing.

    `install_uvloop()` uses the asyncio event loop policy API, which is deprecated since Python 3.14 and scheduled for removal in 3.16. The deprecation warning of that API does not reach your code. On a Python without the API, `install_uvloop()` returns `False` and logs a warning on the `pyresilience` logger. Run the program on a uvloop loop directly there, for example `uvloop.run(main())`. If installing fails for another reason, it also returns `False` and logs a warning.

### orjson

[orjson](https://github.com/ijl/orjson) is a JSON library written in Rust. Its project describes `orjson.dumps()` as about 10x as fast as the standard `json` module. `JsonEventLogger` uses it when it is installed.

```bash
pip install "pyresilience[fast]"
```

No code changes needed — `JsonEventLogger` auto-detects orjson.

### Detection

Check what's available at runtime:

```python
from pyresilience import has_uvloop, has_orjson

print(f"uvloop: {has_uvloop()}")  # True/False
print(f"orjson: {has_orjson()}")  # True/False
```

## Cache Stampede Prevention

When a popular cache key expires, many threads/coroutines may simultaneously attempt to recompute the value (thundering herd). pyresilience uses **per-key locking with a double-check pattern**: only one thread/coroutine computes per cache key while others wait for the result. This eliminates redundant work and protects downstream services from load spikes.

## Sync Timeout Thread Cancellation

When a sync function exceeds its timeout, pyresilience uses `ctypes.pythonapi.PyThreadState_SetAsyncExc` for best-effort thread interruption on CPython. This raises an exception in the worker thread, allowing cleanup to occur. Note that blocking C extensions (e.g., `socket.recv()` without a timeout) cannot be interrupted by this mechanism. The original exception chain is preserved via `from exc`.

## Thread Safety

The sync components can be shared between threads:

- **CircuitBreaker**: Uses `threading.Lock` for all state transitions
- **Bulkhead**: Atomic counter with `threading.Lock` (non-waiting), `threading.Semaphore` (waiting)
- **RateLimiter**: Uses `threading.Lock` (also the weighted limiter, whose single lock is shared by sync and async callers)
- **Fallback cooldown**: Uses `threading.Lock`
- **Shared state**: `InMemoryBackend` uses `threading.Lock`; backend increments must be atomic
- **ResultCache**: Uses `threading.Lock`
- **Registry**: Uses `threading.Lock`
- **MetricsCollector**: Uses `threading.Lock` + `contextvars` for async-safe latency tracking. The last 10,000 latencies are kept per function.

You can share these across threads without external synchronization. The async rate limiter and bulkhead use asyncio primitives and are meant for the event loop they run on.

## Async Performance

For async code, pyresilience uses native asyncio primitives:

- **Timeout**: `asyncio.wait_for()` (no threads)
- **Bulkhead**: `asyncio.Semaphore`
- **Rate limiter**: `asyncio.sleep()` for waiting
- **Retry delay**: `asyncio.sleep()` (non-blocking)

## Best Practices

### 1. Use presets for common patterns

Presets give a starting configuration for common kinds of calls; see [Presets](presets.md) for their values:

```python
from pyresilience import resilient, http_policy

@resilient(**http_policy())
def call_api(): ...
```

### 2. Cache aggressively for read-heavy workloads

```python
from pyresilience import resilient, CacheConfig

@resilient(cache=CacheConfig(max_size=1000, ttl=60.0))
def get_config(key: str) -> str: ...
```

### 3. Use bulkheads to protect connection pools

```python
from pyresilience import resilient, BulkheadConfig

POOL_SIZE = 10  # the size of your connection pool

@resilient(bulkhead=BulkheadConfig(max_concurrent=POOL_SIZE))
def db_query(sql: str): ...
```

### 4. Keep listeners lightweight

Listeners run synchronously in the calling thread. Avoid heavy I/O in listeners:

```python
import requests

events = []

# Good: append to list, increment counter
def fast_listener(event):
    events.append(event)

# Bad: HTTP call in listener
def slow_listener(event):
    requests.post("https://monitoring.example.com", json={"event": event.event_type.value})  # Don't do this
```
