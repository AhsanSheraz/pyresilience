---
title: Python retry, circuit breaker and rate limit FAQ
description: Short answers with tested code to common Python retry, circuit breaker and rate limit questions, from HTTP 429 Retry-After to LLM token limits and timeouts.
---

# Python Retry, Circuit Breaker and Rate Limit FAQ

Short answers to common questions about making Python calls survive failures: retries with exponential backoff, circuit breakers, timeouts, rate limits and fallbacks. [pyresilience](index.md) combines these patterns in one `@resilient()` decorator for regular and `async def` functions, with no runtime dependencies. Each answer links to the full guide, and the code examples are tested.

## What is the Python equivalent of Resilience4j?

pyresilience is a Python library modeled on [Resilience4j](https://resilience4j.readme.io/), a fault tolerance library for Java. Resilience4j's core modules are CircuitBreaker, Retry, RateLimiter, Bulkhead, TimeLimiter and Cache; pyresilience has each of them as a config class (`CircuitBreakerConfig`, `RetryConfig`, `RateLimiterConfig`, `BulkheadConfig`, `TimeoutConfig`, `CacheConfig`), plus `FallbackConfig` for what Resilience4j does with `withFallback`. Where Resilience4j stacks decorators with its `Decorators` builder, pyresilience takes every config in one `@resilient(...)` call and applies them in a fixed order, for regular and `async def` functions alike. See [Resilience4j for Python](getting-started/resilience4j-python.md) for each module and option side by side.

## How do I add a circuit breaker to a Python function?

Decorate the function with `@resilient(circuit_breaker=CircuitBreakerConfig(...))`. After `failure_threshold` failures in a row the circuit opens, and calls raise `CircuitOpenError` without running the function until `recovery_timeout` seconds have passed. Then calls go through on trial (half-open): `success_threshold` successes in a row (2 by default) close the circuit, and one failure opens it again.

```python
import requests
from pyresilience import CircuitBreakerConfig, CircuitOpenError, resilient

@resilient(circuit_breaker=CircuitBreakerConfig(failure_threshold=5, recovery_timeout=30.0))
def get_stock(sku: str) -> dict:
    response = requests.get(f"https://inventory.example.com/stock/{sku}", timeout=5)
    response.raise_for_status()
    return response.json()

try:
    stock = get_stock("A-100")
except CircuitOpenError:
    stock = None  # 5 failures in a row: the service is skipped for 30 seconds
```

Every exception counts as a failure unless you narrow `error_types` or list exceptions in `ignore_on`, and `sliding_window_size` switches to a failure rate over the last N calls. See [CircuitBreaker](core/circuitbreaker.md), or [migrate from pybreaker](migration/from-pybreaker.md) if you use pybreaker today.

## How do I retry a function with exponential backoff in Python?

Pass a `RetryConfig` to `@resilient`. `max_attempts` counts the first call, and the wait after failed attempt *n* is `delay * backoff_factor ** (n - 1)`, capped at `max_delay`. Jitter is on by default: each wait is a random value between 10% and 100% of that number, so clients that failed at the same moment spread out their retries.

```python
import requests
from pyresilience import RetryConfig, resilient

@resilient(retry=RetryConfig(
    max_attempts=5,          # the first call plus up to 4 retries
    delay=0.5,               # waits of up to 0.5, 1, 2 and 4 seconds
    backoff_factor=2.0,
    max_delay=10.0,
    retry_on=(requests.ConnectionError, requests.Timeout),
))
def get_user(user_id: int) -> dict:
    response = requests.get(f"https://api.example.com/users/{user_id}", timeout=5)
    response.raise_for_status()
    return response.json()
```

Only the listed exceptions are retried; any other error, and the last error once the attempts run out, reaches the caller unchanged. See [Retry](core/retry.md) for retrying on return values (`retry_on_result`) and for errors that must never be retried (`ignore_on`).

## Why does bare @resilient not retry?

Since 0.2.0, `@resilient` without arguments is a passthrough: it enables no pattern, so nothing is retried, timed out or cached. Each pattern runs only when you pass its config, so a function with side effects never runs twice unless you configure a retry. `RetryConfig()` with no arguments means 3 attempts in total, with waits of up to 1 and 2 seconds, on any `Exception`.

```python
from pyresilience import RetryConfig, resilient

@resilient  # passthrough: a failure is raised at once
def send_invoice(invoice_id: str) -> None: ...

@resilient(retry=RetryConfig())  # up to 3 attempts, on any Exception
def fetch_rates() -> dict: ...
```

See [`RetryConfig`](api.md#retryconfig) for every option and its default.

## How do I retry on HTTP 429 and honor the Retry-After header?

Use the helpers in `pyresilience.contrib.http` (0.4.0+): `retry_on_status()` retries responses with the listed status codes, and `retry_after_delay()` waits as long as the response's `Retry-After` header asks. The header may be a number of seconds or an HTTP date; without it the normal exponential backoff applies, `max_wait` caps what a server can ask for, and `max_delay` (60 seconds by default) caps every wait.

```python
import requests
from pyresilience import RetryConfig, resilient
from pyresilience.contrib.http import retry_after_delay, retry_on_status

@resilient(retry=RetryConfig(
    max_attempts=4,
    retry_on_result=retry_on_status(429, 503),
    delay_func=retry_after_delay(max_wait=60.0),
))
def list_orders() -> requests.Response:
    return requests.get("https://api.example.com/orders", timeout=10)

response = list_orders()
response.raise_for_status()  # still 429 or 503 after 4 attempts: raise now
```

Return the response rather than calling `raise_for_status()` inside the function, so the retry can see the status code; after the last attempt the last response is returned as it is. The helpers work with requests, httpx and aiohttp responses, and also read the header from an exception that carries a `.response`. See [Retry HTTP 429 with Retry-After in Python](guides/retry-http-429.md).

## How do I handle OpenAI or Anthropic 429 rate limit errors in Python?

The official `openai` and `anthropic` SDKs already retry 429 and 5xx responses twice by default (the client's `max_retries=2`), which covers an occasional 429. To retry with pyresilience instead, for example to get more attempts or a circuit breaker that sees every attempt, create the client with `max_retries=0` so that only one layer retries, and list the SDK's exceptions in `retry_on`. `retry_after_delay()` reads the `Retry-After` header from the exception's `.response`, which the SDKs' `RateLimitError` carries.

```python
import anthropic
from pyresilience import RetryConfig, resilient
from pyresilience.contrib.http import retry_after_delay

client = anthropic.Anthropic(max_retries=0)  # one retry layer: pyresilience

@resilient(retry=RetryConfig(
    max_attempts=5,
    retry_on=(
        anthropic.RateLimitError,
        anthropic.InternalServerError,  # 5xx
        anthropic.OverloadedError,  # 529: not an InternalServerError in older SDKs
        anthropic.APIConnectionError,
    ),
    delay_func=retry_after_delay(max_wait=60.0),
))
def ask(prompt: str) -> str:
    message = client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=1024,
        messages=[{"role": "user", "content": prompt}],
    )
    return message.content[0].text
```

The OpenAI SDK uses the same exception names: `openai.RateLimitError`, `openai.InternalServerError` and `openai.APIConnectionError`. To get fewer 429s in the first place, limit requests and tokens per minute on the client as the next answer shows; see [OpenAI and Anthropic rate limits in Python](guides/llm-rate-limits.md).

## How do I rate limit API calls by tokens per minute?

Add a token limit next to the request limit (0.5.0+): `RateLimiterConfig.limits` takes `RateLimit` entries, and a call goes ahead only when every limit has room. `cost` estimates the tokens from the call's arguments and reserves them before the call, and `actual_cost` reads the real usage from the result, so the difference is given back or charged. With `max_wait`, a call waits for capacity instead of failing at once with `RateLimitExceededError`.

```python
from openai import OpenAI
from pyresilience import RateLimit, RateLimiterConfig, resilient

client = OpenAI()

@resilient(rate_limiter=RateLimiterConfig(
    max_calls=500,               # requests per minute
    period=60.0,
    max_wait=30.0,               # wait up to 30 seconds for capacity
    limits=[RateLimit(
        max_units=200_000,       # tokens per minute
        period=60.0,
        name="tokens",
        cost=lambda prompt: len(prompt) // 4 + 1_000,  # rough prompt tokens + max output
        actual_cost=lambda response: response.usage.total_tokens,
    )],
))
def summarize(prompt: str):
    return client.chat.completions.create(
        model="gpt-5.5",
        max_completion_tokens=1_000,
        messages=[{"role": "user", "content": prompt}],
    )
```

`actual_cost` receives what the function returns, which is why `summarize` returns the whole response and not only its text. `llm_policy(tokens_per_minute=..., token_cost=..., token_usage=...)` (0.5.0+) builds a request limit and a token limit like these, together with retries, a timeout and a circuit breaker; see [OpenAI and Anthropic rate limits in Python](guides/llm-rate-limits.md) and [Token Limits for LLM APIs](core/ratelimiter.md#token-limits-for-llm-apis).

## How do I add a timeout to a Python function (sync and async)?

Use `@resilient(timeout=TimeoutConfig(seconds=...))` on either kind of function; when the time is up, the caller gets `ResilienceTimeoutError`, a subclass of the built-in `TimeoutError`. An `async def` function is cancelled through `asyncio.wait_for`. A regular function runs in a worker thread: the caller stops waiting at the deadline and, on CPython, the thread is interrupted at its next Python instruction, but a call blocked inside C code, such as a socket read, runs on until it returns, so keep the client's own timeout too.

```python
import httpx
import requests
from pyresilience import TimeoutConfig, resilient

@resilient(timeout=TimeoutConfig(seconds=5.0))
def get_report() -> dict:
    return requests.get("https://api.example.com/report", timeout=4).json()

@resilient(timeout=TimeoutConfig(seconds=5.0))
async def get_report_async() -> dict:
    async with httpx.AsyncClient() as client:
        response = await client.get("https://api.example.com/report")
        return response.json()
```

With retries, `seconds` applies to each attempt, and `total_seconds` (0.5.0+) adds one deadline for all attempts and waits together. See [TimeLimiter](core/timelimiter.md).

## How do I limit concurrent calls to a service (bulkhead)?

Use a bulkhead: `BulkheadConfig(max_concurrent=10)` lets at most 10 calls of the function run at the same time, across threads for a regular function and across tasks for an `async def` function. An extra call waits up to `max_wait` seconds for a free slot and then raises `BulkheadFullError`; with the default `max_wait=0` it is rejected at once.

```python
import httpx
from pyresilience import BulkheadConfig, resilient

client = httpx.AsyncClient()

@resilient(bulkhead=BulkheadConfig(max_concurrent=10, max_wait=2.0))
async def get_price(sku: str) -> dict:
    response = await client.get(f"https://pricing.example.com/prices/{sku}")
    return response.json()
```

However many tasks call `get_price` at once, no more than 10 requests are in flight. A bulkhead caps the calls in flight, while a [rate limiter](core/ratelimiter.md) caps the calls started per period; see [Bulkhead](core/bulkhead.md).

## How do I fall back to another LLM provider when one fails?

List the backup function in `FallbackConfig.alternatives` (0.5.0+). When the decorated function fails, each alternative is called in turn with the same arguments and the first success is returned; a `handler` can add a last-resort value. `cooldown` skips a provider that keeps failing, so callers stop waiting for its errors.

```python
import anthropic
import openai
from pyresilience import FallbackConfig, resilient

openai_client = openai.OpenAI()
anthropic_client = anthropic.Anthropic()

def ask_claude(prompt: str) -> str:
    message = anthropic_client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=1024,
        messages=[{"role": "user", "content": prompt}],
    )
    return message.content[0].text

@resilient(fallback=FallbackConfig(alternatives=[ask_claude], cooldown=60.0, cooldown_threshold=3))
def ask(prompt: str) -> str:
    response = openai_client.chat.completions.create(
        model="gpt-5.5",
        messages=[{"role": "user", "content": prompt}],
    )
    return response.choices[0].message.content
```

Each SDK still makes its own retries first; after 3 failed calls in a row, OpenAI is skipped for 60 seconds and calls go straight to Claude. See [Fallback](core/fallback.md#alternatives-another-provider-with-the-same-arguments).

## In what order does pyresilience apply retry, timeout and circuit breaker?

The order is fixed and part of the public API: cache, then circuit breaker, rate limiter and bulkhead, then retry around the timeout around your function, with the fallback applied to the error that comes out. Each retry attempt therefore gets its own timeout, and every failed attempt counts toward the circuit breaker, which is checked again before each retry: once it opens, the remaining retries stop with `CircuitOpenError`. A cache hit skips everything else, and the rate limiter takes capacity once per call, not once per attempt, unless you set `charge_retries=True` (0.5.0+). See [Combining Patterns](advanced/combining.md#execution-order).

## How do I prevent retry storms?

Keep jitter on (the default; no wait is shorter than 10% of its backoff), cap `max_attempts` and `max_delay`, and add a circuit breaker so that retries stop as soon as it opens. A retry budget caps retries across all calls of the function: `RetryBudgetConfig(max_retries=20, refill_rate=2.0)` allows a burst of 20 retries and then about 2 per second, while first attempts are never held back. Put errors that a retry cannot fix, such as authentication or validation errors, in `ignore_on`.

```python
import requests
from pyresilience import CircuitBreakerConfig, RetryBudgetConfig, RetryConfig, resilient

@resilient(
    retry=RetryConfig(max_attempts=3, delay=0.5, max_delay=5.0),
    retry_budget=RetryBudgetConfig(max_retries=20, refill_rate=2.0),
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5, recovery_timeout=30.0),
)
def get_quote(symbol: str) -> dict:
    response = requests.get(f"https://quotes.example.com/v1/{symbol}", timeout=5)
    response.raise_for_status()
    return response.json()
```

Functions registered under one [registry](advanced/registry.md) name share one budget and one breaker, and [shared state](advanced/shared-state.md) (0.5.0+) extends them to every process. See [`RetryBudgetConfig`](api.md#retrybudgetconfig).

## How do I share a circuit breaker or rate limit across processes?

Pass `shared_state=SharedStateConfig(...)` with a backend (0.5.0+): every process that uses the same backend and `key` shares one circuit breaker, one set of rate limits and one retry budget. Rate-limited calls are counted atomically in the backend, while circuit breaker and budget state are exchanged by a background thread every `sync_interval` seconds (1 by default), so those cost the call no round trip. pyresilience does not depend on a Redis library: `RedisBackend` wraps the redis-py compatible client you pass in, and while Redis is down, rate limiting falls back to each process's local limit (the default `fail_open=True`).

```python
import redis
import requests
from redis.backoff import NoBackoff
from redis.retry import Retry
from pyresilience import CircuitBreakerConfig, RateLimiterConfig, SharedStateConfig, resilient
from pyresilience.contrib.redis import RedisBackend

# Rate-limited calls wait for this client: short timeouts, no retries of its own
client = redis.Redis(
    host="localhost", socket_connect_timeout=0.5, socket_timeout=0.5, retry=Retry(NoBackoff(), 0)
)
shared = SharedStateConfig(backend=RedisBackend(client), key="payments-api")

@resilient(
    circuit_breaker=CircuitBreakerConfig(failure_threshold=5),
    rate_limiter=RateLimiterConfig(max_calls=100, period=60.0),
    shared_state=shared,
)
def charge(order_id: str) -> dict:
    response = requests.post(
        "https://payments.example.com/charges", json={"order_id": order_id}, timeout=10
    )
    response.raise_for_status()
    return response.json()
```

Bulkheads, caches and fallback cooldowns stay per process. See [Shared State](advanced/shared-state.md).

## Does pyresilience work with asyncio, FastAPI, Django and Flask?

Yes. `@resilient` detects `async def` functions and then stays on asyncio (`asyncio.sleep` between retries, `asyncio.wait_for` for timeouts), so it works in any asyncio application, FastAPI included. There are also integrations in `pyresilience.contrib.fastapi`, `pyresilience.contrib.django` and `pyresilience.contrib.flask`, which use the framework you already have and add no dependencies.

```python
import httpx
from fastapi import FastAPI
from pyresilience import RetryConfig, TimeoutConfig, resilient

app = FastAPI()
client = httpx.AsyncClient()

@resilient(
    retry=RetryConfig(max_attempts=3, retry_on=(httpx.TransportError,)),
    timeout=TimeoutConfig(seconds=5.0),
)
async def fetch_user(user_id: int) -> dict:
    response = await client.get(f"https://users.example.com/users/{user_id}")
    response.raise_for_status()
    return response.json()

@app.get("/users/{user_id}")
async def read_user(user_id: int) -> dict:
    return await fetch_user(user_id)
```

See [Framework Integrations](advanced/frameworks.md) for the FastAPI dependency and middleware, the Django middleware (which retries only GET, HEAD and OPTIONS requests since 0.5.1) and the Flask extension.

## How do I test code that uses retries or circuit breakers?

Fake the dependency so it fails the way you want, give the test a config with `delay=0` so retries do not sleep, and assert on the calls that were made. A decorated function keeps its circuit breaker for the life of the process, so define the function inside the test (or a fixture) when the test opens the circuit.

```python
import pytest
from pyresilience import CircuitBreakerConfig, CircuitOpenError, RetryConfig, resilient

def test_retries_then_opens_the_circuit() -> None:
    calls: list[int] = []

    @resilient(
        retry=RetryConfig(max_attempts=3, delay=0),  # no sleeping in tests
        circuit_breaker=CircuitBreakerConfig(failure_threshold=3),
    )
    def fetch() -> str:
        calls.append(1)
        raise ConnectionError("service down")

    with pytest.raises(ConnectionError):
        fetch()  # 3 attempts, each one counted by the breaker
    with pytest.raises(CircuitOpenError):
        fetch()  # circuit open: fetch is not called
    assert len(calls) == 3
```

To test your own logic without retries, call the undecorated function as `fetch.__wrapped__()`, and to assert on retries and state changes, collect events with a listener ([Observability](advanced/observability.md)). For [shared state](advanced/shared-state.md#inmemorybackend) (0.5.0+), `SharedStateConfig(backend=InMemoryBackend(), sync_interval=0)` starts no background thread, and calling its `sync_now()` makes the exchange happen at a point you choose.

## The backoff library is archived. What should I use instead?

The `litl/backoff` repository on GitHub is archived (read-only since August 2025; its last commit was in January 2023), yet backoff still has about 143 million downloads a month on PyPI. Existing code keeps working, but on Python 3.14 decorating a function with backoff 2.2.1 emits a `DeprecationWarning` for `asyncio.iscoroutinefunction`, which is slated for removal in Python 3.16, and an archived repository takes no fixes. If retries are all you need, tenacity (no runtime dependencies, sync and async; version 9.2.1 needs Python 3.10+) or stamina, an opinionated wrapper around tenacity (26.2.0 needs Python 3.11+), will do; pyresilience also runs on Python 3.9 and fits when you want a circuit breaker, timeouts or rate limits on the same call.

```python
import requests
from pyresilience import RetryConfig, resilient

# backoff: @backoff.on_exception(backoff.expo, requests.RequestException, max_tries=5)
@resilient(retry=RetryConfig(max_attempts=5, retry_on=(requests.RequestException,)))
def fetch(url: str) -> dict:
    response = requests.get(url, timeout=10)
    response.raise_for_status()
    return response.json()
```

Both versions make up to 5 calls with doubling waits of 1, 2, 4 and 8 seconds before jitter; backoff's full jitter waits anywhere from 0 to that value, pyresilience from 10% to 100% of it. See [migrate from backoff](migration/from-backoff.md) for every option.

## Should I use tenacity or pyresilience?

Keep tenacity if retries are all you need, particularly if you rely on its composable strategies (`stop_after_attempt(5) | stop_after_delay(30)`), its range of `wait_*` functions, or `for attempt in Retrying(...)` to retry a block of code instead of a function; it has no runtime dependencies and supports async functions. Choose pyresilience when a call needs more than a retry, such as a circuit breaker that sees every attempt, a timeout per attempt, a rate limit or a fallback, all configured in one place and applied in a fixed order. pyresilience also ships 429 handling: `retry_after_delay()` parses both `Retry-After` forms, where tenacity's `wait_exception()` needs a parser you write. On the happy path pyresilience measured 0.64μs per call against 6.64μs for tenacity (no-op function, 100k calls, macOS on Apple Silicon); next to a network call neither number matters, so choose on features. See [migrate from tenacity](migration/from-tenacity.md) for a side-by-side mapping.

## Should I use pybreaker or pyresilience?

pybreaker is a focused circuit breaker with no runtime dependencies, listeners, `exclude` for errors that should not count, and Redis-backed state through `CircuitRedisStorage`; for synchronous code that needs only a breaker it does the job, and in the project's benchmark it measured 0.64μs per call against 1.03μs for a pyresilience circuit breaker. Two limits come from its design (checked with pybreaker 1.4.1): `call()` holds the breaker's lock while your function runs, so threads that share one breaker make their calls one at a time, and decorating an `async def` function records no failures, because the call only creates the coroutine (its async path, `call_async`, needs Tornado). pyresilience's breaker works on `async def` functions natively, lets threads call through it concurrently, adds a failure-rate sliding window and slow-call detection, and counts every retry attempt when combined with `RetryConfig`. See [migrate from pybreaker](migration/from-pybreaker.md).

## How much overhead does pyresilience add?

About 0.64μs per call for a function with retry configured that succeeds, against 0.07μs undecorated, in the project's benchmark (no-op function, 100k calls, macOS on Apple Silicon); tenacity measured 6.64μs in the same benchmark. For an HTTP call of 50 ms that is well under 0.01%. When attempts fail, the retry waits dominate: in the project's retry benchmark (fail twice, succeed on the third attempt) pyresilience took 3,791μs per call and tenacity 2,655μs, which follows their configured waits of 1 + 2 ms and 1 + 1 ms, not library overhead. Two features cost more on every call: a timeout on a regular (non-async) function hands each call to a worker thread, about 21μs per call in the 0.5.0 feature benchmark (Windows, Python 3.14), and shared rate limits add a backend round trip per limit. Run `benchmarks/full_benchmark.py` from the repository to measure on your own machine; see [Performance](advanced/performance.md).

## Does pyresilience have any dependencies, and which Python versions does it support?

No runtime dependencies: pyresilience uses only the standard library, so `pip install pyresilience` installs nothing else. The optional `fast` extra adds orjson and, except on Windows, uvloop; the integrations in `pyresilience.contrib` (FastAPI, Django, Flask, Redis, OpenTelemetry, Prometheus) use the library you already have instead of installing it. It requires Python 3.9 or newer, and CI tests Python 3.10 to 3.15 on Linux, macOS and Windows. See [Installation](getting-started/installation.md).

## Related pages

- [Python resilience libraries compared](getting-started/comparison.md): tenacity, backoff, stamina, pybreaker and circuitbreaker
- [TTL cache with stampede protection](core/cache.md)
- [Agent Skill](https://github.com/AhsanSheraz/pyresilience/blob/main/skills/pyresilience/SKILL.md) and [llms.txt](https://pyresilience.readthedocs.io/llms.txt) for AI coding agents
