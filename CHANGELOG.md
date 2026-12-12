# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- New registry decorations use the current default configuration for unregistered names, even if that name previously used a different default.

## [0.5.1] - 2026-11-29

### Changed
- Django `ResilientMiddleware`: only GET, HEAD and OPTIONS requests are retried. A request with any other method (POST, PUT, PATCH, DELETE and the rest) runs the view once: it is not retried after a 5xx response, a timeout or any other error. A retry would repeat the side effects of the view, and the request body stream is already consumed, so the second run would read an empty body or upload. In 0.5.0 such a request was retried when it timed out. The timeout and the circuit breaker still apply to it: its failures count, and it is answered with 503 while the circuit is open. One circuit breaker serves all methods. `resilient_view` is unchanged.
- Sync timeouts: the default of `TimeoutConfig.pool_size` is now 64 (was 4), so calls of a sync function with `timeout=` no longer queue behind a pool of 4 threads. Each sync function with a timeout has its own pool, and its threads start on demand. Functions that share an executor share one pool: sync functions under one registry name, calls through one Flask `Resilience` extension, and the views behind the Django middleware (which has a second pool for the methods it does not retry when `max_attempts` is set). `pool_size` is a hard cap on the timed calls that run at once on that pool: an extra call waits for a free thread, the wait counts against its timeout, and a call that gets no thread in time raises `ResilienceTimeoutError` without running. No caller waits longer than its timeout.
- `shutdown()` now closes the timeout pool of every sync function with a timeout: such a function that was decorated before `shutdown()` raises `RuntimeError` when it is called after it. Before, a function whose `pool_size` was exactly `min(32, os.cpu_count() + 4)` ran on a shared pool that `shutdown()` did not close, so it kept working after `shutdown()`.
- Code that uses `ResultCache` or `AsyncResultCache` directly: `get_key_lock()` and `get_async_key_lock()` now count the caller, so give the lock back with the new `release_key_lock(key, lock)` or `release_async_key_lock(key, lock)` instead of `lock.release()`. A sync lock that is not given back this way stays in the cache. `release_key_lock()` releases the lock only when the calling thread holds it; for `release_async_key_lock()` pass `held=False` when the lock was not acquired. The sync key lock is now re-entrant (a `threading.RLock`). An async key lock belongs to the event loop that asked for it, and the cache holds it weakly: keep the lock until you give it back. An async lock that is not given back leaves a small entry for its key in the cache until `clear()`. Expiry, eviction and `invalidate()` no longer remove key locks; `clear()` still removes them all. Functions decorated with `@resilient` need no change.
- Shared caches (one registry name, one `ResilientDependency`, one Flask `Resilience` extension) key their entries by function and arguments, see Fixed. Two things follow. A callable that is created for each call is a new function every time and is never served from the cache: a `lambda`, a `functools.partial`, and also a method of an object that is built per request (`resilience.call(repo.get_user, 42)` is cached per `repo` object, as with `functools.lru_cache` on a method). Such entries stay until `max_size` pushes them out, so pass a module-level function or keep the object. And code that reached into such a cache through the private `_cache` attribute of an executor with a key from `ResultCache.make_key()` no longer finds the entry: `invalidate()` returns `False`. `clear()` still empties the cache.
- Removed private names that were never exported: the unused JSON helper `pyresilience._compat.get_json_dumps`, `pyresilience._logging.call_id_var`, the shared pool `pyresilience._executor._default_timeout_pool` and the event `pyresilience._executor._in_flight`.

### Fixed
- Result cache: only real successes are stored. A fallback value and a result that `retry_on_result` rejected are still returned to the caller, but they are no longer cached, so the next call runs the function again. Before, a fallback value could be served from the cache until its `ttl` ran out. `None` and other falsy results of a successful call are cached as before.
- Result cache: functions that share one cache no longer read each other's results. This concerns functions registered under one registry name and functions called through one FastAPI `ResilientDependency` or one Flask `Resilience` extension. Their cache key was built from the arguments only, so two functions returned whatever the other one had cached for the same arguments: `get_order(1)` could return the result of `get_user(1)`. The key of such a shared cache now includes the function. The functions still share the cache's `max_size` and `ttl`. A function decorated with `@resilient` has a cache of its own, and its key is unchanged.
- Result cache: stampede protection now works for async functions. Concurrent calls with the same arguments on a cold cache run the function once. Before, each of them ran it. This holds within one event loop: callers on different event loops do not wait for each other, and each loop runs the function once.
- Result cache: the per-key locks behind stampede protection are counted and removed when the last caller of a key leaves. A key whose calls fail no longer leaves a lock behind (a slow memory leak). The callers of a failing key run one at a time: as before for sync functions, and new for async functions, where they ran at the same time in 0.5.0.
- Result cache: a cached sync function that calls itself with the same arguments no longer hangs. The inner call runs without the key lock, and the result of the outer call is the one that stays cached. An async function that does this keeps working with the new stampede protection, also when the inner calls run in child tasks (`asyncio.gather`).
- Result cache: a sync timeout that fires while a call waits for the key of a cached function no longer leaves that key locked for ever. Before, a function with `timeout=` that called a slower cached function, with several concurrent callers of one key, could lock the key permanently, and every later call for it hung.
- Sync timeouts: a sync function with `timeout=` now runs in a copy of the caller's context. Context variables set by the caller are visible inside the call, for example `resilience_context`, the active OpenTelemetry span and Flask's request context. Values set inside the call do not flow back to the caller.
- Sync timeouts: the thread interrupt of a timed-out call is sent only while that call is still running. Before, a call that returned just as its timeout fired could be interrupted after it had finished. The interrupt then ended the idle pool thread: the pool lost that thread for good, and the next call handed to it timed out.
- `MetricsCollector`: latency is now recorded for every call that ends with `success` or `failure`, measured from the start of the call. Before, a call that succeeded on the first attempt had no latency sample, so `avg_latency_ms` and `p99_latency_ms` described retried calls only. Expect these values to change. The collector also keeps no per-call state any more. Before, that state grew without limit when retried calls ended without a `success` or `failure` event, for example in a fallback.
- `SUCCESS` events: `duration` is the real run time of the successful attempt with every configuration, `retry=`, `timeout=` and `cache=` included. Before, it was `0.0` whenever `retry=` or `timeout=` was set without slow-call tracking, so the `PrometheusListener` duration histogram recorded zeros for such functions.
- Graceful shutdown: with in-flight tracking on (`enable_in_flight_tracking()` or `shutdown()`), a decorated call or `shutdown(wait=True)` could block for ever. This happened when the garbage collector finalized an abandoned async call, for example a pending task that nothing references, on a thread that was inside the tracking code: the call's cleanup then waited for a lock that this thread already held. The tracking lock is now re-entrant, and `shutdown()` polls the in-flight count instead of waiting on an event.
- Retry: a very long retry run no longer fails with `OverflowError` from the backoff calculation (from about attempt 1025 with `backoff_factor=2`). The delay stays capped at `max_delay`.
- Fallback: for async functions, an awaitable returned by a handler that is not an `async def` function is now awaited, for example `handler=lambda exc: backup()` or an object with an async `__call__`. Before, the caller received the coroutine object.
- Circuit breaker: recording a call in sliding-window mode takes constant time. Before, every call scanned the whole window, so the cost grew with `sliding_window_size`. States, rates and `metrics` are unchanged.
- FastAPI `ResilientMiddleware`: a config with `cache=` or `fallback=` now raises `ValueError` when the middleware is created (with `app.add_middleware`, at application startup or on the first request). Before, a cache hit or a fallback returned without sending a response, and the server answered 500. `ResilientDependency` still accepts both.
- Django `ResilientMiddleware`: a response with status 500 or above now counts as a failure for retry and for the circuit breaker. Django turns a view exception into such a response before the middleware sees it, so `max_attempts` and `circuit_failure_threshold` had no effect on failing views. After the retries the last 5xx response is returned, and an open circuit is answered with a 503 response. Each retry runs the whole view again, so Django's error reporting fires once per attempt. Only GET, HEAD and OPTIONS requests are retried (see Changed).
- Django `ResilientMiddleware`: it now works under ASGI. In 0.5.0 every request served through Django's ASGI handler was answered with 500 (`AttributeError: 'AsyncToSync' object has no attribute '__name__'`), and the view never ran. One limit remains: with `timeout_seconds` set, an async view runs on an event loop of its own, so it cannot use objects that belong to the server's event loop (a shared `httpx.AsyncClient`, an `asyncio.Lock`): the request fails or waits until the timeout. `timeout_seconds` applies to every view. To use such objects, remove it from `PYRESILIENCE_CONFIG` and put the timeout on the views themselves with `@resilient(timeout=...)`.
- FastAPI `ResilientDependency.call()` and Flask `Resilience.call()`: a callable without `__name__`, such as a `functools.partial` or a callable object, is now accepted. Events name it by its type. Before, the call raised `AttributeError`.
- Flask `Resilience` extension: it no longer registers a `before_request` hook that did nothing. Its documentation now says what it does: resilience applies to calls made through `resilience.call(...)` and to routes decorated with `resilient_route`, not to every route.
- `install_uvloop()` no longer lets the event loop policy `DeprecationWarning` (Python 3.14 and 3.15) reach the caller. On a Python without the event loop policy API it returns `False` and logs a warning that says to run the program on a uvloop loop directly, for example `uvloop.run(main())`. A failed install is logged as well, instead of returning `False` without a message.
- Tests: the unit tests no longer depend on which optional libraries (Django, prometheus-client and others) are installed, and `tests/test_compat.py` no longer installs the real uvloop event loop policy for the rest of the test run.

## [0.5.0] - 2026-11-14

### Added
- Composable timeouts: `TimeoutConfig.total_seconds` is an overall deadline for all attempts and retry waits, enforced together with the per-attempt `seconds`. Each attempt gets `min(seconds, time left)`.
- Stream idle timeout: `TimeoutConfig.stream_idle_seconds` bounds the wait for the first item and between items when a function returns an iterator or async iterator.
- Several rate limits at once: `RateLimiterConfig.limits` takes `RateLimit` entries (for example requests per minute and tokens per minute, or per second and per day). A call proceeds only when every limit has capacity, and nothing is consumed when one rejects it.
- Weighted rate limiting: `RateLimiterConfig.cost` and `RateLimit.cost` compute a call's cost from its arguments.
- Token reconciliation: `actual_cost` reads the real usage from the result and gives back or charges the difference to the reserved estimate.
- Server-driven rate limiting: `RateLimiterConfig.feedback` returns a `RateLimitFeedback`; `retry_after` pauses the limiter and `remaining` lowers its levels. `pyresilience.contrib.http.rate_limit_feedback()` parses `Retry-After`, `x-ratelimit-*`, `anthropic-ratelimit-*` and `RateLimit-*` headers.
- `RateLimiterConfig.charge_retries` debits every retry attempt against the limits.
- `llm_policy()` options `tokens_per_minute`, `token_cost`, `token_usage`, `adaptive_rate_limit` and `rate_limit_max_wait`. Defaults are unchanged.
- Fallback alternatives: `FallbackConfig.alternatives` are tried in order with the original arguments before the handler, for example the same request against another provider.
- Fallback cooldown: `FallbackConfig.cooldown` and `cooldown_threshold` skip a target (the decorated function or an alternative) that keeps failing. New `EventType.COOLDOWN`.
- Shared state across processes: `SharedStateConfig` with a pluggable `StateBackend` shares circuit breaker, rate limit and retry budget state. `InMemoryBackend` ships in the core; `pyresilience.contrib.redis.RedisBackend` wraps a Redis client you supply, so the package still has no dependencies (#29). Forked workers start their own sync thread, and during a backend outage rate limiting skips the backend for at least `sync_interval` seconds after a failed call (longer after a slow one) instead of waiting on every call; after that, one call at a time tries it again.
- `shared_state` parameter on `@resilient` and `ResilienceConfig`.
- `RetryBudget.refund()` gives back a retry token that was acquired but not used.
- Python 3.15 support: classifier, CI matrix and tox environment.
- Benchmarks: `benchmarks/bench_new_features.py` for the new paths, `benchmarks/bench_compare.py` to compare the working tree against a git ref, and `benchmarks/README.md`.
- Documentation pages for Fallback and Shared State.

### Changed
- Registry: sync and async functions registered under one name now share the circuit breaker, rate limits, retry budget and fallback cooldown state. Before, each call style had its own. Bulkhead slots and cached results stay separate per call style.
- Total-deadline timeouts (`per_attempt=False`, and the new `total_seconds`) stop retrying as soon as the time left cannot cover the next retry wait, and raise `ResilienceTimeoutError` chained from the last error. Before, the call slept through the remaining retry waits first. A fallback whose `fallback_on` matches the error that was being retried still applies.
- With `cost`, `limits`, `feedback` or `charge_retries` configured, the `RATE_LIMITED` event detail and the `RateLimitExceededError` message name the limit that rejected the call.

### Fixed
- `ResilienceRegistry.register()` on an existing name now drops the cached executors of that name, so the new configuration takes effect for functions decorated afterwards.
- README examples for the retry budget and the health check output.

## [0.4.1] - 2026-10-18

### Fixed
- Respect the retry budget for `retry_on_result` in sync and async calls. Return the latest result when the budget is exhausted.

## [0.4.0] - 2026-06-12

### Added
- `ignore_on` on `RetryConfig` and `CircuitBreakerConfig` — exception types that are never retried and never counted as circuit-breaker failures; takes precedence over `retry_on` / `error_types`, enabling fail-fast behaviour on terminal client errors such as authentication failures and quota exhaustion.
- `delay_func` on `RetryConfig` — optional callable that receives the triggering exception (or result) and the current attempt number and returns a delay in seconds; return `None` to fall back to the configured exponential backoff. Designed to honour HTTP `Retry-After` headers without requiring custom retry logic outside the decorator.
- `pyresilience.contrib.http` — stdlib-only contrib module providing `retry_on_status()` (duck-typed predicate compatible with requests, httpx, and aiohttp response objects) and `retry_after_delay()` (parses `Retry-After` headers, both delta-seconds and HTTP-date forms, for use as a `delay_func`).
- `llm_policy()` preset — rate limiter + retry with 429-aware, `Retry-After`-honoring backoff + timeout + circuit breaker, tuned for LLM / HTTP API calls; exported from `pyresilience` and `pyresilience.presets`.

## [0.3.2] - 2026-03-21

### Changed
- Removed a dead code branch in the sync timeout thread-interruption path (`_interrupt_thread`); no functional changes.

## [0.3.1] - 2026-03-19

### Added
- Context propagation: `resilience_context` ContextVar carries request-scoped metadata (trace ID, request ID) into every `ResilienceEvent.context` field
- Per-attempt vs total-deadline timeout: `TimeoutConfig(per_attempt=False)` enforces a single deadline across all retry attempts
- Retry budget: `RetryBudget` + `RetryBudgetConfig` shared token pool preventing cascading retries across decorated functions
- `health_check(registry)` summarizing circuit breaker states, in-flight calls, and rate limiter availability
- `OpenTelemetryListener` and `PrometheusListener` under `pyresilience.contrib`
- Graceful shutdown: `shutdown()` drains in-flight calls and releases thread pool resources
- `ResilienceEvent.duration` populated on SUCCESS events

### Fixed
- `AsyncResultCache.put()` race condition; per-key cache locks evicted with their entries (memory leak)
- `PrometheusListener` now observes call duration on SUCCESS events
- Replaced deprecated `asyncio.iscoroutinefunction` usage for Python 3.14+ compatibility
- `ResilienceRegistry.get_executor(name)` exposes executors for runtime introspection

## [0.3.0] - 2026-03-19

### Added
- Circuit breaker manual control: `reset()`, `force_open()`, `force_close()`
- Async fallback handlers: `FallbackConfig.handler` may be an async function with async decorated functions
- Cache stampede prevention via per-key locking with double-check pattern
- Sync timeout best-effort thread cancellation on CPython; `AsyncBulkhead` event-loop change safety

### Changed
- Bulkhead slot released during retry backoff and reacquired before the next attempt
- `MetricsCollector` latency history bounded; default sync timeout pool enlarged to `min(32, cpu_count + 4)`
- Wrapped functions expose `_executor` for runtime introspection

### Fixed
- `FallbackConfig()` works without arguments; `handler=None` clears `fallback_on` (no silent `None` returns)
- Circuit breaker race condition in `allow_request()`; CB state re-checked between retries
- `MetricsCollector` async latency collision fixed via `contextvars`
- Jitter zero-delay floor (10% minimum) prevents retry storms; timeout errors chain via `from exc`
- Django config key `max_retries` renamed to `max_attempts` (old key works with `DeprecationWarning`)

## [0.2.1] - 2026-03-19

### Fixed
- PyPI version badge showing stale version

## [0.2.0] - 2026-03-19

### Added
- Count-based sliding-window circuit breaker (`sliding_window_size`) with `failure_rate_threshold`
- `retry_on_result` predicate — retry based on return values without exceptions
- Slow call detection (`slow_call_duration`, `slow_call_rate_threshold`) and `SLOW_CALL` event type
- Circuit breaker `.metrics` property (failure_rate, slow_call_rate, total_calls)
- Error hierarchy: `ResilienceError` base with `CircuitOpenError`, `BulkheadFullError`, `RateLimitExceededError`, `ResilienceTimeoutError`

### Changed
- Presets renamed `max_retries` to `max_attempts` for consistency with `RetryConfig`
- Bare `@resilient` is a passthrough (no auto-retry)
- Major hot-path performance work: `__slots__`, cached locals, inlined isinstance, fast path without retry/timeout

### Fixed
- Retry loops catch `Exception` instead of `BaseException` (no longer swallows KeyboardInterrupt/SystemExit)
- Full jitter for thundering-herd protection; cache key collisions for unhashable args; thread pool lifecycle with `atexit` cleanup

## [0.1.2] - 2026-03-19

### Changed
- Updated PyPI description to include all seven patterns
- Added missing imports in quickstart examples
- Added comparison table disclaimer
- Added "Why not Tenacity + PyBreaker?" side-by-side example in docs
- Added observability and FastAPI examples to top-level docs
- Added Dependabot auto-merge workflow

## [0.1.1] - 2026-03-19

### Changed
- Improved README with clearer value proposition and comparison table
- Updated project description and documentation links

## [0.1.0] - 2026-03-19

### Added

#### Core Modules (Full Resilience4j Parity)
- `@resilient()` decorator combining all resilience patterns in one call
- `RetryConfig` — exponential backoff with jitter, configurable exception types
- `TimeoutConfig` — per-call time limits (thread-based sync, asyncio async)
- `CircuitBreakerConfig` — state machine (CLOSED/OPEN/HALF_OPEN) with configurable thresholds
- `FallbackConfig` — graceful degradation with static values or callable handlers
- `BulkheadConfig` — semaphore-based concurrency limiting (sync + async)
- `RateLimiterConfig` — token bucket algorithm for call rate limiting
- `CacheConfig` — LRU result cache with TTL and hit/miss statistics
- `ResilienceRegistry` — centralized management of named resilience instances with shared state

#### Infrastructure
- Full sync and async support (auto-detects sync vs async functions)
- Opinionated presets: `http_policy()`, `db_policy()`, `queue_policy()`, `strict_policy()`
- Structured observability: `JsonEventLogger`, `MetricsCollector`, unified event system
- Optional performance backends: uvloop (C-based) + orjson (Rust-based) via `pip install pyresilience[fast]`
- Framework integrations: FastAPI, Django, Flask
- Real-world examples directory

#### Quality
- Zero runtime dependencies — pure Python stdlib
- Type-safe — strict mypy compatible, `py.typed` marker (PEP 561)
- 157+ tests, 98% code coverage
- Python 3.9 — 3.14 support
- Linux, macOS, Windows CI
- Codecov integration
- Comprehensive Resilience4j-style documentation

[0.4.0]: https://github.com/AhsanSheraz/pyresilience/releases/tag/v0.4.0
[0.3.2]: https://github.com/AhsanSheraz/pyresilience/releases/tag/v0.3.2
[0.3.1]: https://github.com/AhsanSheraz/pyresilience/releases/tag/v0.3.1
[0.3.0]: https://github.com/AhsanSheraz/pyresilience/releases/tag/v0.3.0
[0.2.1]: https://github.com/AhsanSheraz/pyresilience/releases/tag/v0.2.1
[0.2.0]: https://github.com/AhsanSheraz/pyresilience/releases/tag/v0.2.0
[0.1.2]: https://github.com/AhsanSheraz/pyresilience/releases/tag/v0.1.2
[0.1.1]: https://github.com/AhsanSheraz/pyresilience/releases/tag/v0.1.1
[0.1.0]: https://github.com/AhsanSheraz/pyresilience/releases/tag/v0.1.0
