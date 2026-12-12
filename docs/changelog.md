---
title: "pyresilience Changelog and Release Notes"
description: "Release notes for every pyresilience version, newest first: new features, behavior changes, bug fixes and performance work in each release since 0.1.0."
---

# pyresilience Changelog

Release notes for each pyresilience version, newest first.

## v0.5.1 (2026-11-29)

### Changes
- **Django middleware retries only GET, HEAD and OPTIONS**: a request with any other method runs the view once, whatever the failure (5xx response, timeout or other error). A retry would repeat the side effects of the view and read a request body that is already consumed. In 0.5.0 such a request was retried when it timed out. The timeout and the circuit breaker still apply to every method, and one circuit breaker serves them all. `resilient_view` is unchanged. See [Framework Integrations](advanced/frameworks.md)
- **Sync timeout pool**: the default of `TimeoutConfig.pool_size` is now 64 (was 4), so calls of a sync function with `timeout=` no longer queue behind 4 threads. Each sync function with a timeout has its own pool, and its threads start on demand; functions that share an executor (one registry name, one Flask `Resilience` extension, the views behind the Django middleware) share a pool. The Django middleware has a second pool for the methods it does not retry when `max_attempts` is set. `pool_size` is a hard cap: an extra call waits for a free thread within its timeout and raises `ResilienceTimeoutError` without running when it gets none. See [TimeLimiter](core/timelimiter.md)
- **`shutdown()`** now closes the timeout pool of every sync function with a timeout: such a function decorated before `shutdown()` raises `RuntimeError` when it is called after it. Before, a function whose `pool_size` was exactly `min(32, os.cpu_count() + 4)` kept working
- **Direct use of `ResultCache` / `AsyncResultCache`**: `get_key_lock()` / `get_async_key_lock()` now count the caller. Give the lock back with the new `release_key_lock(key, lock)` / `release_async_key_lock(key, lock)` instead of `lock.release()`. The sync key lock is re-entrant, an async key lock belongs to one event loop, and expiry, eviction and `invalidate()` no longer remove key locks. A lock that is not given back stays in the cache until `clear()`: the lock itself for a sync cache, a small entry for an async one. Functions decorated with `@resilient` need no change. See [Cache](core/cache.md)
- **Shared caches key by function and arguments** (one registry name, one `ResilientDependency`, one Flask `Resilience` extension): a callable that is created for each call is never served from the cache: a `lambda`, a `functools.partial`, and also a method of an object built per request. Pass a module-level function or keep the object. Code that reached into such a cache through the private `_cache` attribute with a key from `ResultCache.make_key()` no longer finds the entry; `clear()` still empties the cache. See [Cache](core/cache.md)
- **Removed private names** that were never exported: `pyresilience._compat.get_json_dumps`, `pyresilience._logging.call_id_var`, `pyresilience._executor._default_timeout_pool` and `pyresilience._executor._in_flight`

### Bug Fixes
- **Result cache stores only real successes**: a fallback value and a result rejected by `retry_on_result` are returned but no longer cached. Before, a fallback value could be served from the cache until its `ttl` ran out
- **Shared cache, separate results**: functions that share one cache no longer read each other's results. Before, two functions registered under one registry name, or called through one FastAPI `ResilientDependency` or one Flask `Resilience` extension, returned whatever the other one had cached for the same arguments. The key of such a shared cache now includes the function. They still share the cache's `max_size` and `ttl`. The cache of a function decorated with `@resilient` is unchanged. See [Cache](core/cache.md)
- **Async stampede protection**: concurrent calls of an async cached function with the same arguments now run the function once per event loop. Before, each of them ran it. When the function fails, the waiting callers now run it one after the other; in 0.5.0 they ran at the same time
- **Cache key locks**: the per-key locks are counted and removed when the last caller of a key leaves, so a key whose calls fail no longer leaves a lock behind
- **Cached function that calls itself**: a cached sync function that calls itself with the same arguments no longer hangs; the inner call runs without the key lock. An async function that does this keeps working
- **Cache key locked for ever**: a sync timeout that fires while a call waits for the key of a cached function no longer leaves that key locked. Before, a function with `timeout=` that called a slower cached function could lock a key permanently when several callers asked for it
- **Context variables in sync timeouts**: a sync function with `timeout=` runs in a copy of the caller's context, so `resilience_context`, the active OpenTelemetry span and Flask's request context are visible inside the call
- **Late thread interrupt**: the interrupt of a timed-out sync call is sent only while the call is still running. Before, a call that returned just as its timeout fired could end an idle pool thread, and the next call handed to that thread timed out
- **`MetricsCollector` latency**: recorded for every call that ends with `success` or `failure`, first-try successes included, from the start of the call. Expect `avg_latency_ms` and `p99_latency_ms` to change. The collector keeps no per-call state any more. See [Observability](advanced/observability.md)
- **`SUCCESS` event `duration`**: the real run time of the successful attempt with every configuration. Before, it was `0.0` with `retry=` or `timeout=` and no slow-call tracking, so the `PrometheusListener` histogram recorded zeros
- **Graceful shutdown could block**: with in-flight tracking on (`enable_in_flight_tracking()` or `shutdown()`), a decorated call or `shutdown(wait=True)` could block for ever when the garbage collector finalized an abandoned async call on a thread that was inside the tracking code. The tracking lock is now re-entrant, and `shutdown()` polls the in-flight count instead of waiting on an event
- **Retry backoff overflow**: a very long retry run no longer fails with `OverflowError`; the delay stays capped at `max_delay`
- **Awaitable fallback results**: for async functions, an awaitable returned by a handler that is not an `async def` function is now awaited, for example `handler=lambda exc: backup()`
- **Sliding-window circuit breaker**: recording a call takes constant time instead of scanning the whole window
- **FastAPI `ResilientMiddleware`**: a config with `cache=` or `fallback=` raises `ValueError` when the middleware is created. Before, a cache hit or a fallback ended in a 500 response
- **Django `ResilientMiddleware` and 5xx responses**: a response with status 500 or above counts as a failure for retry and for the circuit breaker. After the retries the last 5xx response is returned, and an open circuit is answered with 503. Before, `max_attempts` and `circuit_failure_threshold` had no effect on failing views
- **Django `ResilientMiddleware` under ASGI**: it now works. In 0.5.0 every request served through Django's ASGI handler was answered with 500. One limit remains: with `timeout_seconds` set, an async view runs on an event loop of its own and cannot use objects of the server's event loop. To use them, remove `timeout_seconds` from `PYRESILIENCE_CONFIG` and put the timeout on the views themselves with `@resilient(timeout=...)`. See [Framework Integrations](advanced/frameworks.md)
- **`ResilientDependency.call()` and Flask `Resilience.call()`**: a callable without `__name__`, such as a `functools.partial`, is now accepted. Before, the call raised `AttributeError`
- **Flask `Resilience` extension**: no longer registers a `before_request` hook that did nothing. Resilience applies to `resilience.call(...)` and to routes decorated with `resilient_route`
- **`install_uvloop()`**: the event loop policy `DeprecationWarning` no longer reaches the caller. On a Python without that API it returns `False` and logs a warning that names `uvloop.run(main())`

### Tests
- 1039 tests (up from 863), 98% branch coverage
- The unit tests no longer depend on which optional libraries are installed, and `tests/test_compat.py` no longer installs the real uvloop event loop policy

---

## v0.5.0 (2026-11-14)

### New Features
- **Composable timeouts**: `TimeoutConfig.total_seconds` adds an overall deadline for all attempts and retry waits on top of the per-attempt `seconds`; each attempt gets `min(seconds, time left)`. See [TimeLimiter](core/timelimiter.md)
- **Stream idle timeout**: `TimeoutConfig.stream_idle_seconds` bounds the wait for the first item and between items of an iterator or async iterator result
- **Several rate limits at once**: `RateLimiterConfig.limits` with `RateLimit` entries, acquired all-or-nothing (requests and tokens, per second and per day). See [RateLimiter](core/ratelimiter.md)
- **Weighted rate limiting**: `cost` computes a call's weight from its arguments
- **Token reconciliation**: `actual_cost` settles the reserved estimate against the real usage after the call
- **Server-driven rate limiting**: `RateLimiterConfig.feedback` and `RateLimitFeedback`; `contrib.http.rate_limit_feedback()` parses `Retry-After`, `x-ratelimit-*`, `anthropic-ratelimit-*` and `RateLimit-*` headers
- **`charge_retries`**: debit every retry attempt against the limits
- **`llm_policy()` options**: `tokens_per_minute`, `token_cost`, `token_usage`, `adaptive_rate_limit`, `rate_limit_max_wait` (defaults unchanged)
- **Fallback alternatives**: `FallbackConfig.alternatives` are tried in order with the original arguments before the handler. See [Fallback](core/fallback.md)
- **Fallback cooldown**: `cooldown` and `cooldown_threshold` skip a target that keeps failing; new `EventType.COOLDOWN`
- **Shared state across processes**: `SharedStateConfig` with a pluggable `StateBackend` shares circuit breaker, rate limit and retry budget state; `InMemoryBackend` in the core, `contrib.redis.RedisBackend` around a Redis client you supply. Still zero dependencies. Works in forked workers, and during a backend outage one call at a time waits for the backend instead of every call. See [Shared State](advanced/shared-state.md)
- **Python 3.15**: supported and tested in CI

### Changes
- **Registry**: sync and async functions under one name now share the circuit breaker, rate limits, retry budget and fallback cooldown state (bulkhead slots and cached results stay separate per call style)
- **Total-deadline timeouts** stop retrying as soon as the time left cannot cover the next retry wait and raise `ResilienceTimeoutError` chained from the last error, instead of sleeping through the remaining waits. A fallback for the error that was being retried still applies
- **Rate limit rejections** name the limit in the event detail and error message when `cost`, `limits`, `feedback` or `charge_retries` is configured

### Bug Fixes
- `ResilienceRegistry.register()` on an existing name now drops the cached executors of that name

### Performance
- No measurable cost for features that are not configured: every `bench_overhead.py` configuration is between -1.6% and +2.9% of 0.4.1 (`bench_compare.py`, median of 25 alternating rounds), which is run-to-run noise
- New `benchmarks/bench_new_features.py` and `benchmarks/bench_compare.py`; results in [Performance](advanced/performance.md)

### Tests
- 863 tests (up from 464), 98% branch coverage
- Passing on Python 3.15.1

---

## v0.4.1 (2026-10-18)

### Bug Fixes
- **Retry budget for `retry_on_result`**: result-triggered retries now consume the shared retry budget in both sync and async executors, matching the existing behavior for exception retries. When the budget is exhausted the latest result is returned and a `RETRY_EXHAUSTED` event is emitted. Previously `retry_on_result` retries bypassed the budget entirely.

---

## v0.4.0 (2026-06-12)

### New Features
- **`ignore_on`**: `RetryConfig.ignore_on` and `CircuitBreakerConfig.ignore_on` list exception types that are never retried and never counted as circuit failures — takes precedence over `retry_on`/`error_types` and bypasses fallback, so terminal client errors (auth, quota, validation) fail fast
- **`delay_func`**: `RetryConfig.delay_func` computes the per-attempt delay from the triggering exception or `retry_on_result` value; return `None` to fall back to exponential backoff. Returns are clamped to `[0, max_delay]`
- **`pyresilience.contrib.http`**: stdlib-only helpers, duck-typed for requests/httpx/aiohttp — `retry_on_status()` predicate for `retry_on_result`, and `retry_after_delay()` which parses `Retry-After` headers (delta-seconds and HTTP-date) from responses or exceptions carrying `.response`
- **`llm_policy()` preset**: client-side rate limiter + 429-aware, `Retry-After`-honoring retry + timeout + circuit breaker tuned for LLM/HTTP APIs; exported from the package root

### Performance
- New config fields cost ≤ +0.07μs on the retry happy path; two new `bench_overhead.py` cases track `ignore_on`/`delay_func` overhead permanently

### Tests
- 452 tests (up from 392), 96% branch coverage
- New `tests/test_contrib_http.py` including a source-level guard that `contrib/http.py` imports no third-party HTTP library

---

## v0.3.1 (2026-03-19)

### New Features
- **Context propagation**: `resilience_context` ContextVar carries request-scoped metadata (trace ID, user ID, etc.) into every `ResilienceEvent.context` field automatically
- **Per-attempt timeout**: `TimeoutConfig(per_attempt=False)` enforces a single deadline across all retry attempts instead of resetting per attempt
- **Retry budget**: `RetryBudgetConfig(max_retries=100, refill_rate=10)` provides a shared token pool that prevents cascading retries across decorated functions
- **Health check**: `health_check(registry)` returns a dict summarizing circuit breaker states, in-flight calls, and rate limiter availability for all registered functions
- **OpenTelemetry listener**: `OpenTelemetryListener` emits spans and attributes for each resilience event, integrating with the OpenTelemetry SDK
- **Prometheus listener**: `PrometheusListener` exports counters and histograms to Prometheus via the official client library
- **Graceful shutdown**: `shutdown()` drains in-flight calls and releases thread pool resources cleanly
- **Event duration tracking**: `ResilienceEvent.duration` field populated on SUCCESS events for observability integrations
- **Production/Stable classifier**: PyPI classifier bumped to `Development Status :: 5 - Production/Stable`

### Bug Fixes
- **AsyncResultCache.put() race condition**: Fixed unsafe read of `_store.keys()` without holding the lock; `ResultCache.put()` now returns evicted keys directly
- **Prometheus histogram unused**: `PrometheusListener` now observes call duration via `_duration_histogram` on SUCCESS events
- **Cache lock memory leak**: Per-key locks in cache stampede prevention are now evicted alongside their cache entries, preventing unbounded lock accumulation
- **`asyncio.iscoroutinefunction` deprecation**: Replaced remaining usage with `inspect.iscoroutinefunction` for Python 3.14+ compatibility
- **`install_uvloop` deprecated API**: Switched from `uvloop.install()` to `uvloop.EventLoopPolicy()` to silence deprecation warnings
- **Registry executor exposure**: `ResilienceRegistry` now exposes executors via `get_executor(name)` for runtime introspection without private attribute access

### Performance
- Zero overhead from new features when no listeners attached
- Duration timing gated behind `if has_listeners:` — zero cost on hot path
- Lazy in-flight tracking: counter and lock only allocated when `enable_in_flight_tracking()` is called
- Benchmark results (Apple Silicon): 0.64μs decorator overhead, 223,934 ops/sec throughput, 14.4x faster than tenacity async

### Tests
- 365 tests (up from 289), 96% branch coverage
- New tests for context propagation, per-attempt timeout, retry budget, health check, OpenTelemetry listener, Prometheus listener, graceful shutdown, event duration, and async cache race fix

---

## v0.3.0 (2026-03-19)

### New Features
- **Circuit breaker manual control**: Added `reset()`, `force_open()`, `force_close()` methods to `CircuitBreaker` for operational needs (maintenance windows, graceful degradation)
- **Async fallback handlers**: `FallbackConfig.handler` can now be an async function when used with async decorated functions. Detected via `asyncio.iscoroutinefunction`
- **Cache stampede prevention**: Per-key locking with double-check pattern prevents thundering herd on cache miss. Only one thread/coroutine computes per cache key; others wait for the result
- **Sync timeout thread cancellation**: Uses `ctypes.pythonapi.PyThreadState_SetAsyncExc` for best-effort thread interruption on CPython. Exception chain preserved (`from exc`). Will not interrupt blocking C extensions
- **AsyncBulkhead loop safety**: Detects event loop changes and recreates semaphore automatically. Safe across multiple `asyncio.run()` calls

### Bug Fixes
- **FallbackConfig default constructor**: `FallbackConfig()` now works without arguments. When `handler=None`, `fallback_on` is auto-cleared to `()` to prevent silently returning `None` on exceptions
- **Circuit breaker race condition**: Removed lock-free fast path in `allow_request()` — always acquires lock. Safe for free-threaded Python 3.13+ (`--disable-gil`)
- **Circuit breaker re-checked between retries**: CB state is verified before each retry attempt. If the CB opened (from other threads), retries stop immediately with `CircuitOpenError`
- **MetricsCollector async collision**: Replaced `threading.get_ident()` with `contextvars.ContextVar` — concurrent async coroutines no longer corrupt latency tracking
- **Jitter zero-delay floor**: Jitter now has a 10% minimum floor (`max(base * 0.1, random() * delay)`), preventing zero-delay retry storms
- **Timeout exception chaining**: `ResilienceTimeoutError` now chains via `from exc` instead of `from None`, preserving original traceback for debugging
- **`strict_policy` docstring**: Corrected from "1 retry (2 total attempts)" to "No retries (1 total attempt)"
- **Django `max_retries` → `max_attempts`**: Config key renamed for consistency with `RetryConfig`. Old key still works with `DeprecationWarning`
- **mypy clean**: Fixed uvloop/orjson import errors via `pyproject.toml` overrides. mypy now passes with zero errors

### Improvements
- **Bulkhead released during retry sleep**: Bulkhead slot is now released during retry backoff and reacquired before the next attempt, preventing slot starvation
- **Cooperative timeout cancel**: Sync timeout uses `threading.Event` for cancel signaling instead of no-op `future.cancel()`
- **Listener errors logged**: Broken listeners now emit `logging.warning()` instead of being silently swallowed
- **Bounded MetricsCollector memory**: Latency history bounded to 10,000 entries via `collections.deque(maxlen=10000)`
- **Larger default thread pool**: Sync timeout pool increased from 4 to `min(32, cpu_count + 4)` workers
- **Decorator introspection**: Wrapped functions now expose `_executor` attribute for runtime access to circuit breaker, cache, etc.
- **Config validation**: `FallbackConfig` and `CacheConfig` now validate inputs in `__post_init__`
- **`BulkheadFullError` import cleanup**: Now imported directly from `_exceptions` module

### Performance
- Decorator overhead: 0.73us (tenacity 7.89us = 10.8x faster)
- Throughput: 152K-244K ops/sec (tenacity 67K = 2.3-3.6x faster)
- Async: 0.69us (tenacity 12.14us = 17.6x faster)
- Memory: 1,208KB per 1,000 decorated functions (tenacity 2,181KB = 45% less)
- Circuit breaker: 0.95us (pybreaker 0.64us — trade-off for full thread safety)
- Cache hot path: 0.58us
- Fallback: 0.68us
- Bulkhead: 0.66us

### Tests
- 276 tests (up from 232), 98% branch coverage
- Removed `test_coverage.py` — all tests distributed to relevant feature test files
- Added config validation tests for all dataclasses

---

## v0.2.0 (2026-03-19)

### New Features
- **Sliding window circuit breaker** — Count-based sliding window replaces fragile consecutive failure counting. Configure with `sliding_window_size` parameter.
- **Failure rate % threshold** — `failure_rate_threshold=0.5` trips at 50% failure rate within the sliding window, matching production circuit breaker behavior.
- **Retry on result predicate** — `retry_on_result=lambda r: r.get("status") == 429` retries based on return values without requiring exceptions.
- **Slow call detection** — Calls exceeding `slow_call_duration` count toward circuit opening via `slow_call_rate_threshold`. Detects slow degradation without errors.
- **Circuit breaker metrics** — `.metrics` property exposes real-time failure_rate, slow_call_rate, total_calls.
- **`SLOW_CALL` event type** — New event emitted when a call exceeds the slow call duration threshold.

### Performance
- `__slots__` on all hot-path classes (executor, circuit breaker, cache, rate limiter, logger)
- Cached module-level locals for `time.monotonic`, `random.random`, enum members
- Inlined `isinstance()` checks, guarded event emission with `has_listeners` bool
- Pre-computed rate (tokens/sec) in rate limiter
- Lock-free circuit breaker reads for CLOSED state (CPython GIL atomic reference)
- `atexit` + `weakref` thread pool lifecycle management
- Tuple-based cache keys (fast path for hashable args)
- Integer nanosecond arithmetic in rate limiter (avoids float overhead)
- Fast path: skip retry loop when no retry/timeout/slow-call configured
- Atomic counter with lock for non-waiting bulkhead mode
- Decorator overhead: 0.55us (13x faster than tenacity at 7.02us)
- Circuit breaker overhead: 0.99us (was 1.25us)
- All 7 patterns combined: 0.66us (was 0.94us)
- Memory: 1,104KB per 1,000 decorated functions (51% less than tenacity)
- Throughput: 242K ops/sec (2.8x tenacity)

### Code Quality
- **Error hierarchy**: `ResilienceError` base class with `CircuitOpenError`, `BulkheadFullError`, `RateLimitExceededError`, `ResilienceTimeoutError` subclasses
- **Input validation**: `__post_init__` validation on all config dataclasses
- **Preset naming**: `max_retries` → `max_attempts` for consistency with `RetryConfig`
- Bare `@resilient` is now a passthrough (no auto-retry)

### Fixes
- Replaced deprecated `asyncio.iscoroutinefunction` with `inspect.iscoroutinefunction`
- `BaseException` → `Exception` in retry loops (no longer catches KeyboardInterrupt/SystemExit)
- Full jitter (`random.random() * delay`) for better thundering-herd protection
- Configurable thread pool size for sync timeouts (`TimeoutConfig(pool_size=N)`)
- Thread pool lifecycle management with `atexit` cleanup (prevents resource leaks)
- Cache key collisions fixed with type-qualified string keys for unhashable args

### Tests
- 232 tests (up from 176), 98.56% branch coverage
- New: `test_sliding_window.py` (15 tests), `test_retry_on_result.py` (11 tests)
- Expanded `test_coverage.py` with edge case tests for executor, contrib, presets, and logging modules

---

## v0.1.0 (2026-03-19)

Initial release with all 7 resilience patterns.

### Core Modules
- **CircuitBreaker** — State machine (CLOSED/OPEN/HALF_OPEN) with configurable thresholds
- **Retry** — Exponential backoff with jitter, configurable exception types
- **Bulkhead** — Semaphore-based concurrency limiting (sync + async)
- **TimeLimiter** — Per-call timeouts (thread-based sync, asyncio.wait_for async)
- **RateLimiter** — Token bucket algorithm for call rate limiting
- **Cache** — LRU result cache with TTL and hit/miss statistics

### Infrastructure
- **Registry** — Centralized management of named resilience instances with shared state
- **Presets** — `http_policy()`, `db_policy()`, `queue_policy()`, `strict_policy()`
- **Observability** — `JsonEventLogger`, `MetricsCollector`, unified event system
- **Performance** — Optional uvloop + orjson backends via `pip install pyresilience[fast]`

### Quality
- Zero runtime dependencies
- Full async support (auto-detects sync vs async)
- Strict mypy type checking
- 157 tests, 98% coverage
- Python 3.9 — 3.14 support
- Linux, macOS, Windows CI
