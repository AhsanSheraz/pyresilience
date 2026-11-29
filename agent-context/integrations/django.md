# Django Integration

<!-- human-owned -->

`src/pyresilience/contrib/django.py` offers a middleware configured from Django settings and a per-view decorator. Both use `_SyncExecutor`. Django is imported lazily inside `ResilientMiddleware._load_config` (`from django.conf import settings`) so the module imports without Django installed.

---

## Entry points

- `ResilientMiddleware(get_response)`: builds its executor pair (one that retries, one that does not) on first request from `settings.PYRESILIENCE_CONFIG` (dict). Recognised keys: `timeout_seconds`, `circuit_failure_threshold` (with optional `circuit_recovery_seconds`, default 30.0), `max_attempts` (with optional `retry_delay`, default 1.0), and the deprecated `max_retries` (emits `DeprecationWarning`, used only when `max_attempts` is absent). Missing Django means an empty config.
- `resilient_view(*, retry=None, timeout=None, circuit_breaker=None)`: decorator that builds one `_SyncExecutor` at decoration time and runs the view through it.

---

## Credentials Summary

<!-- /human-owned -->

<!-- agent-updatable -->

| Component | Executor | Credentials |
|---|---|---|
| `ResilientMiddleware` | a lazily created pair of `_SyncExecutor` per middleware instance (retrying, no-retry) that shares one `_Parts`; one executor when no retry is configured | none |
| `resilient_view` | one `_SyncExecutor` per decorated view factory call | none |

- `ResilientMiddleware.__call__` treats a response with `status_code >= 500` as a failure: it raises the private `_ServerErrorResponse(Exception)` (carries `.response`; always caught by the middleware) inside the executor, so the circuit breaker records it and it is retried (GET, HEAD and OPTIONS only). After the retries, or after the single run of any other method, the last 5xx response object is returned. A `CircuitOpenError`, before the call or before a retry attempt, becomes a 503 JSON response (`_service_unavailable()`, which imports `django.http` lazily). A response below 500, or an object without `status_code`, is a success. Other errors propagate.
- Only requests whose method is in `_RETRIED_METHODS` (`GET`, `HEAD`, `OPTIONS`) are retried. `__call__` reads `str(getattr(request, "method", None) or "GET").upper()`: the comparison ignores case, and a request object without `method` (or with `None`) counts as GET. Every other method runs the view once, whatever the failure (5xx response, timeout, any other error). Reason: a retry re-runs the whole view with the same request object, which repeats its side effects, and the request body stream is already consumed, so a second run would read an empty body or upload. The timeout, the circuit breaker (failures count; an open circuit gives 503) and the 5xx rule apply to every method. Django's error logging and `got_request_exception` fire once per failed attempt.
- Internals: `self._executors` is `None` until the first request, then the pair `(retrying, no-retry)`. `_get_executor(retry=True)` builds it under `self._lock` from one `_build_parts(config)` (`_parts.py`) passed as `shared=` to both `_SyncExecutor`s, so both share one circuit breaker: failures of POST requests open the circuit for GET requests and the reverse. The no-retry executor is built from `dataclasses.replace(config, retry=None)`; with no retry configured both entries are the same object. The single-executor attribute of 0.5.0 is gone. Build both executors from the same parts in any change here; two separate builds would mean two circuit breakers.
- With `timeout_seconds` and a retry configured, each of the two executors has its own timeout pool (`pool_size` is the `TimeoutConfig` default, 64; the settings dict has no key for it), so the retried methods and the other methods have separate caps on concurrent timed requests. Threads start only when used. Bulkhead and cache are per executor and would be split the same way; neither can be set through `PYRESILIENCE_CONFIG` today, and a settings key for them needs that decision first.
- ASGI: the sync middleware also runs under Django's async handler. There `get_response` is an asgiref `AsyncToSync` object without `__name__`, so the name passed to the executor is `getattr(self.get_response, "__name__", "get_response")`: `get_response` under ASGI. Under WSGI it is the `__name__` of Django's exception wrapper around the next layer: `_get_response` when the middleware is the last one, `inner` when a class-based middleware follows it.
- `resilient_view` has no method rule: it retries whatever request reaches the view, as configured.
- Known limit: a 5xx `FileResponse` or streaming response that is dropped before a retry is not closed.
- Known limit (ASGI with `timeout_seconds`): the executor calls `get_response` on a thread of its timeout pool. asgiref finds the server's event loop through a thread-local that only Django's own request thread has, so `AsyncToSync` starts a new event loop for each such call and an async view runs there. Objects bound to the server loop and shared between requests (an `httpx.AsyncClient`, an `asyncio.Lock`, an async connection pool) fail with errors such as `is bound to a different event loop`. Without `timeout_seconds` the view runs on the server loop. Documented in `docs/advanced/frameworks.md` with the workaround (`@resilient(timeout=...)` on the async view); the real fix is an async-capable middleware (`async_capable = True`, `__acall__` on `_AsyncExecutor`), which the `shortcut:` comment in `__call__` marks.

<!-- /agent-updatable -->

<!-- human-owned -->

---

## Known Divergences (Do Not Replicate)

- Settings keys are an ad-hoc flat dict, not `ResilienceConfig` fields; only retry, timeout and circuit breaker can be configured through settings. New options need explicit mapping code and tests.
- `_load_config` swallows `ImportError` for Django and silently returns an empty config; a missing or misspelled `PYRESILIENCE_CONFIG` key has no effect and no warning.
- `resilient_view` does not expose fallback, bulkhead, rate limiter, cache, retry budget or listeners, unlike `@resilient`.

<!-- /human-owned -->
