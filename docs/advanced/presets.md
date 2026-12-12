---
title: "Resilience Presets for HTTP, Database and LLM Calls"
description: "Ready-made pyresilience policies for HTTP APIs, databases, message queues and LLM APIs: tuned retry, timeout and circuit breaker defaults in a single call."
---

# Presets: Ready-Made Resilience Policies

pyresilience presets are opinionated default configurations for common integration patterns: `http_policy()`, `db_policy()`, `queue_policy()`, `strict_policy()` and `llm_policy()` each return retry, timeout and circuit breaker settings that you pass to `@resilient(**...)`. Instead of tuning every parameter, pick a preset that matches your use case.

## Available Presets

### `http_policy()`

Optimized for HTTP API calls — fast timeout, moderate retries, standard circuit breaker.

```python
import requests
from pyresilience import resilient
from pyresilience.presets import http_policy

@resilient(**http_policy())
def call_api(url: str) -> dict:
    return requests.get(url).json()
```

| Parameter | Default | Why |
|-----------|---------|-----|
| Timeout | 10s | APIs should respond quickly |
| Max attempts | 3 (2 retries) | Enough to handle transient failures |
| Retry delay | 0.5s | Start fast, backoff exponentially |
| Backoff factor | 2.0 | Standard exponential backoff |
| Max delay | 30s | Don't wait too long between retries |
| Circuit failure threshold | 5 | Open after 5 failures |
| Circuit recovery | 30s | Check again after 30 seconds |
| Jitter | Yes | Prevent thundering herd |

**Customizable:**

```python
from pyresilience import resilient, CacheConfig, RateLimiterConfig
from pyresilience.presets import http_policy

@resilient(**http_policy(
    timeout_seconds=5.0,
    max_attempts=5,
    circuit_failure_threshold=10,
    rate_limit=RateLimiterConfig(max_calls=100, period=60.0),
    cache=CacheConfig(max_size=256, ttl=300.0),
))
def call_api(): ...
```

### `db_policy()`

Optimized for database calls — longer timeout, fewer retries, connection pool protection.

```python
from pyresilience import resilient
from pyresilience.presets import db_policy

@resilient(**db_policy())
def query_db(sql: str) -> list:
    return cursor.execute(sql).fetchall()
```

| Parameter | Default | Why |
|-----------|---------|-----|
| Timeout | 30s | Queries can be slow |
| Max attempts | 2 (1 retry) | Fewer retries to avoid connection pile-up |
| Retry delay | 1.0s | Longer initial delay |
| Backoff factor | 1.5 | Less aggressive than HTTP |
| Max delay | 10s | Don't wait too long |
| Circuit failure threshold | 3 | Trip faster — DB issues are serious |
| Circuit recovery | 60s | Give the DB more time to recover |
| Bulkhead | 10 concurrent, waits up to 5s for a slot | Protect connection pool |

!!! note
    The timeout runs a sync function in a worker thread. Use a connection that may be used from another thread, for example one from a thread-safe pool. A `sqlite3` connection refuses this by default.

### `queue_policy()`

Optimized for message queue producers/consumers — more retries, higher failure tolerance.

```python
from pyresilience import resilient
from pyresilience.presets import queue_policy

@resilient(**queue_policy())
async def publish_message(msg: dict) -> None:
    await producer.send(msg)
```

| Parameter | Default | Why |
|-----------|---------|-----|
| Timeout | 15s | Moderate timeout |
| Max attempts | 5 (4 retries) | Messages should eventually be delivered |
| Retry delay | 2.0s | Longer delay for queue recovery |
| Backoff factor | 2.0 | Standard exponential |
| Max delay | 60s | Allow long waits for queue recovery |
| Circuit failure threshold | 10 | Higher tolerance — queues are bursty |
| Circuit recovery | 60s | Standard recovery time |

### `strict_policy()`

Fail-fast policy for latency-sensitive paths where slow is worse than failing.

```python
from pyresilience import resilient
from pyresilience.presets import strict_policy

@resilient(**strict_policy())
def cache_lookup(key: str) -> dict:
    return redis_client.get(key)
```

| Parameter | Default | Why |
|-----------|---------|-----|
| Timeout | 5s | Fail fast |
| Max attempts | 1 | No retries (1 total attempt) |
| Retry delay | 0.1s | Minimal delay |
| Backoff factor | 1.0 | No backoff |
| Max delay | 0.5s | Cap very low |
| Circuit failure threshold | 3 | Trip quickly |
| Circuit recovery | 60s | Standard recovery |
| Jitter | No | Deterministic for debugging |

### `llm_policy()`

Optimized for LLM APIs such as OpenAI and Anthropic, and other HTTP APIs that answer 429 — retries
on 429/5xx responses, honors the server's `Retry-After` header, and throttles client-side so you
hit the rate limit less often in the first place.

```python
from pyresilience import resilient, llm_policy

@resilient(**llm_policy())
def ask_model(prompt: str):
    return client.chat.completions.create(model="...", messages=[...])
```

| Parameter | Default | Why |
|-----------|---------|-----|
| Timeout | 60s | LLM responses can be slow |
| Max attempts | 4 (3 retries) | Room to wait out a short rate-limit window |
| Retry on exceptions | any `Exception` | Exclude terminal errors with `ignore_on`, or narrow with `retry_on` |
| Retry delay | 1.0s | Base for exponential backoff when no `Retry-After` is present |
| Retry on status | 429, 500, 502, 503, 504 | Retries these response codes via `retry_on_status()` |
| `Retry-After` handling | On, capped at 60s | `retry_after_delay()` parses the header; falls back to backoff |
| Rate limiter | 60 calls / 60s | Client-side smoothing to avoid 429s proactively |
| Circuit failure threshold | 5 | Stop hammering a failing provider |
| Circuit recovery | 30s | Re-probe after a short cool-down |
| `tokens_per_minute` | off | Optional token limit next to the call limit; needs `token_cost` or `token_usage` |
| `adaptive_rate_limit` | off | Follow `Retry-After` and rate-limit headers reported by the server |
| `rate_limit_max_wait` | 0s | How long a call waits for rate-limit capacity before it is rejected |

**Customizable:**

```python
from pyresilience import resilient, llm_policy

# AuthError and QuotaExceededError stand for your client's exception types
@resilient(**llm_policy(
    max_calls=500, period=60.0,                  # paid-tier rate limits
    retry_on_status_codes=(429,),                # only retry rate limits
    ignore_on=(AuthError, QuotaExceededError),   # terminal errors: no retry, no circuit failure
    max_concurrent=8,                            # optional bulkhead
))
def ask_model(prompt: str): ...
```

**Token limits and server feedback** (pyresilience 0.5.0 or later):

```python
from pyresilience import resilient, llm_policy

@resilient(**llm_policy(
    tokens_per_minute=90_000,
    token_cost=lambda prompt: len(prompt) // 4 + 256,          # reserved before the call
    token_usage=lambda response: response.usage.total_tokens,  # settled after the call
    adaptive_rate_limit=True,
    rate_limit_max_wait=10.0,
))
def ask_model(prompt: str): ...
```

With `tokens_per_minute` set, retries are charged against the limits as well, because every
retry spends real tokens. See [RateLimiter](../core/ratelimiter.md#token-limits-for-llm-apis).

`ignore_on` propagates to **both** the retry and the circuit breaker configs — terminal client
errors fail fast and don't trip the circuit. See [HTTP & LLM Helpers](http.md) for the underlying
`retry_on_status()` / `retry_after_delay()` building blocks.

## Custom Presets

Create your own presets following the same pattern:

```python
from pyresilience import RetryConfig, TimeoutConfig, CircuitBreakerConfig, RateLimiterConfig

def my_api_policy(**overrides):
    defaults = {
        "retry": RetryConfig(max_attempts=3, delay=0.5),
        "timeout": TimeoutConfig(seconds=15),
        "circuit_breaker": CircuitBreakerConfig(failure_threshold=5),
        "rate_limiter": RateLimiterConfig(max_calls=50, period=1.0),
    }
    defaults.update(overrides)
    return defaults
```

## Related pages

- [Rate limit LLM API calls with `llm_policy()`](../guides/llm-rate-limits.md#what-does-llm_policy-set-up)
- [Who should retry 429s: pyresilience or the OpenAI and Anthropic SDKs](../guides/retry-http-429.md#who-should-retry-429-pyresilience-or-the-openai-and-anthropic-sdks)
