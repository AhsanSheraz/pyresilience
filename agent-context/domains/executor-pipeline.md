# Domain: Executor Pipeline

## Bounded Context

The executors in `src/pyresilience/_executor.py` turn a `ResilienceConfig` into behaviour around one function call. `_SyncExecutor` and `_AsyncExecutor` mirror each other; `ResilienceRegistry` (`src/pyresilience/_registry.py`) lets several functions share one executor and therefore the same stateful patterns. This is the most change-sensitive code in the repo.

In scope:
- Pattern ordering, retry loop, timeout handling, fallback, event emission.
- Shared state via the registry; in-flight tracking and `shutdown()`.

Out of scope (lives elsewhere):
- Pattern internals: `_circuit_breaker.py`, `_bulkhead.py`, `_rate_limiter.py`, `_cache.py`, `_retry_budget.py` (retry and circuit details: `retry.md`, `circuit-breaker.md`).
- Event listeners: `_logging.py`, `contrib/`.

For product framing see `../business-context.md`.

## State Model

Order of operations in `_execute_core` (verified in code, both executors):

```
1. cache lookup        hit -> return (CACHE_HIT); miss -> CACHE_MISS, take per-key lock, re-check (neither when this call chain already computes the key)
                       (routed mode, primary cooling down: looked up in _execute_routed before the router runs)
2. circuit breaker     allow_request() false -> CIRCUIT_OPEN, fallback if configured else CircuitOpenError
3. rate limiter        acquire() false -> RATE_LIMITED, fallback if configured else RateLimitExceededError
4. bulkhead            acquire() false -> BULKHEAD_REJECTED, fallback if configured else BulkheadFullError
5. call
     fast path (no retry, no timeout, slow_call_duration == 0, no cache): _execute_direct
     otherwise: _execute_with_retry
        for attempt in 1..max_attempts:
          attempt > 1: re-check circuit breaker
          timeout (per attempt, or remaining total deadline) around fn
          retry_on_result predicate, circuit success/failure recording
          ignore_on -> re-raise; retryable -> retry budget -> delay -> retry
          exhausted -> RETRY_EXHAUSTED -> fallback (if fallback_on matches) or re-raise
6. cache.put(result) only after a real success (the retry loop's SUCCESS path);
   release bulkhead slot and the counted per-key lock in finally (the lock's entry is
   deleted when the last caller of the key leaves)
```

The circuit breaker check comes BEFORE the rate limiter and bulkhead (the order is cache, circuit breaker, rate limiter, bulkhead, retry(timeout(fn)), fallback).

## Actors and Permissions

Not applicable.

<!-- human-owned -->

## Invariants

- Pipeline order above is a semantic contract; reordering is a breaking change.
- Sync and async executors must stay behaviourally identical (events, fallback rules, ordering).
- The bulkhead slot is released during retry sleep and re-acquired before the next attempt; `state[0]` tracks ownership so the `finally` releases at most once.
- Exceptions in `ignore_on` bypass retry AND fallback (they emit `FAILURE` and re-raise); they are also never recorded on the circuit breaker if listed in the breaker's `ignore_on`.
- Listener exceptions never propagate (`_emit` catches `Exception`).
- Hot path rules: pre-cached attributes in `__init__`, `has_listeners` guard before every `_emit`, no per-call allocations that can be avoided.
- `retry_on` / `error_types` / `fallback_on` default to `(Exception,)` and must never include `BaseException`.

<!-- /human-owned -->

## External Workflow Wiring

- **Timeouts (sync)**: the call runs on a thread pool that belongs to its executor: every `_SyncExecutor` with a timeout builds one `ThreadPoolExecutor(max_workers=TimeoutConfig.pool_size)` (default 64, threads start on demand); executors never share a pool, and an executor without a timeout has none. The call is submitted through `contextvars.copy_context().run`, so it sees the caller's context variables (values set inside do not flow back). `future.result(timeout=...)` also covers the wait for a free thread, so a call above the cap that gets no thread in time raises `ResilienceTimeoutError` and never runs. On timeout the future is cancelled and, on CPython, `_interrupt_thread` schedules `ResilienceTimeoutError` in the worker, guarded by a per-call lock so that it happens only while the call still runs, never in an idle worker; the call wrapper's `finally` marks the call as ended under the same lock, so an interrupt sent just before that still surfaces inside the wrapper and cannot reach the pool's worker loop. It cannot interrupt blocking C calls, so the worker may keep running (it keeps its thread until the call returns).
- **Timeouts (async)**: `asyncio.wait_for`; `asyncio.TimeoutError` becomes `ResilienceTimeoutError`.
- **Registry**: `_get_executor` caches executors under the keys `"<name>:sync"` and `"<name>:async"`. It builds one `_Parts` per name and passes it to both, so a sync and an async function registered under the same name share the circuit breaker, rate limits, retry budget and fallback cooldown. Bulkhead and cache are per executor, so only functions of the same kind share those. `register()` and `unregister()` drop both cached executors and the `_Parts` of that name; already-decorated functions keep the executor they captured.
- **Retry budget scope**: one `RetryBudget` per executor, or per registry name (shared by the sync and async executors). It is not process-wide. With `SharedStateConfig` it is a `_SyncedRetryBudget` exchanged with the backend in the background.
- **In-flight tracking and shutdown**: tracking is off until `enable_in_flight_tracking()` or `shutdown()`. `shutdown(wait, timeout)` sets `_shutting_down`, enables tracking, waits for drain, then shuts down the timeout pool of every sync executor. `_shutting_down` is written but never read, so `shutdown()` itself rejects nothing. But the pools are closed: a later call through an existing sync executor with a timeout raises `RuntimeError` (cannot schedule new futures after shutdown), which is retried and can reach the fallback like any other `Exception`. Async calls, sync calls without a timeout, and executors built after `shutdown()` still run.
- **Introspection**: decorated wrappers expose `_executor`; `health_check` reads `_circuit_breaker` from it.

<!-- agent-updatable -->

## Key Services / Entry Points

| File | Responsibility |
|---|---|
| `src/pyresilience/_decorator.py` | `resilient`: builds `ResilienceConfig`, chooses executor, wraps with `functools.wraps` |
| `src/pyresilience/_executor.py` | `_SyncExecutor`, `_AsyncExecutor`, `_compute_delay`, `shutdown`, `enable_in_flight_tracking`, `get_in_flight_count`, `_interrupt_thread` |
| `src/pyresilience/_events.py` | `_emit` |
| `src/pyresilience/_fallback.py` | `_apply_fallback(_async)`, `_FallbackRouter` (`fallback.md`) |
| `src/pyresilience/_parts.py` | `_Parts`, `_build_parts`: breaker, limiter, retry budget, router built once per executor or per registry name (`shared-state.md`) |
| `src/pyresilience/_stream.py` | idle-timeout iterator wrappers; each sync stream is read by its own daemon thread (not the timeout pool) that runs in `contextvars.copy_context()` taken at the first `next()`, so the stream body sees the caller's context variables; `with` / `async with` are forwarded |
| `src/pyresilience/_registry.py` | `ResilienceRegistry`: `register`, `set_default`, `get`, `get_or_default`, `decorator`, `get_executor`, `names`, `unregister`, `clear` |
| `src/pyresilience/_health.py` | `health_check` |
| `src/pyresilience/_bulkhead.py` | `Bulkhead` (lock+counter, or semaphore when `max_wait > 0`), `AsyncBulkhead` (semaphore re-created per event loop) |
| `src/pyresilience/_rate_limiter.py` | `RateLimiter`, `AsyncRateLimiter` (integer-nanosecond token bucket; polls with 10 ms sleeps when `max_wait > 0`); weighted variant in `rate-limiting.md` |
| `src/pyresilience/_cache.py` | `ResultCache`, `AsyncResultCache` (LRU via `OrderedDict`, TTL, hits/misses stats, per-key locks). Per-key locks are counted `[lock, users]` entries that exist only while a caller holds or waits for them: every `get_key_lock` / `get_async_key_lock` is paired with one `release_key_lock(key, lock)` / `release_async_key_lock(key, lock, held=True)`. `ResultCache._key_locks` is `key -> [threading.RLock, users]`; `release_key_lock` gives the count back, then releases the lock only when the calling thread owns it (`RuntimeError` from `release()` is swallowed), so it has no flag: a thread interrupt that arrives during the wait surfaces after `acquire()` returned, with the lock taken. `AsyncResultCache._async_key_locks` is `key -> {loop id: [weakref to the asyncio.Lock, users, weakref to the loop]}` (`id()` of the running loop; `None` as id and as loop reference without a running loop, and a `None` loop reference for a loop type that has no weak references). The table holds the lock and the loop weakly on purpose: the calls that use a lock keep it alive through their frames, and the table is never the thing that keeps an abandoned call, its lock, its waiters or its loop alive (a loop dropped without `close()` while a cached call is pending must stay collectable, and on Python 3.14 a future keeps the tasks that await it alive, so any strong reference from the table to a lock pins its waiters). `get_async_key_lock` uses an entry only when its loop reference is the running loop (an entry can be left under the same id by a loop that is gone) and its lock is still alive; `release_async_key_lock` finds the entry by lock identity and takes the explicit flag (pass `False` when the lock was never acquired), because asyncio cancellation is cooperative, and it also drops any entry of the key whose lock is gone. Expiry, eviction and `invalidate` do not touch the entries; `clear()` drops them all. The table lock `_async_key_locks_lock` is a `threading.RLock` on purpose: the garbage collector can finalize an abandoned cached call (a pending task nobody references, the calls of a closed loop) at any bytecode boundary, also while the same thread is inside the table lock, and that call's `finally` runs `release_async_key_lock`. A plain lock deadlocks the event-loop thread there. Both methods are written for such a nested release: `get_async_key_lock` builds the lock before it stores anything (a constructor that raises on Python 3.9 without an event loop leaves no entry), counts the caller first, stores the entry last and checks that the table of the key is still the one in use; `release_async_key_lock` walks `by_loop.copy()` and removes with `pop(..., None)`. Keep `dict.copy()` for that snapshot: before Python 3.12 the collector runs inside allocations, so also inside `tuple(by_loop)` after its iterator exists, and a nested release that removes an entry there ends in `RuntimeError: dictionary changed size during iteration`. `dict.copy()` copies the entries before it allocates the new dict. `release_async_key_lock` swallows the `RuntimeError` of `lock.release()` (closed loop: nobody to wake). Do not take any other non-re-entrant lock on the cleanup path of `_AsyncExecutor._execute_core`. The module `ContextVar` `_computing` holds the `(cache, key)` pairs the current call chain is computing. `_make_call_key(func, args, kwargs)` builds the key of executors that serve several functions; the executor of a decorated function uses `_make_cache_key`, which is what `make_key` returns (see "cache key" below) |
| `src/pyresilience/_logging.py` | `resilience_context`, `_call_start` (start time of the current call; set only when the executor has listeners; read by `MetricsCollector`), listeners |

### Executor internals added in 0.5.0 (both executors, same names)

Verified in `src/pyresilience/_executor.py`.

| Member | Role |
|---|---|
| `__init__(config, shared=None, state_key="", single_function=False)` | `shared` is a `_Parts` from the registry; without it the executor calls `_build_parts(config, state_key)`. Circuit breaker, limiter, retry budget and router come from the parts; bulkhead and cache are built per executor. `single_function` (stored as `_single_function`, added in 0.5.1) chooses the cache key: see "cache key" below |
| `_entry` | Chosen once in `__init__`: `_execute_routed` when a fallback router exists, else `_execute_stream` when `TimeoutConfig.stream_idle_seconds` is set, else `_execute_core`. `execute()` calls `self._entry` |
| `_execute_core` | The pipeline of the State Model section (cache, breaker, limiter, bulkhead, retry loop) |
| `_execute_stream` | Runs the core, then wraps an iterator or async iterator result with the idle limit |
| `_execute_routed` | Runs `_FallbackRouter.run_sync` / `run_async` around `_execute_core`; wraps streams afterwards; the executor's own `_fallback_cfg` and `_fallback_on` are cleared when a router exists. When a cache is configured and `router.primary_cooling()` is true, the cache is looked up first (CACHE_HIT returns the cached value; a miss goes on to the router and is reported as CACHE_MISS through `on_primary_skipped` right before a fallback answers, or by the core when the primary is called after all, so one call reports one miss), so the cache stays first while the primary is skipped |
| `_timeout_total` | Overall deadline in seconds: `TimeoutConfig.seconds` when `per_attempt=False`, else `total_seconds`, else 0 (none) |
| `_on_total_timeout(func_name, listeners, cause)` | Called by the retry loops when the deadline is spent: emits `TIMEOUT` ("exceeded total ... budget") unless the last attempt itself timed out and already reported it, then fallback if `fallback_on` matches the timeout error or its cause (`_fallback_match`; the handler receives the matched error, the `FALLBACK_USED` event still carries the timeout error), else `FAILURE` and raises `ResilienceTimeoutError` with `__cause__` set to the last error |
| `_on_rate_limited(func_name, listeners, blocker)` | Rejection path of the weighted limiter (`rate-limiting.md`) |
| deadline in `_execute_with_retry` | `deadline = monotonic() + _timeout_total`; each attempt gets `min(seconds, time left)`; a retry wait that cannot fit in the time left ends in `_on_total_timeout` |

### Executor internals changed in 0.5.1

Verified in `src/pyresilience/_executor.py`. Both executors unless a row says otherwise.

| Member | Role |
|---|---|
| `_timeout_pool`, `_execute_with_timeout` (sync only) | One pool per `_SyncExecutor` with a timeout, registered in the `_custom_pools` WeakSet for `shutdown()` and exit. Functions that share an executor (one registry name, one Flask extension, each of the two executors of the Django middleware) share the pool and its `pool_size` cap. The call runs in a copy of the caller's context. Per call: `running` (the worker's thread id while the call runs) and the lock `guard`. The caller sends `_interrupt_thread(running[0])` only while `running` is set, under `guard`; the wrapper's `finally` clears `running` under the same lock. Nothing cancels a scheduled interrupt: one sent just before the `finally` surfaces inside it (taking the lock and clearing the list run bytecode), never in the pool's worker loop |
| cache key | Built at four places: the lookup in `_execute_core` and the cooldown pre-check in `_execute_routed`, in both executors. Change all four together, or the pre-check stops finding what the core stored. Each place uses `_make_cache_key(*args, **kwargs)` (the arguments alone, what `ResultCache.make_key` returns) when `self._single_function` is true, else `_make_call_key(func, args, kwargs)` (`_cache.py`). `single_function` is a constructor argument of both executors, default `False`; only `_decorator.py` passes `True`, because a decorated function has its executor and cache to itself. Registry and adapter executors serve several functions and keep the default. So the cache of a decorated function is keyed exactly as in 0.5.0, and `fn._executor._cache` can still be addressed with `make_key`. `_make_call_key` returns `(func, key of the arguments)`; a callable that cannot be hashed (a callable object whose class sets `__hash__ = None`) is wrapped in `_IdentityKey`, which is equal only to a key of the same object and keeps it alive, so a later object at the same address is never mistaken for it. The function is in the key because one cache can serve several functions: functions of one kind under one registry name, `ResilientDependency.call`, Flask `Resilience.call`. In 0.5.0 the key held the arguments only and such functions read each other's results. The key lock and the `_computing` marker use the same key. In such a shared cache a callable created per call never hits: a `lambda`, a `functools.partial`, and a bound method of an object built per request (a bound method is equal only to a bound method of the same object). Its entry keeps the callable and its object alive until LRU eviction or `clear()`; `ttl` does not remove it, because expiry happens on lookup and that key is never looked up again. Tests get the key of a decorated function from `_key_of()` in `tests/test_cache.py` |
| cache key lock in `_execute_core` | One `try/finally` starts before the key lock is taken, so every way out (an interrupt right after `acquire()`, the double-check hit, the normal return, an exception, a fallback) reaches the same cleanup once: reset `_computing`, then `release_key_lock` (sync) or `release_async_key_lock(key, lock, lock_held)` (async; `lock_held` is set after `await acquire()`). On a miss the executor reads `_computing` (`_cache.py`): when `(cache, key)` is in it, the call chain already holds the lock and the call runs without lock and without the double-check; otherwise it takes the lock and adds the pair until the call ends. The async reset ignores the `ValueError` of a reset from another context. Nothing happens on a cache hit or without a cache |
| limits of the key lock handling (known, not fixed) | The self-call rule follows the context. A thread started inside the computation without a copy of the context waits for the outer call when it asks for the same key (a deadlock when the outer call waits for that thread, as in 0.5.0). A task or thread that copied the context during the computation and outlives it keeps skipping the key lock for that key. The context holds the cache and the key (the call arguments) while the key is computed. A thread interrupt that lands inside `release_key_lock` itself can still skip the release, and one that surfaces between the return of `get_key_lock()` and the assignment of its result leaves one count behind (an unlocked entry stays; the key keeps working) |
| guard after the retry loop | `raise RuntimeError("Unexpected state in retry loop")` follows the `for` loop of both `_execute_with_retry` twins, as in 0.5.0 (the rest of the old unreachable tail is gone). It is reached only when the loop runs no attempt, for example `RetryConfig.max_attempts` set to 0 after construction; the function is not called |
| `state` (list built in `_execute_core`) | `state[0]`: the call holds the bulkhead slot. `state[1]`: the call returned a real success. `_execute_with_retry` flips `state[0]` around retry sleeps and sets `state[1]` right before the SUCCESS `return`, nowhere else. `cache.put` runs only when `state[1]` is true |
| `_fast_path` | Also needs `config.cache is None`. A cached function always runs `_execute_with_retry`, the only place that sets `state[1]`; `_execute_direct` never sees a cache |
| `measure` in `_execute_with_retry` | `track_duration or has_listeners`: attempts are timed for the slow-call check or for listeners, so `SUCCESS.duration` is the run time of the successful attempt. `SLOW_CALL` stays tied to `track_duration` |
| `_in_flight_lock`, `shutdown()` | `_in_flight_lock` is a `threading.RLock` and the only lock of the tracking code. `execute()` calls `_track_call_end()` in its `finally`, and for an abandoned async call that `finally` runs when the garbage collector finalizes the call, possibly on a thread that is inside the tracking code. With a plain lock that thread waited for itself (0.5.0). For the same reason there is no `threading.Event` any more: its internal lock is not re-entrant, and `shutdown(wait=True)` hung when the last tracked call was finalized while the thread was inside `Event.wait()`. `shutdown()` polls `get_in_flight_count()` every 10 ms until the count is 0 or the timeout is over. `timeout=None` waits without a limit: the event wait accepted it, so the loop keeps it. `_in_flight_idle` counts the times the count came back to 0, and `shutdown()` takes a change of it as drained: a gap between two back-to-back calls ends the wait, as it did with the event. The deadline check is written `not time.monotonic() < deadline`, so that a NaN timeout gives up at once. Rule: code that runs in the cleanup of an async call must not take a non-re-entrant lock, and nothing may wait on a primitive that such cleanup also touches |
| `execute()` | Sets `_call_start` (`_logging.py`) to the start time of the call when the executor has listeners and resets it in `finally`. The async twin ignores the `ValueError` of a reset from another context (an abandoned call closed at exit) |

<!-- /agent-updatable -->

<!-- human-owned -->

## What NOT to Do

- Do NOT change cache semantics without noting that only a real success is stored: a fallback value produced inside the call stage (`_execute_direct` / `_execute_with_retry`) and a result rejected by `retry_on_result` are returned to `_execute_core` but never stored by `cache.put`. Only the SUCCESS path of `_execute_with_retry` sets `state[1]`; fallbacks from the pre-call rejection checks (steps 2 to 4) are returned before the cache write.
- Do NOT assume a sync and an async function share bulkhead slots or cached results under one registry name; breaker, limits, retry budget and cooldown are shared.
- Do NOT call `_emit` without the `has_listeners` guard in hot paths.
- Do NOT edit `_executor.py` without running the sync and async test classes for the touched behaviour and, for non-trivial changes, `benchmarks/bench_overhead.py`.

<!-- /human-owned -->
