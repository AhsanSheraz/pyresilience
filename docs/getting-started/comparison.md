---
title: "Python Resilience Libraries Compared: tenacity, backoff"
description: "Python resilience libraries compared: tenacity, backoff, stamina and pybreaker vs pyresilience, with each feature checked and advice on which one to use."
---

# Python Resilience Libraries Compared: tenacity, backoff, stamina, pybreaker

Python resilience libraries differ mostly in scope: tenacity, backoff and stamina retry failed calls, pybreaker and circuitbreaker provide a circuit breaker, and pyresilience combines retry, circuit breaker, timeout, fallback, bulkhead, rate limiter and cache in one decorator. For one pattern, a single-purpose library is a good choice; when one call needs several patterns that must work together, pyresilience configures them in one place. Every feature cell below was checked against each library's installed source and PyPI metadata.

Last verified: December 2026 against tenacity 9.2.1, backoff 2.2.1 (archived), pybreaker 1.4.1, stamina 26.2.0, circuitbreaker 2.2.0 and pyresilience 0.5.1.

## Which Python resilience library has which feature?

| | pyresilience | tenacity | backoff | stamina | pybreaker |
|---|---|---|---|---|---|
| Retry | Yes | Yes | Yes | Yes | No |
| Circuit breaker | Yes | No | No | No | Yes |
| Per-attempt timeout | Yes | No | No | No | No |
| Overall deadline for all attempts | Yes, stops the running attempt too | Checked between attempts | Checked between attempts | Checked between attempts | n/a |
| Fallback value | Yes, plus alternatives and cooldown (0.5.0) | After retries run out | No | No | No |
| Bulkhead (concurrency limit) | Yes | No | No | No | No |
| Rate limiter | Yes, several limits and token costs (0.5.0) | No | No | No | No |
| Result cache | Yes | No | No | No | No |
| Retry budget | Yes | No | No | No | No |
| `Retry-After` on HTTP 429 or 503 | Parses the header (0.4.0) | You parse the header | You parse the header | You parse the header | n/a |
| State shared across processes | Breaker, rate limits, retry budget (0.5.0) | No state to share | No state to share | No state to share | Breaker, in Redis |
| Prometheus | Listener | No | No | Retry counter | No |
| OpenTelemetry | Listener | No | No | No | No |
| asyncio | Yes | Yes | Yes | Yes | No (Tornado only) |
| Trio | No | Yes | No | Yes | No |
| Runtime dependencies | None | None | None | tenacity | None |
| Minimum Python | 3.9 | 3.10 | 3.7 | 3.11 | 3.9 |
| Type checkers keep the decorated signature | Yes | Yes | Yes | Yes | No |
| Project status | Active | Active | Archived | Active | Active |

Notes on the table:

- **Timeout.** For async functions pyresilience uses `asyncio.wait_for`. A sync function runs on a worker thread: the caller gets `ResilienceTimeoutError` on time, and the thread is interrupted on a best-effort basis, so a blocking C call keeps running until it returns. See [TimeLimiter](../core/timelimiter.md#implementation).
- **Overall deadline.** tenacity (`stop_after_delay`, `stop_before_delay`) and stamina (`timeout`) check the limit after each failed attempt. backoff compares `max_time` with the time at which the failed attempt started, so after a slow attempt it can start one more. None of them interrupts a running attempt. With a 0.1-second limit and attempts that take 0.5 seconds, tenacity and stamina gave up after 0.5 seconds and backoff after two attempts, about 1 second. pyresilience's `TimeoutConfig(total_seconds=...)` (0.5.0) gives each attempt only the time left, so the deadline also ends the running attempt.
- **Fallback.** tenacity's `retry_error_callback` returns its value in place of an error once retries run out; an error that is not retried still propagates. backoff's `on_giveup` handler runs, but its return value is ignored (`raise_on_giveup=False` makes the call return `None`).
- **Retry-After.** tenacity (`wait_exception`), backoff (`backoff.runtime`) and stamina (an `on` hook that returns seconds, or `TryAgain(after=...)`) accept a wait computed from the error; reading and parsing the header is your code. pyresilience's [`retry_after_delay()`](../advanced/http.md) parses both the seconds form and the HTTP-date form.
- **Shared state.** tenacity, backoff and stamina keep no state between calls, so they have nothing to share. pybreaker's `CircuitRedisStorage` keeps a breaker's state in Redis; you install `redis` and pass a client. pyresilience shares state through a [state backend](../advanced/shared-state.md): `RedisBackend` wraps a Redis client you provide, and `InMemoryBackend` shares state within one process and in tests.
- **Prometheus and OpenTelemetry.** pyresilience's [listeners](../advanced/observability.md#prometheus) need `prometheus-client` or `opentelemetry-api` installed. stamina counts retries in a `stamina_retries_total` counter by default when `prometheus-client` can be imported. tenacity's callbacks and pybreaker's `CircuitBreakerListener` can feed any metrics library.
- **asyncio.** pybreaker's async path, `call_async()`, needs Tornado. A plain `async def` decorated with a pybreaker breaker returns its coroutine before the body runs, so the breaker counts every call as a success and never sees the exception ([details below](#pybreaker-vs-circuitbreaker-which-python-circuit-breaker)).
- **Type checkers.** Checked with mypy `--strict` and `reveal_type`. pybreaker's decorator returns `Callable[..., Any]`, so the parameters and the return type of the decorated function are lost. All five libraries ship a `py.typed` marker.
- **Status.** The [litl/backoff](https://github.com/litl/backoff) repository was archived on GitHub on 2025-08-08. Its last commit was on 2023-01-20, and its last release, 2.2.1, came out in October 2022.

pyresilience also has a [registry](../advanced/registry.md) of named policies that share state, [`health_check()`](../advanced/observability.md#health-check), [context propagation](../advanced/observability.md#context-propagation) into every event and [presets](../advanced/presets.md) such as `http_policy()` and `llm_policy()`. tenacity, backoff, stamina and pybreaker have no registry, health check or presets; circuitbreaker, compared below, keeps a registry of its breakers.

## tenacity vs backoff vs stamina: Python retry library comparison

All three wrap a function and retry it. They differ in defaults, flexibility and maintenance:

| | tenacity 9.2.1 | backoff 2.2.1 | stamina 26.2.0 | pyresilience 0.5.1 |
|---|---|---|---|---|
| Decorator | `@retry(stop=..., wait=..., retry=...)` | `@backoff.on_exception(wait_gen, exception, ...)` | `@stamina.retry(on=..., ...)` | `@resilient(retry=RetryConfig(...))` |
| Limit when you set none | None: bare `@retry` retries forever | None, unless you pass `max_tries` or `max_time` | 10 attempts or 45 seconds | `RetryConfig()`: 3 attempts in total |
| Wait when you set none | No wait | The wait generator you pass, with full jitter | Exponential from 0.1 s plus up to 1 s of jitter, capped at 5 s | Exponential from 1 s, doubling, capped at 60 s; jitter picks 10% to 100% of each wait |
| Choose which errors to retry | Exception types or any predicate | Exception types, plus a `giveup` predicate | Exception types or a predicate | Exception types (`retry_on`, `ignore_on`) |
| Retry on a return value | `retry_if_result` | `@backoff.on_predicate` | No; raise `TryAgain` instead | `retry_on_result` |
| Retry a block of code | `for attempt in Retrying(...)` | No | `retry_context(...)` | No |
| When retries run out | Raises `RetryError`; `reraise=True` raises your error | Raises your error | Raises your error | Raises your error |
| Instrumentation | `before`, `after` and `before_sleep` callbacks, `statistics` | `on_success`, `on_backoff` and `on_giveup` handlers, a logger | Logs each retry, Prometheus counter, your own hooks | Events to listeners, JSON logger, metrics collector |
| Async runtimes | asyncio, Trio, Tornado | asyncio | asyncio, Trio | asyncio |
| Python | 3.10+ | 3.7+ | 3.11+ | 3.9+ |

A bare `@resilient` with no arguments enables no pattern (since 0.2.0); pass `retry=RetryConfig()` to retry. See [Retry](../core/retry.md) and [`RetryConfig`](../api.md#retryconfig) for every option.

**tenacity** is the most flexible. Its strategies are objects you combine, such as `stop_after_attempt(5) | stop_after_delay(30)` or `wait_fixed(1) + wait_random(0, 2)`, with predicates on exceptions, messages and results. It retries code blocks as well as functions, changes the policy for one call with `retry_with()`, and supports asyncio, Trio and Tornado, with no dependencies. Two defaults to watch: a bare `@retry` retries forever without waiting, and when retries run out it raises `RetryError` instead of your exception unless you pass `reraise=True`.

**stamina** is built on tenacity and trades flexibility for safe defaults: `on=` is required, attempts and total time are capped by default, and the backoff is exponential with jitter. It logs each scheduled retry (through structlog when it is installed, otherwise through `logging`), counts retries in Prometheus when `prometheus-client` is installed, and has a test mode, `stamina.set_testing(True)`, that turns off the waits. It needs Python 3.11 or later and installs tenacity.

**backoff** has two small decorators, `on_exception` and `on_predicate`, with wait generators (`expo`, `fibo`, `constant`, `runtime`) and full jitter by default. The project is archived: its GitHub repository was archived on 2025-08-08, its last commit was on 2023-01-20, and the last release, 2.2.1, dates from October 2022, yet pypistats.org counted about 143 million downloads in the month before 2026-12-12. On Python 3.14, decorating a function emits `DeprecationWarning: 'asyncio.iscoroutinefunction' is deprecated and slated for removal in Python 3.16`, so a test suite that turns warnings into errors fails at import. Because the repository is archived, no fix is expected. [Migrating from backoff](../migration/from-backoff.md) maps each option to pyresilience.

**pyresilience** has fewer retry options than tenacity: errors are chosen by type rather than by predicate, it does not retry code blocks, and its async support is asyncio only. What it adds is what surrounds the retry: a per-attempt timeout with an overall deadline (`total_seconds`, 0.5.0), `Retry-After` parsing (0.4.0), a [retry budget](../core/retry.md#retry-budget) shared across functions, and the circuit breaker, rate limiter and fallback in the same decorator. It supports Python 3.9.

## pybreaker vs circuitbreaker: which Python circuit breaker?

Both are small circuit breakers with no dependencies that open after five consecutive failures by default. They differ in async support, thread handling and shared state:

| | pybreaker 1.4.1 | circuitbreaker 2.2.0 | pyresilience 0.5.1 |
|---|---|---|---|
| Usage | `breaker = CircuitBreaker(...)`, then `@breaker`, `breaker.call(fn)` or `with breaker.calling():` | `@circuit(...)` | `@resilient(circuit_breaker=CircuitBreakerConfig(...))` |
| Opens after | `fail_max=5` consecutive failures | `failure_threshold=5` consecutive failures | `failure_threshold=5` consecutive failures, or a failure rate or slow-call rate over a sliding window |
| Stays open for | `reset_timeout=60` seconds | `recovery_timeout=30` seconds | `recovery_timeout=30` seconds |
| Closes after | `success_threshold=1` successful trial call | The first successful call | `success_threshold=2` successful trial calls |
| Errors that count | All, minus `exclude=` (types or predicates) | `expected_exception=` (types or a predicate), default `Exception` | `error_types=` (default `Exception`), minus `ignore_on=` (types) |
| asyncio | No; Tornado only, through `call_async()` | Yes, including async generators | Yes |
| Fallback when open | No | `fallback_function`, called with the same arguments | `FallbackConfig`, also for other failures |
| Events | `CircuitBreakerListener`: `before_call`, `success`, `failure`, `state_change` | None | Listeners get state changes and every call outcome |
| List every breaker | No | `CircuitBreakerMonitor`: `get_open()`, `all_closed()` | `ResilienceRegistry`, `health_check()` |
| Shared across processes | `CircuitRedisStorage`, with a Redis client you provide | No | `SharedStateConfig` with `RedisBackend` (0.5.0) |
| Threads that share one breaker | Run their calls one at a time | Run in parallel; state updates take no lock | Run in parallel |
| Type hints | Yes, but `@breaker` returns `Callable[..., Any]` | None | Yes, signature kept |
| Python, dependencies | 3.9+, none | 3.10+, none | 3.9+, none |

**pybreaker** is the established choice for synchronous code. Its listener API gives logging and metrics a hook for every call and state change, `exclude=` accepts predicates as well as types, and `CircuitRedisStorage` lets several processes share one breaker. Two limits come from its design. `CircuitBreaker.call()` holds the breaker's lock while your function runs, so threads that share one breaker make their calls one at a time: five threads each making a 0.2-second call through one breaker took 1.0 second in total, against 0.2 seconds with circuitbreaker and with pyresilience. And it does not support asyncio coroutines: a decorated `async def` returns its coroutine before the body runs, so failures are never counted.

**circuitbreaker** is the smaller of the two: one decorator, native support for `async def` functions and async generators, a `fallback_function` for an open circuit, and a `CircuitBreakerMonitor` that lists open breakers for a health endpoint. Its state lives in one process, it has no events, and it ships no type hints.

**pyresilience** adds sliding-window failure rates, slow-call detection, `ignore_on` for errors that must never count, state shared across processes (0.5.0), and retry, timeout and fallback in the same decorator. It has no Tornado support. See [CircuitBreaker](../core/circuitbreaker.md) for the options and [Migrating from pybreaker or circuitbreaker](../migration/from-pybreaker.md) for the mapping.

??? example "Reproduce the two pybreaker results"

    ```python
    import asyncio
    import threading
    import time

    import pybreaker

    breaker = pybreaker.CircuitBreaker(fail_max=2)


    @breaker
    async def fetch() -> None:
        raise ConnectionError("upstream down")


    async def main() -> None:
        for _ in range(5):
            try:
                await fetch()
            except ConnectionError:
                pass


    asyncio.run(main())
    print(breaker.current_state, breaker.fail_counter)  # closed 0: no failure was counted

    shared = pybreaker.CircuitBreaker()


    @shared
    def slow_call() -> None:
        time.sleep(0.2)


    threads = [threading.Thread(target=slow_call) for _ in range(5)]
    start = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    print(f"{time.perf_counter() - start:.1f}s")  # 1.0s: the five calls ran one at a time
    ```

## Is pyresilience faster than tenacity? { #performance-benchmarks }

On the happy path, yes. In the project's benchmark (macOS on Apple Silicon, 100,000 calls of a no-op function, each retry library set to 3 attempts), a call through pyresilience took 0.64 μs on average and a call through tenacity 6.64 μs, against 0.07 μs with no decorator. Every figure here is small next to a network call, so choose on features first.

| Library | Mean per call |
|---------|-----:|
| No decorator | 0.07 μs |
| pyresilience | 0.64 μs |
| pybreaker (circuit breaker, no retry) | 0.64 μs |
| backoff | 1.29 μs |
| stamina | 5.33 μs |
| tenacity | 6.64 μs |

The same benchmark has a retry case: the function fails twice and succeeds on the third attempt, 10,000 calls.

| Library | Mean per call |
|---------|-----:|
| backoff | 1,366 μs |
| tenacity | 2,655 μs |
| stamina | 2,834 μs |
| pyresilience | 3,791 μs |

!!! note "The retry case measures the configured waits"
    The four configurations do not wait for the same time. pyresilience's `RetryConfig(delay=0.001, jitter=False)` keeps the default `backoff_factor=2.0`, so it waits 1 ms and then 2 ms (3 ms per call). tenacity and stamina wait 1 ms twice (2 ms). backoff's default full jitter waits a random part of 1 ms each time (about 1 ms per call). The results follow those waits, so this case does not compare library overhead.

Throughput, async and memory results are in [Performance](../advanced/performance.md#vs-competitors). The benchmark code and instructions to run it are in [`benchmarks/`](https://github.com/AhsanSheraz/pyresilience/tree/main/benchmarks).

## Which one should I use?

- **Retries only, on Python 3.10 or later:** tenacity. It is the most flexible and has no dependencies. Set `stop=` and `reraise=True`.
- **Retries only, with safe defaults and built-in logging and metrics, on Python 3.11 or later:** stamina.
- **You already use backoff:** it still works, but it is archived and warns on Python 3.14. Move to tenacity or stamina if retries are all you need, or to pyresilience if you also want a timeout, a circuit breaker or a rate limit.
- **Only a circuit breaker, in sync code:** pybreaker, for its listeners and Redis storage. If many threads call through one breaker, its calls run one at a time.
- **Only a circuit breaker, in asyncio code, on Python 3.10 or later:** circuitbreaker.
- **Several patterns on one call**, for example an HTTP or LLM API call that needs retries, a per-attempt timeout and an overall deadline, a circuit breaker, rate limits and a fallback provider: pyresilience.

Keep tenacity or pybreaker when one pattern covers what you need and your code already works, or when you rely on something pyresilience does not have: tenacity's predicates on exceptions, combined strategies, code-block retries and Trio or Tornado support; pybreaker's predicates in `exclude=` and Tornado support. pyresilience fits better when you would otherwise stack libraries and wire them together yourself: the decorator order, keeping the retry from retrying the breaker's error, a timeout for each attempt and one place to observe it all. The [tenacity guide](../migration/from-tenacity.md#does-tenacity-have-a-circuit-breaker) shows that wiring next to the pyresilience version.

## How do I migrate to pyresilience?

Each guide maps the library's options to pyresilience, with before and after code:

- [Migrating from tenacity](../migration/from-tenacity.md)
- [Migrating from backoff](../migration/from-backoff.md)
- [Migrating from pybreaker or circuitbreaker](../migration/from-pybreaker.md)

## Related pages

- [Resilience4j for Python](resilience4j-python.md): Resilience4j, Polly and Hystrix settings mapped to pyresilience
- [Should I use tenacity or pyresilience?](../faq.md#should-i-use-tenacity-or-pyresilience)
