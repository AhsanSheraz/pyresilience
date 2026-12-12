---
title: "Backoff alternative: migrate from backoff (archived)"
description: "A maintained backoff alternative for Python: map on_exception, on_predicate, expo, max_tries, max_time and handlers to pyresilience, with before and after code."
---

# Backoff alternative: migrate from backoff to pyresilience

The `backoff` package still installs and runs, but its GitHub repository (litl/backoff) is archived, so it gets no bug fixes and no updates for new Python versions. pyresilience is a maintained, zero-dependency alternative: `@resilient(retry=RetryConfig(...))` replaces `@backoff.on_exception` and `@backoff.on_predicate` for sync and async functions. This guide maps every backoff option to its pyresilience equivalent, says where there is no exact match, and shows before and after code for the common patterns.

## Is backoff still maintained?

No. The [litl/backoff](https://github.com/litl/backoff) repository is archived (read-only since August 2025), its last commit was in January 2023, and the latest release on PyPI, 2.2.1, is from October 2022. PyPI still records about 143 million downloads a month (December 2026), so a lot of code depends on a package that is, in practice, unmaintained.

What that means today:

- backoff 2.2.1 lists Python 3.7 to 3.10 in its classifiers.
- On Python 3.14 and 3.15, every `@backoff.on_exception` and `@backoff.on_predicate` decoration emits `DeprecationWarning: 'asyncio.iscoroutinefunction' is deprecated and slated for removal in Python 3.16; use inspect.iscoroutinefunction() instead`. Python's default warning filters hide it; pytest's warnings summary shows it.
- backoff calls that function to tell sync from async functions, so once Python removes it, decorating a function with backoff 2.2.1 raises `AttributeError`. Under `-W error::DeprecationWarning`, Python 3.14 already fails to import a module that uses backoff's decorators.
- Nothing breaks on the day a repository is archived. If backoff does what you need, see [When staying on backoff is fine](#when-staying-on-backoff-is-fine).

As a replacement, pyresilience 0.5.1 supports Python 3.9 to 3.15, has no runtime dependencies, and uses `inspect.iscoroutinefunction`, so it emits no warning there.

## How do I replace `@backoff.on_exception`?

`backoff.on_exception` with `backoff.expo` is the classic Python exponential backoff decorator. In pyresilience the same retry is a `RetryConfig` passed to `@resilient`:

=== "backoff"

    ```python
    import backoff
    import requests


    @backoff.on_exception(
        backoff.expo,
        requests.exceptions.RequestException,
        max_tries=5,
    )
    def get_user(user_id):
        response = requests.get(f"https://api.example.com/users/{user_id}", timeout=10)
        response.raise_for_status()
        return response.json()
    ```

=== "pyresilience"

    ```python
    import requests
    from pyresilience import RetryConfig, resilient


    @resilient(
        retry=RetryConfig(
            max_attempts=5,  # max_tries=5: both count the first call
            delay=1.0,  # backoff.expo: waits of 1, 2, 4, 8 s before jitter
            backoff_factor=2.0,
            retry_on=(requests.exceptions.RequestException,),
        )
    )
    def get_user(user_id):
        response = requests.get(f"https://api.example.com/users/{user_id}", timeout=10)
        response.raise_for_status()
        return response.json()
    ```

Both versions call the function up to 5 times, wait a random time of up to 1, 2, 4 and 8 seconds between calls, and re-raise the last exception when the attempts are used up. The defaults are not the same, so set these values explicitly when you migrate:

| Default | backoff 2.2.1 | pyresilience |
|---------|---------------|--------------|
| Retry limit | None: retries until it succeeds (`max_tries=None`) | `max_attempts=3` |
| What is retried | The exception types you pass (required argument) | `retry_on=(Exception,)`: every exception |
| Wait schedule | Required argument; `backoff.expo` gives 1, 2, 4, 8 s ... | `delay=1.0`, `backoff_factor=2.0`: 1, 2, 4, 8 s ... |
| Longest wait | No cap | `max_delay=60.0` |
| Jitter | `full_jitter`: random wait between 0 and the computed wait | `jitter=True`: random wait between 10% and 100% of the computed wait |
| Logging | `backoff` logger: INFO for each retry, ERROR on give-up | Nothing, until you add a listener |

!!! warning "A bare `@resilient` does not retry"
    `@resilient` without arguments enables no pattern (since 0.2.0): the function runs once, as if it were not decorated. Pass `retry=RetryConfig(...)` to get retries.

## How do backoff options map to pyresilience?

| backoff | pyresilience | Notes |
|---------|--------------|-------|
| `@backoff.on_exception(wait_gen, exception)` | `@resilient(retry=RetryConfig(retry_on=(exception,)))` | `retry_on` defaults to every `Exception`. Copy backoff's exception tuple. |
| `@backoff.on_predicate(wait_gen, predicate)` | `RetryConfig(retry_on_result=predicate, retry_on=())` | backoff's default predicate retries falsy results: pass `retry_on_result=operator.not_`. `retry_on=()` keeps exceptions unretried, as `on_predicate` does. |
| `backoff.expo` (`base=2, factor=1, max_value=None`) | `backoff_factor=base`, `delay=factor`, `max_delay=max_value` | Same schedule: the first wait is `factor` in backoff and `delay` in pyresilience. |
| `backoff.constant` (`interval=1`) | `delay=interval`, `backoff_factor=1.0` | backoff jitters constant waits too, unless `jitter=None`. Use `jitter=False` for a fixed wait. |
| `backoff.fibo`, `constant(interval=[...])`, a custom wait generator | `delay_func=lambda attempt, trigger: ...` | No built-in Fibonacci schedule; see [Fibonacci or custom wait schedules](#fibonacci-or-custom-wait-schedules). |
| `backoff.runtime(value=fn)` | `delay_func=lambda attempt, trigger: fn(trigger)` | `trigger` is the raised exception or the returned value, as in backoff. backoff jitters the value unless `jitter=None`; pyresilience uses it as is. For `Retry-After`, use `retry_after_delay()`. |
| `max_tries=N` | `max_attempts=N` | Both count the first call. pyresilience always has a limit. |
| `max_time=S` | `timeout=TimeoutConfig(seconds=S, total_seconds=S)` | pyresilience 0.5.0+. A hard deadline that also cuts a running attempt, and raises `ResilienceTimeoutError`. `seconds` limits each attempt and defaults to 30.0; set to `S`, only the deadline applies. See [Limit the total retry time](#limit-the-total-retry-time-max_time). |
| `max_tries` or `max_time` given as a callable | No equivalent | pyresilience reads `max_attempts` and the timeouts once, when the function is decorated. A wait can still be computed at call time in `delay_func`. |
| `jitter=backoff.full_jitter` (default) | `jitter=True` (default) | backoff: 0 to 100% of the wait. pyresilience: 10% to 100% of the wait, so a retry never fires at once. |
| `jitter=None` | `jitter=False` | |
| `jitter=backoff.random_jitter` or your own function | `delay_func` | `random_jitter` adds 0 to 1 s to the wait; compute that in `delay_func`. pyresilience does not jitter `delay_func` values. |
| `giveup=predicate` | `ignore_on=(ExceptionType,)` | Types only, no predicate. When the decision needs the exception's contents, raise a dedicated exception type; see [Give up on errors that will not recover](#give-up-on-errors-that-will-not-recover-giveup). |
| `raise_on_giveup=False` | `fallback=FallbackConfig(handler=lambda exc: None, fallback_on=(...))` | `handler=None` turns the fallback off; it does not return `None`. |
| `on_backoff` | Listener for `EventType.RETRY` | |
| `on_giveup` | Listener for `EventType.RETRY_EXHAUSTED` and `EventType.FAILURE` | `RETRY_EXHAUSTED`: attempts used up. `FAILURE`: an error from the function, or a spent deadline, reached the caller. Both fire when the attempts run out and no fallback takes the error. |
| `on_success` | Listener for `EventType.SUCCESS` | `event.attempt`, and `event.duration`: the run time of the successful attempt in seconds (with `retry=` set, since 0.5.1). |
| Handler `details` dict | `ResilienceEvent` | `tries` is `attempt`, `exception` is `error`, `target` is `function_name` (a string). The wait is only in `detail` (`"retrying in 1.23s"`). No `args`, `kwargs`, `elapsed` or `value`: attach request data with [`resilience_context`](../advanced/observability.md#context-propagation). |
| `logger`, `backoff_log_level`, `giveup_log_level` | `listeners=[JsonEventLogger(logger_name=..., level=...)]` | `JsonEventLogger` logs every event as one JSON line at one level. |
| Async functions | Async functions | Both detect `async def`. backoff awaits async handlers; pyresilience calls listeners synchronously, so an `async def` listener is never awaited. |
| A handler that raises | A listener that raises | backoff lets the exception escape from the decorated call. pyresilience logs it as a warning on the `pyresilience` logger and the call goes on. |

Reference: [`RetryConfig`](../api.md#retryconfig), [`TimeoutConfig`](../api.md#timeoutconfig), [`FallbackConfig`](../api.md#fallbackconfig), [`ResilienceEvent`](../api.md#resilienceevent).

## Before and after: common backoff patterns

The tabs on this page switch together: pick backoff or pyresilience once to read one side.

### Give up on errors that will not recover (`giveup`)

backoff's `giveup` receives the exception and decides. pyresilience's `ignore_on` takes exception types, so turn the decision into a type: raise a subclass of the original exception for the cases that must not be retried.

=== "backoff"

    ```python
    import backoff
    import requests


    def is_client_error(exc):
        # A 4xx response other than 429 will not succeed on retry
        status = exc.response.status_code if exc.response is not None else None
        return status is not None and 400 <= status < 500 and status != 429


    @backoff.on_exception(
        backoff.expo,
        requests.exceptions.RequestException,
        max_tries=5,
        giveup=is_client_error,
    )
    def get_user(user_id):
        response = requests.get(f"https://api.example.com/users/{user_id}", timeout=10)
        response.raise_for_status()
        return response.json()
    ```

=== "pyresilience"

    ```python
    import requests
    from pyresilience import RetryConfig, resilient


    class ClientError(requests.exceptions.HTTPError):
        """A 4xx response other than 429: it will not succeed on retry."""


    @resilient(
        retry=RetryConfig(
            max_attempts=5,
            retry_on=(requests.exceptions.RequestException,),
            ignore_on=(ClientError,),
        )
    )
    def get_user(user_id):
        response = requests.get(f"https://api.example.com/users/{user_id}", timeout=10)
        if 400 <= response.status_code < 500 and response.status_code != 429:
            raise ClientError(f"{response.status_code} for {response.url}", response=response)
        response.raise_for_status()
        return response.json()
    ```

`ClientError` is a `requests.exceptions.HTTPError`, so callers that catch `HTTPError` keep working. `ignore_on` wins over `retry_on`. An `ignore_on` error is raised at once and also skips the fallback, if you configure one; an exception that does not match `retry_on` is not retried either, but still reaches the fallback. See [`ignore_on`](../core/retry.md#never-retry-certain-exceptions-ignore_on).

If your function returns response objects instead of raising, `retry_on_result=retry_on_status(429, 500, 502, 503, 504)` from [`pyresilience.contrib.http`](../advanced/http.md) retries by status code.

### Poll until a condition is met (`on_predicate`)

=== "backoff"

    ```python
    import backoff
    import requests


    @backoff.on_predicate(
        backoff.constant,
        lambda job: job["status"] != "done",
        interval=2,
        jitter=None,
        max_tries=30,
    )
    def wait_for_job(job_id):
        return requests.get(f"https://api.example.com/jobs/{job_id}", timeout=10).json()
    ```

=== "pyresilience"

    ```python
    import requests
    from pyresilience import RetryConfig, resilient


    @resilient(
        retry=RetryConfig(
            max_attempts=30,
            delay=2.0,
            backoff_factor=1.0,  # constant interval
            jitter=False,  # jitter=None
            retry_on=(),  # like on_predicate: exceptions are not retried
            retry_on_result=lambda job: job["status"] != "done",
        )
    )
    def wait_for_job(job_id):
        return requests.get(f"https://api.example.com/jobs/{job_id}", timeout=10).json()
    ```

When the attempts run out, both versions return the last result instead of raising, so check `job["status"]` after the call. Without `retry_on=()`, pyresilience would also retry every exception the function raises.

### Fibonacci or custom wait schedules

`delay_func` receives the attempt number (1 for the wait after the first call) and the exception or result that triggered the retry, and returns the wait in seconds. This one reproduces `backoff.fibo(max_value=13)` with backoff's default full jitter:

=== "backoff"

    ```python
    import backoff


    @backoff.on_predicate(backoff.fibo, max_value=13, max_tries=20)
    def poll_for_message(queue):
        return queue.get()
    ```

=== "pyresilience"

    ```python
    import operator
    import random

    from pyresilience import RetryConfig, resilient


    def fibonacci_delay(attempt, trigger):
        a, b = 1, 1
        for _ in range(attempt - 1):
            a, b = b, a + b
        return random.uniform(0, min(a, 13))  # 1, 1, 2, 3, 5, 8, 13, 13 ... with full jitter


    @resilient(
        retry=RetryConfig(
            max_attempts=20,
            retry_on=(),
            retry_on_result=operator.not_,  # on_predicate's default: retry falsy results
            delay_func=fibonacci_delay,
        )
    )
    def poll_for_message(queue):
        return queue.get()
    ```

Values from `delay_func` are not jittered by pyresilience and are clamped to `[0, max_delay]` (60 s by default). Return `None` to use the exponential schedule for that attempt.

### Honor `Retry-After` (`backoff.runtime`)

The backoff README uses `backoff.runtime` to wait as long as a 429 response's `Retry-After` header says. pyresilience ships both halves in [`pyresilience.contrib.http`](../advanced/http.md):

=== "backoff"

    ```python
    import backoff
    import requests


    @backoff.on_predicate(
        backoff.runtime,
        predicate=lambda r: r.status_code == 429,
        value=lambda r: int(r.headers.get("Retry-After")),
        jitter=None,
    )
    def get_url(url):
        return requests.get(url, timeout=10)
    ```

=== "pyresilience"

    ```python
    import requests
    from pyresilience import RetryConfig, resilient
    from pyresilience.contrib.http import retry_after_delay, retry_on_status


    @resilient(
        retry=RetryConfig(
            max_attempts=5,
            retry_on=(),  # like on_predicate: exceptions are not retried
            retry_on_result=retry_on_status(429),
            delay_func=retry_after_delay(max_wait=60.0),
        )
    )
    def get_url(url):
        return requests.get(url, timeout=10)
    ```

Differences:

- The backoff version has no `max_tries`, so it retries a 429 for as long as the server sends one. pyresilience returns the last 429 response after 5 attempts.
- A 429 without a `Retry-After` header makes the backoff version raise `TypeError` from `int(None)`. `retry_after_delay()` returns `None` in that case, and pyresilience falls back to its exponential schedule. It also reads the HTTP-date form of the header.
- Waits longer than `max_wait` are cut to `max_wait`, and every `delay_func` value is cut to `max_delay`.
- To retry connection errors as well, set `retry_on=(requests.exceptions.ConnectionError,)`.

For httpx, aiohttp and the OpenAI and Anthropic SDKs, see [Retry HTTP 429 with Retry-After](../guides/retry-http-429.md).

### Limit the total retry time (`max_time`)

=== "backoff"

    ```python
    import backoff
    import requests


    @backoff.on_exception(backoff.expo, requests.exceptions.RequestException, max_time=30)
    def get_report(report_id):
        response = requests.get(f"https://api.example.com/reports/{report_id}", timeout=10)
        response.raise_for_status()
        return response.json()
    ```

=== "pyresilience"

    ```python
    import requests
    from pyresilience import ResilienceTimeoutError, RetryConfig, TimeoutConfig, resilient


    @resilient(
        retry=RetryConfig(
            max_attempts=10,  # backoff had no try limit here: pick one
            retry_on=(requests.exceptions.RequestException, ResilienceTimeoutError),
        ),
        timeout=TimeoutConfig(seconds=15.0, total_seconds=30.0),  # pyresilience 0.5.0+
    )
    def get_report(report_id):
        response = requests.get(f"https://api.example.com/reports/{report_id}", timeout=10)
        response.raise_for_status()
        return response.json()
    ```

`total_seconds=30.0` is the overall deadline for all attempts and the waits between them. `seconds=15.0` limits one attempt, which backoff cannot do: set it above the HTTP client's own timeout, and list `ResilienceTimeoutError` in `retry_on` if an attempt cut at that limit should be retried. The two deadlines do not behave the same:

- **When the limit is checked.** backoff compares `max_time` with the time at which the failed attempt started, and caps the next wait at the time that was left then. With tries left, a failed attempt that started before the deadline is followed by one more, which can start after it: with 0.4 s attempts and `max_time=0.1`, backoff makes two attempts and raises after about 0.9 s. pyresilience gives each attempt `min(seconds, time left)` and never shortens a wait: when the next wait does not fit before the deadline, it stops at once, which can be well before the deadline. A lower `max_delay` fits more attempts into the budget.
- **What you get when time runs out.** backoff re-raises the last exception. pyresilience raises `ResilienceTimeoutError` (a subclass of `TimeoutError`, not of `RequestException`), with the last error in `__cause__`. An `except requests.exceptions.RequestException` clause that handled the end of `max_time` must also catch `ResilienceTimeoutError`. When the attempts run out before the deadline, the last exception is re-raised as before.
- **Result predicates.** With `retry_on_result`, both return the last result when the time is up.

For sync functions, a timeout runs the call on a worker thread. A call blocked in C code (a socket read without a timeout) cannot be interrupted: the caller gets `ResilienceTimeoutError` on time and the thread finishes in the background. Keep the HTTP client's own timeout. Details: [TimeLimiter](../core/timelimiter.md#per-attempt-limit-and-overall-deadline-together).

### Handlers and logging (`on_backoff`, `on_giveup`)

=== "backoff"

    ```python
    import logging

    import backoff
    import requests

    log = logging.getLogger(__name__)


    def log_retry(details):
        log.warning(
            "Retrying %s in %.1fs after %d tries: %r",
            details["target"].__name__, details["wait"], details["tries"], details["exception"],
        )


    def log_giveup(details):
        log.error("Giving up %s after %d tries", details["target"].__name__, details["tries"])


    @backoff.on_exception(
        backoff.expo,
        requests.exceptions.RequestException,
        max_tries=5,
        on_backoff=log_retry,
        on_giveup=log_giveup,
    )
    def get_user(user_id):
        response = requests.get(f"https://api.example.com/users/{user_id}", timeout=10)
        response.raise_for_status()
        return response.json()
    ```

=== "pyresilience"

    ```python
    import logging

    import requests
    from pyresilience import EventType, ResilienceEvent, RetryConfig, resilient

    log = logging.getLogger(__name__)


    def log_retries(event: ResilienceEvent) -> None:
        if event.event_type == EventType.RETRY:
            log.warning(
                "Retrying %s after attempt %d (%s): %r",
                event.function_name, event.attempt, event.detail, event.error,
            )
        elif event.event_type == EventType.RETRY_EXHAUSTED:
            log.error("Giving up %s after %d attempts", event.function_name, event.attempt)


    @resilient(
        retry=RetryConfig(max_attempts=5, retry_on=(requests.exceptions.RequestException,)),
        listeners=[log_retries],
    )
    def get_user(user_id):
        response = requests.get(f"https://api.example.com/users/{user_id}", timeout=10)
        response.raise_for_status()
        return response.json()
    ```

- `event.detail` reads `retrying in 1.23s`; there is no numeric wait field.
- backoff also logs to the `backoff` logger by default. pyresilience logs nothing on its own: add `JsonEventLogger()` to `listeners` for one JSON log line per event. See [Observability](../advanced/observability.md#custom-listeners).
- One listener receives the events of every pattern on the function (retry, timeout, circuit breaker, fallback), so it can replace all of backoff's handlers.

### Return `None` instead of raising (`raise_on_giveup=False`)

=== "backoff"

    ```python
    import backoff
    import requests


    @backoff.on_exception(
        backoff.expo,
        requests.exceptions.RequestException,
        max_tries=3,
        raise_on_giveup=False,  # return None after the last failure
    )
    def get_user(user_id):
        response = requests.get(f"https://api.example.com/users/{user_id}", timeout=10)
        response.raise_for_status()
        return response.json()
    ```

=== "pyresilience"

    ```python
    import requests
    from pyresilience import FallbackConfig, RetryConfig, resilient


    @resilient(
        retry=RetryConfig(max_attempts=3, retry_on=(requests.exceptions.RequestException,)),
        fallback=FallbackConfig(
            handler=lambda exc: None,  # handler=None would turn the fallback off
            fallback_on=(requests.exceptions.RequestException,),
        ),
    )
    def get_user(user_id):
        response = requests.get(f"https://api.example.com/users/{user_id}", timeout=10)
        response.raise_for_status()
        return response.json()
    ```

`fallback_on` defaults to every `Exception`; limit it to the retried types so that other errors still raise, as they do with backoff. The handler receives the exception, so it can return a default or cached value instead of `None`. See [Fallback](../core/fallback.md).

### Async functions

=== "backoff"

    ```python
    import backoff
    import httpx


    @backoff.on_exception(backoff.expo, httpx.HTTPError, max_tries=5)
    async def get_user(client, user_id):
        response = await client.get(f"https://api.example.com/users/{user_id}")
        response.raise_for_status()
        return response.json()
    ```

=== "pyresilience"

    ```python
    import httpx
    from pyresilience import RetryConfig, resilient


    @resilient(retry=RetryConfig(max_attempts=5, retry_on=(httpx.HTTPError,)))
    async def get_user(client, user_id):
        response = await client.get(f"https://api.example.com/users/{user_id}")
        response.raise_for_status()
        return response.json()
    ```

Both detect `async def` and wait with `asyncio.sleep`, so the event loop keeps running between attempts. Listeners stay plain functions for async code: pyresilience calls them synchronously.

## What happens when retries run out?

| Situation | backoff 2.2.1 | pyresilience |
|-----------|---------------|--------------|
| Exception retries used up (`max_tries` / `max_attempts`) | Re-raises the last exception | Re-raises the last exception |
| The same, with `raise_on_giveup=False` / a `FallbackConfig` | Returns `None` | Returns the fallback handler's value |
| `giveup(e)` is true / the error matches `ignore_on` | Calls `on_giveup`, re-raises at once | Re-raises at once, skips the fallback |
| An exception type that is not retried | Propagates at once, no handler runs | Propagates at once (a `FAILURE` event); the fallback applies if configured |
| `max_time` / `total_seconds` spent | Re-raises the last exception | Raises `ResilienceTimeoutError`, last error in `__cause__` |
| The result predicate still matches on the last try, or the time is up | Returns the last result | Returns the last result |

## What you gain: circuit breaker, timeout and rate limiting in one decorator

backoff only retries. pyresilience puts the rest of a dependency's safety policy in the same decorator:

```python
import requests
from pyresilience import (
    CircuitBreakerConfig,
    RateLimiterConfig,
    ResilienceTimeoutError,
    RetryConfig,
    TimeoutConfig,
    resilient,
)


@resilient(
    retry=RetryConfig(
        max_attempts=5,
        retry_on=(requests.exceptions.RequestException, ResilienceTimeoutError),
    ),
    timeout=TimeoutConfig(seconds=15.0, total_seconds=30.0),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5, recovery_timeout=30.0),
    rate_limiter=RateLimiterConfig(max_calls=10, period=1.0, max_wait=2.0),
)
def get_user(user_id):
    response = requests.get(f"https://api.example.com/users/{user_id}", timeout=10)
    response.raise_for_status()
    return response.json()
```

- **Circuit breaker.** After 5 consecutive failed attempts, calls fail at once with `CircuitOpenError` for 30 seconds instead of waiting on a dependency that is down. Every failed attempt counts, retries included. See [CircuitBreaker](../core/circuitbreaker.md); if you run pybreaker next to backoff today, see [Migrating from pybreaker](from-pybreaker.md).
- **Rate limiter.** A token bucket for this function in each process: bursts of up to 10 calls, refilled at 10 calls per second. A call waits up to 2 seconds for a token, then raises `RateLimitExceededError`. See [RateLimiter](../core/ratelimiter.md).
- **Timeout.** A limit per attempt and a deadline for the whole call, as in the `max_time` example above.
- **One order for all of them.** Each call goes through cache, circuit breaker, rate limiter, bulkhead, then retry around timeout around your function, then fallback. Patterns you do not configure are skipped. See [Combining Patterns](../advanced/combining.md#execution-order).

The same decorator also gives you a fallback chain with alternatives (0.5.0+), a retry budget that the functions under one [registry](../advanced/registry.md) name share, a result cache, Prometheus and OpenTelemetry listeners, and presets such as `http_policy()` and `llm_policy()` ([Presets](../advanced/presets.md)).

Overhead is not a reason to switch in either direction. In the project's happy-path benchmark (macOS on Apple Silicon, 100,000 calls of a no-op function), a decorated call takes 0.64 μs with pyresilience and 1.29 μs with backoff, against 0.07 μs undecorated. Both are small next to a network call. See [Performance Benchmarks](../getting-started/comparison.md#performance-benchmarks).

## When staying on backoff is fine

- You only need retries, backoff 2.2.1 works on the Python versions you run, and the `DeprecationWarning` on Python 3.14 and 3.15 is acceptable or filtered.
- backoff reaches you as a dependency of another package. Replacing your own decorators does not remove it; `pip show backoff` lists the packages that require it.
- You rely on behavior pyresilience has no direct equivalent for: unlimited retries, `max_tries` or `max_time` computed at call time, `giveup` predicates you cannot turn into exception types, custom wait generators you would rather not rewrite, async handlers, or the numeric wait in handler details.
- You want the smallest dependency possible: backoff is under 900 lines of pure Python with no runtime dependencies. pyresilience has no runtime dependencies either, but it is a much larger library.

If you prefer a retry-only library, tenacity also accepts predicates: its `retry_if_exception` takes a function of the exception, so a `giveup` function carries over with its result inverted. See [Python resilience libraries compared](../getting-started/comparison.md).

## Migration checklist

1. Install pyresilience (`pip install "pyresilience>=0.5.0"` if you use `total_seconds`).
2. Replace each decorator and set `max_attempts` explicitly: backoff's default was unlimited, pyresilience's is 3.
3. Copy backoff's exception tuple to `retry_on`. The default, `(Exception,)`, would also retry bugs such as `KeyError`.
4. For `on_predicate`, use `retry_on_result` with `retry_on=()`.
5. Replace `giveup` with `ignore_on` and, where needed, a dedicated exception type.
6. Replace `max_time` with `TimeoutConfig(total_seconds=...)`, choose `seconds` (the per-attempt limit, 30.0 by default), and catch `ResilienceTimeoutError` where the deadline can end a call.
7. Move `on_backoff`, `on_giveup` and `on_success` to one listener, and add `JsonEventLogger()` if you relied on backoff's default logging.
8. Tests that patch `time.sleep` (sync) or `asyncio.sleep` (async) to skip the waits keep working: pyresilience looks both up at call time, like backoff.
9. Remove backoff from your requirements once nothing imports it.

## Related pages

- [Migrate from tenacity](from-tenacity.md)
- [The backoff library is archived. What should I use instead?](../faq.md#the-backoff-library-is-archived-what-should-i-use-instead)
