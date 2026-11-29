# Flask Integration

<!-- human-owned -->

`src/pyresilience/contrib/flask.py` provides a Flask extension object and a route decorator, both built on `_SyncExecutor`. It does not import Flask; it only sets `app.extensions["pyresilience"]` on the object passed to `init_app`.

---

## Entry points

- `Resilience(app=None, config=None)` with `init_app(app, config=None)`: builds one `_SyncExecutor` (empty `ResilienceConfig` when none given) and stores itself in `app.extensions`; it registers no request hook. `executor` property raises `RuntimeError` before `init_app`. `call(func, *args, **kwargs)` runs a callable through the executor.
- `resilient_route(*, retry=None, timeout=None, circuit_breaker=None)`: decorator applying those three patterns to a view.

---

## Credentials Summary

<!-- /human-owned -->

<!-- agent-updatable -->

| Component | Executor | Credentials |
|---|---|---|
| `Resilience` | one `_SyncExecutor` per `init_app` call | none |
| `resilient_route` | one `_SyncExecutor` per decorator call | none |

- `Resilience.call(func, ...)` passes `getattr(func, "__name__", type(func).__name__)` as the function name, so a `functools.partial` or a callable object works (the event name is then the type name, for example `partial`).
- One extension serves many functions through one executor and one cache. The cache key holds the function (`_make_call_key`, see `domains/executor-pipeline.md`), so two functions called with the same arguments keep separate results. A `lambda`, a `partial` or a bound method of an object built per request never hits the cache, and its entry keeps the object alive until LRU eviction.

<!-- /agent-updatable -->

<!-- human-owned -->

---

## Known Divergences (Do Not Replicate)

- No `before_request` hook is registered: installing the extension does NOT wrap requests automatically. Resilience applies only through `Resilience.call` or `resilient_route`.
- `resilient_route` exposes only retry, timeout and circuit breaker, not the full `@resilient` option set.

<!-- /human-owned -->
